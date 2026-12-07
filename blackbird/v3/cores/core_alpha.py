"""Core Alpha v3 — Body: Feed, Rule, Execution, Position Management.

Separate process — communicates only via Message Bus and StateStore.
No shared memory with Beta/Gamma.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from blackbird.v3.constitutional import (
    CoreName, RiskLimits, Consensus, Topics, EventType, Severity, Side
)
from blackbird.live.config import LiveConfig
from blackbird.v3.live.message_bus import (
    MessageBus, AlphaProducer, SystemProducer, create_message_bus
)
from blackbird.v3.live.state_store import StateStore, AlphaState, InMemoryStateStore
from blackbird.v3.live.plugins import PluginRegistry, PluginContext
from blackbird.live.brokers import make_broker
from blackbird.live.feeds import AutoFeed
from blackbird.live.rulebook import RuleBook, RuleConfig
from blackbird.live.bank import StrategyBank
from blackbird.live.tracker import Tracker
from blackbird.models import Account, Order, Proposal
from blackbird.core.killswitch import KillSwitch
from blackbird.core.engine import CoreEngine


# ============================================================
#  Core Alpha Runtime State
# ============================================================

@dataclass
class AlphaRuntime:
    """In-memory state for runtime (persisted to StateStore every cycle)."""
    state: AlphaState
    open_position: Optional[dict] = None
    last_proposal_id: Optional[str] = None
    pending_verdict: bool = False
    pending_veto: bool = False
    cycles: int = 0
    errors: int = 0


# ============================================================
#  Core Alpha Main Class
# ============================================================

class CoreAlpha:
    """Core Alpha — Trade execution, position management, risk."""
    
    def __init__(self, cfg: LiveConfig, state_store=None, mode: str = "distributed"):
        self.cfg = cfg
        self.mode = mode  # "distributed" | "standalone"
        self.runtime: Optional[AlphaRuntime] = None
        self._external_state_store = state_store
        
        # Components
        self.feed = AutoFeed(cfg.feed)
        self.broker = make_broker(cfg, cfg.var_dir / "broker_paper.json")
        self.engine = CoreEngine(Account(0, 0, 0))  # Updated per cycle
        self.rulebook = RuleBook(cfg)
        self.bank = StrategyBank(cfg)
        self.tracker = Tracker(cfg, None, self.broker, cfg.verdict_timeout)
        self.plugins = PluginRegistry(cfg, None, CoreName.ALPHA)  # state_store set later
        
        # Message Bus (distributed mode)
        self.bus: Optional[MessageBus] = None
        self.producer: Optional[AlphaProducer] = None
        self.sys_producer: Optional[SystemProducer] = None
        
        # State Store
        self.state_store: Optional[StateStore] = None
        
        # Control
        self.running = False
        self._shutdown_event = asyncio.Event()
    
    async def initialize(self) -> None:
        """Initialize all components."""
        # State Store
        if self.mode == "distributed":
            self.state_store = StateStore(self.cfg)
        else:
            from blackbird.v3.live.state_store import InMemoryStateStore
            self.state_store = InMemoryStateStore(self.cfg)
        
        # Plugin Registry with state_store
        self.plugins = PluginRegistry(self.cfg, self.state_store, CoreName.ALPHA)
        self.plugins.load_all()
        
        # Load persisted state
        recovered = await self.state_store.load_alpha_state()
        if recovered:
            self.runtime = AlphaRuntime(state=recovered)
            print(f"[Alpha] Recovered state: equity={recovered.equity}, halted={recovered.halted}")
        else:
            # Fresh start
            self.runtime = AlphaRuntime(
                state=AlphaState(
                    equity=self.cfg.balance,
                    peak_equity=self.cfg.balance,
                    start_of_day_equity=self.cfg.balance,
                    day_key=time.strftime("%Y-%m-%d", time.gmtime()),
                )
            )
            print("[Alpha] Fresh start")
        
        # Message Bus (distributed mode)
        if self.mode == "distributed":
            self.bus = await create_message_bus(self.cfg)
            self.producer = AlphaProducer(self.bus)
            self.sys_producer = SystemProducer(self.bus, CoreName.ALPHA)
            await self.sys_producer.emit(EventType.STARTUP, {"mode": self.mode})
        
        # Tracker needs state_store
        self.tracker.state_store = self.state_store
    
    async def shutdown(self) -> None:
        """Clean shutdown."""
        self.running = False
        self._shutdown_event.set()
        
        # Save final state
        if self.runtime and self.state_store:
            await self.state_store.save_alpha_state(self.runtime.state)
        
        if self.mode == "distributed" and self.sys_producer:
            await self.sys_producer.emit(EventType.SHUTDOWN, {"cycles": self.runtime.cycles})
            await self.bus.disconnect()
        
        print("[Alpha] Shutdown complete")
    
    # ============================================================
    #  Main Trading Loop
    # ============================================================
    
    async def run(self) -> None:
        """Main trading loop."""
        self.running = True
        
        if self.mode == "distributed":
            # Start consumers for verdicts and vetoes
            await asyncio.gather(
                self._trading_loop(),
                self._consume_verdicts(),
                self._consume_vetoes(),
            )
        else:
            # Standalone: synchronous Beta/Gamma simulation
            await self._trading_loop_standalone()
    
    async def _trading_loop(self) -> None:
        """Distributed trading loop."""
        while self.running:
            cycle_start = time.time()
            
            try:
                # Day rollover check
                await self._roll_day_if_needed()
                
                # KillSwitch check
                if await self._check_kill_switch():
                    await asyncio.sleep(self.cfg.poll)
                    continue
                
                # Prepare proposal
                proposal_data = await self._prepare_proposal()
                
                if proposal_data:
                    # Publish proposal to Message Bus
                    await self.producer.publish_proposal(
                        pid=proposal_data["pid"],
                        proposal=proposal_data["proposal"],
                        equity=proposal_data["equity"],
                        mark=proposal_data["mark"],
                        strategy_id=proposal_data.get("strategy_id"),
                    )
                    
                    self.runtime.last_proposal_id = proposal_data["pid"]
                    self.runtime.pending_verdict = True
                    self.runtime.pending_veto = True
                
                # Persist state every cycle
                await self._persist_state()
                
            except Exception as e:
                self.runtime.errors += 1
                print(f"[Alpha] Cycle error: {e}")
                if self.sys_producer:
                    await self.sys_producer.emit(EventType.ERROR, {"error": str(e)}, Severity.HIGH)
            
            # Rate control
            self.runtime.cycles += 1
            elapsed = time.time() - cycle_start
            await asyncio.sleep(max(0.1, self.cfg.poll - elapsed))
    
    async def _trading_loop_standalone(self) -> None:
        """Standalone trading loop (without Message Bus - for development)."""
        from blackbird.v3.cores.core_beta import CoreBeta
        from blackbird.v3.cores.core_gamma import CoreGamma
        
        # Instantiate Beta/Gamma locally
        beta = CoreBeta(self.cfg, self.state_store)
        gamma = CoreGamma(self.cfg, self.state_store)
        await beta.initialize()
        await gamma.initialize()
        
        while self.running:
            cycle_start = time.time()
            
            try:
                await self._roll_day_if_needed()
                
                if await self._check_kill_switch():
                    await asyncio.sleep(self.cfg.poll)
                    continue
                
                proposal_data = await self._prepare_proposal()
                
                if proposal_data:
                    # Direct call to Beta/Gamma (in-process)
                    verdict = await beta.decide(proposal_data)
                    veto = await gamma.verify(proposal_data)
                    
                    if verdict.approved and veto.allow:
                        await self._execute_proposal(proposal_data, verdict)
                
                await self._persist_state()
                
            except Exception as e:
                self.runtime.errors += 1
                print(f"[Alpha] Cycle error: {e}")
            
            self.runtime.cycles += 1
            elapsed = time.time() - cycle_start
            await asyncio.sleep(max(0.1, self.cfg.poll - elapsed))
    
    # ============================================================
    #  Cycle Steps
    # ============================================================
    
    async def _roll_day_if_needed(self) -> None:
        """Check and apply day rollover."""
        current_day = time.strftime("%Y-%m-%d", time.gmtime())
        if self.runtime.state.day_key != current_day:
            print(f"[Alpha] Day rollover: {self.runtime.state.day_key} -> {current_day}")
            
            # Reset daily counters
            self.runtime.state.day_key = current_day
            self.runtime.state.start_of_day_equity = self.runtime.state.equity
            self.runtime.state.trades_today = 0
            self.runtime.state.consecutive_losses = 0
            self.runtime.state.cooldown_until = 0.0
            self.runtime.state.halted = False
            
            # Notify
            if self.sys_producer:
                await self.sys_producer.emit(EventType.DAILY_ROLLOVER, {
                    "day": current_day,
                    "equity": self.runtime.state.equity,
                })
    
    async def _check_kill_switch(self) -> bool:
        """Check KillSwitch — if halted True, stop."""
        if self.runtime.state.halted:
            return True
        
        # Update equity from broker
        mark = self.feed.market(self.cfg.symbol).price
        equity = self.broker.equity(mark)
        self.runtime.state.equity = equity
        self.runtime.state.peak_equity = max(self.runtime.state.peak_equity, equity)
        
        # KillSwitch logic
        ks = KillSwitch(Account(
            equity=equity,
            start_of_day_equity=self.runtime.state.start_of_day_equity,
            peak_equity=self.runtime.state.peak_equity,
            daily_loss_limit=self.cfg.daily_loss_limit,
            total_loss_limit=self.cfg.total_loss_limit,
        ))
        ks.update_equity(equity)
        
        if ks.active:
            self.runtime.state.halted = True
            print(f"[Alpha] KILL SWITCH TRIGGERED: equity={equity}, peak={self.runtime.state.peak_equity}")
            if self.sys_producer:
                await self.sys_producer.emit(EventType.KILL_SWITCH_TRIGGERED, {
                    "equity": equity,
                    "peak": self.runtime.state.peak_equity,
                    "daily_loss_pct": (self.runtime.state.start_of_day_equity - equity) / self.runtime.state.start_of_day_equity,
                    "drawdown_pct": (self.runtime.state.peak_equity - equity) / self.runtime.state.peak_equity,
                }, Severity.CRITICAL)
            return True
        
        return False
    
    async def _prepare_proposal(self) -> Optional[dict]:
        """Step 1: Observe feed, evaluate RuleBook, generate proposal."""
        # Check trading limits
        if self.runtime.state.trades_today >= self.cfg.max_trades_day:
            return None
        
        if time.time() < self.runtime.state.cooldown_until:
            return None
        
        # Get market data
        data = self.feed.market(self.cfg.symbol)
        candles = self.feed.candles(self.cfg.symbol, self.cfg.interval, self.cfg.klines)
        mark = data.price
        
        # Update equity
        equity = self.broker.equity(mark)
        self.runtime.state.equity = equity
        self.runtime.state.peak_equity = max(self.runtime.state.peak_equity, equity)
        
        # Check open position management first
        if self.runtime.open_position:
            closed = self.tracker.check(candles[-1] if candles else None, mark, halted=self.runtime.state.halted)
            if closed:
                await self._handle_position_closed(closed)
                return None  # Skip new proposal this cycle
            return None  # Position still open
        
        # Select strategy from bank
        strategy = self.bank.select(data.trend)
        if strategy:
            rules = RuleBook(self.cfg, RuleConfig.from_strategy(strategy))
            strategy.mark_used()
        else:
            rules = self.rulebook
            strategy = None
        
        # Evaluate RuleBook
        proposal = rules.evaluate(
            candles, mark, self.cfg.symbol, equity,
            self.runtime.state.trades_today, self.runtime.state.last_trade_ts,
            time.time()
        )
        
        if not proposal:
            return None
        
        # Plugin: Signal Filter
        ok, reason = await self.plugins.filter_signal(proposal)
        if not ok:
            print(f"[Alpha] Proposal filtered by plugin: {reason}")
            return None
        
        # Plugin: Risk Overlay (get multiplier)
        risk_mult = await self.plugins.risk_multiplier(self.cfg.symbol, mark)
        
        # Size position
        qty = rules.size(proposal, equity, risk_mult)
        if qty <= 0:
            return None
        
        # Plugin: Fee Model
        fee = await self.plugins.calculate_fee(self.cfg.symbol, proposal.side, qty, proposal.entry, True)
        slippage = await self.plugins.estimate_slippage(self.cfg.symbol, proposal.side, qty, proposal.entry)
        
        pid = f"prop-{int(time.time()*1000)}-{uuid.uuid4().hex[:6]}"
        
        return {
            "pid": pid,
            "proposal": {
                "scout": proposal.scout,
                "side": proposal.side.value,
                "symbol": proposal.symbol,
                "entry": proposal.entry,
                "stop": proposal.stop,
                "target": proposal.target,
                "rationale": proposal.rationale,
                "confidence": proposal.confidence,
            },
            "equity": equity,
            "mark": mark,
            "strategy_id": strategy.id if strategy else None,
            "risk_multiplier": risk_mult,
            "fee_estimate": fee,
            "slippage_estimate": slippage,
        }
    
    async def _execute_proposal(self, proposal_data: dict, verdict: Any) -> None:
        """Step 2: Execute after Beta and Gamma approval."""
        pid = proposal_data["pid"]
        proposal_dict = proposal_data["proposal"]
        
        # Reconstruct proposal
        proposal = Proposal(
            scout=proposal_dict["scout"],
            side=Side(proposal_dict["side"]),
            symbol=proposal_dict["symbol"],
            entry=proposal_dict["entry"],
            stop=proposal_dict["stop"],
            target=proposal_dict["target"],
            rationale=proposal_dict["rationale"],
            confidence=proposal_dict["confidence"],
        )
        
        # JEV Latency Budget check
        decision_ts = verdict.timestamp if hasattr(verdict, 'timestamp') else time.time()
        if time.time() - decision_ts > self.cfg.jev_max_latency_ms / 1000:
            print(f"[Alpha] JEV latency budget exceeded for {pid}")
            if self.sys_producer:
                await self.sys_producer.emit(EventType.WARNING, {"pid": pid, "reason": "jev_latency_budget"}, Severity.MEDIUM)
            return
        
        # Final risk multiplier (MIN of verdict + plugin overlay)
        risk_mult = min(verdict.risk_multiplier, proposal_data.get("risk_multiplier", 1.0))
        
        # Size
        rules = self.rulebook
        if proposal_data.get("strategy_id"):
            strategy = self.bank.get(proposal_data["strategy_id"])
            if strategy:
                rules = RuleBook(self.cfg, RuleConfig.from_strategy(strategy))
        
        qty = rules.size(proposal, proposal_data["equity"], risk_mult)
        if qty <= 0:
            return
        
        # Submit order
        order = Order(
            symbol=proposal.symbol,
            side=proposal.side,
            quantity=qty,
            price=proposal.entry,
            maker=True,
        )
        
        # Plugin: Execution Hook (pre-submit)
        order = await self.plugins.on_pre_submit(order)
        if not order:
            print(f"[Alpha] Order cancelled by plugin hook")
            return
        
        try:
            submitted = self.broker.submit(order)
            
            # Register with tracker
            self.tracker.register(proposal, submitted, pid, proposal_data.get("strategy_id"))
            
            # Update state
            self.runtime.state.trades_today += 1
            self.runtime.state.last_trade_ts = time.time()
            self.runtime.open_position = {
                "pid": pid,
                "side": proposal.side.value,
                "entry": proposal.entry,
                "stop": proposal.stop,
                "target": proposal.target,
                "qty": qty,
                "strategy_id": proposal_data.get("strategy_id"),
                "bars": 0,
            }
            
            # Publish order event
            if self.producer:
                await self.producer.publish_order(
                    pid=pid,
                    order={
                        "symbol": submitted.symbol,
                        "side": submitted.side.value,
                        "quantity": submitted.quantity,
                        "price": submitted.price,
                        "maker": submitted.maker,
                    },
                    risk_multiplier=risk_mult,
                    overlay_multiplier=risk_mult,
                    strategy_id=proposal_data.get("strategy_id"),
                )
            
            if self.sys_producer:
                await self.sys_producer.emit(EventType.INFO, {
                    "pid": pid,
                    "action": "order_submitted",
                    "side": proposal.side.value,
                    "qty": qty,
                    "price": proposal.entry,
                })
            
        except Exception as e:
            print(f"[Alpha] Broker error: {e}")
            if self.sys_producer:
                await self.sys_producer.emit(EventType.ERROR, {"pid": pid, "error": str(e)}, Severity.HIGH)
    
    async def _handle_position_closed(self, closed: Any) -> None:
        """Handle closed position."""
        if not self.runtime.open_position:
            return
        
        pid = self.runtime.open_position.get("pid")
        strategy_id = self.runtime.open_position.get("strategy_id")
        
        # Record result in strategy bank
        if strategy_id:
            self.bank.record_result(strategy_id, closed.r_multiple, closed.pnl)
        
        # Update equity
        mark = self.feed.market(self.cfg.symbol).price
        self.runtime.state.equity = self.broker.equity(mark)
        self.runtime.state.peak_equity = max(self.runtime.state.peak_equity, self.runtime.state.equity)
        
        # Update consecutive losses
        if closed.pnl < 0:
            self.runtime.state.consecutive_losses += 1
            if self.runtime.state.consecutive_losses >= self.cfg.max_consecutive_losses:
                self.runtime.state.cooldown_until = time.time() + self.cfg.cooldown_sec
        else:
            self.runtime.state.consecutive_losses = 0
        
        # Publish fill event
        if self.producer:
            await self.producer.publish_fill(
                pid=pid or f"fill-{int(time.time()*1000)}",
                fill={
                    "symbol": self.cfg.symbol,
                    "side": self.runtime.open_position.get("side", "BUY"),
                    "quantity": self.runtime.open_position.get("qty", 0),
                    "price": mark,
                    "fee": 0,
                    "slippage": 0,
                },
                pnl=closed.pnl,
                r_multiple=closed.r_multiple,
            )
        
        # Clear open position
        self.runtime.open_position = None
        self.runtime.last_proposal_id = None
        
        if self.sys_producer:
            await self.sys_producer.emit(EventType.INFO, {
                "pid": pid,
                "action": "position_closed",
                "pnl": closed.pnl,
                "r_multiple": closed.r_multiple,
                "reason": closed.reason,
            })
    
    # ============================================================
    #  Message Consumers (Distributed Mode)
    # ============================================================
    
    async def _consume_verdicts(self) -> None:
        """Consume Verdicts from Core Beta."""
        if not self.bus:
            return
        
        async def handle_verdict(envelope):
            if self.runtime.last_proposal_id and envelope.payload.get("pid") == self.runtime.last_proposal_id:
                self.runtime.pending_verdict = False
                verdict = envelope.payload
                
                # If veto also received, execute
                if not self.runtime.pending_veto and verdict.get("approved"):
                    proposal_data = {
                        "pid": verdict["pid"],
                        "proposal": {},
                        "equity": self.runtime.state.equity,
                        "risk_multiplier": verdict.get("risk_multiplier", 1.0),
                    }
                    if verdict.get("approved"):
                        class MockVerdict:
                            def __init__(self, d): self.__dict__.update(d)
                        await self._execute_proposal(proposal_data, MockVerdict(verdict))
        
        await self.bus.consume(
            Topics.BETA_VERDICTS,
            Topics.CG_ALPHA,
            f"alpha-verdict-{uuid.uuid4().hex[:6]}",
            handle_verdict,
        )
    
    async def _consume_vetoes(self) -> None:
        """Consume Vetoes from Core Gamma."""
        if not self.bus:
            return
        
        async def handle_veto(envelope):
            if self.runtime.last_proposal_id and envelope.payload.get("pid") == self.runtime.last_proposal_id:
                self.runtime.pending_veto = False
                veto = envelope.payload
                
                if not veto.get("allow"):
                    print(f"[Alpha] Veto received for {veto['pid']}: {veto['reason']}")
                    if self.sys_producer:
                        await self.sys_producer.emit(EventType.WARNING, {
                            "pid": veto["pid"],
                            "veto_reason": veto["reason"],
                        }, Severity.MEDIUM)
                    # Clear pending
                    self.runtime.last_proposal_id = None
                    self.runtime.pending_verdict = False
        
        await self.bus.consume(
            Topics.GAMMA_VETOES,
            Topics.CG_ALPHA,
            f"alpha-veto-{uuid.uuid4().hex[:6]}",
            handle_veto,
        )
    
    # ============================================================
    #  Persistence
    # ============================================================
    
    async def _persist_state(self) -> None:
        """Persist state to StateStore."""
        if self.state_store and self.runtime:
            self.runtime.state.cycles = self.runtime.cycles
            await self.state_store.save_alpha_state(self.runtime.state)
            
            # Journal entry
            await self.state_store.append_journal(CoreName.ALPHA, {
                "cycle": self.runtime.cycles,
                "equity": self.runtime.state.equity,
                "trades_today": self.runtime.state.trades_today,
                "halted": self.runtime.state.halted,
                "open_position": self.runtime.open_position is not None,
            })


# ============================================================
#  Entry Point
# ============================================================

async def main_alpha(mode: str = "distributed") -> None:
    """Entry point for Core Alpha."""
    cfg = LiveConfig.from_env()
    cfg.ensure_dirs()
    
    alpha = CoreAlpha(cfg, mode=mode)
    await alpha.initialize()
    
    try:
        await alpha.run()
    except KeyboardInterrupt:
        print("[Alpha] Interrupted")
    finally:
        await alpha.shutdown()


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "distributed"
    asyncio.run(main_alpha(mode))