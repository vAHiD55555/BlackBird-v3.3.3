"""کلاینت HTTP کوچک (فقط standard library) + امضای HMAC."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from ..security.redact import redact_text

UA = "BlackBird/1.0 (+rule-first)"


class LiveError(RuntimeError):
    """هر خطای زیرساخت زنده (شبکه/بروکر/فید)."""


def _request(url: str, method: str, headers: Dict[str, str],
             body: Optional[bytes], timeout: float) -> Any:
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:      # 4xx/5xx
        detail = exc.read()[:300].decode("utf-8", "replace")
        raise LiveError(f"HTTP {exc.code} {redact_text(url)}: {redact_text(detail)}") from exc
    except urllib.error.URLError as exc:
        raise LiveError(f"network {redact_text(url)}: {redact_text(exc.reason)}") from exc
    except TimeoutError as exc:
        raise LiveError(f"timeout {redact_text(url)}") from exc
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise LiveError(f"bad json from {redact_text(url)}") from exc


def get_json(url: str, headers: Optional[Dict[str, str]] = None,
             timeout: float = 6.0) -> Any:
    return _request(url, "GET", headers or {}, None, timeout)


def post_json(url: str, payload: Dict[str, Any],
              headers: Optional[Dict[str, str]] = None,
              timeout: float = 8.0) -> Any:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return _request(url, "POST", h, body, timeout)


def sign_hmac(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def now_ms() -> int:
    return int(time.time() * 1000)


def with_retries(fn, attempts: int = 2, delay: float = 0.4):
    """تلاش مجدد ملایم؛ در نهایت LiveError."""
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            return fn()
        except LiveError as exc:
            last = exc
            if i + 1 < attempts:
                time.sleep(delay * (i + 1))
    raise LiveError(redact_text(str(last)))