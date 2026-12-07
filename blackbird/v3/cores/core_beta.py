"""Core Beta v3 — Mind: Council, JEV, Commander, Strategy, Ministry.

Separate process — decision making based on Alpha proposals.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, asdict
from typing import Any, Optional

from blackbird.v3.constitutional import (
    CoreName, Consensus, Topics, EventType, Severity, Bias, Verdict
)
from blackbird.live.config import LiveConfig
from blackbird.v3.live.message_bus import (
    MessageBus, BetaProducer, SystemProducer, create_message_bus
)
from blackbird.v3.live.state_store import StateStore, BetaState, InMemoryStateStore
from blackbird.v3.live.plugins import PluginRegistry
from blackbird.governance.council import Council
from blackbird.cognitive.jev import JEV
from blackbird.governance.commander import Commander
from blackbird.governance.crisis import CrisisProtocol
from blackbird.v3.governance.config_guard_v2 import ConfigGuardV2
from blackbird.immune.dolphin import Dolphin
from blackbird.immune.witness import Witness
from blackbird.immune.auditors import Auditor, Lawyer
from blackbird.models import Proposal, Vote, Decision
from blackbird.live.bank import StrategyBank
from blackbird.live.backtest import Backtester
from blackbird.live.researcher import Researcher
from blackbird.ministry.integration import MinistryIntegration
from blackbird.legal import LegalAdvisor
from blackbird.v3.resources.ai_gateway import AIGateway, classify_regime, AITask


# ============================================================
#  Core Beta Runtime State
# ============================================================

@dataclass
class BetaRuntime:
    state: BetaState
    pending_proposals: dict[str, dict] = None  # pid -> proposal_data
    cycles: int = 0
    errors: int = 0
    
    def __post_init__(self):
        if self.pending_proposals is None:
            self.pending_proposals = {}


# ============================================================
#  Core Beta Main Class
# ============================================================

class CoreBeta:
    """Core Beta — Decision making, Council, Strategy management, Ministry."""
    
    def __init__(self, cfg: LiveConfig, state_store: StateStore, mode: str = "distributed"):
        self.cfg = cfg
        self.mode = mode
        self.state_store = state_store
        self.runtime: Optional[BetaRuntime] = None
        
        # Governance components
        self.council = Council()
        self.jev = JEV()
        self.commander = Commander()
        self.crisis = CrisisProtocol()
        
        # Immune (shared with Gamma but Beta uses for decision)
        self.dolphin = Dolphin()
        
        # Strategy & Research
        self.bank = StrategyBank(cfg)
        self.backtester = Backtester(cfg)
        self.researcher = Researcher(cfg)
        
        # Ministry & Legal
        self.ministry = MinistryIntegration()
        self.legal = LegalAdvisor()
        
        # AI Gateway
        self.ai_gateway = AIGateway(cfg)
        
        # Message Bus
        self.bus: Optional[MessageBus] = None
        self.producer: Optional[BetaProducer] = None
        self.sys_producer: Optional[SystemProducer] = None
        
        # Config Guard
        self.config_guard: Optional[ConfigGuardV2] = None
        
        # Control
        self.running = False
        self._shutdown_event = asyncio.Event()
    
    async def initialize(self) -> None:
        """Initialize."""
        # Load persisted state
        recovered = await self.state_store.load_beta_state()
        if recovered:
            self.runtime = BetaRuntime(state=recovered)
            print(f"[Beta] Recovered state: {len(recovered.strategies)} strategies")
        else:
            self.runtime = BetaRuntime(state=BetaState())
            print("[Beta] Fresh start")
        
        # Message Bus
        if self.mode == "distributed":
            self.bus = await create_message_bus(self.cfg)
            self.producer = BetaProducer(self.bus)
            self.sys_producer = SystemProducer(self.bus, CoreName.BETA)
            await self.sys_producer.emit(EventType.STARTUP, {"mode": self.mode})
        
        # Plugin Registry
        self.plugins = PluginRegistry(self.cfg, self.state_store, CoreName.BETA)
        self.plugins.load_all()
        
        # Config Guard (needs message bus producer)
        if self.mode == "distributed" and self.bus:
            from blackbird.v3.live.message_bus import ConfigGuardProducer
            cg_producer = ConfigGuardProducer(self.bus)
            self.config_guard = ConfigGuardV2(self.cfg, self.state_store, cg_producer)
    
    async def shutdown(self) -> None:
        """Clean shutdown."""
        self.running = False
        self._shutdown_event.set()
        
        # Save state
        if self.runtime and self.state_store:
            await self.state_store.save_beta_state(self.runtime.state)
        
        if self.mode == "distributed" and self.sys_producer:
            await self.sys_producer.emit(EventType.SHUTDOWN, {"cycles": self.runtime.cycles})
            await self.bus.disconnect()
        
        print("[Beta] Shutdown complete")
    
    # ============================================================
    #  Main Loop (Distributed)
    # ============================================================
    
    async def run(self) -> None:
        """Main Beta loop."""
        self.running = True
        
        if self.mode == "distributed":
            await asyncio.gather(
                self._consume_proposals(),
                self._daily_maintenance_loop(),
            )
        else:
            # Standalone: passive, called by Alpha
            pass
    
    async def _consume_proposals(self) -> None:
        """Consume proposals from Alpha."""
        if not self.bus:
            return
        
        async def handle_proposal(envelope):
            pid = envelope.payload.get("pid")
            proposal_data = envelope.payload
            
            # Store for decision
            self.runtime.pending_proposals[pid] = proposal_data
            
            # Process decision asynchronously
            asyncio.create_task(self._process_decision(pid, proposal_data))
        
        await self.bus.consume(
            Topics.ALPHA_PROPOSALS,
            Topics.CG_BETA,
            f"beta-proposal-{uuid.uuid4().hex[:6]}",
            handle_proposal,
        )
    
    async def _process_decision(self, pid: str, proposal_data: dict) -> None:
        """Process decision: Dolphin -> Council -> JEV -> Commander."""
        try:
            proposal_dict = proposal_data.get("proposal", {})
            
            # Reconstruct Proposal
            proposal = Proposal(
                scout=proposal_dict.get("scout", "rulebook"),
                side=proposal_dict.get("side", "BUY"),
                symbol=proposal_dict.get("symbol", self.cfg.symbol),
                entry=proposal_dict.get("entry", 0),
                stop=proposal_dict.get("stop", 0),
                target=proposal_dict.get("target", 0),
                rationale=proposal_dict.get("rationale", ""),
                confidence=proposal_dict.get("confidence", 0.5),
            )
            
            # 1. Dolphin Veto (immune layer)
            dolphin_ok, dolphin_reason = self.dolphin.review(proposal)
            if not dolphin_ok:
                await self._publish_verdict(pid, False, 0.0, f"Dolphin veto: {dolphin_reason}", [])
                return
            
            # 2. Council Debate
            votes = self.council.debate(proposal)
            
            # 3. JEV Arbitration
            risk_mult, jev_note = self.jev.arbitrate(proposal, votes)
            
            # 4. Commander Decision
            decision = self.commander.decide(proposal, votes, risk_mult, hibernation=self.crisis.hibernating)
            
            # 5. Publish Verdict
            await self._publish_verdict(
                pid=pid,
                approved=decision.approved,
                risk_multiplier=risk_mult if decision.approved else 0.0,
                reason=decision.reason,
                council_votes=[asdict(v) for v in votes],
                jev_note=jev_note,
            )
            
        except Exception as e:
            print(f"[Beta] Decision error for {pid}: {e}")
            if self.sys_producer:
                await self.sys_producer.emit(EventType.ERROR, {"pid": pid, "error": str(e)}, Severity.HIGH)
            await self._publish_verdict(pid, False, 0.0, f"Decision error: {e}", [])
        finally:
            # Cleanup
            if pid in self.runtime.pending_proposals:
                del self.runtime.pending_proposals[pid]
    
    async def _publish_verdict(self, pid: str, approved: bool, risk_multiplier: float, 
                               reason: str, council_votes: list, jev_note: str = "") -> None:
        """Publish Verdict to Message Bus."""
        if not self.producer:
            return
        
        await self.producer.publish_verdict(
            pid=pid,
            approved=approved,
            risk_multiplier=risk_multiplier,
            reason=reason,
            council_votes=council_votes,
            jev_note=jev_note,
        )
        
        if self.sys_producer:
            await self.sys_producer.emit(EventType.INFO, {
                "pid": pid,
                "approved": approved,
                "risk_multiplier": risk_multiplier,
                "reason": reason,
            })
    
    # ============================================================
    #  Daily Maintenance Loop (Autonomous)
    # ============================================================
    
    async def _daily_maintenance_loop(self) -> None:
        """Daily maintenance loop — runs at 00:00 UTC."""
        while self.running:
            now = time.time()
            import datetime
            utc_now = datetime.datetime.utcnow()
            next_midnight = (utc_now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            wait_seconds = (next_midnight - utc_now).total_seconds()
            
            await asyncio.sleep(wait_seconds)
            
            if not self.running:
                break
            
            await self._run_daily_maintenance()
    
    async def _run_daily_maintenance(self) -> None:
        """Run all autonomous daily tasks."""
        print("[Beta] Starting daily maintenance...")
        
        try:
            # 1. ConfigGuard: Apply pending changes
            if self.config_guard:
                results = await self.config_guard.apply_pending_at_rollover()
                print(f"[Beta] ConfigGuard applied {len(results)} changes")
                for r in results:
                    if not r["success"]:
                        print(f"[Beta] Config change failed: {r['key']} - {r['message']}")
            
            # 2. Strategy Bank: Daily maintenance (retire/promote)
            self.bank.daily_maintenance()
            
            # 3. Researcher: Generate new candidates
            candidates = await self.researcher.generate_candidates(self.cfg.research_candidates)
            print(f"[Beta] Generated {len(candidates)} new strategy candidates")
            
            # 4. Backtester: Validate candidates
            validated = []
            for cand in candidates:
                result = await self._validate_candidate(cand)
                if result:
                    validated.append(result)
            
            print(f"[Beta] {len(validated)} candidates passed backtest validation")
            
            # 5. Ministry: Submit and vote
            for v in validated:
                await self._submit_to_ministry(v)
            
            # 6. Deploy approved to Bank (Paper mode)
            await self._deploy_approved_strategies()
            
            # 7. Legal: Daily scan
            alerts = self.legal.scan()
            if alerts:
                print(f"[Beta] Legal alerts: {len(alerts)}")
            
            # 8. Save state snapshot
            await self.state_store.daily_snapshot()
            
            if self.sys_producer:
                await self.sys_producer.emit(EventType.DAILY_ROLLOVER, {
                    "strategies_retired": self.bank.get_retired_count(),
                    "strategies_promoted": self.bank.get_promoted_count(),
                    "candidates_tested": len(candidates),
                    "candidates_validated": len(validated),
                })
            
            print("[Beta] Daily maintenance complete")
            
        except Exception as e:
            print(f"[Beta] Daily maintenance error: {e}")
            if self.sys_producer:
                await self.sys_producer.emit(EventType.ERROR, {"error": str(e)}, Severity.HIGH)
    
    async def _validate_candidate(self, candidate: dict) -> Optional[dict]:
        """Validate candidate with backtest."""
        try:
            result = self.backtester.run(
                symbol=candidate.get("symbol", self.cfg.symbol),
                months=12,
                balance=self.cfg.balance,
            )
            
            # Criteria for promotion
            if (result.trades >= self.cfg.promote_min_trades and
                result.expectancy >= self.cfg.promote_min_expectancy and
                result.profit_factor >= self.cfg.promote_min_profit_factor):
                
                return {
                    "candidate": candidate,
                    "backtest": result.to_dict(),
                }
        except Exception as e:
            print(f"[Beta] Backtest error for {candidate}: {e}")
        
        return None
    
    async def _submit_to_ministry(self, validated: dict) -> None:
        """Submit validated strategy to Ministry for voting."""
        candidate = validated["candidate"]
        bt = validated["backtest"]
        
        update_id = f"strat-{candidate['kind']}-{int(time.time())}"
        title = f"استراتژی {candidate['kind']}: {candidate.get('name', 'unnamed')}"
        
        decision = self.ministry.submit_update(update_id, title)
        
        # Auto-vote from 3 oversight sources (simulated)
        sources = ["src-oversight-1", "src-oversight-2", "src-oversight-3"]
        for src in sources:
            # Vote logic: if expectancy > 0.1 and profit_factor > 1.2 -> approve
            approve = bt.get("expectancy", 0) > 0.1 and bt.get("profit_factor", 0) > 1.2
            reason = f"Expectancy: {bt.get('expectancy', 0):.3f}, PF: {bt.get('profit_factor', 0):.2f}"
            self.ministry.cast_vote(update_id, src, approve, reason)
        
        # Deploy if approved
        if decision.approved:
            self.ministry.deploy_paper_mode(update_id)
    
    async def _deploy_approved_strategies(self) -> None:
        """Deploy approved strategies to Bank."""
        for decision in self.ministry.decisions:
            if decision.approved and decision.paper_mode_deployed:
                # Strategy already in Bank (added by researcher)
                # Here we just activate it
                for strat in self.bank.all():
                    if strat.kind == decision.update_id.split("-")[1] and strat.status == "paper":
                        self.bank.activate(strat.id)
                        print(f"[Beta] Activated strategy: {strat.name}")
    
    # ============================================================
    #  Standalone Interface (for Alpha in standalone mode)
    # ============================================================
    
    async def decide(self, proposal_data: dict) -> Any:
        """Interface for Alpha in standalone mode."""
        pid = proposal_data.get("pid", f"dec-{int(time.time()*1000)}")
        
        proposal_dict = proposal_data.get("proposal", {})
        proposal = Proposal(
            scout=proposal_dict.get("scout", "rulebook"),
            side=proposal_dict.get("side", "BUY"),
            symbol=proposal_dict.get("symbol", self.cfg.symbol),
            entry=proposal_dict.get("entry", 0),
            stop=proposal_dict.get("stop", 0),
            target=proposal_dict.get("target", 0),
            rationale=proposal_dict.get("rationale", ""),
            confidence=proposal_dict.get("confidence", 0.5),
        )
        
        # Dolphin
        dolphin_ok, dolphin_reason = self.dolphin.review(proposal)
        if not dolphin_ok:
            return type('Verdict', (), {
                'approved': False, 'risk_multiplier': 0.0,
                'reason': f"Dolphin veto: {dolphin_reason}",
                'pid': pid, 'timestamp': time.time()
            })()
        
        # Council
        votes = self.council.debate(proposal)
        
        # JEV
        risk_mult, jev_note = self.jev.arbitrate(proposal, votes)
        
        # Commander
        decision = self.commander.decide(proposal, votes, risk_mult, hibernation=self.crisis.hibernating)
        
        return type('Verdict', (), {
            'approved': decision.approved,
            'risk_multiplier': risk_mult if decision.approved else 0.0,
            'reason': decision.reason,
            'pid': pid,
            'timestamp': time.time(),
            'council_votes': [asdict(v) for v in votes],
            'jev_note': jev_note,
        })()
    
    # ============================================================
    #  AI-Enhanced Regime Classification
    # ============================================================
    
    async def classify_regime_ai(self, candles: list, mark: float) -> str:
        """Classify regime with AI (fallback to RuleBased)."""
        return await classify_regime(self.ai_gateway, candles, mark)


# ============================================================
#  Entry Point
# ============================================================

async def main_beta(mode: str = "distributed") -> None:
    """Entry point for Core Beta."""
    cfg = LiveConfig.from_env()
    cfg.ensure_dirs()
    
    if mode == "distributed":
        state_store = StateStore(cfg)
    else:
        from blackbird.v3.live.state_store import InMemoryStateStore
        state_store = InMemoryStateStore(cfg)
    
    beta = CoreBeta(cfg, state_store, mode=mode)
    await beta.initialize()
    
    try:
        await beta.run()
    except KeyboardInterrupt:
        print("[Beta] Interrupted")
    finally:
        await beta.shutdown()


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "distributed"
    asyncio.run(main_beta(mode))