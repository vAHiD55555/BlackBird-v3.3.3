"""تست‌های داشبورد موبایل: اخبار، وضعیت موتور، KILL و پنل ادمین."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from blackbird import server

RSS = b"""<?xml version="1.0" encoding="utf-8"?><rss><channel><title>Test Feed</title>
<item><title>Bitcoin holds a range</title><description>&lt;p&gt;Traders wait &amp;amp; watch.&lt;/p&gt;</description></item>
<item><title>Ether slips</title><link>http://example.test/eth</link></item>
</channel></rss>"""


class TestNewsParsing(unittest.TestCase):
    def setUp(self):
        server.NEWS_CACHE.update({"at": 0.0, "items": []})

    def test_parse_feed_contract_shape(self):
        items = server._parse_feed(RSS, "Fallback", 8)
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertEqual(set(item), {"title", "source", "summary"})
        self.assertEqual(items[0]["title"], "Bitcoin holds a range")
        self.assertEqual(items[0]["source"], "Test Feed")
        self.assertEqual(items[0]["summary"], "Traders wait & watch.")
        self.assertNotIn("<p>", items[0]["summary"])

    def test_fetch_news_returns_empty_on_error(self):
        with mock.patch.object(server.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertEqual(server.fetch_news(8), [])

    def test_fetch_news_is_cached(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        fake.read.return_value = RSS
        with mock.patch.object(server.urllib.request, "urlopen", return_value=fake) as call:
            first = server.fetch_news(8)
            second = server.fetch_news(8)
        self.assertEqual(first, second)
        self.assertEqual(call.call_count, 1)


class TestMobileHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=dict(headers or {}))
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def cookie(self, role: str) -> dict:
        session = server.ACCESS.create_session(
            f"{role}-mobile@blackbird.ir", "Test", "", f"sub-{role}", role)
        return {"Cookie": f"bb_session={session.token}"}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._old_var_dir = server.CFG.var_dir
        self._old_cache = dict(server.NEWS_CACHE)
        server.CFG.var_dir = self.tmp

    def tearDown(self):
        server.CFG.var_dir = self._old_var_dir
        server.NEWS_CACHE.update(self._old_cache)
        try:
            server.STATE["bird"].resume()
        except Exception:
            pass
        for path in sorted(self.tmp.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        try:
            self.tmp.rmdir()
        except OSError:
            pass

    # ---------- /api/news ----------
    def test_news_is_public_and_shaped(self):
        items = [{"title": "BTC up", "source": "Desk", "summary": "note"}]
        with mock.patch.object(server, "fetch_news", return_value=items):
            status, headers, body = self.request("GET", "/api/news")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))
        payload = json.loads(body)
        self.assertEqual(payload["items"], items)

    def test_news_never_returns_500(self):
        with mock.patch.object(server, "fetch_news", side_effect=RuntimeError("boom")):
            status, _, body = self.request("GET", "/api/news")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"], [])

    # ---------- /api/mobile/status ----------
    def test_mobile_status_requires_session(self):
        status, _, _ = self.request("GET", "/api/mobile/status")
        self.assertEqual(status, 401)

    def test_mobile_status_no_engine_has_nulls(self):
        status, _, body = self.request("GET", "/api/mobile/status",
                                       headers=self.cookie("user"))
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["source"], "no-data")
        self.assertIsNone(payload["account"]["equity"])
        self.assertIsNone(payload["account"]["sharpe"])
        self.assertEqual(payload["positions"], [])
        self.assertEqual(payload["equity_curve"], [])
        # سقف‌های ریسک از پیکربندی واقعی می‌آیند، نه از داده ساختگی
        self.assertEqual(payload["risk"]["per_trade_pct"], 0.005)

    def test_mobile_status_ignores_orphan_live_state(self):
        (self.tmp / "live_state.json").write_text(json.dumps({
            "equity": 10000.0, "day": "2026-12-12",
            "start_of_day_equity": 10000.0, "peak_equity": 10000.0,
        }), encoding="utf-8")
        status, _, body = self.request("GET", "/api/mobile/status",
                                       headers=self.cookie("user"))
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["source"], "no-data")
        self.assertIsNone(payload["account"]["equity"])
        self.assertIsNone(payload["account"]["today_pnl"])

    def test_mobile_status_reads_engine_state(self):
        import time
        now = time.time()
        (self.tmp / "engine_status.json").write_text(json.dumps({
            "at": "2026-12-12 10:00:00", "executed": True, "seconds": 1.2, "error": "",
            "snapshot": {"ts": now, "stale_seconds": 180, "price": 100.0,
                         "equity": 1010.0, "drawdown_pct": 1.0,
                         "trades_today": 2, "stop_price": 95.0,
                         "mode": "paper", "symbol": "BTCUSDT", "feed": "binance"},
        }), encoding="utf-8")
        today = time.strftime("%Y-%m-%d", time.gmtime())
        (self.tmp / "live_state.json").write_text(json.dumps({
            "equity": 1010.0, "day": today, "start_of_day_equity": 1000.0,
            "peak_equity": 1020.0, "halted": False,
        }), encoding="utf-8")
        (self.tmp / "broker_paper.json").write_text(json.dumps({
            "cash": 0.0, "qty": 2.0, "entry": 100.0,
        }), encoding="utf-8")

        status, _, body = self.request("GET", "/api/mobile/status",
                                       headers=self.cookie("user"))
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["source"], "engine")
        self.assertEqual(payload["account"]["equity"], 1010.0)
        self.assertEqual(payload["account"]["today_pnl"], 10.0)
        self.assertEqual(payload["account"]["drawdown_pct"], 0.01)
        self.assertEqual(len(payload["positions"]), 1)
        position = payload["positions"][0]
        self.assertEqual(position["symbol"], "BTCUSDT")
        self.assertEqual(position["side"], "long")
        self.assertEqual(position["stop"], 95.0)
        self.assertEqual(position["pnl"], 0.0)
        self.assertEqual(payload["market"]["exposure_pct"],
                         round(2.0 * 100.0 / 1010.0, 6))

    # ---------- KILL ----------
    def test_same_origin_accepts_proxy_host(self):
        status, _, _ = self.request(
            "POST", "/api/kill", body="{}",
            headers={**self.cookie("admin"), "Content-Type": "application/json",
                     "Origin": "https://panel.example",
                     "X-Forwarded-Host": "panel.example",
                     "X-Forwarded-Proto": "https"})
        self.assertEqual(status, 200)

    def test_same_origin_accepted_via_sec_fetch_site(self):
        """پراکسی Host داخلی می‌فرستد؛ مرورگر Sec-Fetch-Site= same-origin می‌گذارد."""
        status, _, _ = self.request(
            "POST", "/api/kill", body="{}",
            headers={**self.cookie("admin"), "Content-Type": "application/json",
                     "Origin": "https://public.example",
                     "Host": "10.0.0.5:3003",
                     "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(status, 200)

    def test_cross_origin_still_rejected_with_proxy_headers(self):
        status, _, _ = self.request(
            "POST", "/api/kill", body="{}",
            headers={**self.cookie("admin"), "Content-Type": "application/json",
                     "Origin": "https://evil.example",
                     "X-Forwarded-Host": "panel.example"})
        self.assertEqual(status, 403)

    def test_kill_requires_admin(self):
        status, _, _ = self.request(
            "POST", "/api/kill", body="{}",
            headers={**self.cookie("user"), "Content-Type": "application/json"})
        self.assertEqual(status, 403)
        self.assertFalse((self.tmp / "kill.flag").exists())

    def test_kill_writes_flag_and_log(self):
        status, _, body = self.request(
            "POST", "/api/kill", body="{}",
            headers={**self.cookie("admin"), "Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["halted"])
        self.assertTrue((self.tmp / "kill.flag").is_file())
        log = (self.tmp / "kill_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(log), 1)
        self.assertEqual(json.loads(log[0])["by"], "admin-mobile@blackbird.ir")

    # ---------- admin panel ----------
    def test_admin_panel_is_admin_only(self):
        status, _, _ = self.request("GET", "/api/panel",
                                    headers=self.cookie("user"))
        self.assertEqual(status, 403)
        status, _, body = self.request("GET", "/api/panel",
                                       headers=self.cookie("admin"))
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertIn("env", payload)
        self.assertEqual(payload["user"]["role"], "admin")

    def test_admin_panel_saves_settings(self):
        status, _, _ = self.request(
            "POST", "/api/panel",
            body=json.dumps({"title": "T1", "welcome": "W", "warning": "X"}),
            headers={**self.cookie("admin"), "Content-Type": "application/json"})
        self.assertEqual(status, 200)
        saved = json.loads((self.tmp / "admin_panel.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["title"], "T1")

    # ---------- assets ----------
    def test_mobile_assets_are_served(self):
        for path in ("/static/brand/blackbird_mark.webp",
                     "/static/brand/blackbird_stone_bg.webp",
                     "/static/brand/blackbird_logo.webp"):
            status, _, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body)


if __name__ == "__main__":
    unittest.main()
