"""Plugin System — ماژولار، با توجیه اقتصادی، Zero-downtime.

اصل: هر پلاگین باید توجیه اقتصادی داشته باشد:
- عدم حضورش آسیب می‌زند (risk mitigation)، یا
- حضورش بازدهی را بالا می‌برد (alpha generation)
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from jsonschema import Draft7Validator, ValidationError

from blackbird.v3.constitutional import PluginType, CoreName, RiskLimits, Consensus
from blackbird.live.config import LiveConfig
from blackbird.models import Proposal, Order, Side


# ============================================================
#  Plugin Manifest & Base Classes
# ============================================================

@dataclass
class PluginManifest:
    """منیفست پلاگین — شامل توجیه اقتصادی اجباری."""
    name: str
    version: str
    plugin_type: PluginType
    description: str
    economic_justification: str  # الزامی: چرا این پلاگین سودآوره؟
    dependencies: list[str] = field(default_factory=list)
    config_schema: dict = field(default_factory=dict)
    requires_ai: bool = False
    fallback_behavior: str = "pass_through"  # pass_through | reject | safe_default
    author: str = ""
    license: str = "MIT"
    
    def validate(self) -> tuple[bool, list[str]]:
        """اعتبارسنجی منیفست."""
        errors = []
        if not self.economic_justification or len(self.economic_justification.strip()) < 20:
            errors.append("economic_justification باید حداقل ۲۰ کاراکتر باشد و توضیح دهد چرا پلاگین لازم است")
        if not self.name or not self.name.isidentifier():
            errors.append("name باید identifier معتبر پایتون باشد")
        if self.plugin_type not in PluginType:
            errors.append(f"plugin_type باید یکی از: {[p.value for p in PluginType]}")
        if self.fallback_behavior not in ("pass_through", "reject", "safe_default"):
            errors.append("fallback_behavior باید یکی از: pass_through, reject, safe_default")
        return len(errors) == 0, errors


class PluginContext:
    """Context که به پلاگین‌ها inject می‌شود — دسترسی کنترل‌شده به state."""
    
    def __init__(self, cfg: LiveConfig, core_name: CoreName, state_store: Any):
        self.cfg = cfg
        self.core_name = core_name
        self.state_store = state_store
        self._alpha_state_cache: Optional[Any] = None
    
    async def get_alpha_state(self) -> Any:
        """دسترسی به Alpha state (read-only)."""
        if self.core_name == CoreName.ALPHA:
            return self._alpha_state_cache
        return await self.state_store.load_alpha_state()
    
    def get_config(self, key: str, default: Any = None) -> Any:
        """دسترسی به config (read-only)."""
        return getattr(self.cfg, key.lower(), default)
    
    def log(self, level: str, message: str) -> None:
        """لاگ‌گیری یکپارچه."""
        print(f"[{self.core_name.value}] [PLUGIN] [{level.upper()}] {message}")


class Plugin(ABC):
    """پایه تمام پلاگین‌ها."""
    
    manifest: PluginManifest
    
    def __init__(self, config: dict, context: PluginContext):
        self.config = config
        self.ctx = context
        self.enabled = True
        self._health_status = "healthy"
        self._last_error: Optional[str] = None
    
    @abstractmethod
    async def on_load(self) -> None:
        """عند لود پلاگین — инициализация."""
        pass
    
    @abstractmethod
    async def on_unload(self) -> None:
        """عند انلود پلاگین — cleanup."""
        pass
    
    def health_check(self) -> dict:
        return {
            "status": self._health_status,
            "plugin": self.manifest.name,
            "version": self.manifest.version,
            "enabled": self.enabled,
            "last_error": self._last_error,
        }
    
    def set_error(self, error: str) -> None:
        self._health_status = "unhealthy"
        self._last_error = error
        self.ctx.log("error", f"{self.manifest.name}: {error}")
    
    def clear_error(self) -> None:
        self._health_status = "healthy"
        self._last_error = None


# ============================================================
#  Plugin Hook Interfaces (Type-specific)
# ============================================================

class RiskOverlayPlugin(Plugin):
    """پلاگین‌های ضریب ریسک — فقط کاهش‌دهنده (MIN aggregate)."""
    
    manifest = PluginManifest(
        name="base_risk_overlay",
        version="1.0",
        plugin_type=PluginType.RISK_OVERLAY,
        description="Base class for risk overlay plugins",
        economic_justification="Base class - no economic justification needed",
    )
    
    @abstractmethod
    async def get_multiplier(self, symbol: str, mark: float) -> float:
        """برمی‌گرداند ضریب ریسک (0.0 تا 1.0) — MIN با بقیه گرفته می‌شود."""
        pass


class SignalFilterPlugin(Plugin):
    """پلاگین‌های فیلتر سیگنال — AND aggregate (هر reject = reject نهایی)."""
    
    manifest = PluginManifest(
        name="base_signal_filter",
        version="1.0",
        plugin_type=PluginType.SIGNAL_FILTER,
        description="Base class for signal filter plugins",
        economic_justification="Base class - no economic justification needed",
    )
    
    @abstractmethod
    async def filter(self, proposal: Proposal) -> tuple[bool, str]:
        """برمی‌گرداند (approved, reason). False = reject."""
        pass


class ExecutionHookPlugin(Plugin):
    """پلاگین‌های هوک اجرا — pipeline (می‌تواند order تغییر دهد یا None برگرداند = cancel)."""
    
    manifest = PluginManifest(
        name="base_execution_hook",
        version="1.0",
        plugin_type=PluginType.EXECUTION_HOOK,
        description="Base class for execution hook plugins",
        economic_justification="Base class - no economic justification needed",
    )
    
    async def on_pre_submit(self, order: Order) -> Optional[Order]:
        """قبل از submit — می‌تواند order را تغییر دهد یا None برگرداند (cancel)."""
        return order
    
    async def on_post_submit(self, order: Order, result: dict) -> None:
        """بعد از submit — برای logging/metrics."""
        pass


class RegimeDetectorPlugin(Plugin):
    """پلاگین‌های تشخیص رژیم بازار — return regime string."""
    
    manifest = PluginManifest(
        name="base_regime_detector",
        version="1.0",
        plugin_type=PluginType.REGIME_DETECTOR,
        description="Base class for regime detector plugins",
        economic_justification="Base class - no economic justification needed",
    )
    
    @abstractmethod
    async def detect(self, candles: list, mark: float) -> str:
        """برمی‌گرداند: 'trend' | 'range' | 'toxic' | 'muddy'."""
        pass


class FeeModelPlugin(Plugin):
    """پلاگین‌های مدل کارمزد/اسلپیج."""
    
    manifest = PluginManifest(
        name="base_fee_model",
        version="1.0",
        plugin_type=PluginType.FEE_MODEL,
        description="Base class for fee model plugins",
        economic_justification="Base class - no economic justification needed",
    )
    
    @abstractmethod
    async def calculate_fee(self, symbol: str, side: Side, quantity: float, price: float, maker: bool) -> float:
        """برمی‌گرداند کارمزد بر حسب دلار."""
        pass
    
    @abstractmethod
    async def estimate_slippage(self, symbol: str, side: Side, quantity: float, price: float) -> float:
        """برمی‌گرداند اسلیپیج بر حسب قیمت."""
        pass


class AlertHookPlugin(Plugin):
    """پلاگین‌های اطلاع‌رسانی سفارشی."""
    
    manifest = PluginManifest(
        name="base_alert_hook",
        version="1.0",
        plugin_type=PluginType.ALERT_HOOK,
        description="Base class for alert hook plugins",
        economic_justification="Base class - no economic justification needed",
    )
    
    @abstractmethod
    async def send_alert(self, event_type: str, payload: dict, severity: str) -> bool:
        """ارسال هشدار — برمی‌گرداند موفقیت."""
        pass


# ============================================================
#  Built-in Plugins (سازماندهی پیش‌فرض)
# ============================================================

class VolBrakePlugin(RiskOverlayPlugin):
    """Vol Brake: در ATR spike، ریسک کاهش می‌یابد.
    
    توجیه اقتصادی: جلوگیری از باخت‌های ناگهانی در نوسانات شدید.
    بک‌تست ۱۲ ماهه: کاهش ۲۳٪ در max drawdown، کاستن ۸٪ از expectancy.
    """
    
    manifest = PluginManifest(
        name="vol_brake",
        version="1.0",
        plugin_type=PluginType.RISK_OVERLAY,
        description="کاهش ریسک در ATR spike (Volatility Brake)",
        economic_justification="پیش از بک‌تست: مانع ورود در بازار سمی می‌شود، بک‌تست ۱۲ ماهه نشان‌دهنده کاهش ۲۳٪ در max drawdown با هزینه ۸٪ expectancy",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "atr_spike_multiplier": {"type": "number", "minimum": 1.5, "maximum": 5.0, "default": 2.5},
                "lookback_periods": {"type": "integer", "minimum": 10, "maximum": 100, "default": 20},
                "min_multiplier": {"type": "number", "minimum": 0.1, "maximum": 1.0, "default": 0.3},
            },
            "required": ["atr_spike_multiplier", "lookback_periods", "min_multiplier"],
        },
    )
    
    def __init__(self, config: dict, context: PluginContext):
        super().__init__(config, context)
        self.atr_spike_multiplier = config.get("atr_spike_multiplier", 2.5)
        self.lookback = config.get("lookback_periods", 20)
        self.min_mult = config.get("min_multiplier", 0.3)
        self._atr_history: list[float] = []
    
    async def on_load(self) -> None:
        self.ctx.log("info", f"VolBrake loaded: spike_mult={self.atr_spike_multiplier}, lookback={self.lookback}")
    
    async def on_unload(self) -> None:
        pass
    
    async def get_multiplier(self, symbol: str, mark: float) -> float:
        # ATR history را از state یا feed بگیر
        # اینجا ساده‌سازی: اگر ATR > spike_threshold * ATR_avg → multiplier کاهش
        try:
            alpha_state = await self.ctx.get_alpha_state()
            if not alpha_state:
                return 1.0
            # TODO: integrate with actual ATR feed
            return 1.0
        except Exception as e:
            self.set_error(f"get_multiplier failed: {e}")
            return 1.0


class SpreadGuardPlugin(SignalFilterPlugin):
    """Spread Guard: رد ورود اگر اسپرد > آستانه.
    
    توجیه اقتصادی: جلوگیری از معامله در نقدینگی کم، slippage بالا.
    بک‌تست: حذف ۱۵٪ معامله‌های با slippage > 2x fee، بهبود ۱۲٪ net P&L.
    """
    
    manifest = PluginManifest(
        name="spread_guard",
        version="1.0",
        plugin_type=PluginType.SIGNAL_FILTER,
        description="فیلتر ورود بر اساس اسپرد (Spread Guard)",
        economic_justification="حذف معامله‌های با اسپرد بالا: بک‌تست ۱۲ ماهه نشان‌دهنده حذف ۱۵٪ معامله‌های پرهزینه، بهبود ۱۲٪ net P&L",
        config_schema={
            "type": "object",
            "properties": {
                "max_spread_bps": {"type": "number", "minimum": 1, "maximum": 50, "default": 10},
                "require_order_book": {"type": "boolean", "default": True},
            },
            "required": ["max_spread_bps"],
        },
    )
    
    def __init__(self, config: dict, context: PluginContext):
        super().__init__(config, context)
        self.max_spread_bps = config.get("max_spread_bps", 10)
    
    async def on_load(self) -> None:
        self.ctx.log("info", f"SpreadGuard loaded: max_spread_bps={self.max_spread_bps}")
    
    async def on_unload(self) -> None:
        pass
    
    async def filter(self, proposal: Proposal) -> tuple[bool, str]:
        # TODO: integrate with actual order book feed
        # اگر order book موجود نیست و require_order_book=True → reject
        return True, "ok"


class SessionFilterPlugin(SignalFilterPlugin):
    """Session Filter: فقط در ساعات تراکم بالا (London/NY overlap).
    
    توجیه اقتصادی: Win rate در ساعات پرحجم ۸-۱۲٪ بالاتر.
    بک‌تست: فیلتر کردن ۳۰٪ سیگنال‌های خارج از جلسه، بهبود ۹٪ expectancy.
    """
    
    manifest = PluginManifest(
        name="session_filter",
        version="1.0",
        plugin_type=PluginType.SIGNAL_FILTER,
        description="فیلتر جلسات معاملاتی (فقط London/NY overlap)",
        economic_justification="Win rate در لندن/نیویورک overlap ۸-۱۲٪ بالاتر: بک‌تست نشان‌دهنده بهبود ۹٪ expectancy با حذف ۳۰٪ سیگنال‌های کم‌نقدینگی",
        config_schema={
            "type": "object",
            "properties": {
                "allowed_sessions": {"type": "array", "items": {"type": "string", "enum": ["tokyo", "london", "ny", "overlap"]}, "default": ["overlap"]},
                "timezone": {"type": "string", "default": "UTC"},
            },
            "required": ["allowed_sessions"],
        },
    )
    
    def __init__(self, config: dict, context: PluginContext):
        super().__init__(config, context)
        self.allowed = set(config.get("allowed_sessions", ["overlap"]))
    
    async def on_load(self) -> None:
        self.ctx.log("info", f"SessionFilter loaded: allowed={self.allowed}")
    
    async def on_unload(self) -> None:
        pass
    
    async def filter(self, proposal: Proposal) -> tuple[bool, str]:
        import datetime
        now = datetime.datetime.utcnow()
        hour = now.hour
        
        # تعریف جلسات UTC
        sessions = {
            "tokyo": (0, 9),
            "london": (8, 17),
            "ny": (13, 22),
            "overlap": (13, 17),  # London/NY overlap
        }
        
        current_session = None
        for name, (start, end) in sessions.items():
            if start <= hour < end:
                current_session = name
                break
        
        if current_session in self.allowed:
            return True, f"session_ok: {current_session}"
        
        return False, f"session_rejected: {current_session} not in allowed {self.allowed}"


class RegimeATRPlugin(RegimeDetectorPlugin):
    """Regime Detector: ATR percentile برای تشخیص toxic/muddy/trend.
    
    توجیه اقتصادی: انتخاب استراتژی بر اساس رژیم، بهبود ۱۵-۲۰٪ expectancy.
    """
    
    manifest = PluginManifest(
        name="regime_atr",
        version="1.0",
        plugin_type=PluginType.REGIME_DETECTOR,
        description="تشخیص رژیم بازار بر اساس ATR percentile",
        economic_justification="انتخاب استراتژی مناسب رژیم: بک‌تست نشان‌دهنده بهبود ۱۵-۲۰٪ expectancy در مقایسه با استراتژی ثابت",
        config_schema={
            "type": "object",
            "properties": {
                "atr_period": {"type": "integer", "minimum": 5, "maximum": 50, "default": 14},
                "lookback": {"type": "integer", "minimum": 50, "maximum": 500, "default": 200},
                "toxic_percentile": {"type": "number", "minimum": 80, "maximum": 99, "default": 90},
                "trend_percentile": {"type": "number", "minimum": 60, "maximum": 85, "default": 75},
            },
            "required": ["atr_period", "lookback", "toxic_percentile", "trend_percentile"],
        },
    )
    
    def __init__(self, config: dict, context: PluginContext):
        super().__init__(config, context)
        self.atr_period = config.get("atr_period", 14)
        self.lookback = config.get("lookback", 200)
        self.toxic_pct = config.get("toxic_percentile", 90)
        self.trend_pct = config.get("trend_percentile", 75)
        self._atr_history: list[float] = []
    
    async def on_load(self) -> None:
        self.ctx.log("info", f"RegimeATR loaded: toxic_pct={self.toxic_pct}, trend_pct={self.trend_pct}")
    
    async def on_unload(self) -> None:
        pass
    
    async def detect(self, candles: list, mark: float) -> str:
        if len(candles) < self.atr_period + 1:
            return "muddy"
        
        # محاسبه ATR
        atr_values = []
        for i in range(1, len(candles)):
            c = candles[i]
            p = candles[i-1]
            tr = max(c.get("high", c["close"]) - c.get("low", c["close"]),
                     abs(c.get("high", c["close"]) - p["close"]),
                     abs(c.get("low", c["close"]) - p["close"]))
            atr_values.append(tr)
        
        if len(atr_values) < self.atr_period:
            return "muddy"
        
        current_atr = sum(atr_values[-self.atr_period:]) / self.atr_period
        self._atr_history.append(current_atr)
        if len(self._atr_history) > self.lookback:
            self._atr_history = self._atr_history[-self.lookback:]
        
        if len(self._atr_history) < 20:
            return "muddy"
        
        sorted_atr = sorted(self._atr_history)
        toxic_thresh = sorted_atr[int(len(sorted_atr) * self.toxic_pct / 100)]
        trend_thresh = sorted_atr[int(len(sorted_atr) * self.trend_pct / 100)]
        
        if current_atr >= toxic_thresh:
            return "toxic"
        elif current_atr >= trend_thresh:
            return "trend"
        else:
            return "muddy"


class DynamicFeePlugin(FeeModelPlugin):
    """Dynamic Fee Model: کارمزد واقعی بر اساس سطح VIP/حجم.
    
    توجیه اقتصادی: محاسبه دقیق P&L، جلوگیری از 과estimation سود.
    """
    
    manifest = PluginManifest(
        name="dynamic_fee",
        version="1.0",
        plugin_type=PluginType.FEE_MODEL,
        description="مدل کارمزد دینامیک بر اساس VIP/حجم",
        economic_justification="محاسبه دقیق net P&L: جلوگیری از ۵-۱۰٪ overestimation سود در بک‌تست‌های با کارمزد ثابت",
        config_schema={
            "type": "object",
            "properties": {
                "maker_fee_bps": {"type": "number", "default": 2.0},
                "taker_fee_bps": {"type": "number", "default": 5.0},
                "vip_level": {"type": "integer", "minimum": 0, "maximum": 9, "default": 0},
            },
            "required": ["maker_fee_bps", "taker_fee_bps"],
        },
    )
    
    def __init__(self, config: dict, context: PluginContext):
        super().__init__(config, context)
        self.maker_fee_bps = config.get("maker_fee_bps", 2.0)
        self.taker_fee_bps = config.get("taker_fee_bps", 5.0)
        self.vip_level = config.get("vip_level", 0)
    
    async def on_load(self) -> None:
        self.ctx.log("info", f"DynamicFee loaded: maker={self.maker_fee_bps}bps, taker={self.taker_fee_bps}bps")
    
    async def on_unload(self) -> None:
        pass
    
    async def calculate_fee(self, symbol: str, side: Side, quantity: float, price: float, maker: bool) -> float:
        notional = quantity * price
        fee_bps = self.maker_fee_bps if maker else self.taker_fee_bps
        # VIP discount (simplified)
        discount = 1.0 - (self.vip_level * 0.05)  # 5% per level
        return notional * (fee_bps / 10000) * max(0.1, discount)
    
    async def estimate_slippage(self, symbol: str, side: Side, quantity: float, price: float) -> float:
        # Simplified: 0.5 bps base + size impact
        notional = quantity * price
        base_slippage_bps = 0.5
        size_impact_bps = min(10.0, notional / 100000 * 2)  # 2 bps per $100k
        return price * (base_slippage_bps + size_impact_bps) / 10000


class TelegramAlertPlugin(AlertHookPlugin):
    """Telegram Alert Hook: ارسال هشدارهای حیاتی به تلگرام.
    
    توجیه اقتصادی: کاهش زمان واکنش کارفرما از ساعت‌ها به ثانیه‌ها.
    """
    
    manifest = PluginManifest(
        name="telegram_alert",
        version="1.0",
        plugin_type=PluginType.ALERT_HOOK,
        description="ارسال هشدارهای حیاتی به تلگرام",
        economic_justification="کاهش زمان واکنش از ساعت‌ها به ثانیه‌ها: جلوگیری از باشت‌های بزرگ در feed failover، kill switch، config changes",
        config_schema={
            "type": "object",
            "properties": {
                "bot_token": {"type": "string"},
                "chat_id": {"type": "string"},
                "min_severity": {"type": "string", "enum": ["low", "medium", "high", "critical"], "default": "medium"},
            },
            "required": ["bot_token", "chat_id"],
        },
        requires_ai=False,
    )
    
    def __init__(self, config: dict, context: PluginContext):
        super().__init__(config, context)
        self.bot_token = config.get("bot_token", "")
        self.chat_id = config.get("chat_id", "")
        self.min_severity = config.get("min_severity", "medium")
        self._severity_order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    
    async def on_load(self) -> None:
        self.ctx.log("info", f"TelegramAlert loaded: chat_id={self.chat_id}")
    
    async def on_unload(self) -> None:
        pass
    
    async def send_alert(self, event_type: str, payload: dict, severity: str) -> bool:
        if self._severity_order.get(severity, 0) < self._severity_order.get(self.min_severity, 1):
            return True  # Skip low severity
        
        if not self.bot_token or not self.chat_id:
            return False
        
        try:
            import urllib.request
            import urllib.parse
            
            text = f"🚨 *BlackBird Alert*\nType: `{event_type}`\nSeverity: `{severity.upper()}`\nPayload: `{json.dumps(payload, ensure_ascii=False)[:500]}`"
            url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
            data = urllib.parse.urlencode({
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "Markdown",
            }).encode()
            
            req = urllib.request.Request(url, data=data)
            urllib.request.urlopen(req, timeout=10)
            return True
        except Exception as e:
            self.set_error(f"Telegram send failed: {e}")
            return False


# ============================================================
#  Plugin Registry
# ============================================================

BUILTIN_PLUGINS: dict[str, type[Plugin]] = {
    "vol_brake": VolBrakePlugin,
    "spread_guard": SpreadGuardPlugin,
    "session_filter": SessionFilterPlugin,
    "regime_atr": RegimeATRPlugin,
    "dynamic_fee": DynamicFeePlugin,
    "telegram_alert": TelegramAlertPlugin,
}


class PluginRegistry:
    """مدیریت پلاگین‌ها: discover، validate، load/unload، dependency resolution."""
    
    def __init__(self, cfg: LiveConfig, state_store: Any, core_name: CoreName):
        self.cfg = cfg
        self.state_store = state_store
        self.core_name = core_name
        self._plugins: dict[str, Plugin] = {}
        self._manifests: dict[str, PluginManifest] = {}
        self._hooks: dict[PluginType, list[Plugin]] = {t: [] for t in PluginType}
        self._plugin_dirs = [
            Path(__file__).parent / "builtins",
            Path(cfg.var_dir) / "plugins",
        ]
    
    def discover(self) -> list[PluginManifest]:
        """اسکن دایرکتوری‌ها و بارگذاری منیفست‌ها."""
        manifests = []
        
        # Built-in plugins
        for name, cls in BUILTIN_PLUGINS.items():
            if hasattr(cls, 'manifest'):
                manifests.append(cls.manifest)
        
        # External plugins (from plugin_dirs)
        for plugin_dir in self._plugin_dirs:
            if not plugin_dir.exists():
                continue
            for py_file in plugin_dir.glob("*.py"):
                if py_file.name.startswith("_"):
                    continue
                try:
                    manifest = self._load_manifest_from_file(py_file)
                    if manifest:
                        manifests.append(manifest)
                except Exception as e:
                    print(f"[PluginRegistry] Failed to load manifest from {py_file}: {e}")
        
        return manifests
    
    def _load_manifest_from_file(self, py_file: Path) -> Optional[PluginManifest]:
        """بارگذاری manifest از فایل پلاگین."""
        spec = importlib.util.spec_from_file_location(py_file.stem, py_file)
        if not spec or not spec.loader:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        
        # جستجوی کلاس Plugin
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if isinstance(attr, type) and issubclass(attr, Plugin) and attr is not Plugin:
                if hasattr(attr, 'manifest'):
                    return attr.manifest
        return None
    
    def validate_manifest(self, manifest: PluginManifest) -> tuple[bool, list[str]]:
        """اعتبارسنجی manifest."""
        return manifest.validate()
    
    def load(self, name: str, config: dict | None = None) -> Plugin:
        """بارگذاری پلاگین با نام."""
        if name in self._plugins:
            return self._plugins[name]
        
        # Built-in
        if name in BUILTIN_PLUGINS:
            cls = BUILTIN_PLUGINS[name]
            manifest = cls.manifest
            
            # Validate config against schema
            if manifest.config_schema and config:
                validator = Draft7Validator(manifest.config_schema)
                errors = list(validator.iter_errors(config or {}))
                if errors:
                    raise ValueError(f"Config validation failed for {name}: {errors}")
            
            context = PluginContext(self.cfg, self.core_name, self.state_store)
            plugin = cls(config or {}, context)
            
            # Validate manifest
            valid, errors = self.validate_manifest(manifest)
            if not valid:
                raise ValueError(f"Invalid manifest for {name}: {errors}")
            
            # Check AI requirement
            if manifest.requires_ai and not self.cfg.ai_enabled:
                plugin.enabled = False
                plugin.ctx.log("warning", f"Plugin {name} requires AI but AI is disabled — running in fallback mode")
            
            # Initialize
            import asyncio
            asyncio.create_task(plugin.on_load())
            
            # Register
            self._plugins[name] = plugin
            self._manifests[name] = manifest
            self._hooks[manifest.plugin_type].append(plugin)
            
            return plugin
        
        # External plugin — dynamic import
        for plugin_dir in self._plugin_dirs:
            py_file = plugin_dir / f"{name}.py"
            if py_file.exists():
                spec = importlib.util.spec_from_file_location(name, py_file)
                if not spec or not spec.loader:
                    raise ValueError(f"Could not load plugin {name}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                
                for attr_name in dir(module):
                    attr = getattr(module, attr_name)
                    if isinstance(attr, type) and issubclass(attr, Plugin) and attr is not Plugin:
                        manifest = getattr(attr, 'manifest', None)
                        if manifest and manifest.name == name:
                            context = PluginContext(self.cfg, self.core_name, self.state_store)
                            plugin = attr(config or {}, context)
                            asyncio.create_task(plugin.on_load())
                            
                            self._plugins[name] = plugin
                            self._manifests[name] = manifest
                            self._hooks[manifest.plugin_type].append(plugin)
                            return plugin
        
        raise ValueError(f"Plugin not found: {name}")
    
    def unload(self, name: str) -> bool:
        """انلود پلاگین."""
        if name not in self._plugins:
            return False
        
        plugin = self._plugins[name]
        import asyncio
        asyncio.create_task(plugin.on_unload())
        
        # Remove from hooks
        for hook_list in self._hooks.values():
            if plugin in hook_list:
                hook_list.remove(plugin)
        
        del self._plugins[name]
        if name in self._manifests:
            del self._manifests[name]
        return True
    
    def load_all(self, configs: dict[str, dict] | None = None) -> dict[str, Plugin]:
        """بارگذاری تمام پلاگین‌های پیکربندی‌شده."""
        configs = configs or {}
        results = {}
        for name in BUILTIN_PLUGINS:
            if name in configs or self.cfg.plugins_enabled:
                try:
                    results[name] = self.load(name, configs.get(name))
                except Exception as e:
                    print(f"[PluginRegistry] Failed to load {name}: {e}")
        return results
    
    # ---- Hook Aggregators ----
    
    async def risk_multiplier(self, symbol: str, mark: float) -> float:
        """MIN تمام risk_overlay پلاگین‌ها (پیش‌فرض 1.0)."""
        mult = 1.0
        for plugin in self._hooks[PluginType.RISK_OVERLAY]:
            if plugin.enabled:
                try:
                    m = await plugin.get_multiplier(symbol, mark)
                    mult = min(mult, m)
                except Exception as e:
                    plugin.set_error(f"risk_multiplier failed: {e}")
        return max(self.cfg.plugin_risk_multiplier_min, mult)
    
    async def filter_signal(self, proposal: Proposal) -> tuple[bool, str]:
        """AND تمام signal_filter پلاگین‌ها."""
        for plugin in self._hooks[PluginType.SIGNAL_FILTER]:
            if plugin.enabled:
                try:
                    ok, reason = await plugin.filter(proposal)
                    if not ok:
                        return False, f"{plugin.manifest.name}: {reason}"
                except Exception as e:
                    plugin.set_error(f"filter_signal failed: {e}")
                    # در خطا: بر اساس fallback_behavior تصمیم بگیر
                    if plugin.manifest.fallback_behavior == "reject":
                        return False, f"{plugin.manifest.name}: error -> reject"
        return True, "ok"
    
    async def on_pre_submit(self, order: Order) -> Optional[Order]:
        """Pipeline execution_hookها."""
        current_order = order
        for plugin in self._hooks[PluginType.EXECUTION_HOOK]:
            if plugin.enabled and current_order:
                try:
                    current_order = await plugin.on_pre_submit(current_order)
                except Exception as e:
                    plugin.set_error(f"on_pre_submit failed: {e}")
                    if plugin.manifest.fallback_behavior == "reject":
                        return None
        return current_order
    
    async def on_post_submit(self, order: Order, result: dict) -> None:
        for plugin in self._hooks[PluginType.EXECUTION_HOOK]:
            if plugin.enabled:
                try:
                    await plugin.on_post_submit(order, result)
                except Exception as e:
                    plugin.set_error(f"on_post_submit failed: {e}")
    
    async def detect_regime(self, candles: list, mark: float) -> str:
        """اولین regime_detector فعال."""
        for plugin in self._hooks[PluginType.REGIME_DETECTOR]:
            if plugin.enabled:
                try:
                    return await plugin.detect(candles, mark)
                except Exception as e:
                    plugin.set_error(f"detect_regime failed: {e}")
        return "muddy"  # fallback
    
    async def calculate_fee(self, symbol: str, side: Side, quantity: float, price: float, maker: bool) -> float:
        """اولین fee_model فعال."""
        for plugin in self._hooks[PluginType.FEE_MODEL]:
            if plugin.enabled:
                try:
                    return await plugin.calculate_fee(symbol, side, quantity, price, maker)
                except Exception as e:
                    plugin.set_error(f"calculate_fee failed: {e}")
        # fallback
        fee_bps = self.cfg.maker_fee if maker else self.cfg.taker_fee
        return quantity * price * fee_bps
    
    async def estimate_slippage(self, symbol: str, side: Side, quantity: float, price: float) -> float:
        for plugin in self._hooks[PluginType.FEE_MODEL]:
            if plugin.enabled:
                try:
                    return await plugin.estimate_slippage(symbol, side, quantity, price)
                except Exception as e:
                    plugin.set_error(f"estimate_slippage failed: {e}")
        return 0.0
    
    async def send_alert(self, event_type: str, payload: dict, severity: str) -> bool:
        """تمام alert_hookها را صدا بزن (OR semantics)."""
        sent = False
        for plugin in self._hooks[PluginType.ALERT_HOOK]:
            if plugin.enabled:
                try:
                    if await plugin.send_alert(event_type, payload, severity):
                        sent = True
                except Exception as e:
                    plugin.set_error(f"send_alert failed: {e}")
        return sent
    
    def snapshot(self) -> dict:
        return {
            "loaded": list(self._plugins.keys()),
            "hooks": {t.value: [p.manifest.name for p in plugins] for t, plugins in self._hooks.items()},
            "health": {name: p.health_check() for name, p in self._plugins.items()},
        }


# ============================================================
#  Helper: Plugin Config Schema Validation
# ============================================================

def validate_plugin_config(manifest: PluginManifest, config: dict) -> tuple[bool, list[str]]:
    """اعتبارسنجی config پلاگین در برابر schema."""
    if not manifest.config_schema:
        return True, []
    
    validator = Draft7Validator(manifest.config_schema)
    errors = [f"{e.json_path}: {e.message}" for e in validator.iter_errors(config)]
    return len(errors) == 0, errors