"""Supervisor v3 — Orchestrator: Health Check, Failover, Daily Autonomous Loop.

Separate process — oversees three cores, manages lifecycle, zero human interaction.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import psutil

from blackbird.v3.constitutional import (
    CoreName, Topics, EventType, Severity, Consensus, RiskLimits
)
from blackbird.live.config import LiveConfig
from blackbird.v3.live.message_bus import (
    MessageBus, SystemProducer, create_message_bus
)
from blackbird.v3.live.state_store import StateStore, InMemoryStateStore, RecoveryReport
from blackbird.v3.governance.config_guard_v2 import ConfigGuardV2
from blackbird.v3.live.message_bus import ConfigGuardProducer
from blackbird.v3.resources.ai_gateway import AIGateway
from blackbird.ministry.integration import MinistryIntegration, NanDarkLawyer
from blackbird.legal import LegalAdvisor
from blackbird.notify.telegram_bot import TelegramBot


# ============================================================
#  Supervisor State
# ============================================================

@dataclass
class CoreHealth:
    """Health of a core."""
    name: CoreName
    status: str = "unknown"  # unknown | starting | healthy | degraded | dead
    last_heartbeat: float = 0
    cycles: int = 0
    errors: int = 0
    restart_count: int = 0
    pid: int = 0
    memory_mb: float = 0.0
    cpu_percent: float = 0.0


@dataclass
class SupervisorState:
    """Supervisor state."""
    version: int = 3
    timestamp: float = field(default_factory=time.time)
    cores: Dict[CoreName, CoreHealth] = field(default_factory=dict)
    global_halted: bool = False
    maintenance_mode: bool = False
    last_daily_maintenance: float = 0
    total_cycles: int = 0
    uptime_seconds: float = 0
    start_time: float = field(default_factory=time.time)


# ============================================================
#  Supervisor Main Class
# ============================================================

class Supervisor:
    """System Supervisor — manages all cores, Failover, Daily Loop."""
    
    def __init__(self, cfg: LiveConfig, mode: str = "distributed"):
        self.cfg = cfg
        self.mode = mode
        self.state = SupervisorState()
        self.state_store: Optional[StateStore] = None
        self.bus: Optional[MessageBus] = None
        self.sys_producer: Optional[SystemProducer] = None
        self.config_guard: Optional[ConfigGuardV2] = None
        self.ai_gateway = AIGateway(cfg)
        self.ministry = MinistryIntegration()
        self.lawyer = NanDarkLawyer()
        self.legal = LegalAdvisor()
        
        # Core processes (PIDs for monitoring)
        self._core_processes: Dict[CoreName, asyncio.subprocess.Process] = {}
        self._core_tasks: Dict[CoreName, asyncio.Task] = {}
        
        # Control
        self.running = False
        self._shutdown_event = asyncio.Event()
        self._start_time = time.time()
    
    async def initialize(self) -> None:
        """Initialize Supervisor."""
        # State Store
        if self.mode == "distributed":
            self.state_store = StateStore(self.cfg)
        else:
            self.state_store = InMemoryStateStore(self.cfg)
        
        # Recovery
        recovery = await self.state_store.recover_all()
        if recovery.consistency_check:
            print(f"[Supervisor] Recovery successful: Alpha={recovery.alpha_recovered}, Beta={recovery.beta_recovered}, Gamma={recovery.gamma_recovered}")
        else:
            print(f"[Supervisor] Recovery warnings: {recovery.warnings}")
            for err in recovery.errors:
                print(f"[Supervisor] Recovery error: {err}")
        
        # Message Bus
        if self.mode == "distributed":
            self.bus = await create_message_bus(self.cfg)
            self.sys_producer = SystemProducer(self.bus, CoreName.SUPERVISOR)
            await self.sys_producer.emit(EventType.STARTUP, {
                "mode": self.mode,
                "recovery": {
                    "alpha": recovery.alpha_recovered,
                    "beta": recovery.beta_recovered,
                    "gamma": recovery.gamma_recovered,
                }
            })
        
        # Config Guard
        if self.mode == "distributed" and self.bus:
            cg_producer = ConfigGuardProducer(self.bus)
            self.config_guard = ConfigGuardV2(self.cfg, self.state_store, cg_producer)
        
        # Initialize core health tracking
        for core in [CoreName.ALPHA, CoreName.BETA, CoreName.GAMMA]:
            self.state.cores[core] = CoreHealth(name=core)
        
        # Setup signal handlers
        self._setup_signals()
    
    def _setup_signals(self) -> None:
        """Setup signal handlers for graceful shutdown."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda s=sig: asyncio.create_task(self.shutdown(s)))
            except NotImplementedError:
                pass  # Windows
    
    async def shutdown(self, sig: signal.Signals = None) -> None:
        """Graceful shutdown of all cores."""
        print(f"[Supervisor] Shutdown initiated ({sig.name if sig else 'manual'})")
        self.running = False
        self._shutdown_event.set()
        
        # Stop all core tasks
        for core, task in self._core_tasks.items():
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        
        # Terminate subprocesses
        for core, proc in self._core_processes.items():
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=10)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
        
        # Save state
        if self.state_store:
            self.state.timestamp = time.time()
            self.state.uptime_seconds = time.time() - self._start_time
            await self._save_supervisor_state()
        
        if self.sys_producer:
            await self.sys_producer.emit(EventType.SHUTDOWN, {
                "uptime_seconds": self.state.uptime_seconds,
                "total_cycles": self.state.total_cycles,
            })
            await self.bus.disconnect()
        
        print("[Supervisor] Shutdown complete")
    
    async def _save_supervisor_state(self) -> None:
        """Save supervisor state."""
        path = self.cfg.var_dir / "state" / "supervisor_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        
        data = {
            "version": self.state.version,
            "timestamp": self.state.timestamp,
            "cores": {k.value: {
                "name": v.name.value,
                "status": v.status,
                "last_heartbeat": v.last_heartbeat,
                "cycles": v.cycles,
                "errors": v.errors,
                "restart_count": v.restart_count,
                "pid": v.pid,
                "memory_mb": v.memory_mb,
                "cpu_percent": v.cpu_percent,
            } for k, v in self.state.cores.items()},
            "global_halted": self.state.global_halted,
            "maintenance_mode": self.state.maintenance_mode,
            "last_daily_maintenance": self.state.last_daily_maintenance,
            "total_cycles": self.state.total_cycles,
            "uptime_seconds": self.state.uptime_seconds,
            "start_time": self.state.start_time,
        }
        
        # Atomic write
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    
    # ============================================================
    #  Core Lifecycle Management
    # ============================================================
    
    async def start_core(self, core: CoreName, mode: str = None) -> bool:
        """Start a core (as subprocess)."""
        if core in self._core_processes and self._core_processes[core].returncode is None:
            print(f"[Supervisor] Core {core.value} already running")
            return True
        
        mode = mode or self.mode
        script_map = {
            CoreName.ALPHA: "blackbird.v3.cores.core_alpha",
            CoreName.BETA: "blackbird.v3.cores.core_beta",
            CoreName.GAMMA: "blackbird.v3.cores.core_gamma",
        }
        
        script = script_map.get(core)
        if not script:
            return False
        
        try:
            # Start as subprocess
            proc = await asyncio.create_subprocess_exec(
                "python", "-m", script, mode,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            
            self._core_processes[core] = proc
            self.state.cores[core].pid = proc.pid
            self.state.cores[core].status = "starting"
            self.state.cores[core].restart_count += 1
            
            # Start log reader tasks
            asyncio.create_task(self._read_core_logs(core, proc.stdout, "stdout"))
            asyncio.create_task(self._read_core_logs(core, proc.stderr, "stderr"))
            
            # Wait for healthy (with timeout)
            for _ in range(30):  # 30 seconds max
                await asyncio.sleep(1)
                if self.state.cores[core].status == "healthy":
                    print(f"[Supervisor] Core {core.value} started (PID: {proc.pid})")
                    return True
            
            print(f"[Supervisor] Core {core.value} failed to become healthy")
            return False
            
        except Exception as e:
            print(f"[Supervisor] Failed to start core {core.value}: {e}")
            return False
    
    async def _read_core_logs(self, core: CoreName, stream, stream_name: str) -> None:
        """Read core logs."""
        while True:
            line = await stream.readline()
            if not line:
                break
            msg = line.decode().strip()
            if msg:
                print(f"[{core.value}:{stream_name}] {msg}")
                # Parse health signals
                if "healthy" in msg.lower() or "startup" in msg.lower():
                    self.state.cores[core].status = "healthy"
                elif "error" in msg.lower() or "failed" in msg.lower():
                    self.state.cores[core].errors += 1
    
    async def stop_core(self, core: CoreName) -> bool:
        """Stop a core."""
        proc = self._core_processes.get(core)
        if not proc:
            return True
        
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        
        self.state.cores[core].status = "stopped"
        return True
    
    async def restart_core(self, core: CoreName) -> bool:
        """Restart a core."""
        print(f"[Supervisor] Restarting core {core.value}...")
        await self.stop_core(core)
        await asyncio.sleep(2)
        return await self.start_core(core)
    
    # ============================================================
    #  Health Monitoring & Failover
    # ============================================================
    
    async def _health_monitoring_loop(self) -> None:
        """Health monitoring loop (every 10 seconds)."""
        while self.running:
            try:
                await self._check_core_health()
                await self._check_system_resources()
                await self._check_message_bus()
                
                # Update uptime
                self.state.uptime_seconds = time.time() - self._start_time
                self.state.timestamp = time.time()
                
            except Exception as e:
                print(f"[Supervisor] Health check error: {e}")
            
            await asyncio.sleep(10)
    
    async def _check_core_health(self) -> None:
        """Check health of each core."""
        for core, health in self.state.cores.items():
            proc = self._core_processes.get(core)
            
            if proc is None:
                health.status = "not_started"
                continue
            
            if proc.returncode is not None:
                # Process died
                health.status = "dead"
                print(f"[Supervisor] Core {core.value} died (exit code: {proc.returncode})")
                
                # Failover: restart if not in maintenance mode
                if not self.state.maintenance_mode and health.restart_count < 5:
                    print(f"[Supervisor] Auto-restarting {core.value} (attempt {health.restart_count + 1})")
                    await self.restart_core(core)
                else:
                    await self.sys_producer.emit(EventType.ERROR, {
                        "core": core.value,
                        "reason": "process_died",
                        "restart_count": health.restart_count,
                    }, Severity.CRITICAL)
                continue
            
            # Check heartbeat (via state store or logs)
            if self.state_store:
                try:
                    if core == CoreName.ALPHA:
                        alpha_state = await self.state_store.load_alpha_state()
                        if alpha_state:
                            health.cycles = alpha_state.cycles
                            health.last_heartbeat = alpha_state.timestamp
                    elif core == CoreName.BETA:
                        beta_state = await self.state_store.load_beta_state()
                        if beta_state:
                            health.cycles = int(beta_state.timestamp)
                    elif core == CoreName.GAMMA:
                        gamma_state = await self.state_store.load_gamma_state()
                        if gamma_state:
                            health.cycles = int(gamma_state.timestamp)
                except Exception:
                    pass
            
            # Check if stale (no heartbeat for 60 seconds)
            if health.last_heartbeat > 0 and time.time() - health.last_heartbeat > 60:
                health.status = "degraded"
                print(f"[Supervisor] Core {core.value} stale (no heartbeat)")
            else:
                health.status = "healthy"
            
            # System resources
            if health.pid > 0:
                try:
                    p = psutil.Process(health.pid)
                    health.memory_mb = p.memory_info().rss / 1024 / 1024
                    health.cpu_percent = p.cpu_percent()
                    
                    # Alert on high resource usage
                    if health.memory_mb > 1000:  # 1GB
                        await self.sys_producer.emit(EventType.WARNING, {
                            "core": core.value,
                            "memory_mb": health.memory_mb,
                        }, Severity.MEDIUM)
                except psutil.NoSuchProcess:
                    pass
    
    async def _check_system_resources(self) -> None:
        """Check system resources."""
        try:
            cpu = psutil.cpu_percent(interval=0.1)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage('/')
            
            if cpu > 90:
                await self.sys_producer.emit(EventType.WARNING, {
                    "resource": "cpu", "percent": cpu
                }, Severity.HIGH)
            
            if mem.percent > 90:
                await self.sys_producer.emit(EventType.WARNING, {
                    "resource": "memory", "percent": mem.percent
                }, Severity.HIGH)
            
            if disk.percent > 90:
                await self.sys_producer.emit(EventType.WARNING, {
                    "resource": "disk", "percent": disk.percent
                }, Severity.CRITICAL)
        except Exception:
            pass
    
    async def _check_message_bus(self) -> None:
        """Check Message Bus connection."""
        if self.bus:
            try:
                # Ping Redis
                await self.bus._client.ping()
            except Exception:
                await self.sys_producer.emit(EventType.ERROR, {
                    "component": "message_bus",
                    "reason": "redis_connection_lost",
                }, Severity.CRITICAL)
    
    # ============================================================
    #  Daily Autonomous Maintenance Loop
    # ============================================================
    
    async def _daily_maintenance_loop(self) -> None:
        """Daily maintenance loop (runs at 00:00 UTC)."""
        while self.running:
            now = time.time()
            import datetime
            utc_now = datetime.datetime.utcnow()
            next_midnight = (utc_now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            wait_seconds = (next_midnight - utc_now).total_seconds()
            
            # If less than 1 hour remaining, wait
            if wait_seconds < 3600:
                await asyncio.sleep(wait_seconds)
            else:
                # Wait until 1 hour before midnight
                await asyncio.sleep(wait_seconds - 3600)
            
            if not self.running:
                break
            
            # In the last hour before midnight, check if all cores are healthy
            await self._pre_maintenance_check()
            
            # Wait until exact midnight
            remaining = (next_midnight - datetime.datetime.utcnow()).total_seconds()
            if remaining > 0:
                await asyncio.sleep(remaining)
            
            if not self.running:
                break
            
            await self._run_daily_maintenance()
    
    async def _pre_maintenance_check(self) -> None:
        """Pre-maintenance check."""
        # If any core is dead, try to restart
        for core, health in self.state.cores.items():
            if health.status == "dead":
                print(f"[Supervisor] Pre-maintenance: restarting dead core {core.value}")
                await self.restart_core(core)
    
    async def _run_daily_maintenance(self) -> None:
        """Run all autonomous daily tasks."""
        print("[Supervisor] Starting daily maintenance at 00:00 UTC...")
        self.state.maintenance_mode = True
        self.state.last_daily_maintenance = time.time()
        
        maintenance_report = {
            "timestamp": time.time(),
            "config_changes": [],
            "strategy_changes": [],
            "legal_alerts": [],
            "system_health": {},
            "errors": [],
        }
        
        try:
            # 1. ConfigGuard: Apply pending changes
            if self.config_guard:
                results = await self.config_guard.apply_pending_at_rollover()
                maintenance_report["config_changes"] = results
                for r in results:
                    if r["success"]:
                        print(f"[Supervisor] Applied config: {r['key']} = {r['message']}")
                    else:
                        print(f"[Supervisor] Config failed: {r['key']} - {r['message']}")
                        maintenance_report["errors"].append(f"Config {r['key']}: {r['message']}")
            
            # 2. Strategy Bank maintenance (via Beta if running, else direct)
            if self.mode == "standalone":
                from blackbird.live.bank import StrategyBank
                bank = StrategyBank(self.cfg)
                bank.daily_maintenance()
            
            # 3. Legal scan
            alerts = self.legal.scan()
            maintenance_report["legal_alerts"] = [a.to_dict() for a in alerts]
            for alert in alerts:
                if alert.severity == "critical":
                    await self.sys_producer.emit(EventType.WARNING, {
                        "source": "legal",
                        "alert": alert.to_dict(),
                    }, Severity.HIGH)
            
            # 4. Ministry: Daily report from lawyer
            if self.lawyer.telegram_bot and self.lawyer.channel_id:
                pass  # Handled by Beta in distributed mode
            
            # 5. State Store: Daily snapshot (archive)
            if self.state_store:
                archive_path = await self.state_store.daily_snapshot()
                print(f"[Supervisor] Daily archive saved: {archive_path}")
            
            # 6. System health snapshot
            maintenance_report["system_health"] = {
                "uptime_seconds": self.state.uptime_seconds,
                "cores": {k.value: v.status for k, v in self.state.cores.items()},
                "total_cycles": self.state.total_cycles,
            }
            
            # 7. Telegram summary
            await self._send_daily_summary(maintenance_report)
            
            print("[Supervisor] Daily maintenance complete")
            
        except Exception as e:
            print(f"[Supervisor] Daily maintenance error: {e}")
            maintenance_report["errors"].append(str(e))
            await self.sys_producer.emit(EventType.ERROR, {
                "phase": "daily_maintenance",
                "error": str(e),
            }, Severity.CRITICAL)
        finally:
            self.state.maintenance_mode = False
            self.state.total_cycles = sum(h.cycles for h in self.state.cores.values())
    
    async def _send_daily_summary(self, report: dict) -> None:
        """Send daily summary to Telegram."""
        try:
            if not self.cfg.telegram_bot_token or not self.cfg.telegram_chat_id:
                return
            
            bot = TelegramBot(self.cfg.telegram_bot_token)
            
            config_applied = len([r for r in report["config_changes"] if r.get("success")])
            config_failed = len([r for r in report["config_changes"] if not r.get("success")])
            
            text = (
                f"📊 *BlackBird Daily Summary* `{time.strftime('%Y-%m-%d')}`\n\n"
                f"⚙️ Config Changes: `{config_applied}` applied, `{config_failed}` failed\n"
                f"⚖️ Legal Alerts: `{len(report['legal_alerts'])}`\n"
                f"🔧 System Health: All cores `{', '.join([f'{k.value}={v.status}' for k,v in self.state.cores.items()])}`\n"
                f"📈 Total Cycles: `{report['system_health'].get('total_cycles', 0)}`\n"
                f"⏱️ Uptime: `{report['system_health'].get('uptime_seconds', 0)/3600:.1f}h`\n"
            )
            
            if report["errors"]:
                text += f"\n❌ Errors: `{len(report['errors'])}`"
                for err in report["errors"][:3]:
                    text += f"\n  • {err[:100]}"
            
            bot.send(self.cfg.telegram_chat_id, text)
        except Exception as e:
            print(f"[Supervisor] Telegram summary failed: {e}")
    
    # ============================================================
    #  Main Run
    # ============================================================
    
    async def run(self) -> None:
        """Main Supervisor run."""
        self.running = True
        
        # Start all cores
        print("[Supervisor] Starting cores...")
        for core in [CoreName.ALPHA, CoreName.BETA, CoreName.GAMMA]:
            success = await self.start_core(core)
            if not success:
                print(f"[Supervisor] Failed to start {core.value}")
                if self.mode == "distributed":
                    # In distributed mode, we can continue with degraded capacity
                    pass
        
        # Wait a bit for cores to stabilize
        await asyncio.sleep(5)
        
        # Start monitoring loops
        await asyncio.gather(
            self._health_monitoring_loop(),
            self._daily_maintenance_loop(),
            self._supervisor_heartbeat_loop(),
        )
    
    async def _supervisor_heartbeat_loop(self) -> None:
        """Supervisor heartbeat."""
        while self.running:
            try:
                self.state.timestamp = time.time()
                self.state.uptime_seconds = time.time() - self._start_time
                await self._save_supervisor_state()
                
                if self.sys_producer:
                    await self.sys_producer.emit(EventType.INFO, {
                        "component": "supervisor",
                        "uptime_seconds": self.state.uptime_seconds,
                        "cores_status": {k.value: v.status for k, v in self.state.cores.items()},
                    })
            except Exception as e:
                print(f"[Supervisor] Heartbeat error: {e}")
            
            await asyncio.sleep(60)  # Every minute


# ============================================================
#  Entry Point
# ============================================================

async def main_supervisor(mode: str = "distributed") -> None:
    """Entry point for Supervisor."""
    cfg = LiveConfig.from_env()
    cfg.ensure_dirs()
    
    if mode == "distributed":
        state_store = StateStore(cfg)
    else:
        state_store = InMemoryStateStore(cfg)
    
    supervisor = Supervisor(cfg, mode=mode)
    supervisor.state_store = state_store
    await supervisor.initialize()
    
    try:
        await supervisor.run()
    except KeyboardInterrupt:
        print("[Supervisor] Interrupted")
    finally:
        await supervisor.shutdown()


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "distributed"
    asyncio.run(main_supervisor(mode))