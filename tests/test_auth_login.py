"""تست‌های ورود با نام کاربری/رمز و ورود گیت‌هاب."""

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
from blackbird.security import local_users


class TestPasswordLogin(unittest.TestCase):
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

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.users_file = self.tmp / "users.json"
        self._old_users = os.environ.get("BLACKBIRD_USERS_FILE")
        os.environ["BLACKBIRD_USERS_FILE"] = str(self.users_file)
        server.ACCESS.throttle._blocked.clear()
        server.ACCESS.throttle._failures.clear()

    def tearDown(self):
        if self._old_users is None:
            os.environ.pop("BLACKBIRD_USERS_FILE", None)
        else:
            os.environ["BLACKBIRD_USERS_FILE"] = self._old_users
        for path in sorted(self.tmp.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        self.tmp.rmdir()

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=dict(headers or {}))
        response = conn.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        conn.close()
        return result

    def post_password(self, username, password):
        return self.request(
            "POST", "/api/auth/password",
            body=json.dumps({"username": username, "password": password}),
            headers={"Content-Type": "application/json"},
        )

    # ---------- رمز ----------
    def test_password_login_grants_session(self):
        local_users.add_user("boss", "correct-horse-battery", "admin")
        status, headers, body = self.post_password("boss", "correct-horse-battery")
        self.assertEqual(status, 200, body)
        self.assertTrue(json.loads(body)["ok"])
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("bb_session=", cookie)
        self.assertIn("HttpOnly", cookie)
        token = cookie.split("bb_session=", 1)[1].split(";", 1)[0]
        status, _, _ = self.request("GET", "/api/mobile/status",
                                    headers={"Cookie": f"bb_session={token}"})
        self.assertEqual(status, 200)
        session = server.ACCESS.get_session(token)
        self.assertIsNotNone(session)
        self.assertEqual(session.role, "admin")

    def test_wrong_password_is_rejected(self):
        local_users.add_user("boss", "correct-horse-battery", "user")
        status, _, body = self.post_password("boss", "wrong-password")
        self.assertEqual(status, 401)
        self.assertFalse(json.loads(body)["ok"])

    def test_unknown_user_is_rejected(self):
        local_users.add_user("boss", "correct-horse-battery", "user")
        status, _, _ = self.post_password("nobody", "correct-horse-battery")
        self.assertEqual(status, 401)

    def test_no_users_file_fails_closed(self):
        status, _, _ = self.post_password("boss", "correct-horse-battery")
        self.assertEqual(status, 401)

    def test_password_is_not_stored_in_plain_text(self):
        local_users.add_user("boss", "correct-horse-battery", "admin")
        raw = self.users_file.read_text(encoding="utf-8")
        self.assertNotIn("correct-horse-battery", raw)
        self.assertIn("pbkdf2_sha256", raw)

    def test_session_reports_password_enabled(self):
        status, _, body = self.request("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["password_enabled"])
        local_users.add_user("boss", "correct-horse-battery", "user")
        _, _, body = self.request("GET", "/api/session")
        self.assertTrue(json.loads(body)["password_enabled"])

    # ---------- گیت‌هاب ----------
    def test_github_disabled_redirects_with_flag(self):
        status, headers, _ = self.request("GET", "/api/auth/github/start")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/dashboard?auth=github_off")

    def test_github_start_builds_authorize_redirect(self):
        with mock.patch.dict(os.environ, {"GITHUB_CLIENT_ID": "gh-test-id",
                                          "GITHUB_CLIENT_SECRET": "gh-test-secret"}):
            status, headers, _ = self.request("GET", "/api/auth/github/start")
        self.assertEqual(status, 302)
        location = headers.get("Location", "")
        self.assertTrue(location.startswith("https://github.com/login/oauth/authorize?"))
        self.assertIn("client_id=gh-test-id", location)
        self.assertIn("state=", location)
        self.assertIn("bb_gh_state=", headers.get("Set-Cookie", ""))

    def test_github_callback_rejects_bad_state(self):
        with mock.patch.dict(os.environ, {"GITHUB_CLIENT_ID": "gh-test-id",
                                          "GITHUB_CLIENT_SECRET": "gh-test-secret"}):
            status, headers, _ = self.request(
                "GET", "/api/auth/github/callback?code=abc&state=wrong",
                headers={"Cookie": "bb_gh_state=expected"},
            )
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), "/dashboard?auth=state")

    def test_github_session_flag(self):
        with mock.patch.dict(os.environ, {"GITHUB_CLIENT_ID": "gh-test-id"}):
            _, _, body = self.request("GET", "/api/session")
        self.assertTrue(json.loads(body)["github_enabled"])

    def test_login_page_has_github_and_password_ui(self):
        _, _, body = self.request("GET", "/dashboard")
        self.assertIn(b'id="githubBtn"', body)
        self.assertIn(b'id="passForm"', body)
        self.assertIn(b'id="passUser"', body)
        self.assertIn(b'id="passPass"', body)
        self.assertIn(b"/api/auth/github/start", body)
        self.assertIn(b"/api/auth/password", body)


if __name__ == "__main__":
    unittest.main()
