"""Tests for dashboard/engine persisted-state integration."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from blackbird import server


class TestEngineStateIntegration(unittest.TestCase):
    def setUp(self):
        self._old_var_dir = server.CFG.var_dir
        self._old_botkeep = os.environ.get("BOTKEEP_MODE")
        os.environ["BOTKEEP_MODE"] = "1"
        self.tmp = Path(tempfile.mkdtemp())
        server.CFG.var_dir = self.tmp

    def tearDown(self):
        server.CFG.var_dir = self._old_var_dir
        if self._old_botkeep is None:
            os.environ.pop("BOTKEEP_MODE", None)
        else:
            os.environ["BOTKEEP_MODE"] = self._old_botkeep
        # best-effort cleanup
        for p in sorted(self.tmp.rglob("*"), reverse=True):
            if p.is_file() or p.is_symlink():
                p.unlink()
            elif p.is_dir():
                p.rmdir()
        try:
            self.tmp.rmdir()
        except OSError:
            pass

    def _session(self):
        return server.ACCESS.create_session(
            "admin-engine@blackbird.ir", "Test", "", "sub-engine", "admin"
        )

    def _write_status(self, payload):
        (self.tmp).mkdir(parents=True, exist_ok=True)
        (self.tmp / "engine_status.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def test_missing_state_is_no_data(self):
        overview = server.build_overview(self._session())
        self.assertEqual(overview["market"]["source"], "no-data")
        self.assertIsNone(overview["market"]["price"])
        self.assertFalse(overview["engine"]["available"])
        self.assertFalse(overview["engine"]["status_file_exists"])

    def test_invalid_state_is_no_data(self):
        self.tmp.mkdir(parents=True, exist_ok=True)
        (self.tmp / "engine_status.json").write_text("{bad json", encoding="utf-8")
        overview = server.build_overview(self._session())
        self.assertEqual(overview["market"]["source"], "no-data")
        self.assertIsNone(overview["market"]["price"])
        self.assertFalse(overview["engine"]["available"])
        self.assertTrue(overview["engine"]["errors"])

    def test_empty_state_is_no_data(self):
        self.tmp.mkdir(parents=True, exist_ok=True)
        (self.tmp / "engine_status.json").write_text("   ", encoding="utf-8")
        overview = server.build_overview(self._session())
        self.assertEqual(overview["market"]["source"], "no-data")
        self.assertFalse(overview["engine"]["available"])

    def test_engine_state_sources_market(self):
        now = time.time()
        self._write_status({
            "at": "2026-12-07 04:33:32",
            "seconds": 0.02,
            "executed": False,
            "error": "",
            "snapshot": {
                "ts": now,
                "symbol": "BTCUSDT",
                "price": 12345.67,
                "feed": "bybit",
                "mode": "paper",
                "stale_seconds": 180,
            },
        })
        overview = server.build_overview(self._session())
        self.assertEqual(overview["market"]["source"], "engine")
        self.assertEqual(overview["market"]["price"], 12345.67)
        self.assertEqual(overview["market"]["feed"], "bybit")
        self.assertFalse(overview["market"]["stale"])
        self.assertTrue(overview["engine"]["available"])
        self.assertEqual(overview["provenance"]["market"], "engine:bybit")

    def test_stale_state_is_marked_stale(self):
        old = time.time() - 1000
        self._write_status({
            "at": "2026-12-07 04:00:00",
            "seconds": 0.02,
            "executed": False,
            "error": "",
            "snapshot": {
                "ts": old,
                "symbol": "BTCUSDT",
                "price": 111.0,
                "feed": "binance",
                "mode": "paper",
                "stale_seconds": 180,
            },
        })
        overview = server.build_overview(self._session())
        self.assertEqual(overview["market"]["source"], "engine")
        self.assertEqual(overview["market"]["price"], 111.0)
        self.assertTrue(overview["market"]["stale"])
        self.assertFalse(overview["engine"]["fresh"])

    def test_read_engine_state_missing(self):
        state = server.read_engine_state(cfg=server.CFG)
        self.assertFalse(state["available"])
        self.assertEqual(state["engine_status_reason"], "missing")
        self.assertTrue(state["errors"] == [] or state["errors"] is not None)


if __name__ == "__main__":
    unittest.main()

