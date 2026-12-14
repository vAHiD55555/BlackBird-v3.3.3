"""AccessControl — کنترل دسترسی پیش‌فرض-بسته (default-deny).

قواعد:
- فقط فهرست کوتاه و صریحی از مسیرها عمومی است؛ هر چیز دیگر نیازمند جلسهٔ معتبر.
- عضویت سازمانی از راه ایمیل/دامنهٔ مجاز تعیین می‌شود؛ حساب گوگلِ بیرونی
  «معتبر» است اما «مجاز» نیست و فقط دموی کهکشان را می‌بیند.
- مسیرهای حساس (ops، تغییر پیکربندی، کنترل موتور) فقط برای نقش admin.
- ابتکار عمل با کارفرما نیست: هیچ مسیری با «ناشناس» باز نمی‌شود.

جلسه‌ها در حافظه نگه‌داری می‌شوند (سرور تک‌نمونه) و کوکی HttpOnly دارند؛
هیچ توکنی در JavaScript یا localStorage قرار نمی‌گیرد.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from . import local_users
from .cloudflare import CloudflareInfo, CloudflareShield
from .google_auth import GoogleAuth, GoogleAuthResult
from .ids import IntrusionDetector


class Role(str):
    ADMIN = "admin"
    EMPLOYER = "employer"
    USER = "user"

    @classmethod
    def all(cls) -> list[str]:
        return [cls.ADMIN, cls.EMPLOYER, cls.USER]

    @classmethod
    def hierarchy(cls) -> dict[str, int]:
        return {cls.USER: 1, cls.EMPLOYER: 2, cls.ADMIN: 3}

    @classmethod
    def label_fa(cls, role: str) -> str:
        return {
            cls.ADMIN: "مدیر سیستم",
            cls.EMPLOYER: "کارفرما",
            cls.USER: "کاربر سازمانی",
        }.get(role, role)


@dataclass
class Session:
    token: str
    email: str
    name: str
    picture: str
    sub: str
    role: str = Role.USER
    created_at: float = field(default_factory=time.time)
    last_access: float = field(default_factory=time.time)
    ip: str = ""
    ua_hash: str = ""
    ttl: float = 8 * 3600.0
    absolute_ttl: float = 24 * 3600.0

    def is_expired(self) -> bool:
        now = time.time()
        return (now - self.last_access > self.ttl) or (now - self.created_at > self.absolute_ttl)

    def has_role(self, required: str) -> bool:
        return Role.hierarchy().get(self.role, 0) >= Role.hierarchy().get(required, 0)

    def touch(self) -> None:
        self.last_access = time.time()


@dataclass
class AccessDecision:
    allowed: bool
    reason: str = ""
    user: Optional[Session] = None
    cf_info: Optional[CloudflareInfo] = None
    status_code: int = 200
    is_member: bool = True


class AuthThrottle:
    """محدودیت نرخ ورود — ضدحملهٔ brute-force روی توکن/حساب."""

    def __init__(self, max_failures: int = 10, window: float = 300.0, block_for: float = 600.0) -> None:
        self.max_failures = max_failures
        self.window = window
        self.block_for = block_for
        self._failures: dict[str, list[float]] = {}
        self._blocked: dict[str, float] = {}
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self._lock:
            until = self._blocked.get(ip)
            if until and time.time() < until:
                return True
            if until:
                del self._blocked[ip]
            return False

    def fail(self, ip: str) -> None:
        now = time.time()
        with self._lock:
            hits = [t for t in self._failures.get(ip, []) if now - t <= self.window]
            hits.append(now)
            self._failures[ip] = hits
            if len(hits) >= self.max_failures:
                self._blocked[ip] = now + self.block_for
                self._failures[ip] = []

    def reset(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


class AccessControl:
    # مسیرهای عمومی — حداقلی و صریح
    PUBLIC_EXACT: frozenset[str] = frozenset({
        "/",
        "/demo",
        "/dashboard",
        "/guide",
        "/health",
        "/healthz",
        "/readyz",
        "/api/public/status",
        "/api/news",
        "/api/auth/google",
        "/api/auth/password",
        "/api/auth/github/start",
        "/api/auth/github/callback",
        "/api/session",
        "/favicon.ico",
    })
    PUBLIC_PREFIXES: tuple[str, ...] = ("/static/",)

    # فقط admin
    ADMIN_PREFIXES: tuple[str, ...] = ("/ops/",)
    ADMIN_EXACT: frozenset[str] = frozenset({
        "/api/control",
        "/api/kill",
        "/api/panel",
        "/api/config/guard/apply",
        "/api/config/guard/approve",
        "/api/config/guard/reject",
        "/api/config/guard/ignore",
        "/api/vars/apply",
        "/api/telegram/poll",
        "/api/email/test",
        "/api/notify/test",
        "/api/weekly/run",
    })

    def __init__(self) -> None:
        self.google = GoogleAuth()
        self.cloudflare = CloudflareShield()
        self.ids = IntrusionDetector(window=60.0, max_requests=240)
        self.throttle = AuthThrottle()
        self.sessions: dict[str, Session] = {}
        self._lock = threading.RLock()
        self.email_roles: dict[str, str] = self._load_authorized_emails()
        self.allowed_domains: set[str] = {
            d.strip().lower()
            for d in os.environ.get("GOOGLE_ALLOWED_DOMAINS", "").split(",")
            if d.strip()
        }
        # مالک می‌تواند به شکل owner@x.com یا owner@x.com:admin و حتی فهرست
        # جداشده با ویرگول نوشته شود؛ پیش‌تر «:admin» بخشی از ایمیل حساب می‌شد
        # و مالک واقعی هرگز عضو شناخته نمی‌شد (حلقهٔ ورود).
        for owner_entry in os.environ.get("BLACKBIRD_OWNER_EMAIL", "").split(","):
            owner_entry = owner_entry.strip()
            if not owner_entry:
                continue
            owner_email, _, owner_role = owner_entry.partition(":")
            owner_email = owner_email.strip().lower()
            owner_role = owner_role.strip().lower() or Role.ADMIN
            if "@" not in owner_email or owner_role not in Role.all():
                continue
            self.email_roles[owner_email] = owner_role
        self.stats = {"requests": 0, "blocked": 0, "authed": 0, "cf_verified": 0,
                      "nonmember": 0, "denied_role": 0}

    # ---------- عضویت ----------
    @staticmethod
    def _load_authorized_emails() -> dict[str, str]:
        """email:role,email:role — ناشناس‌ها هرگز عضو نمی‌شوند."""
        raw = os.environ.get("GOOGLE_AUTHORIZED_EMAILS", "").strip()
        out: dict[str, str] = {}
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if ":" in entry:
                email, role = entry.split(":", 1)
            else:
                email, role = entry, Role.USER
            email, role = email.strip().lower(), role.strip().lower()
            if "@" not in email or role not in Role.all():
                continue
            out[email] = role
        return out

    def role_for(self, email: str, hosted_domain: str = "") -> Optional[str]:
        """نقش عضو سازمان؛ None یعنی غیرمجاز (دمو)."""
        email = (email or "").strip().lower()
        if not email:
            return None
        if email in self.email_roles:
            return self.email_roles[email]
        domain = email.split("@")[-1]
        if domain and domain in self.allowed_domains:
            return Role.USER
        hd = (hosted_domain or "").strip().lower()
        if hd and hd in self.allowed_domains:
            return Role.USER
        return None

    # ---------- جلسه ----------
    def create_session(self, email: str, name: str, picture: str, sub: str,
                       role: str, ip: str = "", user_agent: str = "") -> Session:
        token = secrets.token_urlsafe(32)
        sess = Session(
            token=token, email=email, name=name, picture=picture, sub=sub,
            role=role, ip=ip,
            ua_hash=hashlib.sha256((user_agent or "").encode("utf-8")).hexdigest()[:16],
        )
        with self._lock:
            self._purge_locked()
            # سقف جلسات فعال — جلوگیری از رشد بی‌کران حافظه
            if len(self.sessions) >= 500:
                oldest = sorted(self.sessions.values(), key=lambda s: s.last_access)[:100]
                for s in oldest:
                    self.sessions.pop(s.token, None)
            self.sessions[token] = sess
        return sess

    def get_session(self, token: str) -> Optional[Session]:
        if not token:
            return None
        with self._lock:
            sess = self.sessions.get(token)
            if sess is None:
                return None
            if sess.is_expired():
                self.sessions.pop(token, None)
                return None
            sess.touch()
            return sess

    def remove_session(self, token: str) -> None:
        with self._lock:
            self.sessions.pop(token or "", None)

    def _purge_locked(self) -> None:
        for token in [t for t, s in self.sessions.items() if s.is_expired()]:
            self.sessions.pop(token, None)

    # ---------- ورود گوگل ----------
    def authenticate_google(self, id_token: str, ip: str = "", user_agent: str = "") -> tuple[GoogleAuthResult, Optional[str]]:
        """تأیید توکن؛ بازگرداندن (نتیجه، نقش). نقش None = غیرعضو."""
        if self.throttle.blocked(ip):
            return GoogleAuthResult(ok=False, error="تلاش‌های ناموفق زیاد؛ چند دقیقه بعد تلاش کنید"), None
        result = self.google.verify_token(id_token)
        if not result.ok or result.user is None:
            self.throttle.fail(ip)
            return result, None
        role = self.role_for(result.user.email, result.user.hosted_domain)
        if role is None:
            self.stats["nonmember"] += 1
            self.throttle.reset(ip)
            return result, None
        self.throttle.reset(ip)
        return result, role

    # ---------- ورود با نام کاربری و رمز ----------
    def authenticate_password(self, username: str, password: str, ip: str = "") \
            -> tuple[Optional[dict], str]:
        """(رکورد کاربر، خطا). رمز فقط روی سرور و ثابت‌زمان بررسی می‌شود."""
        if self.throttle.blocked(ip):
            return None, "تلاش‌های ناموفق زیاد؛ چند دقیقه بعد تلاش کنید"
        record = local_users.verify(username, password)
        if record is None:
            self.throttle.fail(ip)
            return None, "نام کاربری یا رمز درست نیست"
        self.throttle.reset(ip)
        return record, ""

    def password_enabled(self) -> bool:
        return local_users.has_users()

    # ---------- تصمیم مسیر ----------
    def _is_public(self, base: str) -> bool:
        if base in self.PUBLIC_EXACT:
            return True
        return any(base.startswith(p) for p in self.PUBLIC_PREFIXES)

    def _is_admin_only(self, base: str) -> bool:
        return base in self.ADMIN_EXACT or any(base.startswith(p) for p in self.ADMIN_PREFIXES)

    def decide(self, remote_addr: str, headers, path: str, body: str = "",
               token: str = "") -> AccessDecision:
        self.stats["requests"] += 1

        cf_info = self.cloudflare.extract(remote_addr, headers)
        if cf_info.verified:
            self.stats["cf_verified"] += 1
        real_ip = cf_info.real_ip or remote_addr

        # IDS: فقط مسیر و User-Agent — بدنهٔ JSON دادهٔ کاربر است و نباید
        # باعث قرنطینهٔ مدیر شود (باگ self-DoS در نسخهٔ قبل).
        ev = self.ids.inspect(real_ip, path, headers.get("User-Agent", ""))
        if ev is not None and ev.severity in ("high", "medium"):
            self.stats["blocked"] += 1
            return AccessDecision(allowed=False, reason="درخواست مسدود شد (IDS)",
                                  cf_info=cf_info, status_code=403)

        base = path.split("?")[0]
        if self._is_public(base):
            return AccessDecision(allowed=True, cf_info=cf_info)

        if not token:
            auth_header = headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:].strip()

        session = self.get_session(token)
        if session is None:
            self.stats["blocked"] += 1
            return AccessDecision(allowed=False, reason="احراز هویت سازمانی لازم است",
                                  cf_info=cf_info, status_code=401)

        if self._is_admin_only(base) and not session.has_role(Role.ADMIN):
            self.stats["denied_role"] += 1
            return AccessDecision(allowed=False, reason="این عملیات فقط برای مدیر سیستم است",
                                  user=session, cf_info=cf_info, status_code=403)

        self.stats["authed"] += 1
        return AccessDecision(allowed=True, user=session, cf_info=cf_info)

    def snapshot(self) -> dict:
        with self._lock:
            active = len(self.sessions)
        return {
            "google_enabled": self.google.enabled,
            "password_enabled": self.password_enabled(),
            "cloudflare_enabled": self.cloudflare.enabled,
            "members_configured": len(self.email_roles) + len(self.allowed_domains),
            "stats": dict(self.stats),
            "active_sessions": active,
            "quarantined_ips": self.ids.snapshot().get("quarantined_ips", []),
            "google": self.google.snapshot(),
        }

    def auth_snapshot(self) -> dict:
        return {
            "google_enabled": self.google.enabled,
            "members_configured": len(self.email_roles) + len(self.allowed_domains),
            "throttled": False,
        }


ACCESS: Optional[AccessControl] = None


def init_access_control() -> AccessControl:
    global ACCESS
    ACCESS = AccessControl()
    return ACCESS


def get_access_control() -> Optional[AccessControl]:
    return ACCESS
