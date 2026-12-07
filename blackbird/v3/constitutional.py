"""BlackBird Constitutional Constants — Shared across all cores.

این فایل «مرام‌نامه» کد است. تمام ثابت‌ها، Enumها و اصول بنیادین اینجا تعریف شده‌اند.
هیچ هسته‌ای نباید این مقادیر را هاردکد کند — همیشه از این ماژول import کند.
"""

from __future__ import annotations

from enum import Enum
from dataclasses import dataclass
from typing import Final


# ============================================================
#  اصول بنیادین (Constitutional Principles)
# ============================================================

CONSTITUTION = {
    "version": "3.4",
    "spirit": "بقا و سودآوری حداقلی، حتی بدون هوش مصنوعی یا شبکه (fail-safe).",
    "governance": "حاکمیت داده‌محور؛ بدون ویرایش فایل روی سرور؛ فرمان‌پذیری از کارفرما.",
    "values": ["صداقت (بدون تقلب)", "شفافیت (پنهان‌نکردن ضعف)", "خودگردانی", "انطباق حقوقی"],
    "articles": {
        1: "هیچ لایه‌ای (ریسک‌مانیس، کمیسیون، استراتژی) نمی‌تواند محدودیت‌های سخت سرمایه را نادیده بگیرد.",
        2: "Proposal.rationale اجباری است — هیچ پیشنهادی بدون دلیل پذیرفته نمی‌شود.",
        3: "KillSwitch مستقیم به Account وصل است — یک منبع حقیقت، دور‌زدنی نیست.",
        4: "PaperBroker از بلند و کوتاه پشتیبانی می‌کند — شبیه‌سازی صادقانه.",
        5: "CoreAlpha در هر چرخه از بانک استراتژی براساس رژیم بازار انتخاب می‌کند.",
        6: "بک‌تست صادقانه: از همان RuleBook و CoreAlpha استفاده می‌کند، هیچ سود مصنوعی تزریق نمی‌شود.",
        7: "اجماع استراتژی: حداقل ۷۷٪ برای تائید به سوداگر سازمان.",
        8: "گزارش‌ها در reports/ ذخیره می‌شوند (نه var/).",
        9: "APIها پیش‌فرض‌بسته‌اند — فقط مسیرهای عمومی مجاز.",
        10: "ورود گوگل واقعی است — fail-closed، بدون fallback امضای نامعتبر.",
        11: "جلسه در کوکی HttpOnly + SameSite=Strict — توکن در localStorage/URL/JS ممنوع.",
        12: "فرانت‌اند بدون CDN و inline style/script — CSP سخت‌گیرانه.",
        13: "داده صادقانه: مسیر داشبورد SyntheticProvider است و باید synthetic-paper برچسب بخورد.",
        14: "حدود ریسک در چرخه اعمال می‌شوند (۴٪/۱۲٪/۰.۵٪/۲۰٪/۳۰ معامله/کول‌داون ۶۰۰ث/۱۵$).",
        15: "AI فقط اگر ROI مثبت داشته باشد — fallback قاعده‌محور همیشه فعال.",
        16: "سه هسته مجزا (Alpha/Beta/Gamma) — ارتباط فقط از طریق Message Bus.",
        17: "پلاگین‌ها داده‌اند، نه کد در هسته — نصب/حذف Zero-downtime.",
        18: "ConfigGuard: تغییرات → pending queue → day_rollover apply، validation در برابر open position.",
    }
}


# ============================================================
#  محدودیت‌های سخت ریسک (Hard Risk Limits — Article 1, 14)
# ============================================================

class RiskLimits:
    """اعداد پایهٔ قانون اساسی — غیرقابل تغییر از طریق ConfigGuard (critical)."""
    
    # ضرر روزانه ۴٪ — توقف روزانه (Article 14)
    MAX_DAILY_LOSS_PCT: Final[float] = 0.04
    
    # دراوداون کشنده ۱۲٪ — Kill Switch (Article 3, 14)
    KILL_SWITCH_DRAWDOWN_PCT: Final[float] = 0.12
    
    # ریسک هر معامله ۰.۵٪ (Article 14)
    MAX_RISK_PER_TRADE: Final[float] = 0.005
    
    # سقف هر پوزیشن ۲۰٪ سرمایه (Article 14)
    MAX_POSITION_FRACTION: Final[float] = 0.20
    
    # سقف معاملات روزانه ۳۰ (Article 14)
    MAX_TRADES_PER_DAY: Final[int] = 30
    
    # ۴ باخت متوالی → ۱۰ دقیقه استراحت (Article 14)
    MAX_CONSECUTIVE_LOSSES: Final[int] = 4
    COOLDOWN_AFTER_LOSS_MS: Final[int] = 600_000  # ۱۰ دقیقه
    
    # حداقل نوتیونی ۱۵ دلار (Article 14)
    MIN_NOTIONAL_USD: Final[float] = 15.0
    
    # کارمزدها (پیش‌فرض)
    MAKER_FEE_BPS: Final[float] = 2.0
    TAKER_FEE_BPS: Final[float] = 5.0
    
    # قیمت قدیمی = خطرناک (۲۰ ثانیه)
    STALE_PRICE_MS: Final[int] = 20_000
    
    # شاهد: حداکثر انحراف ۳۵ بیس
    WITNESS_MAX_DIVERGENCE_BPS: Final[float] = 35.0
    
    # سقف پوزیشن‌های باز
    MAX_OPEN_POSITIONS: Final[int] = 8
    
    # تعرض نماد ۲۵٪، تعرض خالص ۷۰٪
    MAX_SYMBOL_EXPOSURE_PCT: Final[float] = 0.25
    MAX_NET_EXPOSURE_PCT: Final[float] = 0.70


# ============================================================
#  اجماع و آستانه‌ها (Consensus Thresholds)
# ============================================================

class Consensus:
    """آستانه‌های رأی‌گیری — قانون اساسی ماده ۷"""
    STRATEGY_APPROVAL: Final[float] = 0.77  # ۷۷٪ برای تایید استراتژی
    MINISTRY_APPROVAL: Final[float] = 0.77  # ۷۷٪ برای تایید آپدیت وزارت
    COUNCIL_MIN_APPROVE: Final[int] = 2   # حداقل ۲ از ۳ افسر در Board
    BOARD_REQUIRE_ZERO_VETOES: Final[bool] = True  # وتو واحد مسدود می‌کند


# ============================================================
#  Enums مشترک
# ============================================================

class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Bias(str, Enum):
    AGGRESSIVE = "AGGRESSIVE"
    CONSERVATIVE = "CONSERVATIVE"
    TECHNICAL = "TECHNICAL"
    DEVIL = "DEVIL"
    QUANT = "QUANT"


class Verdict(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    ABSTAIN = "ABSTAIN"


class CoreName(str, Enum):
    ALPHA = "alpha"
    BETA = "beta"
    GAMMA = "gamma"
    SUPERVISOR = "supervisor"


class PluginType(str, Enum):
    RISK_OVERLAY = "risk_overlay"
    SIGNAL_FILTER = "signal_filter"
    EXECUTION_HOOK = "execution_hook"
    REGIME_DETECTOR = "regime_detector"
    FEE_MODEL = "fee_model"
    ALERT_HOOK = "alert_hook"


class AITier(str, Enum):
    FREE_LOCAL = "free_local"
    FREE_API = "free_api"
    PAID_API = "paid_api"
    RULE_BASED = "rule_based"


class EventType(str, Enum):
    STARTUP = "startup"
    SHUTDOWN = "shutdown"
    HALT = "halt"
    RESUME = "resume"
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"
    CONFIG_CHANGE = "config_change"
    PLUGIN_LOAD = "plugin_load"
    PLUGIN_UNLOAD = "plugin_unload"
    DAILY_ROLLOVER = "daily_rollover"
    STRATEGY_PROMOTED = "strategy_promoted"
    STRATEGY_RETIRED = "strategy_retired"
    KILL_SWITCH_TRIGGERED = "kill_switch_triggered"
    FEED_FAILOVER = "feed_failover"


class Severity(str, Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ConfigChangeStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"
    FAILED = "failed"
    IGNORED = "ignored"


# ============================================================
#  Topic Names (Message Bus)
# ============================================================

class Topics:
    """نام‌های تاپیک‌های Redis Streams — یک منبع حقیقت."""
    ALPHA_PROPOSALS = "alpha.proposals"
    BETA_VERDICTS = "beta.verdicts"
    GAMMA_VETOES = "gamma.vetoes"
    ALPHA_ORDERS = "alpha.orders"
    ALPHA_FILLS = "alpha.fills"
    SYSTEM_EVENTS = "system.events"
    CONFIG_CHANGES = "config.changes"
    
    # Consumer Groups
    CG_BETA = "beta-consumer"
    CG_GAMMA = "gamma-consumer"
    CG_ALPHA = "alpha-consumer"
    CG_SUPERVISOR = "supervisor-consumer"
    CG_DASHBOARD = "dashboard-consumer"
    CG_JOURNAL = "journal-consumer"


# ============================================================
#  Schema Versions
# ============================================================

class SchemaVersions:
    """نسخه‌های اسکیما — برای evolvability."""
    CORE_ALPHA_PROPOSAL = "v1"
    CORE_BETA_VERDICT = "v1"
    CORE_GAMMA_VETO = "v1"
    CORE_ALPHA_ORDER = "v1"
    CORE_ALPHA_FILL = "v1"
    SYSTEM_EVENTS = "v1"
    CONFIG_CHANGES = "v1"


# ============================================================
#  Helper Functions
# ============================================================

def validate_risk_limits(config: dict) -> list[str]:
    """اعتبارسنجی تنظیمات ریسک در برابر قانون اساسی."""
    errors = []
    if config.get("risk_per_trade", 0) > RiskLimits.MAX_RISK_PER_TRADE:
        errors.append(f"risk_per_trade > {RiskLimits.MAX_RISK_PER_TRADE} (ماده ۱۴)")
    if config.get("max_position_fraction", 0) > RiskLimits.MAX_POSITION_FRACTION:
        errors.append(f"max_position_fraction > {RiskLimits.MAX_POSITION_FRACTION} (ماده ۱۴)")
    if config.get("daily_loss_limit", 0) > RiskLimits.MAX_DAILY_LOSS_PCT:
        errors.append(f"daily_loss_limit > {RiskLimits.MAX_DAILY_LOSS_PCT} (ماده ۱۴)")
    if config.get("total_loss_limit", 0) > RiskLimits.KILL_SWITCH_DRAWDOWN_PCT:
        errors.append(f"total_loss_limit > {RiskLimits.KILL_SWITCH_DRAWDOWN_PCT} (ماده ۳، ۱۴)")
    return errors


def is_critical_config_key(key: str) -> bool:
    """بررسی اینکه آیا کلید ConfigCritical است (ConfigGuard)."""
    critical_keys = {
        "ADMIN_TOKEN", "BLACKBIRD_API_KEY", "BLACKBIRD_API_SECRET",
        "BLACKBIRD_MODE", "BLACKBIRD_RISK_PER_TRADE", "BLACKBIRD_DAILY_LOSS_LIMIT",
        "BLACKBIRD_SYMBOL", "BLACKBIRD_PORT", "BLACKBIRD_HOST",
    }
    return key in critical_keys


def requires_restart(key: str) -> bool:
    """بررسی نیاز به ری‌استارت."""
    restart_keys = {"BLACKBIRD_PORT", "BLACKBIRD_HOST", "BLACKBIRD_MODE"}
    return key in restart_keys