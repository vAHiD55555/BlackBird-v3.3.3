"""پیکربندی یک‌جای زیرساخت زhalte زنده.

تراز اولویت: پیش‌فرض کلاس < config.json < متغیر محیطی (BLACKBIRD_*).
هیچ‌یک از مقادیر باعث خطای راه‌اندازی نمی‌شوند؛ validate() به صورت صریح فراخوانی می‌شود
و یک گزارش قابل-readhuman می‌چاپد.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path


def _env(key: str, default: str) -> str:
    v = os.environ.get(f"BLACKBIRD_{key}")
    return v if v not in (None, "") else default


def _envf(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _envi(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _envb(key: str, default: bool) -> bool:
    v = _env(key, str(default)).strip().lower()
    return v in ("1", "true", "yes", "y", "on")


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


@dataclass
class LiveConfig:
    """تنظیمات یکپارچه. پیش‌فرض: paper + فید خودکار + بروکر کاغذی."""

    mode: str = "paper"                 # paper | live
    symbol: str = "BTCUSDT"
    balance: float = 10_000.0
    var_dir: Path = field(default_factory=lambda: Path("var"))
    config_path: Path = field(default_factory=lambda: Path("config.json"))

    # ریسک و محدودیت‌های سخت (قانون اساسی بخش ۷)
    risk_per_trade: float = 0.005       # ۰.۵٪
    max_position_fraction: float = 0.20
    max_trades_day: int = 30
    daily_loss_limit: float = 0.04      # ۴٪
    total_loss_limit: float = 0.12      # ۱۲٪
    cooldown_sec: float = 600.0

    # هزینه‌ها
    maker_fee: float = 0.0002
    taker_fee: float = 0.0006
    slip_buffer: float = 0.0005

    # منابع
    feed: str = "auto"                  # auto | bybit | binance | synthetic
    broker: str = "auto"                # auto | paper | bybit | binance
    interval: str = "5"                 # دقیقه
    klines: int = 120

    # زمان‌بندی
    poll: float = 2.0
    verdict_timeout: float = 8.0
    jev_max_latency_ms: int = 400        # بودجهٔ تأخیر JEV؛ بیشتر از آن ورود لغو می‌شود
    cycles: int = 0                     # ۰ = بی‌نهایت

    # پژوهش و بانک استراتژی
    research_interval: float = 86400.0  # روزانه (ثانیه)
    research_candidates: int = 24       # نامزد در هر دور پژوهش
    promote_min_expectancy: float = 0.08
    promote_min_profit_factor: float = 1.1
    promote_min_trades: int = 5
    bank_max_active: int = 40

    # پلاگین‌ها
    plugins_enabled: bool = True
    plugin_risk_multiplier_min: float = 0.5

    # اعتبارنامه (فقط در حالت live لازم است)
    api_key: str = ""
    api_secret: str = ""
    
    # Redis (برای Message Bus در معماری توزیع‌شده)
    redis_url: str = "redis://localhost:6379/0"
    
    # AI Gateway settings
    ai_enabled: bool = False
    ai_daily_budget_usd: float = 0.0
    ai_enable_paid: bool = False
    ai_ollama_config: dict = field(default_factory=dict)
    ai_groq_config: dict = field(default_factory=dict)
    ai_gemini_config: dict = field(default_factory=dict)
    ai_openai_config: dict = field(default_factory=dict)
    ai_anthropic_config: dict = field(default_factory=dict)

    # ---------- ساخت ----------
    @classmethod
    def from_env(cls, config_path: str | Path | None = None) -> "LiveConfig":
        # Anchor relative paths to the application root so state always lives
        # under the app directory (BotKeep persistent storage), not the cwd.
        _app_root = Path(__file__).resolve().parent.parent.parent
        cp = Path(config_path) if config_path is not None else Path(_env("CONFIG_PATH", "config.json"))
        if not cp.is_absolute():
            cp = _app_root / cp
        json_data = _load_json(cp)
        var = Path(_env("VAR_DIR", "var"))
        if not var.is_absolute():
            var = _app_root / var

        def env_or_json(key: str, default):
            # متغیر محیطی برنده است؛ اگر نبود، از config.json می‌خواند؛ اگر نبود، پیش‌فرض.
            env_key = f"BLACKBIRD_{key}"
            if env_key in os.environ and os.environ[env_key] not in ("", None):
                return os.environ[env_key]
            if key in json_data and json_data[key] not in (None, ""):
                return json_data[key]
            return default

        # Helper for dict configs from JSON
        def env_or_json_dict(key: str, default: dict) -> dict:
            env_key = f"BLACKBIRD_{key}"
            if env_key in os.environ and os.environ[env_key]:
                try:
                    return json.loads(os.environ[env_key])
                except json.JSONDecodeError:
                    pass
            if key in json_data and json_data[key]:
                return json_data[key]
            return default
        
        return cls(
            mode=str(env_or_json("MODE", "paper")),
            symbol=str(env_or_json("SYMBOL", "BTCUSDT")),
            balance=float(env_or_json("BALANCE", 10_000.0)),
            var_dir=var,
            config_path=cp,
            risk_per_trade=float(env_or_json("RISK_PER_TRADE", 0.005)),
            max_position_fraction=float(env_or_json("MAX_POSITION_FRACTION", 0.20)),
            max_trades_day=int(env_or_json("MAX_TRADES_DAY", 30)),
            daily_loss_limit=float(env_or_json("DAILY_LOSS_LIMIT", 0.04)),
            total_loss_limit=float(env_or_json("TOTAL_LOSS_LIMIT", 0.12)),
            cooldown_sec=float(env_or_json("COOLDOWN_SEC", 600.0)),
            maker_fee=float(env_or_json("MAKER_FEE", 0.0002)),
            taker_fee=float(env_or_json("TAKER_FEE", 0.0006)),
            slip_buffer=float(env_or_json("SLIP_BUFFER", 0.0005)),
            feed=str(env_or_json("FEED", "auto")),
            broker=str(env_or_json("BROKER", "auto")),
            interval=str(env_or_json("INTERVAL", "5")),
            klines=int(env_or_json("KLINES", 120)),
            poll=float(env_or_json("POLL", 2.0)),
            verdict_timeout=float(env_or_json("VERDICT_TIMEOUT", 8.0)),
            jev_max_latency_ms=int(env_or_json("JEV_MAX_LATENCY_MS", 400)),
            cycles=int(env_or_json("CYCLES", 0)),
            research_interval=float(env_or_json("RESEARCH_INTERVAL", 86400.0)),
            research_candidates=int(env_or_json("RESEARCH_CANDIDATES", 24)),
            promote_min_expectancy=float(env_or_json("PROMOTE_MIN_EXPECTANCY", 0.08)),
            promote_min_profit_factor=float(env_or_json("PROMOTE_MIN_PROFIT_FACTOR", 1.1)),
            promote_min_trades=int(env_or_json("PROMOTE_MIN_TRADES", 5)),
            bank_max_active=int(env_or_json("BANK_MAX_ACTIVE", 40)),
            plugins_enabled=bool(env_or_json("PLUGINS_ENABLED", True)),
            plugin_risk_multiplier_min=float(env_or_json("PLUGIN_RISK_MULTIPLIER_MIN", 0.5)),
            api_key=os.environ.get("BLACKBIRD_API_KEY", "") or json_data.get("API_KEY", ""),
            api_secret=os.environ.get("BLACKBIRD_API_SECRET", "") or json_data.get("API_SECRET", ""),
            redis_url=str(env_or_json("REDIS_URL", "redis://localhost:6379/0")),
            ai_enabled=bool(env_or_json("AI_ENABLED", False)),
            ai_daily_budget_usd=float(env_or_json("AI_DAILY_BUDGET_USD", 0.0)),
            ai_enable_paid=bool(env_or_json("AI_ENABLE_PAID", False)),
            ai_ollama_config=env_or_json_dict("AI_OLLAMA_CONFIG", {}),
            ai_groq_config=env_or_json_dict("AI_GROQ_CONFIG", {}),
            ai_gemini_config=env_or_json_dict("AI_GEMINI_CONFIG", {}),
            ai_openai_config=env_or_json_dict("AI_OPENAI_CONFIG", {}),
            ai_anthropic_config=env_or_json_dict("AI_ANTHROPIC_CONFIG", {}),
        )

    # ---------- اعتبارسنجی ----------
    def validate(self) -> list[str]:
        """بررسی ناهماهنگی‌ها. لیستی از خطاها برمی‌گرداند (خالی = سالم)."""
        errors: list[str] = []
        if self.mode not in ("paper", "live"):
            errors.append(f"MODE نامعتبر: {self.mode!r} (باید paper یا live باشد)")
        if self.balance <= 0:
            errors.append(f"BALANCE باید مثبت باشد: {self.balance}")
        if not (0 < self.risk_per_trade <= 0.1):
            errors.append(f"RISK_PER_TRADE خارج از بازه امن: {self.risk_per_trade}")
        if not (0 < self.max_position_fraction <= 1.0):
            errors.append(f"MAX_POSITION_FRACTION خارج از بازه: {self.max_position_fraction}")
        if self.max_trades_day < 1:
            errors.append(f"MAX_TRADES_DAY باید >= 1 باشد: {self.max_trades_day}")
        if not (0 < self.daily_loss_limit <= 0.5):
            errors.append(f"DAILY_LOSS_LIMIT خارج از بازه: {self.daily_loss_limit}")
        if not (0 < self.total_loss_limit <= 1.0):
            errors.append(f"TOTAL_LOSS_LIMIT خارج از بازه: {self.total_loss_limit}")
        if self.maker_fee < 0 or self.taker_fee < 0:
            errors.append("کارمزد نمی‌تواند منفی باشد")
        if self.slip_buffer < 0:
            errors.append("slip_buffer نمی‌تواند منفی باشد")
        if self.feed not in ("auto", "live", "bybit", "binance", "okx",
                            "bitget", "mexc", "synthetic"):
            errors.append(f"FEED نامعتبر: {self.feed}")
        if self.broker not in ("auto", "paper", "bybit", "binance"):
            errors.append(f"BROKER نامعتبر: {self.broker}")
        if self.poll <= 0:
            errors.append(f"POLL باید مثبت باشد: {self.poll}")
        if self.verdict_timeout <= 0:
            errors.append(f"VERDICT_TIMEOUT باید مثبت باشد: {self.verdict_timeout}")
        if self.research_candidates < 1:
            errors.append(f"RESEARCH_CANDIDATES باید >= 1 باشد: {self.research_candidates}")
        if not (0 < self.promote_min_profit_factor):
            errors.append(f"PROMOTE_MIN_PROFIT_FACTOR باید مثبت باشد: {self.promote_min_profit_factor}")
        if self.bank_max_active < 1:
            errors.append(f"BANK_MAX_ACTIVE باید >= 1 باشد: {self.bank_max_active}")
        if not (0 < self.plugin_risk_multiplier_min <= 1.0):
            errors.append(f"PLUGIN_RISK_MULTIPLIER_MIN خارج از بازه (۰، ۱]: {self.plugin_risk_multiplier_min}")
        if self.is_live and not (self.api_key and self.api_secret):
            errors.append("در حالت live هر دو BLACKBIRD_API_KEY و BLACKBIRD_API_SECRET الزامی است")
        return errors

    # ---------- مشتقات ----------
    @property
    def is_live(self) -> bool:
        return self.mode == "live"

    def round_trip_cost_for(self, maker_entry: bool = False) -> float:
        """هزینهٔ واقع‌گرایانهٔ رفت‌وبرگشت (کسر قیمت).

        خروج (حد ضرر/هدف/زمان) در عمل همیشه taker است؛ ورود فقط وقتی maker است
        که واقعاً سفارش limit باشد. اسلیپیج هر دو سمت اعمال می‌شود.
        """
        entry = self.maker_fee if maker_entry else self.taker_fee
        return entry + self.taker_fee + 2 * self.slip_buffer

    @property
    def round_trip_cost(self) -> float:
        """هزینهٔ پیش‌فرض RuleBook: ورود market (taker) و خروج taker."""
        return self.round_trip_cost_for(maker_entry=False)

    def ensure_dirs(self) -> None:
        for sub in ("spool", "logs", "journal", "bank"):
            (self.var_dir / sub).mkdir(parents=True, exist_ok=True)

    def redacted(self) -> dict:
        """خروجی امن برای لاگ/داشبورد (بدون راز)."""
        return {
            "mode": self.mode,
            "symbol": self.symbol,
            "balance": self.balance,
            "risk_per_trade": self.risk_per_trade,
            "max_trades_day": self.max_trades_day,
            "daily_loss_limit": self.daily_loss_limit,
            "feed": self.feed,
            "broker": self.broker,
            "interval": self.interval,
            "has_keys": bool(self.api_key and self.api_secret),
            "plugins_enabled": self.plugins_enabled,
        }

    def as_dict(self) -> dict:
        """تمام فیلدها به‌صورت dict (برای ذخیره در config.json)."""
        out: dict = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if isinstance(v, Path):
                v = str(v)
            out[f.name] = v
        out.pop("config_path", None)
        return out

    def save_json(self, path: str | Path | None = None) -> None:
        """تنظیمات فعلی را به config.json می‌نویسد (برای نسخه‌سازی)."""
        target = Path(path) if path is not None else self.config_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            json.dump(self.as_dict(), fh, ensure_ascii=False, indent=2)
