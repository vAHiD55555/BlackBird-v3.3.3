"""سرور داشبورد BlackBird — فقط standard library (http.server).

مسیرها:
  GET  /                → دموی کهکشان (ناشناس) یا ریدایرکت به داشبورد (عضو)
  GET  /dashboard       → داشبورد (فقط عضو سازمانی)
  GET  /guide           → راهنما (فقط عضو سازمانی)
  GET  /demo            → دموی کهکشان نقطه‌ها
  GET  /api/overview    → نمای یکپارچه (نیازمند جلسه)
  GET  /api/session     → وضعیت نشست
  POST /api/auth/google → ورود با توکن ID گوگل (کوکی HttpOnly)
  POST /api/auth/password → ورود با نام کاربری و رمز محلی
  GET  /api/auth/github/start | /callback → ورود با گیت‌هاب (OAuth App)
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
import secrets
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import fields
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from .lifecycle import BlackBird
from .live.bank import StrategyBank
from .live.config import LiveConfig
from .live.strategy import Strategy
from .market import MarketHub, SyntheticProvider
from .live.engine_state import read_engine_state as _read_engine_state
from .models import Account

ROOT = Path(__file__).resolve().parent.parent
DASH = ROOT / "dashboard"
STATIC_DIR = (DASH / "static").resolve()
PAGES = {
    "app": DASH / "mobile.html",
    "guide": DASH / "guide.html",
    "demo": DASH / "demo.html",
}

COOKIE_NAME = "bb_session"
MAX_BODY = 64 * 1024
# نسخهٔ دارایی‌های استاتیک؛ با هر تغییر CSS/JS یکی بالا برود تا کش مرورگر
# بلافاصله کنار برود (به‌همراه Cache-Control: no-cache برای بازاعتبارسنجی).
ASSET_VERSION = "3.3.0"

# ── اخبار بازار (بدون کلید، با کش کوتاه) ──
NEWS_SOURCES = (
    ("https://www.coindesk.com/arc/outboundfeeds/rss/", "CoinDesk"),
    ("https://cointelegraph.com/rss", "Cointelegraph"),
)
NEWS_TTL_SEC = 60.0
NEWS_CACHE = {"at": 0.0, "items": []}
NEWS_LOCK = threading.Lock()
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
def mobile_csp() -> str:
    """CSP مخصوص صفحهٔ تک‌فایلی موبایل.

    این صفحه عمداً بدون مرحلهٔ بیلد است و استایل/اسکریپت درون‌خطی دارد؛ پس
    فقط برای همین سند 'unsafe-inline' مجاز می‌شود. بقیهٔ صفحات و APIها
    سیاست سخت‌گیرانهٔ پیش‌فرض را نگه می‌دارند.
    """
    ancestors = " ".join(frame_ancestors()) if frame_ancestors() else "'none'"
    return (
        "default-src 'self'; base-uri 'none'; object-src 'none'; "
        f"frame-ancestors {ancestors}; form-action 'self'; "
        "img-src 'self' data:; "
        "script-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/client; "
        "style-src 'self' 'unsafe-inline'; font-src 'self'; "
        "connect-src 'self' https://accounts.google.com; "
        "frame-src 'self' data: about: https://accounts.google.com; worker-src 'none'"
    )


LOCK = threading.RLock()

# ── وضعیت سرور (در حافظه) ──
CFG = LiveConfig.from_env()
STATE = {
    "bird": BlackBird(Account(CFG.balance, CFG.balance, CFG.balance)),
    "hub": MarketHub(SyntheticProvider(seed=11)),
    "last": None,
    "data": None,
    "data_at": 0.0,
    "data_slot": -1,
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

read_engine_state = _read_engine_state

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


def _analysis(engine=None) -> dict:
    """تحلیل صادقانه: هیچ عدد بازاری جعل نمی‌شود."""
    if engine and engine.get("available"):
        data_source = "engine:" + str(engine.get("feed") or "unknown")
        summary = "دادهٔ بازار از موتور مهندسی (فید: %s) است." % (engine.get("feed") or "نامشخص")
    elif engine and engine.get("status_file_exists"):
        data_source = "no-data"
        summary = "فایل وضعیت موتور موجود اما نامعتبر یا خالی است."
    else:
        data_source = "synthetic-paper"
        summary = "دادهٔ بازار این نمونه شبیه‌سازی‌شده (Paper) است؛ تحلیل زنده فعال نیست."
    return {
        "healthy": True,
        "live": False,
        "data_source": data_source,
        "opinions": [{
            "id": "analysis_provenance",
            "source": "سیستم تحلیل",
            "summary": summary,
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
    engine = read_engine_state(cfg=CFG)
    engine_file_exists = bool(engine.get("status_file_exists"))
    botkeep_mode = os.environ.get("BOTKEEP_MODE") == "1"
    synthetic_fallback = (not engine_file_exists) and (not botkeep_mode)

    with LOCK:
        bird: BlackBird = STATE["bird"]
        data = market_snapshot() if synthetic_fallback else None
        cycle = STATE["last"] if synthetic_fallback else None
        snap = build_snapshot(bird, cycle, data) if synthetic_fallback else None

        if synthetic_fallback:
            account = {
                "equity": bird.account.equity,
                "peak": bird.account.peak_equity,
                "start_of_day": bird.account.start_of_day_equity,
                "halted": bird.account.halted,
                "day_key": bird.account.day_key,
                "source": "synthetic-paper",
            }
            risk = _risk_view(bird)
            market = {
                "symbol": data.symbol,
                "price": data.price,
                "vwap": data.vwap,
                "trend": data.trend,
                "timestamp": data.timestamp,
                "stale": (time.time() - data.timestamp) * 1000 > bird.risk_limits.stale_price_ms,
                "source": "synthetic-paper",
                "feed": "synthetic",
            }
            recent = bird.recent_entries(40)
            journal = {
                "entries": len(bird.journal.entries),
                "ok": bird.journal.verify(),
                "counts": snap.get("counts", {}) if snap else {},
                "recent": recent,
                "source": "synthetic-paper",
            }
            biases = bird.biases()
            angry = snap.get("angrybird", {}) if snap else {}
            strategies = BANK.snapshot()
        elif engine.get("available"):
            snap_es = engine.get("engine_status") or {}
            es_snapshot = snap_es.get("snapshot") or {}
            live_state = engine.get("live_state") or {}
            broker = engine.get("broker") or {}

            equity = live_state.get("equity", es_snapshot.get("equity"))
            peak = live_state.get("peak_equity")
            start_of_day = live_state.get("start_of_day_equity")
            halted = live_state.get("halted", es_snapshot.get("kill_switch", False))
            day_key = live_state.get("day")

            account = {
                "equity": equity,
                "peak": peak,
                "start_of_day": start_of_day,
                "halted": bool(halted) if halted is not None else False,
                "day_key": day_key,
                "cash": broker.get("cash"),
                "qty": broker.get("qty"),
                "entry": broker.get("entry"),
                "realized_pnl": broker.get("realized_pnl"),
                "trades": broker.get("trades"),
                "wins": broker.get("wins"),
                "fees": broker.get("fees"),
                "initial_balance": broker.get("initial_balance"),
                "source": "engine",
            }
            risk = _risk_view(bird) if False else {
                "limits": {
                    "daily_loss_pct": CFG.daily_loss_limit,
                    "total_loss_pct": CFG.total_loss_limit,
                    "risk_per_trade_pct": CFG.risk_per_trade,
                    "max_trades_day": CFG.max_trades_day,
                    "cooldown_sec": CFG.cooldown_sec,
                },
                "current": {
                    "drawdown_pct": engine.get("drawdown_pct"),
                    "trades_today": engine.get("trades_today", live_state.get("trades_today")),
                    "max_trades_day": engine.get("max_trades_day", CFG.max_trades_day),
                    "cooldown_ok": engine.get("cooldown_ok"),
                },
                "source": "engine",
            }
            market = {
                "symbol": engine.get("symbol", CFG.symbol),
                "price": engine.get("price"),
                "vwap": None,
                "trend": None,
                "timestamp": es_snapshot.get("ts"),
                "stale": (not bool(engine.get("fresh"))) or bool(engine.get("feed_stale")),
                "source": "engine",
                "feed": engine.get("feed"),
                "feed_live": engine.get("feed_live"),
                "feed_last_tick_at": engine.get("feed_last_tick_at"),
                "feed_last_error": engine.get("feed_last_error"),
                "feed_stale": engine.get("feed_stale"),
                "mode": engine.get("mode"),
                "engine_status": ("ok" if not engine.get("last_error")
                                  and not engine.get("feed_stale") else "error"),
            }
            journal = {
                "entries": engine.get("journal_count", 0),
                "ok": engine.get("journal_ok", True),
                "counts": {},
                "recent": engine.get("journal_recent", []),
                "source": "engine",
            }
            biases = bird.biases()
            angry = {}
            strategies = BANK.snapshot()
            cycle = {
                "step": "engine",
                "executed": engine.get("executed"),
                "reason": engine.get("last_error") or "ok",
                "seconds": engine.get("cycle_seconds"),
                "at": engine.get("last_cycle_at"),
                "source": "engine",
            }
        else:
            # Engine state file exists but is missing/empty/invalid, or BotKeep
            # has no engine file: never fall back to invented numbers.
            account = {
                "equity": None, "peak": None, "start_of_day": None,
                "halted": None, "day_key": None, "source": "no-data",
            }
            risk = {"limits": {}, "current": {}, "source": "no-data"}
            market = {
                "symbol": CFG.symbol, "price": None, "vwap": None, "trend": None,
                "timestamp": None, "stale": True, "source": "no-data", "feed": None,
            }
            journal = {"entries": 0, "ok": None, "counts": {}, "recent": [], "source": "no-data"}
            biases = []
            angry = {}
            strategies = BANK.snapshot()
            cycle = None

    is_admin = bool(user and user.has_role(Role.ADMIN))
    now = float(STATE.get("data_at") or time.time()) if synthetic_fallback else time.time()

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
        "analysis": _safe(lambda: _analysis(engine), errors, "analysis"),
        "access": _safe(lambda: ACCESS.snapshot(), errors, "access") if is_admin else None,
    }

    market_source = market.get("source", "no-data")
    provenance_market = market_source
    if market_source == "engine" and market.get("feed"):
        provenance_market = "engine:" + str(market.get("feed"))

    return {
        "generated_at": now,
        "provenance": {
            "mode": CFG.mode,
            "market": provenance_market,
            "engine": "deterministic-rules",
            "note": (
                "دادهٔ بازار از موتور مهندسی است." if market_source == "engine"
                else ("دادهٔ بازار شبیه‌سازی‌شده است؛ این داشبورد ادعای معاملهٔ زنده ندارد."
                      if market_source == "synthetic-paper"
                      else "دادهٔ موتور هنوز موجود نیست.")
            ),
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
        "cycle": cycle,
        "biases": biases,
        "angrybird": angry,
        "strategies": strategies,
        "sections": sections,
        "engine": {
            "available": bool(engine.get("available")),
            "status_file_exists": engine.get("status_file_exists"),
            "fresh": engine.get("fresh"),
            "age_seconds": engine.get("age_seconds"),
            "last_cycle_at": engine.get("last_cycle_at"),
            "last_error": engine.get("last_error"),
            "executed": engine.get("executed"),
            "cycle_seconds": engine.get("cycle_seconds"),
            "mode": engine.get("mode"),
            "feed": engine.get("feed"),
            "feed_live": engine.get("feed_live"),
            "feed_last_tick_at": engine.get("feed_last_tick_at"),
            "feed_last_error": engine.get("feed_last_error"),
            "feed_stale": engine.get("feed_stale"),
            "feed_sources": engine.get("feed_sources"),
            "errors": engine.get("errors", []),
        },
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



# ── اخبار ──
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _clean_text(raw, limit: int = 180) -> str:
    text = _TAG_RE.sub(" ", str(raw or ""))
    for old, new in (("&nbsp;", " "), ("&amp;", "&"), ("&quot;", '"'),
                     ("&#39;", "'"), ("&apos;", "'"), ("&lt;", "<"), ("&gt;", ">")):
        text = text.replace(old, new)
    return _WS_RE.sub(" ", text).strip()[:limit].rstrip()


def _parse_feed(xml_bytes: bytes, default_source: str, limit: int = 8) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    channel_title = _clean_text(root.findtext("channel/title"), 40) or default_source
    items: list[dict] = []
    for node in root.findall(".//item"):
        title = _clean_text(node.findtext("title"), 140)
        if not title:
            continue
        source = _clean_text(node.findtext("source"), 40) or channel_title
        # عنوان‌های بلند فید (مثل «CoinDesk: Bitcoin, Ethereum, ...») در کادر باریک
        # شکسته و زشت می‌شوند؛ فقط بخش اول را نگه می‌داریم.
        source = source.split(":", 1)[0].strip() or channel_title
        items.append({
            "title": title,
            "source": source[:28],
            "summary": _clean_text(node.findtext("description"), 180),
        })
        if len(items) >= limit:
            break
    return items


def fetch_news(limit: int = 8) -> list[dict]:
    """سرخط‌های کریپتو از فیدهای رایگان و بدون کلید. هرگز استثنا نمی‌دهد."""
    now = time.time()
    with NEWS_LOCK:
        if NEWS_CACHE["items"] and now - NEWS_CACHE["at"] < NEWS_TTL_SEC:
            return list(NEWS_CACHE["items"])
    items: list[dict] = []
    for url, name in NEWS_SOURCES:
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "BlackBird/1.0 (+news)",
                              "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                raw = resp.read(400_000)
            items = _parse_feed(raw, name, limit)
        except Exception:
            items = []
        if items:
            break
    with NEWS_LOCK:
        if items:
            NEWS_CACHE["items"] = items
            NEWS_CACHE["at"] = now
        return list(items or NEWS_CACHE["items"])


# ── داده صفحهٔ موبایل (فقط از وضعیت نوشته‌شدهٔ موتور؛ هیچ عدد جعلی) ──
def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def kill_flag_path() -> Path:
    return Path(CFG.var_dir) / "kill.flag"


def read_kill_flag() -> dict | None:
    path = kill_flag_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"at": None, "by": None, "reason": "kill-switch"}
    return data if isinstance(data, dict) else {"at": None, "by": None, "reason": "kill-switch"}


def _journal_line(entry: dict) -> dict:
    payload = entry.get("payload")
    detail = ""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, TypeError):
            payload = None
    if isinstance(payload, dict):
        detail = _clean_text(payload.get("reason") or payload.get("rationale")
                            or payload.get("strategy") or "", 120)
        if not detail and payload.get("pnl") is not None:
            detail = "سود/زیان: " + str(payload.get("pnl"))
    at = _finite(entry.get("ts"))
    return {"kind": str(entry.get("kind") or "event"), "detail": detail, "at": at}


def build_mobile_status(user=None) -> dict:
    """وضعیت موتور برای داشبورد موبایل. هر مقدار ناموجود None است (در UI «—»)."""
    engine = read_engine_state(cfg=CFG)
    available = bool(engine.get("available"))
    live = engine.get("live_state") or {}
    broker = engine.get("broker") or {}
    snap = ((engine.get("engine_status") or {}).get("snapshot") or {}) if available else {}

    price = _finite(engine.get("price")) if available else None
    # بدون فایل وضعیت معتبر موتور، هیچ عدد حسابی نمایش داده نمی‌شود؛
    # live_state.json تنها زمانی معتبر است که موتور هم وضعیت نوشته باشد.
    equity = _finite(live.get("equity")) if available else None
    if equity is None and available:
        equity = _finite(snap.get("equity"))
    peak = _finite(live.get("peak_equity")) if available else None
    start_of_day = _finite(live.get("start_of_day_equity")) if available else None
    day = str(live.get("day") or "")
    today = time.strftime("%Y-%m-%d", time.gmtime())
    today_pnl = None
    if equity is not None and start_of_day is not None and day == today:
        today_pnl = round(equity - start_of_day, 2)

    drawdown = _finite(engine.get("drawdown_pct"))
    if drawdown is not None:
        drawdown = round(abs(drawdown) / 100.0, 6)

    qty = _finite(broker.get("qty"))
    entry = _finite(broker.get("entry"))
    stop = _finite(engine.get("stop_price")) if available else None
    symbol = engine.get("symbol") or CFG.symbol
    positions: list[dict] = []
    exposure = None
    if available and qty and entry is not None:
        floating = None
        if price is not None:
            floating = round((price - entry) * qty, 2)
        positions.append({
            "symbol": symbol,
            "side": "long" if qty > 0 else "short",
            "entry": entry,
            "size": abs(qty),
            "stop": stop,
            "pnl": floating,
        })
        if price is not None and equity:
            exposure = round(abs(qty * price) / equity, 6)

    kill_flag = read_kill_flag()
    halted = False
    if available:
        halted = bool(live.get("halted")) or bool(engine.get("kill_switch"))
    halted = halted or kill_flag is not None

    bank = BANK.snapshot()
    active = [s for s in bank.get("strategies", []) if s.get("status") == "active"]
    active.sort(key=lambda s: s.get("created") or 0, reverse=True)
    technique = None
    if active:
        best = active[0]
        technique = {"id": best.get("id"), "name": best.get("name"),
                     "kind": best.get("kind"), "status": best.get("status"),
                     "score": None}

    journal = [_journal_line(e) for e in (engine.get("journal_recent") or [])][-8:]
    journal.reverse()

    curve = []
    if available:
        points = snap.get("equity_curve")
        if isinstance(points, list):
            curve = [p for p in points if _finite(p) is not None][-60:]

    return {
        "ok": True,
        "generated_at": time.time(),
        "version": ASSET_VERSION,
        "source": "engine" if available else "no-data",
        "engine": {
            "available": available,
            "fresh": bool(engine.get("fresh")),
            "age_seconds": _finite(engine.get("age_seconds")),
            "mode": engine.get("mode") or CFG.mode,
            "feed": engine.get("feed"),
            "last_cycle_at": engine.get("last_cycle_at"),
        },
        "account": {
            "currency": "USDT",
            "equity": equity,
            "peak": peak,
            "start_of_day": start_of_day,
            "today_pnl": today_pnl,
            "sharpe": None,
            "drawdown_pct": drawdown,
            "halted": halted,
            "kill_flag": kill_flag,
        },
        "equity_curve": curve,
        "positions": positions,
        "market": {"symbol": symbol, "price": price,
                   "exposure_pct": exposure},
        "risk": {
            "per_trade_pct": _finite(CFG.risk_per_trade),
            "daily_loss_pct": _finite(CFG.daily_loss_limit),
            "max_drawdown_pct": _finite(CFG.total_loss_limit),
            "trades_today": _finite(engine.get("trades_today")) if available else None,
            "max_trades_day": _finite(CFG.max_trades_day),
        },
        "technique": technique,
        "strategies": bank.get("strategies", [])[:10],
        "journal": journal,
        "user": ({"email": user.email, "name": user.name,
                  "role": user.role, "role_label": Role.label_fa(user.role),
                  "is_admin": user.has_role(Role.ADMIN)} if user else None),
    }


def admin_panel_path() -> Path:
    return Path(CFG.var_dir) / "admin_panel.json"


def build_admin_panel(user) -> dict:
    stored = {}
    path = admin_panel_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                stored = data
        except (OSError, ValueError):
            stored = {}
    env = [{"key": f"BLACKBIRD_{f.name.upper()}",
            "value": mask_secret(f.name, getattr(CFG, f.name))} for f in fields(CFG)]
    return {
        "ok": True,
        "user": {"email": user.email, "name": user.name,
                 "role": user.role, "role_label": Role.label_fa(user.role)},
        "session_created_at": user.created_at,
        "mode": CFG.mode,
        "env": env,
        "panel": {"title": stored.get("title") or "BlackBird Trading OS",
                  "welcome": stored.get("welcome") or "",
                  "warning": stored.get("warning") or ""},
        "journal": [_journal_line(e) for e in (read_engine_state(cfg=CFG).get("journal_recent") or [])][-5:],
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
    def _security_headers(self, csp: str | None = None) -> None:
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
            csp or (
                "default-src 'self'; base-uri 'none'; object-src 'none'; "
                f"frame-ancestors {csp_ancestors}; form-action 'self'; "
                "img-src 'self' data: https://*.googleusercontent.com; "
                "script-src 'self' https://accounts.google.com/gsi/client; "
                "style-src 'self'; font-src 'self'; connect-src 'self' https://accounts.google.com; "
                "frame-src https://accounts.google.com; worker-src 'none'"
            ),
        )
        if self._is_https():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    def _is_https(self) -> bool:
        # 1. Force HTTPS via env (for reverse proxy deployments)
        if os.environ.get("BLACKBIRD_FORCE_HTTPS", "").strip().lower() in ("1", "true", "yes", "on"):
            return True
        # 2. Check X-Forwarded-Proto header (standard for reverse proxies)
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto:
            return proto == "https"
        # 3. Check X-Forwarded-Ssl header (alternative)
        fwd_ssl = (self.headers.get("X-Forwarded-Ssl") or "").strip().lower()
        if fwd_ssl in ("on", "true", "1"):
            return True
        # 4. Fallback: check TLS connection directly
        try:
            return self.connection.cipher() is not None
        except Exception:
            return False

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None,
              csp: str | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if ctype.startswith("text/html") or ctype.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        self._security_headers(csp)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        pending_cookie = getattr(self, "_pending_cookie", "")
        if pending_cookie:
            self.send_header("Set-Cookie", pending_cookie)
            self._pending_cookie = ""
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200, extra: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", extra)

    def _html(self, path: Path, code: int = 200, csp: str | None = None) -> None:
        self._send(code, render_page(path), "text/html; charset=utf-8", csp=csp)

    def _redirect(self, location: str) -> None:
        self._send(302, b"", "text/plain; charset=utf-8", {"Location": location})

    # ---------- پل Cloudflare Access ----------
    def _access_email(self) -> str:
        email = (self.headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower()
        if not email or "@" not in email:
            return ""
        raw = os.environ.get("CLOUDFLARE_ACCESS_ALLOWED_EMAILS", "vahid.ghazinour@gmail.com")
        allowed = {e.strip().lower() for e in raw.split(",") if e.strip()}
        return email if email in allowed else ""

    def _access_login(self, token: str) -> str:
        if ACCESS.get_session(token):
            return token
        email = self._access_email()
        if not email:
            return token
        # نقش پیش‌فرض کمترین دسترسی است؛ ارتقاء به admin صریحاً از
        # GOOGLE_AUTHORIZED_EMAILS یا BLACKBIRD_OWNER_EMAIL می‌آید، نه پیش‌فرض.
        role = ACCESS.role_for(email) or Role.USER
        sess = ACCESS.create_session(
            email, email.split("@")[0], "", "cf-access:" + email, role,
            ip=self._client_ip(), user_agent=self.headers.get("User-Agent", ""),
        )
        self._pending_cookie = self._session_cookie(sess.token)
        return sess.token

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
        # SameSite=Lax allows cookie on top-level navigations (OAuth redirects)
        # while still providing CSRF protection for same-site requests.
        parts = [
            f"{COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        # Secure flag required for HTTPS (and when SameSite=None, but we use Lax)
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_cookie(self) -> str:
        parts = [f"{COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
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
        # پراکسی می‌تواند Host را داخلی کند؛ Sec-Fetch-Site را فقط مرورگر
        # می‌فرستد و JavaScript نمی‌تواند جعلش کند.
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if site in ("same-origin", "none"):
            return True
        origin = self.headers.get("Origin")
        if not origin:
            return True  # کلاینت غیرمرورگری؛ محافظ اصلی کوکی SameSite=Strict است
        if origin == "null":
            return False
        # پشت پراکسی (BotKeep/Freebuff) هدر Host داخلی است و Origin عمومی؛
        # میزبان اصلی را از X-Forwarded-Host بخوانید تا POST هم‌مبدأ رد نشود.
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host", ""))
        host = host.split(",")[0].strip()
        allowed = {f"https://{host}", f"http://{host}"}
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto in ("http", "https"):
            allowed.add(f"{proto}://{host}")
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
        token = self._access_login(self._cookie_token())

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
            body = {
                "status": "ok", "service": "blackbird",
                "feed": None, "feed_live": None, "feed_last_tick_at": None,
                "feed_last_error": None, "feed_stale": None,
                "feed_configured": CFG.feed,
            }
            # وضعیت فید از حالتِ نوشته‌شدهٔ موتور خوانده می‌شود؛ هیچ عددی جعل نمی‌شود.
            try:
                es = read_engine_state(cfg=CFG)
            except Exception:
                es = {}
            if es.get("available"):
                body.update({
                    "feed": es.get("feed"),
                    "feed_live": es.get("feed_live"),
                    "feed_last_tick_at": es.get("feed_last_tick_at"),
                    "feed_last_error": es.get("feed_last_error"),
                    "feed_stale": es.get("feed_stale"),
                })
            self._json(body)
            return
        if path == "/api/public/status":
            self._json({
                "ok": True, "service": "blackbird", "status": "ok",
                "auth_configured": ACCESS.google.enabled,
                "members_configured": ACCESS.snapshot()["members_configured"],
            })
            return
        if path == "/api/news":
            # سرخط‌های عمومی؛ در هر خطا آرایهٔ خالی و هرگز 500.
            try:
                items = fetch_news(8)
            except Exception:
                items = []
            self._json({"ok": True, "items": items})
            return

        session = ACCESS.get_session(token)

        # ورود گیت‌هاب (بازگشت از github.com)
        if path == "/api/auth/github/start":
            self._github_start()
            return
        if path == "/api/auth/github/callback":
            self._github_callback(parsed.query)
            return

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
            # همین صفحه برای مهمان هم سرو می‌شود تا صفحهٔ ورود واقعاً قابل
            # استفاده باشد؛ داده‌ها پشت همان APIهای نشست‌دار می‌مانند.
            self._html(PAGES["app"], csp=mobile_csp())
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
                "github_enabled": bool((os.environ.get("GITHUB_CLIENT_ID") or "").strip()),
                "password_enabled": ACCESS.password_enabled(),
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
        if path == "/api/mobile/status":
            self._json(build_mobile_status(session))
            return
        if path == "/api/panel":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json(build_admin_panel(session))
            return
        if path == "/api/strategies":
            with LOCK:
                self._json(BANK.snapshot())
            return
        if path == "/api/analysis":
            self._json(_analysis())
            return
        if path == "/api/config/public":
            _es = read_engine_state(cfg=CFG)
            self._json({
                "mode": _es.get("mode", CFG.mode) if _es.get("available") else CFG.mode,
                "symbol": _es.get("symbol", CFG.symbol) if _es.get("available") else CFG.symbol,
                "feed": _es.get("feed", CFG.feed) if _es.get("available") else CFG.feed,
                "broker": CFG.broker,
                "port": int(os.environ.get("PORT", "20089")),
                "host": os.environ.get("HOST", "0.0.0.0"),
                "marker": ("engine:" + str(_es.get("feed"))) if _es.get("available")
                          else ("synthetic-paper" if os.environ.get("BOTKEEP_MODE") != "1"
                                else "no-data"),
                "engine_available": bool(_es.get("available")),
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
        if candidate.suffix.lower() not in {".css", ".js", ".svg", ".png", ".webp",
                                            ".jpg", ".jpeg", ".woff2"}:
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

        # ورود — مسیرهای عمومی POST
        if path == "/api/auth/google":
            self._login()
            return
        if path == "/api/auth/password":
            self._login_password()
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
            # فقط مدیر سیستم: اجرای زنجیرهٔ چرخه‌ها منحصربه‌فرد و پرهزینه است
            # و در دسترس همه می‌تواند ابزار توقف سرویس باشد.
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "این عملیات فقط برای مدیر سیستم است"}, 403)
                return
            q = parse_qs(parsed.query)
            try:
                n = min(12, max(1, int(q.get("n", [str(body.get("n", 12))])[0])))
            except (ValueError, TypeError):
                n = 12
            with LOCK:
                bird = STATE["bird"]
                hub = STATE["hub"]
                last = None
                for _ in range(n):
                    d = hub.snapshot()
                    last = bird.run_cycle(d)
                    if last.order is not None and last.proposal is not None:
                        nxt = hub.snapshot()
                        correct = ((nxt.price > d.price) if last.proposal.side == Side.BUY
                                   else (nxt.price < d.price))
                        bird.record_outcome(last.proposal.scout, correct=correct)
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
                    if ok:
                        try:
                            kill_flag_path().unlink(missing_ok=True)
                        except OSError:
                            pass
                    self._json({"ok": ok, "action": "resume",
                                "error": None if ok else "دراوداون هنوز بالای حد کشنده است"})
                else:
                    self._json({"ok": False, "error": "action نامعتبر"}, 400)
            return

        if path == "/api/kill":
            # فقط مدیر؛ موتور را متوقف می‌کند و پرچم kill را برای موتور پیپر می‌نویسد.
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "این عملیات فقط برای مدیر سیستم است"}, 403)
                return
            self._kill(session)
            return

        if path == "/api/panel":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            panel = {
                "title": str(body.get("title") or "")[:120],
                "welcome": str(body.get("welcome") or "")[:240],
                "warning": str(body.get("warning") or "")[:240],
            }
            try:
                path_out = admin_panel_path()
                path_out.parent.mkdir(parents=True, exist_ok=True)
                tmp = path_out.with_suffix(".tmp")
                tmp.write_text(json.dumps(panel, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path_out)
            except OSError:
                self._json({"ok": False, "error": "ذخیرهٔ تنظیمات ناموفق بود"}, 500)
                return
            self._json({"ok": True, "panel": panel})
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
            # تغذیهٔ منبع خبری تغییر می‌دهد؛ فقط مدیر سیستم
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "این عملیات فقط برای مدیر سیستم است"}, 403)
                return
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

    def _kill(self, session) -> None:
        """توقف امن: حالت سرور و پرچم kill برای موتور. هیچ سفارشی ارسال نمی‌شود."""
        stamp = time.time()
        record = {"at": stamp, "by": session.email, "role": session.role,
                  "reason": "dashboard-kill", "mode": CFG.mode}
        with LOCK:
            STATE["bird"].halt("kill-switch")
        stored = True
        try:
            base = Path(CFG.var_dir)
            base.mkdir(parents=True, exist_ok=True)
            target = kill_flag_path()
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, target)
            with (base / "kill_log.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            stored = False
        print(f"[blackbird] KILL by {session.email} ({session.role}) at {stamp:.0f} stored={stored}",
              flush=True)
        self._json({"ok": True, "halted": True, "kill_flag": stored, "at": stamp})

    # ---------- ورود با نام کاربری و رمز ----------
    def _login_password(self) -> None:
        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        if not username or not password or len(username) > 64 or len(password) > 256:
            self._json({"ok": False, "error": "نام کاربری و رمز لازم است"}, 400)
            return
        ip = self._client_ip()
        ua = self.headers.get("User-Agent", "")
        record, error = ACCESS.authenticate_password(username, password, ip)
        if record is None:
            self._json({"ok": False, "error": error or "ورود ناموفق بود"}, 401)
            return
        sess = ACCESS.create_session(
            f"{record['username']}@local", str(record.get("name") or record["username"]), "",
            "local:" + str(record["username"]).lower(),
            str(record.get("role") or Role.USER), ip=ip, user_agent=ua,
        )
        self._json({
            "ok": True,
            "user": {"email": sess.email, "name": sess.name, "picture": sess.picture,
                     "role": sess.role, "role_label": Role.label_fa(sess.role)},
            "redirect": "/dashboard",
        }, 200, {"Set-Cookie": self._session_cookie(sess.token)})

    # ---------- ورود گیت‌هاب ----------
    GH_STATE_COOKIE = "bb_gh_state"

    def _base_url(self) -> str:
        origin = (os.environ.get("APP_ORIGIN") or "").strip().rstrip("/")
        if origin:
            return origin
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto not in ("http", "https"):
            proto = "https" if self._is_https() else "http"
        host = (self.headers.get("X-Forwarded-Host") or
                self.headers.get("Host", "")).split(",")[0].strip()
        return f"{proto}://{host}" if host else ""

    def _cookie_value(self, name: str) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(name)
            return morsel.value if morsel else ""
        except Exception:
            return ""

    @staticmethod
    def _github_env() -> tuple[str, str]:
        return ((os.environ.get("GITHUB_CLIENT_ID") or "").strip().replace('"', ""),
                (os.environ.get("GITHUB_CLIENT_SECRET") or "").strip().replace('"', ""))

    def _github_start(self) -> None:
        client_id, _ = self._github_env()
        base = self._base_url()
        if not client_id or not base:
            self._redirect("/dashboard?auth=github_off")
            return
        state = secrets.token_urlsafe(24)
        secure = "; Secure" if self._is_https() else ""
        self._pending_cookie = (
            f"{self.GH_STATE_COOKIE}={state}; Path=/; HttpOnly; SameSite=Lax; Max-Age=600{secure}"
        )
        query = urlencode({
            "client_id": client_id,
            "redirect_uri": f"{base}/api/auth/github/callback",
            "scope": "read:user user:email",
            "state": state,
            "allow_signup": "false",
        })
        self._redirect("https://github.com/login/oauth/authorize?" + query)

    @staticmethod
    def _github_get(url: str, token: str):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "BlackBird"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read(256 * 1024)
        return json.loads(raw.decode("utf-8") or "null")

    def _github_callback(self, query: str) -> None:
        params = parse_qs(query)
        code = (params.get("code") or [""])[0].strip()
        state = (params.get("state") or [""])[0].strip()
        expected = self._cookie_value(self.GH_STATE_COOKIE)
        client_id, client_secret = self._github_env()
        if not client_id or not client_secret:
            self._redirect("/dashboard?auth=github_off")
            return
        if not code or not state or not expected or not hmac.compare_digest(state, expected):
            self._redirect("/dashboard?auth=state")
            return
        clear_state = f"{self.GH_STATE_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        try:
            payload = urlencode({
                "client_id": client_id, "client_secret": client_secret, "code": code,
                "redirect_uri": f"{self._base_url()}/api/auth/github/callback",
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://github.com/login/oauth/access_token", data=payload,
                headers={"Accept": "application/json", "User-Agent": "BlackBird",
                         "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                token_data = json.loads(resp.read(64 * 1024).decode("utf-8") or "{}")
            token = str((token_data or {}).get("access_token") or "")
            if not token:
                self._redirect("/dashboard?auth=failed")
                return
            user = self._github_get("https://api.github.com/user", token)
            if not isinstance(user, dict):
                self._redirect("/dashboard?auth=failed")
                return
            email = str(user.get("email") or "").strip()
            if not email:
                emails = self._github_get("https://api.github.com/user/emails", token)
                for item in (emails if isinstance(emails, list) else []):
                    if isinstance(item, dict) and item.get("primary") and item.get("verified"):
                        email = str(item.get("email") or "").strip()
                        break
            if not email:
                self._redirect("/dashboard?auth=noemail")
                return
            role = ACCESS.role_for(email)
            if role is None:
                self._redirect("/dashboard?auth=nonmember")
                return
            login = str(user.get("login") or email.split("@")[0])
            sess = ACCESS.create_session(
                email, str(user.get("name") or login), str(user.get("avatar_url") or ""),
                "github:" + str(user.get("id") or login), role,
                ip=self._client_ip(), user_agent=self.headers.get("User-Agent", ""),
            )
            self._pending_cookie = self._session_cookie(sess.token)
            self._send(302, b"", "text/plain; charset=utf-8",
                       {"Location": "/dashboard", "Set-Cookie": clear_state})
        except Exception:
            self._redirect("/dashboard?auth=failed")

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

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"BlackBird dashboard → http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
