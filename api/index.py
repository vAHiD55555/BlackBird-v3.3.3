"""Vercel entrypoint for BlackBird."""

import os
import sys
import traceback

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_DIAG = ""

try:
    from blackbird.server import Handler as handler  # noqa: E402,F401
except Exception:
    _DIAG = traceback.format_exc() + "\n\nROOT FILES:\n" + "\n".join(sorted(os.listdir(_ROOT)))

    from http.server import BaseHTTPRequestHandler

    class handler(BaseHTTPRequestHandler):  # type: ignore[no-redef]
        def _out(self):
            body = _DIAG.encode("utf-8", "replace")
            self.send_response(500)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = _out
        do_POST = _out
