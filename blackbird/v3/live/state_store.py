"""State Store — Atomic, versioned, crash-safe persistence for all cores.

اصل: هیچ داده‌ای از دست نرود. KillSwitch روی ری‌استارت کار کند.
هر هسته state خود را می‌نویسد، Supervisor recovery را مدیریت می‌کند.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from blackbird.live.config import LiveConfig
from blackbird.v3.constitutional import CoreName


# ============================================================
#  State Dataclasses
# ============================================================

@dataclass
class AlphaState:
    """State حیاتی Core Alpha — ذخیره هر چرخه (۲-۵ ثانیه)."""
    version: int = 3
    timestamp: float = field(default_factory=time.time)
    equity: float = 0.0
    peak_equity: float = 0.0
    start_of_day_equity: float = 0.0
    trades_today: int = 0
    day_key: str = ""
    consecutive_losses: int = 0
    cooldown_until: float = 0.0
    halted: bool = False
    open_position: Optional[dict] = None
    last_trade_ts: float = 0.0
    cycles: int = 0
    
    def to_dict(self) -> dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: dict) -> "AlphaState":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class BetaState:
    """State Core Beta — استراتژی‌ها، رأی‌ها، وزارت."""
    version: int = 2
    timestamp: float = field(default_factory=time.time)
    strategies: dict = field(default_factory=dict)
    ministry_decisions: list = field(default_factory=list)
    strategist_proposals: list = field(default_factory=list)
    
    def to_dict(self) -> dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: dict) -> "BetaState":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class GammaState:
    """State Core Gamma — امنیت، وتوها، گزارشات."""
    version: int = 2
    timestamp: float = field(default_factory=time.time)
    vetoes: list = field(default_factory=list)
    audits: list = field(default_factory=list)
    lawyer_reports: list = field(default_factory=list)
    ids_events: list = field(default_factory=list)
    
    def to_dict(self) -> dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, data: dict) -> "GammaState":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class RecoveryReport:
    """گزارش بازیابی عند startup."""
    alpha_recovered: bool = False
    beta_recovered: bool = False
    gamma_recovered: bool = False
    alpha_state: Optional[AlphaState] = None
    beta_state: Optional[BetaState] = None
    gamma_state: Optional[GammaState] = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    consistency_check: bool = True


# ============================================================
#  Storage Backend Interface
# ============================================================

class StorageBackend(ABC):
    """ابسترکشن لایه ذخیره‌سازی — قابل جایگزینی (File / Redis / DB)."""
    
    @abstractmethod
    async def write_atomic(self, path: Path, data: dict) -> None: ...
    
    @abstractmethod
    async def read(self, path: Path) -> Optional[dict]: ...
    
    @abstractmethod
    async def append_journal(self, path: Path, entry: dict) -> None: ...
    
    @abstractmethod
    async def read_journal(self, path: Path, limit: int = 100) -> list[dict]: ...
    
    @abstractmethod
    async def list_files(self, pattern: str) -> list[Path]: ...


class FileStorageBackend(StorageBackend):
    """Backend فایل‌سیستمی با atomic write (fsync + rename)."""
    
    def __init__(self, base_dir: Path):
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}
    
    def _get_lock(self, path: Path) -> asyncio.Lock:
        key = str(path)
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]
    
    async def write_atomic(self, path: Path, data: dict) -> None:
        """Atomic write: temp file → fsync → rename."""
        lock = self._get_lock(path)
        async with lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            
            # Write to temp
            content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            tmp.write_text(content, encoding="utf-8")
            
            # fsync for durability
            with tmp.open("r") as f:
                os.fsync(f.fileno())
            
            # Atomic rename
            os.replace(tmp, path)
    
    async def read(self, path: Path) -> Optional[dict]:
        if not path.exists():
            return None
        try:
            content = path.read_text(encoding="utf-8")
            if not content.strip():
                return None
            return json.loads(content)
        except (json.JSONDecodeError, OSError):
            return None
    
    async def append_journal(self, path: Path, entry: dict) -> None:
        """Append-only journal entry با hash chain."""
        lock = self._get_lock(path)
        async with lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            
            # محاسبه hash برای tamper-evident
            prev_hash = ""
            if path.exists():
                lines = path.read_text(encoding="utf-8").strip().splitlines()
                if lines:
                    try:
                        last = json.loads(lines[-1])
                        prev_hash = last.get("hash", "")
                    except (json.JSONDecodeError, KeyError):
                        pass
            
            entry_with_hash = {
                **entry,
                "prev_hash": prev_hash,
                "hash": self._compute_hash(entry, prev_hash),
                "timestamp": time.time(),
            }
            
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry_with_hash, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
    
    def _compute_hash(self, entry: dict, prev_hash: str) -> str:
        import hashlib
        content = json.dumps(entry, sort_keys=True) + prev_hash
        return hashlib.sha256(content.encode()).hexdigest()[:16]
    
    async def read_journal(self, path: Path, limit: int = 100) -> list[dict]:
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        entries = []
        for line in lines[-limit:]:
            if line.strip():
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return entries
    
    async def list_files(self, pattern: str) -> list[Path]:
        return list(self.base_dir.glob(pattern))


# ============================================================
#  State Store (High-level API)
# ============================================================

class StateStore:
    """API سطح بالا برای ذخیره/بازیابی state هسته‌ها."""
    
    def __init__(self, cfg: LiveConfig):
        self.cfg = cfg
        self.base = cfg.var_dir / "state"
        self.backend = FileStorageBackend(self.base)
        self._alpha_path = self.base / "alpha_state.json"
        self._beta_path = self.base / "beta_state.json"
        self._gamma_path = self.base / "gamma_state.json"
        self._journal_dir = self.base / "journals"
        self._journal_dir.mkdir(parents=True, exist_ok=True)
    
    # ---- Alpha State (Critical - every cycle) ----
    async def save_alpha_state(self, state: AlphaState) -> None:
        """ذخیره اتمیک state Alpha — فراخوانی در هر چرخه."""
        state.timestamp = time.time()
        await self.backend.write_atomic(self._alpha_path, state.to_dict())
    
    async def load_alpha_state(self) -> Optional[AlphaState]:
        """بازیابی Alpha state عند startup."""
        data = await self.backend.read(self._alpha_path)
        if data is None:
            return None
        try:
            return AlphaState.from_dict(data)
        except Exception as e:
            return None
    
    # ---- Beta State ----
    async def save_beta_state(self, state: BetaState) -> None:
        state.timestamp = time.time()
        await self.backend.write_atomic(self._beta_path, state.to_dict())
    
    async def load_beta_state(self) -> Optional[BetaState]:
        data = await self.backend.read(self._beta_path)
        if data is None:
            return None
        try:
            return BetaState.from_dict(data)
        except Exception:
            return None
    
    # ---- Gamma State ----
    async def save_gamma_state(self, state: GammaState) -> None:
        state.timestamp = time.time()
        await self.backend.write_atomic(self._gamma_path, state.to_dict())
    
    async def load_gamma_state(self) -> Optional[GammaState]:
        data = await self.backend.read(self._gamma_path)
        if data is None:
            return None
        try:
            return GammaState.from_dict(data)
        except Exception:
            return None
    
    # ---- Journal (Immutable, Append-only) ----
    async def append_journal(self, core: CoreName, entry: dict) -> None:
        """هر هسته ژورنال خود را می‌نویسد — خطا در نوشتن = HALT."""
        path = self._journal_dir / f"{core.value}.jsonl"
        await self.backend.append_journal(path, entry)
    
    async def read_journal(self, core: CoreName, limit: int = 100) -> list[dict]:
        path = self._journal_dir / f"{core.value}.jsonl"
        return await self.backend.read_journal(path, limit)
    
    # ---- Recovery ----
    async def recover_all(self) -> RecoveryReport:
        """بازیابی کامل عند startup Supervisor."""
        report = RecoveryReport()
        
        # Alpha
        alpha_state = await self.load_alpha_state()
        if alpha_state:
            report.alpha_recovered = True
            report.alpha_state = alpha_state
            # Consistency check
            if alpha_state.halted and alpha_state.equity > 0:
                report.warnings.append("Alpha was halted but equity > 0 — verify kill switch")
        else:
            report.errors.append("Alpha state not found — fresh start")
        
        # Beta
        beta_state = await self.load_beta_state()
        if beta_state:
            report.beta_recovered = True
            report.beta_state = beta_state
        else:
            report.warnings.append("Beta state not found — will initialize fresh")
        
        # Gamma
        gamma_state = await self.load_gamma_state()
        if gamma_state:
            report.gamma_recovered = True
            report.gamma_state = gamma_state
        else:
            report.warnings.append("Gamma state not found — will initialize fresh")
        
        # Cross-core consistency
        if report.alpha_recovered and report.beta_recovered:
            # چک کنید استراتژی‌های فعال در Beta با Alpha همخوانی دارند
            pass
        
        report.consistency_check = len(report.errors) == 0
        return report
    
    # ---- Daily Snapshot (Archive) ----
    async def daily_snapshot(self) -> Path:
        """فشرده‌سازی روزانه برای audit/backtest."""
        date_str = time.strftime("%Y-%m-%d", time.gmtime())
        archive_dir = self.base / "archives" / date_str
        archive_dir.mkdir(parents=True, exist_ok=True)
        
        # کپی stateها
        for name, path in [("alpha", self._alpha_path), ("beta", self._beta_path), ("gamma", self._gamma_path)]:
            if path.exists():
                data = await self.backend.read(path)
                if data:
                    out = archive_dir / f"{name}_state.json"
                    await self.backend.write_atomic(out, data)
        
        # کپی ژورنال‌ها
        for core in CoreName:
            if core == CoreName.SUPERVISOR:
                continue
            journal_path = self._journal_dir / f"{core.value}.jsonl"
            if journal_path.exists():
                out = archive_dir / f"{core.value}_journal.jsonl"
                import shutil
                shutil.copy2(journal_path, out)
        
        return archive_dir


# ============================================================
#  In-Memory Fallback (برای standalone mode بدون Redis)
# ============================================================

class InMemoryStateStore(StateStore):
    """StateStore در حافظه برای توسعه/تست — بدون dependency خارجی."""
    
    def __init__(self, cfg: LiveConfig):
        super().__init__(cfg)
        self._alpha_memory: Optional[AlphaState] = None
        self._beta_memory: Optional[BetaState] = None
        self._gamma_memory: Optional[GammaState] = None
        self._journals: dict[CoreName, list[dict]] = {c: [] for c in CoreName if c != CoreName.SUPERVISOR}
    
    async def save_alpha_state(self, state: AlphaState) -> None:
        self._alpha_memory = state
        # همیشه به فایل هم بنویس برای persistence
        await super().save_alpha_state(state)
    
    async def load_alpha_state(self) -> Optional[AlphaState]:
        if self._alpha_memory:
            return self._alpha_memory
        return await super().load_alpha_state()
    
    async def save_beta_state(self, state: BetaState) -> None:
        self._beta_memory = state
        await super().save_beta_state(state)
    
    async def load_beta_state(self) -> Optional[BetaState]:
        if self._beta_memory:
            return self._beta_memory
        return await super().load_beta_state()
    
    async def save_gamma_state(self, state: GammaState) -> None:
        self._gamma_memory = state
        await super().save_gamma_state(state)
    
    async def load_gamma_state(self) -> Optional[GammaState]:
        if self._gamma_memory:
            return self._gamma_memory
        return await super().load_gamma_state()
    
    async def append_journal(self, core: CoreName, entry: dict) -> None:
        self._journals[core].append({**entry, "timestamp": time.time()})
        await super().append_journal(core, entry)
    
    async def read_journal(self, core: CoreName, limit: int = 100) -> list[dict]:
        mem = self._journals.get(core, [])
        return mem[-limit:] if mem else await super().read_journal(core, limit)