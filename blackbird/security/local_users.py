"""کاربران محلی — ورود با نام کاربری و رمز، بدون وابستگی خارجی.

قواعد:
- رمز هرگز ذخیره نمی‌شود؛ فقط PBKDF2-HMAC-SHA256 با نمک تصادفی و
  مقایسهٔ ثابت‌زمان (hmac.compare_digest).
- فایل کاربران پیش‌فرض `var/users.json` است (در .gitignore) و با دسترسی
  فقط‌مالک نوشته می‌شود.
- ساخت کاربر فقط با اسکریپت `scripts/add_user.py` انجام می‌شود؛ هیچ مسیری
  در وب کاربر نمی‌سازد.
- اگر فایل نباشد، هیچ ورود رمزی وجود ندارد (fail-closed).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Optional

ALGO = "pbkdf2_sha256"
ITERATIONS = 200_000
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
ROLES = ("admin", "employer", "user")


def users_path() -> Path:
    raw = (os.environ.get("BLACKBIRD_USERS_FILE") or "").strip()
    if raw:
        return Path(raw)
    var_dir = (os.environ.get("BLACKBIRD_VAR_DIR") or "").strip()
    base = Path(var_dir) if var_dir else Path(__file__).resolve().parents[2] / "var"
    return base / "users.json"


def _hash(password: str, salt: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
    ).hex()


def hash_password(password: str, iterations: int = ITERATIONS) -> dict:
    salt = secrets.token_hex(16)
    return {"algo": ALGO, "salt": salt, "iterations": iterations,
            "hash": _hash(password, salt, iterations)}


def load_users(path: Optional[Path] = None) -> list[dict]:
    target = path or users_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    users = raw.get("users") if isinstance(raw, dict) else None
    if not isinstance(users, list):
        return []
    return [u for u in users if isinstance(u, dict) and u.get("username")]


def save_users(users: list[dict], path: Optional[Path] = None) -> None:
    target = path or users_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "users": users}
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)


def has_users(path: Optional[Path] = None) -> bool:
    return bool(load_users(path))


def verify(username: str, password: str, path: Optional[Path] = None) -> Optional[dict]:
    """بررسی نام کاربری و رمز؛ درستی → رکورد کاربر، وگرنه None."""
    username = (username or "").strip()
    if not username or not password:
        return None
    for user in load_users(path):
        if str(user.get("username", "")).lower() != username.lower():
            continue
        try:
            iterations = int(user.get("iterations") or ITERATIONS)
        except (TypeError, ValueError):
            return None
        expected = str(user.get("hash") or "")
        actual = _hash(password, str(user.get("salt") or ""), iterations)
        if expected and hmac.compare_digest(expected, actual):
            return user
        return None
    return None


def add_user(username: str, password: str, role: str = "user",
             name: str = "", path: Optional[Path] = None) -> dict:
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError("نام کاربری باید ۳ تا ۳۲ نویسه از A-Z a-z 0-9 . _ - باشد")
    if len(password or "") < 10:
        raise ValueError("رمز باید حداقل ۱۰ نویسه باشد")
    if role not in ROLES:
        raise ValueError("نقش باید admin، employer یا user باشد")
    users = load_users(path)
    for user in users:
        if str(user["username"]).lower() == username.lower():
            raise ValueError("این نام کاربری از قبل وجود دارد")
    record = {
        "username": username,
        "name": (name or username).strip(),
        "role": role,
        "created_at": int(time.time()),
        **hash_password(password),
    }
    users.append(record)
    save_users(users, path)
    return record


def remove_user(username: str, path: Optional[Path] = None) -> bool:
    users = load_users(path)
    kept = [u for u in users if str(u["username"]).lower() != (username or "").strip().lower()]
    if len(kept) == len(users):
        return False
    save_users(kept, path)
    return True
