"""Root entrypoint for Vercel's Python builder.

Vercel looks for a top-level ``app`` / ``application`` / ``handler`` variable.
``blackbird.server:Handler`` is a ``BaseHTTPRequestHandler`` subclass, so it is
exposed as ``handler``.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from blackbird.server import Handler as handler  # noqa: E402,F401
