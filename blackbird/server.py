"""سرور داشبورد BlackBird — فقط standard library (http.server).

مسیرها:
  GET  /                → دموی کهکشان (ناشناس) یا ریدایرکت به داشبورد (عضو)
  GET  /dashboard       → داشبورد (فقط عضو سازمانی)
  GET  /guide           → راهنما (فقط عضو سازمانی)
  GET  /demo            → دموی کهکشان نقطه‌ها
  GET  /api/overview    → نمای یکپارچه (نیازمند جلسه)
  GET  /api/session     → وضعیت نشست
  POST /api/auth/google → ورود با توکن ID گوگل (کوکی HttpOnly)
  POST /api/auth/logout
  POST /api/cycle | /api/series | /api/strategies/*
  POST /api/control     → halt/resume (فقط admin)
  GET  /ops/status      → (admin)

امنیت: default-deny، کوکی HttpOnly + SameSite=Strict، بررسی هم‌مبدأ بودن،
سقف بدنه، هدرهای امنیتی، مسیر ایستا با resolve امن، قفل سراسری وضعیت.
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import threading
import time
from dataclasses import fields
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .lifecycle import BlackBird
from .live.bank import StrategyBank
from .live.config import LiveConfig
from .live.brokers.rest import make_broker
from .security.redact import install_global_redaction, redact_text
from .live.runner import start_paper_runner, stop_paper_runner
from .live.strategy import Strategy
from .market import MarketHub, SyntheticProvider
from .models import Account

ROOT = Path(__file__).resolve().parent.parent
DASH = ROOT / "dashboard"
STATIC_DIR = (DASH / "static").resolve()
PAGES = {
    "app": DASH / "index.html",
    "guide": DASH / "guide.html",
    "demo": DASH / "demo.html",
}

COOKIE_NAME = "bb_session"
MAX_BODY = 64 * 1024
# نسخهٔ دارایی‌های استاتیک؛ با هر تغییر CSS/JS یکی بالا برود تا کش مرورگر
# بلافاصله کنار برود (به‌همراه Cache-Control: no-cache برای بازاعتبارسنجی).
ASSET_VERSION = "3.1.3"
# عکس بازار برای همهٔ صفحه‌ها مشترک است تا برچسب «آخرین به‌روزرسانی»
# در داشبورد و راهنما یک عدد باشد، نه زمان هر درخواست.
DATA_TTL_SEC = 10.0


def frame_ancestors() -> list[str]:
    """مبدأهای مجاز برای جای‌گیری در iframe.

    پیش‌فرض خالی است → `frame-ancestors 'none'` و `X-Frame-Options: DENY`.
    فقط مبدأ دقیق پنل/میزبان را بنویسید؛ `*` پذیرفته نمی‌شود تا هرگز
    همهٔ سایت‌ها نتوانند داشبورد را در iframe بگذارند.
    """
    raw = (os.environ.get("BLACKBIRD_FRAME_ANCESTORS") or "").strip()
    if not raw:
        return []
    allowed: list[str] = []
    for item in raw.split():
        item = item.strip()
        if item == "'self'":
            allowed.append(item)
        elif item.startswith("https://") and not any(ch in item for ch in "*;,\"\r\n"):
            allowed.append(item)
    return allowed
LOCK = threading.RLock()

# ── وضعیت سرور (در حافظه) ──
CFG = LiveConfig.from_env()
install_global_redaction()

STATE = {
    "bird": BlackBird(Account(CFG.balance, CFG.balance, CFG.balance)),
    "hub": MarketHub(SyntheticProvider(seed=11)),
    "last": None,
    "data": None,
    "data_at": 0.0,
    "data_slot": -1,
    "paper_broker": make_broker(CFG, CFG.var_dir / "broker_paper.json"),
    "feed_source": "unknown",
    "feed_symbol": CFG.symbol,
    "feed_price": None,
    "feed_updated_at": None,
    "runner_last_error": None,
}


def market_snapshot():
    """عکس مشترک بازار برای یک «بازهٔ» زمانی (DATA_TTL_SEC).

    همهٔ صفحه‌ها در یک بازه همان عکس و همان زمان تولید را می‌بینند؛ پس
    برچسب «آخرین به‌روزرسانی» در داشبورد و راهنما یکی است — نه زمان
    هر درخواست (که با هر poll چند ثانیه فرق می‌کرد).
    """
    slot = int(time.time() // DATA_TTL_SEC)
    with LOCK:
        if STATE.get("data") is None or STATE.get("data_slot") != slot:
            data = STATE["hub"].snapshot()
            STATE["data"] = data
            STATE["data_at"] = float(data.timestamp or time.time())
            STATE["data_slot"] = slot
        return STATE["data"]

# ── ماژول‌های سازمان (singleton) ──
from .architect import Architect
from .cores import CoreAlpha, CoreBeta, CoreGamma
from .governance.config_guard import ConfigGuard
from .legal import LegalAdvisor
from .live.backtest import Backtester
from .live.opportunity import OpportunityScanner
from .ministry import MinistryIntegration
from .models import Side
from .monitor import CORES, CoreLoadMonitor
from .monitor.cost_benefit import CostBenefitFilter
from .monitor.source_monitor import SourceMonitor
from .notify import EmailNotifier, HiddenInformants, MediaMonitor, TelegramChannel
from .notify.telegram_bot import TelegramBot
from .resources import AIManager
from .security import DigitalShield
from .security.access import Role, init_access_control
from .security.local_watch import init_local_watch

SHIELD = DigitalShield(CFG)
TELEGRAM = TelegramChannel()
INFORMANTS = HiddenInformants(TELEGRAM)
LEGAL = LegalAdvisor()
ARCHITECT = Architect()
OPPS = OpportunityScanner()
BACKTEST = Backtester(CFG)
MEDIA = MediaMonitor()
EMAIL = EmailNotifier()
LOAD_MONITOR = CoreLoadMonitor()
SOURCE_MONITOR = SourceMonitor()
COST_BENEFIT = CostBenefitFilter()
MINISTRY = MinistryIntegration()
AI = AIManager()
CORE_ALPHA = CoreAlpha(CFG)
CORE_BETA = CoreBeta(CFG)
CORE_GAMMA = CoreGamma(CFG)
CONFIG_GUARD = ConfigGuard(CFG)
TELEGRAM_BOT = TelegramBot(config_guard=CONFIG_GUARD)
BANK = StrategyBank(CFG)
ACCESS = init_access_control()
LOCAL_WATCH = init_local_watch(CFG)

SECRET_RE = re.compile(r"(secret|token|password|passwd|credential|api_key|apikey|private)", re.I)


def mask_secret(name: str, value) -> str:
    if SECRET_RE.search(name or ""):
        return "••••••" if value else ""
    return str(value)


# ── نمای وضعیت ──
def build_snapshot(bird: BlackBird | None = None, cycle=None, data=None) -> dict:
    bird = bird or STATE["bird"]
    data = data or market_snapshot()
    snap = bird.snapshot(cycle if cycle is not None else STATE["last"], data)
    snap["recent"] = bird.recent_entries(40)
    snap["biases"] = bird.biases()
    return snap


def _analysis() -> dict:
    """تحلیل صادقانه: هیچ عدد بازاری جعل نمی‌شود."""
    return {
        "healthy": True,
        "live": False,
        "data_source": "synthetic-paper",
        "opinions": [{
            "id": "analysis_provenance",
            "source": "سیستم تحلیل",
            "summary": "داده‌ی بازار این نمونه شبیه‌سازی‌شده (Paper) است؛ تحلیل زنده فعال نیست.",
            "detail": ("هیچ عدد بازاری جعل نشده است. این داشبورد با SyntheticProvider "
                       "کار می‌کند؛ مسیر اجرای زنده (Bybit/Binance) در run_live است."),
            "correctness": 0.0,
            "confidence": "ندارد",
            "supplementary": [
                "داده: SyntheticProvider (Paper)",
                "برای داده واقعی، مسیر run_live با فید bybit/binance",
                "در حالت live، کلید API الزامی است",
            ],
        }],
    }


def _risk_view(bird: BlackBird) -> dict:
    a = bird.account
    rl = bird.risk_limits
    daily = (a.start_of_day_equity - a.equity) / max(1e-9, a.start_of_day_equity)
    dd = (a.peak_equity - a.equity) / max(1e-9, a.peak_equity)
    return {
        "limits": {
            "daily_loss_pct": rl.max_daily_loss_pct,
            "drawdown_pct": rl.kill_switch_drawdown_pct,
            "risk_per_trade": bird.engine.limits.max_risk_per_trade,
            "max_position_fraction": bird.engine.limits.max_position_fraction,
            "max_trades_per_day": rl.max_trades_per_day,
            "max_consecutive_losses": rl.max_consecutive_losses,
            "cooldown_sec": rl.cooldown_after_loss_ms / 1000.0,
            "min_notional_usd": rl.min_notional_usd,
            "max_symbol_exposure_pct": rl.max_symbol_exposure_pct,
            "max_net_exposure_pct": rl.max_net_exposure_pct,
            "max_open_positions": rl.max_open_positions,
        },
        "usage": {
            "daily_loss_pct": round(max(0.0, daily), 6),
            "drawdown_pct": round(max(0.0, dd), 6),
            "headroom_daily_pct": round(max(0.0, rl.max_daily_loss_pct - max(0.0, daily)), 6),
            "headroom_drawdown_pct": round(max(0.0, rl.kill_switch_drawdown_pct - max(0.0, dd)), 6),
            "trades_today": a.trades_today,
            "consecutive_losses": a.consecutive_losses,
            "cooldown_remaining_sec": max(0, int(a.cooldown_until - time.time())),
        },
    }


def _safe(fn, errors: list, label: str):
    try:
        return fn()
    except Exception as exc:  # بخش خراب نباید کل داشبورد را از کار بیندازد
        errors.append({"section": label, "error": type(exc).__name__})
        return None


def build_overview(user=None) -> dict:
    errors: list = []
    with LOCK:
        bird: BlackBird = STATE["bird"]
        data = market_snapshot()
        cycle = STATE["last"]
        snap = build_snapshot(bird, cycle, data)
        account = {
            "equity": bird.account.equity,
            "peak": bird.account.peak_equity,
            "start_of_day": bird.account.start_of_day_equity,
            "halted": bird.account.halted,
            "day_key": bird.account.day_key,
        }
        risk = _risk_view(bird)
        with LOCK:
            feed_source = STATE.get("feed_source")
            feed_price = STATE.get("feed_price")
            feed_updated_at = STATE.get("feed_updated_at")
        market = {
            "symbol": data.symbol,
            "price": data.price,
            "vwap": data.vwap,
            "trend": data.trend,
            "timestamp": data.timestamp,
            "stale": (time.time() - data.timestamp) * 1000 > bird.risk_limits.stale_price_ms,
            "source": feed_source or "synthetic-paper",
            "feed_price": feed_price,
            "feed_updated_at": feed_updated_at,
        }
        recent = bird.recent_entries(40)
        journal = {
            "entries": len(bird.journal.entries),
            "ok": bird.journal.verify(),
            "counts": snap.get("counts", {}),
            "recent": recent,
        }
        biases = bird.biases()
        angry = snap.get("angrybird", {})
        strategies = BANK.snapshot()
        with LOCK:
            broker = STATE.get("paper_broker")
        try:
            paper = broker.snapshot() if broker is not None and hasattr(broker, "snapshot") else {}
        except Exception:
            paper = {}
        paper = paper or {}
        paper["feed_source"] = STATE.get("feed_source")
        paper["feed_price"] = STATE.get("feed_price")
        paper["feed_updated_at"] = STATE.get("feed_updated_at")
        paper["runner_error"] = STATE.get("runner_last_error")

    is_admin = bool(user and user.has_role(Role.ADMIN))
    # زمان تولید دادهٔ نمایش‌داده‌شده (نه زمان این درخواست)
    now = float(STATE.get("data_at") or time.time())

    sections = {
        "security": _safe(lambda: {
            "shield": SHIELD.snapshot(),
            "health": SHIELD.health(),
            "watch": LOCAL_WATCH.snapshot(),
            "ids_events": SHIELD.snapshot().get("ids", {}).get("events", [])[-8:] if is_admin else [],
        }, errors, "security"),
        "notify": _safe(lambda: {
            "channel": TELEGRAM.snapshot(),
            "informants": INFORMANTS.snapshot(),
            "verification": "not_tested",
        }, errors, "notify"),
        "legal": _safe(lambda: LEGAL.snapshot(), errors, "legal"),
        "architect": _safe(lambda: ARCHITECT.snapshot(), errors, "architect"),
        "media": _safe(lambda: MEDIA.snapshot(), errors, "media"),
        "monitor": _safe(lambda: LOAD_MONITOR.snapshot(), errors, "monitor"),
        "cost_benefit": _safe(lambda: COST_BENEFIT.snapshot(), errors, "cost_benefit"),
        "ministry": _safe(lambda: MINISTRY.snapshot(), errors, "ministry"),
        "email": _safe(lambda: EMAIL.snapshot(), errors, "email"),
        "resources": _safe(lambda: AI.snapshot(), errors, "resources"),
        "cores": _safe(lambda: {
            "alpha": CORE_ALPHA.snapshot(),
            "beta": CORE_BETA.snapshot(),
            "gamma": CORE_GAMMA.snapshot(),
            "expected": list(CORES),
            "load": LOAD_MONITOR.snapshot(),
        }, errors, "cores"),
        "config_guard": _safe(lambda: CONFIG_GUARD.snapshot(), errors, "config_guard"),
        "telegram": _safe(lambda: TELEGRAM_BOT.snapshot(), errors, "telegram"),
        "analysis": _safe(lambda: _analysis(), errors, "analysis"),
        "access": _safe(lambda: ACCESS.snapshot(), errors, "access") if is_admin else None,
    }

    return {
        "generated_at": now,
        "provenance": {
            "mode": CFG.mode,
            "market": "synthetic-paper",
            "engine": "deterministic-rules",
            "note": "داده‌ی بازار شبیه‌سازی‌شده است؛ این داشبورد ادعای معامله‌ی زنده ندارد.",
        },
        "user": ({
            "email": user.email, "name": user.name, "picture": user.picture,
            "role": user.role, "role_label": Role.label_fa(user.role),
            "is_admin": is_admin,
        } if user else None),
        "account": account,
        "risk": risk,
        "market": market,
        "journal": journal,
        "cycle": snap.get("cycle"),
        "biases": biases,
        "angrybird": angry,
        "strategies": strategies,
        "paper": paper,
        "sections": sections,
        "vars": _safe(lambda: [
            {
                "key": f"BLACKBIRD_{f.name.upper()}",
                "value": mask_secret(f.name, getattr(CFG, f.name)),
                "critical": f.name.upper() in CONFIG_GUARD.CRITICAL_KEYS,
                "restart_required": f.name.upper() in CONFIG_GUARD.RESTART_REQUIRED_KEYS,
                "env_set": f"BLACKBIRD_{f.name.upper()}" in os.environ,
            }
            for f in fields(CFG)
        ], errors, "vars"),
        "errors": errors,
    }


def render_page(path: Path) -> bytes:
    text = path.read_text(encoding="utf-8")
    client_id = (os.environ.get("GOOGLE_CLIENT_ID", "") or "").replace('"', "")
    text = text.replace("__GOOGLE_CLIENT_ID__", client_id)
    text = text.replace("__ASSET_VERSION__", ASSET_VERSION)
    return text.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "BlackBird/3.1"
    sys_version = ""

    def version_string(self) -> str:
        return self.server_version

    # ---------- پاسخ ----------
    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        # X-Frame-Options نمی‌تواند فهرست مبدأ بدهد؛ اگر جای‌گیری صریحاً مجاز
        # شده باشد آن را نمی‌فرستیم و کنترل کامل به frame-ancestors می‌سپاریم.
        ancestors = frame_ancestors()
        if not ancestors:
            self.send_header("X-Frame-Options", "DENY")
        csp_ancestors = " ".join(ancestors) if ancestors else "'none'"
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; object-src 'none'; "
            f"frame-ancestors {csp_ancestors}; form-action 'self'; "
            "img-src 'self' data: https://*.googleusercontent.com; "
            "script-src 'self' https://accounts.google.com/gsi/client; "
            "style-src 'self' 'unsafe-inline' https://accounts.google.com; font-src 'self' https://fonts.gstatic.com; connect-src 'self' https://accounts.google.com; "
            "frame-src https://accounts.google.com; worker-src 'none'",
        )
        if self._is_https():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    def _is_https(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto:
            return proto == "https"
        try:
            return self.connection.cipher() is not None
        except Exception:
            return False

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if ctype.startswith("text/html") or ctype.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200, extra: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", extra)

    def _html(self, path: Path, code: int = 200) -> None:
        self._send(code, render_page(path), "text/html; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self._send(302, b"", "text/plain; charset=utf-8", {"Location": location})

    # ---------- نشست ----------
    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(COOKIE_NAME)
            return morsel.value if morsel else ""
        except Exception:
            return ""

    def _session_cookie(self, token: str, max_age: int = 8 * 3600) -> str:
        parts = [
            f"{COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Strict",
            f"Max-Age={max_age}",
        ]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_cookie(self) -> str:
        parts = [f"{COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Strict", "Max-Age=0"]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _remote_addr(self) -> str:
        addr = getattr(self, "client_address", ("127.0.0.1", 0))
        try:
            return addr[0] or "127.0.0.1"
        except Exception:
            return "127.0.0.1"

    def _client_ip(self) -> str:
        remote = self._remote_addr()
        info = ACCESS.cloudflare.extract(remote, self.headers)
        return info.real_ip or remote

    # ---------- بدنه ----------
    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("بدنه بیش از حد بزرگ است")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("بدنه باید شیء JSON باشد")
        return data

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # کلاینت غیرمرورگری؛ محافظ اصلی کوکی SameSite=Strict است
        if origin == "null":
            return False
        host = self.headers.get("Host", "")
        allowed = {f"https://{host}", f"http://{host}"}
        app_origin = (os.environ.get("APP_ORIGIN") or "").rstrip("/")
        if app_origin:
            allowed.add(app_origin)
        return origin in allowed

    def _admin_token_ok(self) -> bool:
        expected = os.environ.get("ADMIN_TOKEN", "")
        if not expected:
            return False
        provided = self.headers.get("X-Admin-Token", "") or \
            self.headers.get("Authorization", "").replace("Bearer ", "", 1)
        return hmac.compare_digest(expected, provided or "")

    # ---------- GET ----------
    def do_GET(self) -> None:
        try:
            self._get()
        except Exception as exc:
            if os.environ.get("BLACKBIRD_QUIET", "1") != "1":
                import sys
                sys.stderr.write(f"[blackbird] GET error: {type(exc).__name__}\n")
            self._json({"ok": False, "error": "خطای داخلی سرور"}, 500)

    def _get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        token = self._cookie_token()

        # ops — توکن ادمین یا جلسهٔ admin
        if path.startswith("/ops/"):
            self._ops(path)
            return

        decision = ACCESS.decide(self._remote_addr(), self.headers, path, token=token)
        if not decision.allowed:
            if path.startswith("/api/"):
                self._json({"ok": False, "error": decision.reason}, decision.status_code)
            elif path.startswith("/static/"):
                # فایل ایستا: دلیل مسدودسازی را افشا نکن
                self._json({"ok": False, "error": "یافت نشد"}, 404)
            else:
                self._redirect("/")
            return

        if path in ("/health", "/healthz", "/readyz"):
            self._json({"status": "ok", "service": "blackbird"})
            return
        if path == "/api/public/status":
            with LOCK:
                feed_source = STATE.get("feed_source")
                feed_symbol = STATE.get("feed_symbol", CFG.symbol)
                feed_price = STATE.get("feed_price")
                feed_updated_at = STATE.get("feed_updated_at")
            self._json({
                "ok": True, "service": "blackbird", "status": "ok",
                "auth_configured": ACCESS.google.enabled,
                "members_configured": ACCESS.snapshot()["members_configured"],
                "feed": {
                    "source": feed_source,
                    "symbol": feed_symbol,
                    "price": feed_price,
                    "last_update": feed_updated_at,
                    "stale": bool(feed_updated_at) and (time.time() - float(feed_updated_at)) > 3 * 60,
                },
            })
            return

        session = ACCESS.get_session(token)

        # صفحات
        if path in ("/", "/index.html"):
            if session:
                self._redirect("/dashboard")
            else:
                self._html(PAGES["demo"])
            return
        if path == "/demo":
            self._html(PAGES["demo"])
            return
        if path == "/dashboard":
            if not session:
                self._redirect("/")
                return
            self._html(PAGES["app"])
            return
        if path == "/guide":
            if not session:
                self._redirect("/")
                return
            self._html(PAGES["guide"])
            return
        if path == "/favicon.ico":
            icon = STATIC_DIR / "logo.svg"
            if icon.is_file():
                self._send(200, icon.read_bytes(), "image/svg+xml")
            else:
                self._json({"ok": False}, 404)
            return

        if path.startswith("/static/"):
            self._static(path)
            return

        if path == "/api/session":
            self._json({
                "ok": True,
                "authenticated": bool(session),
                "member": bool(session),
                "user": ({"email": session.email, "name": session.name,
                          "picture": session.picture, "role": session.role,
                          "role_label": Role.label_fa(session.role)} if session else None),
                "google_enabled": ACCESS.google.enabled,
                "client_id": os.environ.get("GOOGLE_CLIENT_ID", ""),
                "members_configured": ACCESS.snapshot()["members_configured"],
            })
            return

        if not session:
            self._json({"ok": False, "error": "احراز هویت سازمانی لازم است"}, 401)
            return

        # API های داده
        if path in ("/api/overview", "/api/snapshot"):
            self._json(build_overview(session))
            return
        if path == "/api/strategies":
            with LOCK:
                self._json(BANK.snapshot())
            return
        if path == "/api/analysis":
            self._json(_analysis())
            return
        if path == "/api/config/public":
            self._json({
                "mode": CFG.mode, "symbol": CFG.symbol,
                "feed": CFG.feed, "broker": CFG.broker,
                "port": int(os.environ.get("PORT", "20089")),
                "host": os.environ.get("HOST", "0.0.0.0"),
                "marker": "synthetic-paper",
            })
            return
        if path == "/api/vars/list":
            out = []
            for f in fields(CFG):
                key = f"BLACKBIRD_{f.name.upper()}"
                out.append({
                    "key": key,
                    "value": mask_secret(f.name, getattr(CFG, f.name)),
                    "critical": f.name.upper() in CONFIG_GUARD.CRITICAL_KEYS,
                    "restart_required": f.name.upper() in CONFIG_GUARD.RESTART_REQUIRED_KEYS,
                    "env_set": key in os.environ,
                })
            self._json({"ok": True, "vars": out,
                        "critical_count": sum(1 for v in out if v["critical"])})
            return
        if path == "/api/security/health":
            self._json(SHIELD.health())
            return
        if path == "/api/security/status":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json(SHIELD.snapshot())
            return
        if path == "/api/notify/status":
            self._json({"channel": TELEGRAM.snapshot(),
                        "informants": INFORMANTS.snapshot(),
                        "verification": "not_tested"})
            return
        if path == "/api/legal/status":
            self._json(LEGAL.snapshot())
            return
        if path == "/api/architect/status":
            self._json(ARCHITECT.snapshot())
            return
        if path == "/api/opportunities":
            self._json(OPPS.snapshot(["BTCUSDT", "ETHUSDT", "SOLUSDT"]))
            return
        if path == "/api/media/snapshot":
            self._json(MEDIA.snapshot())
            return
        if path == "/api/media/pulse":
            item = MEDIA.synthetic_pulse()
            self._json({"ok": True, "item": item.to_dict() if item else None})
            return
        if path == "/api/monitor/snapshot":
            self._json(LOAD_MONITOR.snapshot())
            return
        if path == "/api/monitor/poll-sources":
            ideas = SOURCE_MONITOR.poll_all()
            self._json({"ok": True, "ideas": [i.to_dict() for i in ideas]})
            return
        if path == "/api/monitor/cost-benefit":
            self._json(COST_BENEFIT.snapshot())
            return
        if path == "/api/ministry/snapshot":
            self._json(MINISTRY.snapshot())
            return
        if path == "/api/email/snapshot":
            self._json(EMAIL.snapshot())
            return
        if path == "/api/resources/snapshot":
            self._json(AI.snapshot())
            return
        if path == "/api/cores/snapshot":
            self._json({"alpha": CORE_ALPHA.snapshot(), "beta": CORE_BETA.snapshot(),
                        "gamma": CORE_GAMMA.snapshot(), "load": LOAD_MONITOR.snapshot()})
            return
        if path == "/api/config/guard/snapshot":
            self._json(CONFIG_GUARD.snapshot())
            return
        if path == "/api/telegram/snapshot":
            self._json(TELEGRAM_BOT.snapshot())
            return
        if path == "/api/access/snapshot":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json(ACCESS.snapshot())
            return

        self._json({"ok": False, "error": "مسیر یافت نشد"}, 404)

    def _static(self, path: str) -> None:
        rel = path[len("/static/"):]
        parts = [segment for segment in rel.split("/") if segment not in ("", ".")]
        unsafe = (not rel or "\\" in rel or not parts or
                  any(segment == ".." or segment.startswith(".") for segment in parts))
        if unsafe:
            self._json({"ok": False, "error": "مسیر نامعتبر"}, 404)
            return
        candidate = STATIC_DIR.joinpath(*parts).resolve()
        try:
            if os.path.commonpath([str(STATIC_DIR), str(candidate)]) != str(STATIC_DIR):
                self._json({"ok": False, "error": "مسیر نامعتبر"}, 404)
                return
        except ValueError:
            self._json({"ok": False, "error": "مسیر نامعتبر"}, 404)
            return
        if not candidate.is_file():
            self._json({"ok": False, "error": "یافت نشد"}, 404)
            return
        if candidate.suffix.lower() not in {".css", ".js", ".svg", ".png", ".webp", ".woff2"}:
            self._json({"ok": False, "error": "نوع فایل مجاز نیست"}, 404)
            return
        ctype = {
            ".woff2": "font/woff2",
            ".svg": "image/svg+xml",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
        }.get(candidate.suffix.lower()) or mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        data = candidate.read_bytes()
        # no-cache یعنی مرورگر نگه می‌دارد ولی هر بار بازاعتبارسنجی می‌کند؛
        # اصلاح CSS/JS فوراً دیده می‌شود و 304 هزینهٔ شبکه را کم می‌کند.
        stat = candidate.stat()
        etag = f'W/"bf-{int(stat.st_mtime)}-{len(data)}"'
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self._security_headers()
            self.end_headers()
            return
        self._send(200, data, ctype, {"Cache-Control": "no-cache", "ETag": etag})

    def _ops(self, path: str) -> None:
        session = ACCESS.get_session(self._cookie_token())
        if not (self._admin_token_ok() or (session and session.has_role(Role.ADMIN))):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        with LOCK:
            if path == "/ops/status":
                self._json({
                    "bird": build_snapshot(),
                    "bank": BANK.snapshot(),
                    "config": CFG.redacted(),
                })
                return
        self._json({"ok": False, "error": "مسیر یافت نشد"}, 404)

    # ---------- POST ----------
    def do_POST(self) -> None:
        try:
            self._post()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception:
            self._json({"ok": False, "error": "خطای داخلی سرور"}, 500)

    def _post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._same_origin():
            self._json({"ok": False, "error": "درخواست از مبدأ غیرمجاز"}, 403)
            return

        if path == "/ops/control":
            if not (self._admin_token_ok() or (
                    ACCESS.get_session(self._cookie_token()) and
                    ACCESS.get_session(self._cookie_token()).has_role(Role.ADMIN))):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            body = self._body()
            action = str(body.get("action") or "")
            with LOCK:
                if action == "halt":
                    STATE["bird"].halt("manual")
                    self._json({"ok": True, "action": "halt"})
                elif action == "resume":
                    ok = STATE["bird"].resume()
                    self._json({"ok": ok, "action": "resume",
                                "error": None if ok else "دراوداون هنوز بالای حد کشنده است"})
                else:
                    self._json({"ok": False, "error": "action نامعتبر"}, 400)
            return

        # ورود — تنها مسیر عمومی POST
        if path == "/api/auth/google":
            self._login()
            return

        token = self._cookie_token()
        decision = ACCESS.decide(self._remote_addr(), self.headers, path, token=token)
        if not decision.allowed:
            self._json({"ok": False, "error": decision.reason}, decision.status_code)
            return
        session = ACCESS.get_session(token)

        if path == "/api/auth/logout":
            ACCESS.remove_session(token)
            self._json({"ok": True}, 200, {"Set-Cookie": self._clear_cookie()})
            return

        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return

        if path == "/api/cycle":
            with LOCK:
                data = market_snapshot()
                STATE["last"] = STATE["bird"].run_cycle(data)
            self._json(build_overview(session))
            return

        if path == "/api/series":
            q = parse_qs(parsed.query)
            try:
                n = min(50, max(1, int(q.get("n", [str(body.get("n", 12))])[0])))
            except (ValueError, TypeError):
                n = 12
            with LOCK:
                bird = BlackBird(Account(CFG.balance, CFG.balance, CFG.balance))
                hub = STATE["hub"]
                for _ in range(n):
                    d = hub.snapshot()
                    last = bird.run_cycle(d)
                    if last.order is not None and last.proposal is not None:
                        nxt = hub.snapshot()
                        correct = ((nxt.price > d.price) if last.proposal.side == Side.BUY
                                   else (nxt.price < d.price))
                        bird.record_outcome(last.proposal.scout, correct=correct)
                STATE["bird"] = bird
                STATE["last"] = last
            overview = build_overview(session)
            overview["series"] = {"steps": n}
            self._json(overview)
            return

        if path == "/api/strategies/add":
            name = str(body.get("name") or "استراتژی دستی")[:80]
            kind = str(body.get("kind") or "trend").lower()
            regime = str(body.get("regime") or "any").lower()
            params = body.get("params") if isinstance(body.get("params"), dict) else None
            if not params:
                from .live.strategy import default_params
                params = default_params()
            s = Strategy.new(name=name, kind=kind, regime=regime, params=params,
                             source="manual", status="active")
            with LOCK:
                BANK.add(s)
            self._json({"ok": True, "strategy": s.to_dict()})
            return
        if path in ("/api/strategies/retire", "/api/strategies/activate"):
            sid = str(body.get("id") or "")
            with LOCK:
                ok = BANK.retire(sid) if path.endswith("retire") else BANK.activate(sid)
            self._json({"ok": ok, "id": sid})
            return

        if path == "/api/control":
            action = str(body.get("action") or "")
            with LOCK:
                if action == "halt":
                    STATE["bird"].halt("manual")
                    self._json({"ok": True, "action": "halt"})
                elif action == "resume":
                    ok = STATE["bird"].resume()
                    self._json({"ok": ok, "action": "resume",
                                "error": None if ok else "دراوداون هنوز بالای حد کشنده است"})
                else:
                    self._json({"ok": False, "error": "action نامعتبر"}, 400)
            return

        if path == "/api/backtest":
            symbol = str(body.get("symbol") or CFG.symbol)
            try:
                months = float(body.get("months") or 12)
            except (TypeError, ValueError):
                months = 12
            res = BACKTEST.run(symbol, min(36.0, max(1.0, months)))
            self._json({"ok": True, "result": res.to_dict()})
            return
        if path == "/api/legal/scan":
            alerts = LEGAL.scan()
            self._json({"ok": True, "alerts": [a.to_dict() for a in alerts]})
            return
        if path == "/api/architect/run":
            out = ARCHITECT.run(build_snapshot())
            self._json({"ok": True, "result": out})
            return
        if path == "/api/media/ingest":
            item = MEDIA.ingest(str(body.get("source_id") or ""),
                                str(body.get("title") or "")[:200],
                                str(body.get("text") or "")[:2000],
                                float(body.get("impact") or 0.0),
                                str(body.get("category") or "market"))
            self._json({"ok": True, "item": item.to_dict()})
            return
        if path == "/api/media/pulse":
            item = MEDIA.synthetic_pulse()
            self._json({"ok": True, "item": item.to_dict() if item else None})
            return
        if path == "/api/ministry/submit":
            uid = str(body.get("id") or f"upd-{int(time.time())}")[:80]
            dec = MINISTRY.submit_update(uid, str(body.get("title") or "آپدیت جدید")[:120])
            self._json({"ok": True, "decision": dec.to_dict()})
            return
        if path == "/api/ministry/vote":
            uid = str(body.get("id") or "")
            ok = MINISTRY.cast_vote(uid, str(body.get("source_id") or ""),
                                    bool(body.get("approve", False)),
                                    str(body.get("reason") or "")[:200])
            dec = MINISTRY._find_decision(uid) if ok else None
            self._json({"ok": ok, "decision": dec.to_dict() if dec else None})
            return
        if path == "/api/ministry/deploy":
            uid = str(body.get("id") or "")
            ok = MINISTRY.deploy_paper_mode(uid)
            self._json({"ok": ok, "id": uid})
            return
        if path == "/api/resources/handle":
            result = AI.handle(str(body.get("text") or "")[:500],
                               body.get("context") if isinstance(body.get("context"), dict) else {})
            self._json({"ok": True, "result": result.to_dict()})
            return
        if path == "/api/cores/control":
            core_name = str(body.get("core") or "alpha")
            action = str(body.get("action") or "")
            if core_name not in ("alpha", "beta", "gamma"):
                self._json({"ok": False, "error": "core ناشناخته"}, 400)
                return
            if action != "heartbeat":
                self._json({"ok": False, "error": "action ناشناخته"}, 400)
                return
            LOAD_MONITOR.heartbeat(core_name)
            self._json({"ok": True, "core": core_name, "action": "heartbeat"})
            return
        if path == "/api/cores/step":
            core = {"alpha": CORE_ALPHA, "beta": CORE_BETA, "gamma": CORE_GAMMA}.get(
                str(body.get("core") or "alpha"))
            if not core:
                self._json({"ok": False, "error": "core ناشناخته"}, 400)
                return
            self._json({"ok": True, "core": str(body.get("core") or "alpha"),
                        "result": core.step()})
            return
        if path == "/api/config/guard/assess":
            impact = CONFIG_GUARD.assess(str(body.get("key") or ""), str(body.get("value") or ""))
            self._json({"ok": True, "impact": impact.to_dict()})
            return
        if path == "/api/config/guard/approve":
            key = str(body.get("key") or "")
            self._json({"ok": CONFIG_GUARD.approve(key), "key": key})
            return
        if path == "/api/config/guard/reject":
            key = str(body.get("key") or "")
            self._json({"ok": CONFIG_GUARD.reject(key, str(body.get("reason") or "")), "key": key})
            return
        if path == "/api/config/guard/apply" or path == "/api/vars/apply":
            key = str(body.get("key") or "")
            ok, msg = CONFIG_GUARD.apply(key)
            self._json({"ok": ok, "key": key, "message": msg})
            return
        if path == "/api/config/guard/ignore":
            key = str(body.get("key") or "")
            self._json({"ok": CONFIG_GUARD.ignore(key), "key": key})
            return
        if path == "/api/email/test":
            ok = EMAIL.send("تست ایمیل BlackBird", "این یک پیام تستی از سیستم BlackBird است.")
            self._json({"ok": ok, "snapshot": EMAIL.snapshot()})
            return
        if path == "/api/notify/test":
            self._json(TELEGRAM.test())
            return

        self._json({"ok": False, "error": "مسیر یافت نشد"}, 404)

    def _login(self) -> None:
        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        credential = str(body.get("credential") or body.get("id_token") or "")
        if not credential or len(credential) > 8192:
            self._json({"ok": False, "error": "توکن ورود موجود نیست"}, 400)
            return
        ip = self._client_ip()
        ua = self.headers.get("User-Agent", "")
        result, role = ACCESS.authenticate_google(credential, ip, ua)
        if not result.ok or result.user is None:
            self._json({"ok": False, "error": result.error or "ورود ناموفق بود"}, 401)
            return
        if role is None:
            # حساب گوگل معتبر است اما عضو سازمان نیست → فقط دمو
            self._json({
                "ok": False,
                "demo": True,
                "error": "این حساب عضو سازمان بلک‌برد نیست؛ فقط دموی کهکشان در دسترس است.",
            }, 403)
            return
        sess = ACCESS.create_session(
            result.user.email, result.user.name, result.user.picture,
            result.user.sub, role, ip=ip, user_agent=ua,
        )
        self._json({
            "ok": True,
            "user": {"email": sess.email, "name": sess.name, "picture": sess.picture,
                     "role": sess.role, "role_label": Role.label_fa(sess.role)},
            "redirect": "/dashboard",
        }, 200, {"Set-Cookie": self._session_cookie(sess.token)})

    def do_OPTIONS(self) -> None:
        self._json({"ok": False, "error": "این API فقط same-origin است"}, 405)

    def log_message(self, fmt, *args):
        if os.environ.get("BLACKBIRD_QUIET", "1") != "1":
            import sys
            sys.stderr.write(f"[{self.address_string()}] {fmt % args}\n")


def serve(host: str | None = None, port: int | None = None) -> None:
    if host is None:
        host = os.environ.get("HOST", "0.0.0.0")
    if port is None:
        try:
            port = int(os.environ.get("PORT", "20089"))
        except ValueError:
            port = 20089

    if not ACCESS.google.enabled:
        print("⚠ GOOGLE_CLIENT_ID تنظیم نشده — ورود غیرفعال است و همه فقط دمو را می‌بینند.")
    if ACCESS.snapshot()["members_configured"] == 0:
        print("⚠ هیچ عضو سازمانی تعریف نشده — GOOGLE_ALLOWED_DOMAINS یا GOOGLE_AUTHORIZED_EMAILS را تنظیم کنید.")

    # زمان‌بند گزارش‌های ساعتی (تهران) — پیش‌فرض فعال
    if os.environ.get("BLACKBIRD_REPORTS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            from .reporting import start_scheduler, write_hourly_report
            start_scheduler()
            # اگر گزارش این ساعت هنوز نوشته نشده، یکی بنویس
            try:
                write_hourly_report()
            except Exception:
                pass
        except Exception:
            pass

    # ایمنی: در حالت live بدون کلید، سفارش واقعی ارسال نمی‌شود (fail-closed)
    if CFG.is_live and not (CFG.api_key and CFG.api_secret):
        print("⚠ MODE=live اما کلید صرافی تنظیم نشده — بروکر کاغذی استفاده می‌شود (fail-closed).")

    # Paper-cycle runner (پیش‌فرض فعال)
    if os.environ.get("PAPER_AUTORUN", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            start_paper_runner()
        except Exception:
            pass

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"BlackBird dashboard → http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
