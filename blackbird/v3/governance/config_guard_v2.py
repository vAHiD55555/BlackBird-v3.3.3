"""ConfigGuard v2 — لایه محافظت از تنظیمات با pending queue و day-rollover apply.

اصل: هیچ تغییر تنظیماتی بلافاصله اعمال نمی‌شود.
تغییرات → pending queue → validation در برابر open position → day_rollover apply.
اگر critical + irreversible → REJECT بلافاصله (قانون اساسی).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional

from blackbird.v3.constitutional import (
    RiskLimits, ConfigChangeStatus, Severity, is_critical_config_key, requires_restart, validate_risk_limits
)
from blackbird.live.config import LiveConfig
from blackbird.v3.live.message_bus import ConfigGuardProducer
from blackbird.v3.live.state_store import StateStore


# ============================================================
#  Data Classes
# ============================================================

@dataclass
class ChangeImpact:
    """تاثیر احتمالی یک تغییر متغیر."""
    key: str
    old_value: str
    new_value: str
    risk_level: str  # "low", "medium", "high", "critical"
    description: str
    affected_layers: list[str] = field(default_factory=list)
    reversible: bool = True
    requires_restart: bool = False
    projected_risk_pct: float = 0.0  # ریسک پیش‌بینی‌شده بر پوزیشن باز
    
    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChangeRequest:
    """درخواست تغییر متغیر."""
    change_id: str
    key: str
    old_value: str
    new_value: str
    requested_by: str
    reason: str
    timestamp: float = field(default_factory=time.time)
    status: ConfigChangeStatus = ConfigChangeStatus.PENDING
    impact: Optional[ChangeImpact] = None
    validation_errors: list[str] = field(default_factory=list)
    approved_by: str = ""
    approved_at: float = 0.0
    applied_at: float = 0.0
    ignore_reason: str = ""
    
    def to_dict(self) -> dict:
        d = asdict(self)
        if self.impact:
            d["impact"] = self.impact.to_dict()
        return d


# ============================================================
#  ConfigGuard V2
# ============================================================

class ConfigGuardV2:
    """ConfigGuard نسخه ۲ — با pending queue، validation پیشرفته، day-rollover apply."""
    
    # کلیدهای بحرانی که تغییر آن‌ها تاثیرات عمیق دارد
    CRITICAL_KEYS = {
        "ADMIN_TOKEN": "دسترسی مدیریت",
        "BLACKBIRD_API_KEY": "کلید API بروکر",
        "BLACKBIRD_API_SECRET": "رمز API بروکر",
        "BLACKBIRD_MODE": "حالت سیستم (paper/live)",
        "BLACKBIRD_RISK_PER_TRADE": "ریسک هر معامله",
        "BLACKBIRD_DAILY_LOSS_LIMIT": "حد ضرر روزانه",
        "BLACKBIRD_TOTAL_LOSS_LIMIT": "حد ضرر کل (Kill Switch)",
        "BLACKBIRD_SYMBOL": "نماد معاملاتی",
        "BLACKBIRD_PORT": "پورت سرور",
        "BLACKBIRD_HOST": "هاست سرور",
        "BLACKBIRD_MAX_POSITION_FRACTION": "سقف پوزیشن",
        "BLACKBIRD_MAX_TRADES_DAY": "سقف معاملات روزانه",
    }
    
    # آستانه‌های خطرناک برای مقادیر عددی
    NUMERIC_LIMITS = {
        "BLACKBIRD_RISK_PER_TRADE": (0.0, 0.05),           # ۰ تا ۵٪
        "BLACKBIRD_DAILY_LOSS_LIMIT": (0.0, 0.20),         # ۰ تا ۲۰٪
        "BLACKBIRD_TOTAL_LOSS_LIMIT": (0.0, 0.50),         # ۰ تا ۵۰٪
        "BLACKBIRD_MAX_POSITION_FRACTION": (0.0, 1.0),     # ۰ تا ۱۰۰٪
        "BLACKBIRD_MAX_TRADES_DAY": (1, 1000),
        "BLACKBIRD_PORT": (1024, 65535),
        "BLACKBIRD_COOLDOWN_SEC": (0, 86400),
    }
    
    # متغیرهایی که تغییر آن‌ها نیاز به ری‌استارت دارد
    RESTART_REQUIRED_KEYS = {
        "BLACKBIRD_PORT", "BLACKBIRD_HOST", "BLACKBIRD_MODE",
        "BLACKBIRD_SYMBOL", "BLACKBIRD_FEED", "BLACKBIRD_BROKER",
    }
    
    def __init__(self, cfg: LiveConfig, state_store: StateStore, message_bus_producer: ConfigGuardProducer):
        self.cfg = cfg
        self.state_store = state_store
        self.producer = message_bus_producer
        self._pending: dict[str, ChangeRequest] = {}  # key -> ChangeRequest
        self._history: list[ChangeRequest] = []
        self._lock = asyncio.Lock()
    
    # ============================================================
    #  Public API
    # ============================================================
    
    async def propose_change(
        self,
        key: str,
        new_value: str,
        requested_by: str = "operator",
        reason: str = "",
    ) -> ChangeRequest:
        """پیشنهاد تغییر متغیر — اعتبارسنجی کامل، ثبت در pending queue."""
        async with self._lock:
            # نرمال‌سازی کلید
            key = key.upper()
            
            # مقدار فعلی
            old_value = str(getattr(self.cfg, key.lower(), ""))
            
            # اگر مقدار تغییری نکرده
            if old_value == new_value:
                return ChangeRequest(
                    change_id=f"chg-{int(time.time()*1000)}-{uuid.uuid4().hex[:6]}",
                    key=key, old_value=old_value, new_value=new_value,
                    requested_by=requested_by, reason=reason,
                    status=ConfigChangeStatus.IGNORED,
                    ignore_reason="مقدار تغییری نکرده است",
                )
            
            # محاسبه تاثیر
            impact = self._compute_impact(key, old_value, new_value)
            
            # اعتبارسنجی مقادیر عددی
            validation_errors = validate_risk_limits({key.lower(): new_value})
            if key in self.NUMERIC_LIMITS:
                try:
                    val = float(new_value)
                    lo, hi = self.NUMERIC_LIMITS[key]
                    if val < lo or val > hi:
                        validation_errors.append(f"مقدار {new_value} خارج از محدوده مجاز [{lo}, {hi}]")
                except ValueError:
                    validation_errors.append(f"مقدار {new_value} عدد معتبر نیست")
            
            # بررسی تاثیر بر پوزیشن باز
            projected_risk = await self._project_risk_impact(key, new_value)
            impact.projected_risk_pct = projected_risk
            
            # اگر critical + irreversible → REJECT بلافاصله (قانون اساسی ماده ۳)
            if impact.risk_level == "critical" and not impact.reversible:
                req = ChangeRequest(
                    change_id=f"chg-{int(time.time()*1000)}-{uuid.uuid4().hex[:6]}",
                    key=key, old_value=old_value, new_value=new_value,
                    requested_by=requested_by, reason=reason,
                    status=ConfigChangeStatus.REJECTED,
                    impact=impact,
                    validation_errors=validation_errors,
                    ignore_reason=(
                        "درخواست به حق حیات اکوسیستم آسیب جدی و غیرقابل بازگشت وارد می‌کند. "
                        "سیستم حق نادیده گرفتن فرمان را دارد. اینجا همه در برابر قانون یکسان هستند."
                    ),
                )
                self._history.append(req)
                await self._emit_change_event(req)
                return req
            
            # ساخت درخواست
            req = ChangeRequest(
                change_id=f"chg-{int(time.time()*1000)}-{uuid.uuid4().hex[:6]}",
                key=key, old_value=old_value, new_value=new_value,
                requested_by=requested_by, reason=reason,
                impact=impact,
                validation_errors=validation_errors,
            )
            
            # تعیین وضعیت اولیه
            if validation_errors:
                req.status = ConfigChangeStatus.REJECTED
            elif impact.risk_level in ("high", "critical"):
                req.status = ConfigChangeStatus.PENDING  # نیاز به تایید ادمین
            else:
                req.status = ConfigChangeStatus.PENDING  # auto-approve در day_rollover
            
            # ثبت در pending queue
            self._pending[key] = req
            self._history.append(req)
            
            # ارسال رویداد به Message Bus
            await self._emit_change_event(req)
            
            return req
    
    async def approve(self, key: str, approved_by: str = "admin") -> tuple[bool, str]:
        """تایید تغییر در انتظار."""
        async with self._lock:
            key = key.upper()
            req = self._pending.get(key)
            if not req:
                return False, "درخواست یافت نشد"
            
            if req.status not in (ConfigChangeStatus.PENDING, ConfigChangeStatus.REJECTED):
                return False, f"وضعیت نامعتبر برای تایید: {req.status.value}"
            
            if req.impact and req.impact.risk_level in ("high", "critical") and req.status == ConfigChangeStatus.REJECTED:
                return False, "تغییر رد شده و نیاز به بررسی مجدد دارد"
            
            req.status = ConfigChangeStatus.APPROVED
            req.approved_by = approved_by
            req.approved_at = time.time()
            
            await self._emit_change_event(req)
            return True, f"تغییر {key} تایید شد — در day_rollover اعمال خواهد شد"
    
    async def reject(self, key: str, reason: str = "", rejected_by: str = "admin") -> tuple[bool, str]:
        """رد تغییر."""
        async with self._lock:
            key = key.upper()
            req = self._pending.get(key)
            if not req:
                return False, "درخواست یافت نشد"
            
            req.status = ConfigChangeStatus.REJECTED
            req.reason = reason or req.reason
            req.approved_by = rejected_by
            
            await self._emit_change_event(req)
            return True, f"تغییر {key} رد شد"
    
    async def ignore(self, key: str, ignore_reason: str) -> tuple[bool, str]:
        """نادیده گرفتن تغییر (برای critical irreversible)."""
        async with self._lock:
            key = key.upper()
            req = self._pending.get(key)
            if not req:
                return False, "درخواست یافت نشد"
            
            req.status = ConfigChangeStatus.IGNORED
            req.ignore_reason = ignore_reason
            
            await self._emit_change_event(req)
            return True, f"تغییر {key} نادیده گرفته شد"
    
    async def apply_pending_at_rollover(self) -> list[dict]:
        """اعمال تمام تغییرات تاییدشده در day_rollover.
        
        این متد توسط Supervisor در ۰۰:۰۰ UTC فراخوانی می‌شود.
        """
        async with self._lock:
            results = []
            
            # فیلتر تغییرات تاییدشده و pending
            to_apply = [
                req for req in self._pending.values()
                if req.status == ConfigChangeStatus.APPROVED
            ]
            
            for req in to_apply:
                success, message = await self._apply_single(req)
                results.append({
                    "change_id": req.change_id,
                    "key": req.key,
                    "success": success,
                    "message": message,
                })
                
                if success:
                    req.status = ConfigChangeStatus.APPLIED
                    req.applied_at = time.time()
                    # حذف از pending
                    if req.key in self._pending:
                        del self._pending[req.key]
                    await self._emit_change_event(req)
                else:
                    req.status = ConfigChangeStatus.FAILED
                    await self._emit_change_event(req)
            
            return results
    
    async def force_apply(self, key: str) -> tuple[bool, str]:
        """اعمال اجباری (فقط برای admin در موارد اضطراری)."""
        async with self._lock:
            key = key.upper()
            req = self._pending.get(key)
            if not req:
                return False, "درخواست یافت نشد"
            
            # Validation مجدد
            if req.validation_errors:
                return False, f"Validation errors: {req.validation_errors}"
            
            success, message = await self._apply_single(req)
            if success:
                req.status = ConfigChangeStatus.APPLIED
                req.applied_at = time.time()
                if req.key in self._pending:
                    del self._pending[req.key]
                await self._emit_change_event(req)
            return success, message
    
    # ============================================================
    #  Internal Methods
    # ============================================================
    
    def _compute_impact(self, key: str, old_value: str, new_value: str) -> ChangeImpact:
        """محاسبه تاثیر تغییر."""
        affected = ["config"]
        risk = "low"
        desc = "تغییر معمولی تنظیمات."
        reversible = True
        restart = False
        
        if key in self.CRITICAL_KEYS:
            affected.extend(["security", "governance"])
            risk = "high"
            desc = f"تغییر {self.CRITICAL_KEYS[key]} — تاثیر بر لایه امنیت و حاکمیت."
        
        if key == "BLACKBIRD_MODE":
            affected.extend(["cores", "broker", "feeds"])
            risk = "critical"
            desc = "تغییر حالت سیستم (paper/live) — تاثیر بر همه هسته‌ها و بروکر."
            reversible = False  # تغییر live→paper در وسط معامله خطرناک
            restart = True
        
        if key in ("BLACKBIRD_API_KEY", "BLACKBIRD_API_SECRET"):
            risk = "critical"
            desc = "تغییر کلید API — تاثیر بر اتصال به بروکر و معاملات."
            reversible = True
            restart = False
        
        if key == "BLACKBIRD_RISK_PER_TRADE":
            affected.extend(["risk", "execution", "alpha"])
            risk = "high"
            desc = "تغییر ریسک هر معامله — تاثیر بر حجم معامله و سلامت سرمایه."
        
        if key == "BLACKBIRD_DAILY_LOSS_LIMIT":
            affected.extend(["risk", "immune", "gamma"])
            risk = "high"
            desc = "تغییر حد ضرر روزانه — تاثیر بر سیستم ایمنی و توقف خودکار."
        
        if key == "BLACKBIRD_TOTAL_LOSS_LIMIT":
            affected.extend(["risk", "immune", "gamma"])
            risk = "critical"
            desc = "تغییر حد ضرر کل (Kill Switch) — تاثیر مستقیم بر بقای سیستم."
            reversible = False
        
        if key == "BLACKBIRD_MAX_POSITION_FRACTION":
            affected.extend(["risk", "execution"])
            risk = "high"
            desc = "تغییر سقف پوزیشن — تاثیر بر تعرض بازار."
        
        if key in ("BLACKBIRD_PORT", "BLACKBIRD_HOST"):
            affected.append("network")
            risk = "medium"
            desc = "تغییر تنظیمات شبکه — نیاز به ری‌استارت سرور."
            restart = True
        
        if key in self.RESTART_REQUIRED_KEYS:
            restart = True
        
        return ChangeImpact(
            key=key,
            old_value=old_value,
            new_value=new_value,
            risk_level=risk,
            description=desc,
            affected_layers=affected,
            reversible=reversible,
            requires_restart=restart,
        )
    
    async def _project_risk_impact(self, key: str, new_value: str) -> float:
        """پیش‌بینی تاثیر تغییر بر ریسک پوزیشن باز (۰ تا ۱)."""
        try:
            alpha_state = await self.state_store.load_alpha_state()
            if not alpha_state or not alpha_state.open_position:
                return 0.0
            
            pos = alpha_state.open_position
            equity = alpha_state.equity
            entry = pos.get("entry", 0)
            qty = pos.get("qty", 0)
            side = pos.get("side", "BUY")
            
            if not entry or not qty:
                return 0.0
            
            # شبیه‌سازی محاسبه ریسک جدید
            if key == "BLACKBIRD_RISK_PER_TRADE":
                new_risk = float(new_value)
                current_risk = self.cfg.risk_per_trade
                # ریسک پوزیشن باز = |entry - stop| * qty / equity
                # اگر risk_per_trade افزایش یابد، stop نزدیک‌تر می‌شود → ریسک واقعی افزایش نمی‌یابد
                # اما معامله‌های جدید ریسک بیشتر خواهند داشت
                return min(1.0, new_risk / RiskLimits.MAX_RISK_PER_TRADE)
            
            if key == "BLACKBIRD_MAX_POSITION_FRACTION":
                new_frac = float(new_value)
                current_notional = abs(qty) * entry
                max_allowed = equity * new_frac
                if current_notional > max_allowed:
                    return current_notional / max_allowed  # > 1 = över exposure
                return current_notional / max_allowed
            
            if key == "BLACKBIRD_DAILY_LOSS_LIMIT":
                new_limit = float(new_value)
                current_dd = (alpha_state.start_of_day_equity - equity) / alpha_state.start_of_day_equity
                return current_dd / new_limit if new_limit > 0 else 1.0
            
            if key == "BLACKBIRD_TOTAL_LOSS_LIMIT":
                new_limit = float(new_value)
                current_dd = (alpha_state.peak_equity - equity) / alpha_state.peak_equity
                return current_dd / new_limit if new_limit > 0 else 1.0
            
        except Exception:
            pass
        
        return 0.0
    
    async def _apply_single(self, req: ChangeRequest) -> tuple[bool, str]:
        """اعمال یک تغییر تاییدشده."""
        try:
            key = req.key
            attr = key.lower()
            if attr.startswith("blackbird_"):
                attr = attr[len("blackbird_"):]
            
            # تبدیل مقدار
            new_val = req.new_value
            if hasattr(self.cfg, attr):
                current = getattr(self.cfg, attr)
                if isinstance(current, bool):
                    new_val = req.new_value.lower() in ("true", "1", "yes", "بله")
                elif isinstance(current, int):
                    new_val = int(req.new_value)
                elif isinstance(current, float):
                    new_val = float(req.new_value)
                else:
                    new_val = req.new_value
                setattr(self.cfg, attr, new_val)
            
            # همگام‌سازی با محیط
            os.environ[key] = str(new_val)
            
            # اگر نیاز به ری‌استارت دارد، flag برای Supervisor
            if req.impact and req.impact.requires_restart:
                self.cfg._pending_restart = True
                return True, f"{key} به '{req.new_value}' تغییر کرد — برای اثرگذاری کامل، ری‌استارت سرور لازم است"
            
            return True, f"{key} با موفقیت به '{req.new_value}' تغییر کرد"
        except Exception as e:
            return False, f"خطا در اعمال تغییر: {e}"
    
    async def _emit_change_event(self, req: ChangeRequest) -> None:
        """ارسال رویداد تغییر به Message Bus."""
        try:
            await self.producer.publish_change(
                change_id=req.change_id,
                key=req.key,
                old_value=req.old_value,
                new_value=req.new_value,
                requested_by=req.requested_by,
                reason=req.reason,
                status=req.status,
                risk_level=req.impact.risk_level if req.impact else "low",
                requires_restart=req.impact.requires_restart if req.impact else False,
                validation_errors=req.validation_errors,
            )
        except Exception as e:
            print(f"[ConfigGuard] Failed to emit change event: {e}")
    
    # ============================================================
    #  Query Methods
    # ============================================================
    
    def get_pending(self) -> list[ChangeRequest]:
        return list(self._pending.values())
    
    def get_history(self, limit: int = 50) -> list[ChangeRequest]:
        return self._history[-limit:]
    
    def get_by_key(self, key: str) -> Optional[ChangeRequest]:
        return self._pending.get(key.upper())
    
    def snapshot(self) -> dict:
        return {
            "pending_count": len(self._pending),
            "pending": [req.to_dict() for req in self._pending.values()],
            "history_count": len(self._history),
            "recent_history": [req.to_dict() for req in self._history[-10:]],
            "pending_restart": getattr(self.cfg, "_pending_restart", False),
        }


# ============================================================
#  Factory
# ============================================================

async def create_config_guard(cfg: LiveConfig, state_store: StateStore, producer: ConfigGuardProducer) -> ConfigGuardV2:
    """ساخت ConfigGuard v2."""
    return ConfigGuardV2(cfg, state_store, producer)