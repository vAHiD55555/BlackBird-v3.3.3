"""Core Gamma v3 — Immune: Dolphin Veto, Witness, Auditor, Lawyer, IDS.

Separate process — final approval and veto before execution.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

from blackbird.v3.constitutional import (
    CoreName, Topics, EventType, Severity, RiskLimits
)
from blackbird.live.config import LiveConfig
from blackbird.v3.live.message_bus import (
    MessageBus, GammaProducer, SystemProducer, create_message_bus
)
from blackbird.v3.live.state_store import StateStore, GammaState, InMemoryStateStore
from blackbird.v3.live.plugins import PluginRegistry
from blackbird.immune.dolphin import Dolphin
from blackbird.immune.witness import Witness
from blackbird.immune.auditors import Auditor, Lawyer
from blackbird.security.ids import IntrusionDetector
from blackbird.security.shield import DigitalShield
from blackbird.ministry.integration import NanDarkLawyer
from blackbird.models import Proposal, Order, Side, AuditReport
from blackbird.cognitive.angrybird import AngryBird


# ============================================================
#  Core Gamma Runtime State
# ============================================================

@dataclass
class GammaRuntime:
    state: GammaState
    pending_proposals: dict[str, dict] = None  # pid -> proposal_data for veto
    cycles: int = 0
    errors: int = 0
    
    def __post_init__(self):
        if self.pending_proposals is None:
            self.pending_proposals = {}


# ============================================================
#  Core Gamma Main Class
# ============================================================

class CoreGamma:
    """Core Gamma — Safety layer, veto, oversight."""
    
    def __init__(self, cfg: LiveConfig, state_store: StateStore, mode: str = "distributed"):
        self.cfg = cfg
        self.mode = mode
        self.state_store = state_store
        self.runtime: Optional[GammaRuntime] = None
        
        # Immune components
        self.dolphin = Dolphin()
        self.witness = Witness()
        self.auditor = Auditor()
        self.lawyer = Lawyer()
        
        # Security
        self.ids = IntrusionDetector()
        self.shield = DigitalShield(cfg)
        
        # NanDark Lawyer
        self.nan_dark_lawyer = NanDarkLawyer()
        
        # AngryBird (for anomaly detection)
        self.angry_bird = AngryBird()
        
        # Message Bus
        self.bus: Optional[MessageBus] = None
        self.producer: Optional[GammaProducer] = None
        self.sys_producer: Optional[SystemProducer] = None
        
        # Plugin Registry
        self.plugins = None
        
        # Control
        self.running = False
        self._shutdown_event = asyncio.Event()
    
    async def initialize(self) -> None:
        """Initialize."""
        # Load persisted state
        recovered = await self.state_store.load_gamma_state()
        if recovered:
            self.runtime = GammaRuntime(state=recovered)
            print(f"[Gamma] Recovered state: {len(recovered.vetoes)} vetoes, {len(recovered.audits)} audits")
        else:
            self.runtime = GammaRuntime(state=GammaState())
            print("[Gamma] Fresh start")
        
        # Message Bus
        if self.mode == "distributed":
            self.bus = await create_message_bus(self.cfg)
            self.producer = GammaProducer(self.bus)
            self.sys_producer = SystemProducer(self.bus, CoreName.GAMMA)
            await self.sys_producer.emit(EventType.STARTUP, {"mode": self.mode})
        
        # Plugin Registry
        self.plugins = PluginRegistry(self.cfg, self.state_store, CoreName.GAMMA)
        self.plugins.load_all()
    
    async def shutdown(self) -> None:
        """Clean shutdown."""
        self.running = False
        self._shutdown_event.set()
        
        if self.runtime and self.state_store:
            await self.state_store.save_gamma_state(self.runtime.state)
        
        if self.mode == "distributed" and self.sys_producer:
            await self.sys_producer.emit(EventType.SHUTDOWN, {"cycles": self.runtime.cycles})
            await self.bus.disconnect()
        
        print("[Gamma] Shutdown complete")
    
    # ============================================================
    #  Main Loop (Distributed)
    # ============================================================
    
    async def run(self) -> None:
        """Main Gamma loop."""
        self.running = True
        
        if self.mode == "distributed":
            await asyncio.gather(
                self._consume_proposals_for_veto(),
                self._consume_orders_for_audit(),
                self._security_monitoring_loop(),
            )
        else:
            pass  # Standalone: passive
    
    async def _consume_proposals_for_veto(self) -> None:
        """Consume proposals from Alpha for veto."""
        if not self.bus:
            return
        
        async def handle_proposal(envelope):
            pid = envelope.payload.get("pid")
            proposal_data = envelope.payload
            
            # Store for veto processing
            self.runtime.pending_proposals[pid] = proposal_data
            
            # Process veto asynchronously
            asyncio.create_task(self._process_veto(pid, proposal_data))
        
        await self.bus.consume(
            Topics.ALPHA_PROPOSALS,
            Topics.CG_GAMMA,
            f"gamma-proposal-{uuid.uuid4().hex[:6]}",
            handle_proposal,
        )
    
    async def _process_veto(self, pid: str, proposal_data: dict) -> None:
        """Process veto: Dolphin + Witness + Auditor + Lawyer."""
        try:
            proposal_dict = proposal_data.get("proposal", {})
            
            # Reconstruct Proposal
            proposal = Proposal(
                scout=proposal_dict.get("scout", "rulebook"),
                side=Side(proposal_dict.get("side", "BUY")),
                symbol=proposal_dict.get("symbol", self.cfg.symbol),
                entry=proposal_dict.get("entry", 0),
                stop=proposal_dict.get("stop", 0),
                target=proposal_dict.get("target", 0),
                rationale=proposal_dict.get("rationale", ""),
                confidence=proposal_dict.get("confidence", 0.5),
            )
            
            checks = {}
            details = {}
            all_ok = True
            veto_reasons = []
            
            # 1. Dolphin Veto
            dolphin_ok, dolphin_reason = self.dolphin.review(proposal)
            checks["dolphin"] = dolphin_ok
            details["dolphin_reason"] = dolphin_reason
            if not dolphin_ok:
                all_ok = False
                veto_reasons.append(f"Dolphin: {dolphin_reason}")
            
            # 2. Witness Verification (Cross-exchange price check)
            witness_ok = await self._verify_witness(proposal)
            checks["witness"] = witness_ok
            if not witness_ok:
                all_ok = False
                veto_reasons.append("Witness: Price divergence exceeded threshold")
            
            # 3. Auditor
            audit_reports = self._audit_proposal(proposal, proposal_data)
            checks["auditor"] = all(r.ok for r in audit_reports)
            details["auditor_reports"] = [r.to_dict() for r in audit_reports]
            if not checks["auditor"]:
                all_ok = False
                veto_reasons.append("Auditor: Failed audit checks")
            
            # 4. Lawyer
            lawyer_ok, lawyer_verdict, lawyer_reason = self._lawyer_review(proposal, proposal_data)
            checks["lawyer"] = lawyer_ok
            details["lawyer_verdict"] = lawyer_verdict
            details["lawyer_reason"] = lawyer_reason
            if not lawyer_ok:
                all_ok = False
                veto_reasons.append(f"Lawyer: {lawyer_reason}")
            
            # 5. AngryBird Anomaly Detection
            angry_ok = self._angry_bird_check(proposal, proposal_data)
            checks["angrybird"] = angry_ok
            if not angry_ok:
                all_ok = False
                veto_reasons.append("AngryBird: Anomalous pattern detected")
            
            # Compile final verdict
            allow = all_ok
            reason = "All checks passed" if allow else " | ".join(veto_reasons)
            
            # Publish Veto
            await self._publish_veto(pid, allow, reason, checks, details)
            
            # NanDark Lawyer Report
            await self._generate_lawyer_report(pid, proposal, proposal_data, allow, lawyer_verdict, lawyer_reason)
            
        except Exception as e:
            print(f"[Gamma] Veto error for {pid}: {e}")
            if self.sys_producer:
                await self.sys_producer.emit(EventType.ERROR, {"pid": pid, "error": str(e)}, Severity.HIGH)
            # Fail-safe: veto on error
            await self._publish_veto(pid, False, f"Veto processing error: {e}", {}, {})
        finally:
            if pid in self.runtime.pending_proposals:
                del self.runtime.pending_proposals[pid]
    
    async def _verify_witness(self, proposal: Proposal) -> bool:
        """Verify price via Witness (cross-exchange)."""
        try:
            if not self.cfg.witness_enabled:
                return True  # Skip if disabled
            
            # Get reference price
            ref_price = self.witness.price(proposal.symbol)
            if not ref_price:
                return True  # No reference available, skip
            
            ref = ref_price.get("price", 0)
            if ref <= 0:
                return True
            
            local = proposal.entry
            divergence_bps = abs((local - ref) / ref) * 10000
            
            max_div = self.cfg.witness_max_divergence_bps
            return divergence_bps <= max_div
        except Exception:
            return True  # Fail-open for witness
    
    def _audit_proposal(self, proposal: Proposal, proposal_data: dict) -> list[AuditReport]:
        """Audit proposal."""
        reports = []
        
        # Risk fraction audit
        risk_fraction = self.cfg.risk_per_trade * proposal_data.get("risk_multiplier", 1.0)
        reports.append(self.auditor.audit(Order(
            symbol=proposal.symbol,
            side=proposal.side,
            quantity=0,  # Not sized yet
            price=proposal.entry,
        )))
        
        # Lawyer check
        reports.append(self.lawyer.check(Order(
            symbol=proposal.symbol,
            side=proposal.side,
            quantity=0,
            price=proposal.entry,
        ), risk_fraction))
        
        return reports
    
    def _lawyer_review(self, proposal: Proposal, proposal_data: dict) -> tuple[bool, str, str]:
        """Lawyer review."""
        risk_fraction = self.cfg.risk_per_trade * proposal_data.get("risk_multiplier", 1.0)
        
        # Lawyer checks
        order = Order(
            symbol=proposal.symbol,
            side=proposal.side,
            quantity=proposal_data.get("quantity", 0) or 1,  # placeholder
            price=proposal.entry,
        )
        
        lawyer_report = self.lawyer.check(order, risk_fraction)
        
        if lawyer_report.ok:
            return True, "compliant", lawyer_report.detail
        else:
            return False, lawyer_report.severity, lawyer_report.detail
    
    def _angry_bird_check(self, proposal: Proposal, proposal_data: dict) -> bool:
        """AngryBird anomaly check."""
        # If AngryBird is mature and has voting right
        if self.angry_bird.mature and self.angry_bird.voting_right:
            # AngryBird prediction
            from blackbird.market import MarketData
            market_data = MarketData(
                symbol=proposal.symbol,
                price=proposal.entry,
                vwap=proposal.entry,
                trend="up" if proposal.side == Side.BUY else "down",
            )
            ab_proposal = self.angry_bird.predict(market_data)
            if ab_proposal and ab_proposal.side != proposal.side:
                return False  # Anomaly: AngryBird predicts opposite
        return True
    
    async def _publish_veto(self, pid: str, allow: bool, reason: str, 
                            checks: dict, details: dict) -> None:
        """Publish Veto to Message Bus."""
        if not self.producer:
            return
        
        await self.producer.publish_veto(
            pid=pid,
            allow=allow,
            reason=reason,
            checks=checks,
            details=details,
        )
        
        # Store for history
        self.runtime.state.vetoes.append({
            "pid": pid,
            "allow": allow,
            "reason": reason,
            "checks": checks,
            "timestamp": time.time(),
        })
        
        if self.sys_producer:
            await self.sys_producer.emit(
                EventType.INFO if allow else EventType.WARNING,
                {
                    "pid": pid,
                    "allow": allow,
                    "reason": reason,
                    "checks": checks,
                },
                Severity.LOW if allow else Severity.MEDIUM
            )
    
    async def _generate_lawyer_report(self, pid: str, proposal: Proposal, 
                                       proposal_data: dict, allow: bool,
                                       lawyer_verdict: str, lawyer_reason: str) -> None:
        """Generate NanDark Lawyer report."""
        # Estimate notional
        notional = proposal_data.get("quantity", 0) * proposal.entry
        
        report = self.nan_dark_lawyer.generate_report(
            report_type="trade",
            symbol=proposal.symbol,
            notional_usd=notional,
            pnl_usd=0,  # Pre-execution
            pnl_pct=0,
            decision="approved" if allow else "vetoed",
            consensus_ratio=0.77,  # placeholder
            lawyer_verdict=lawyer_verdict,
            lawyer_reason=lawyer_reason,
        )
        
        self.runtime.state.lawyer_reports.append(report.__dict__)
    
    async def _consume_orders_for_audit(self) -> None:
        """Consume orders from Alpha for post-execution audit."""
        if not self.bus:
            return
        
        async def handle_order(envelope):
            pid = envelope.payload.get("pid")
            order_data = envelope.payload.get("order", {})
            
            # Audit after execution
            order = Order(
                symbol=order_data.get("symbol", self.cfg.symbol),
                side=Side(order_data.get("side", "BUY")),
                quantity=order_data.get("quantity", 0),
                price=order_data.get("price", 0),
            )
            
            risk_mult = envelope.payload.get("risk_multiplier", 1.0)
            risk_fraction = self.cfg.risk_per_trade * risk_mult
            
            reports = [
                self.auditor.audit(order),
                self.lawyer.check(order, risk_fraction),
            ]
            
            self.runtime.state.audits.extend([r.to_dict() for r in reports])
            
            if self.sys_producer:
                await self.sys_producer.emit(EventType.INFO, {
                    "pid": pid,
                    "audits": [r.to_dict() for r in reports],
                })
        
        await self.bus.consume(
            Topics.ALPHA_ORDERS,
            Topics.CG_GAMMA,
            f"gamma-order-{uuid.uuid4().hex[:6]}",
            handle_order,
        )
    
    async def _security_monitoring_loop(self) -> None:
        """Security monitoring loop (IDS, Shield)."""
        while self.running:
            try:
                # In real mode: monitor network traffic, logs, etc.
                # Here simulation: check IDS events
                ids_snapshot = self.ids.snapshot()
                if ids_snapshot.get("stats", {}).get("blocked", 0) > 0:
                    if self.sys_producer:
                        await self.sys_producer.emit(EventType.WARNING, {
                            "source": "ids",
                            "blocked": ids_snapshot["stats"]["blocked"],
                            "quarantined": len(ids_snapshot.get("quarantined_ips", [])),
                        }, Severity.MEDIUM)
                
                shield_health = self.shield.health()
                if not shield_health.get("healthy", True):
                    if self.sys_producer:
                        await self.sys_producer.emit(EventType.WARNING, {
                            "source": "shield",
                            "threat_level": shield_health.get("threat_level"),
                        }, Severity.HIGH)
                
                await asyncio.sleep(30)  # Every 30 seconds
            except Exception as e:
                print(f"[Gamma] Security monitoring error: {e}")
                await asyncio.sleep(30)
    
    # ============================================================
    #  Standalone Interface
    # ============================================================
    
    async def verify(self, proposal_data: dict) -> Any:
        """Interface for Alpha in standalone mode."""
        pid = proposal_data.get("pid", f"veto-{int(time.time()*1000)}")
        
        proposal_dict = proposal_data.get("proposal", {})
        proposal = Proposal(
            scout=proposal_dict.get("scout", "rulebook"),
            side=Side(proposal_dict.get("side", "BUY")),
            symbol=proposal_dict.get("symbol", self.cfg.symbol),
            entry=proposal_dict.get("entry", 0),
            stop=proposal_dict.get("stop", 0),
            target=proposal_dict.get("target", 0),
            rationale=proposal_dict.get("rationale", ""),
            confidence=proposal_dict.get("confidence", 0.5),
        )
        
        # Run all checks
        checks = {}
        all_ok = True
        veto_reasons = []
        
        # Dolphin
        dolphin_ok, dolphin_reason = self.dolphin.review(proposal)
        checks["dolphin"] = dolphin_ok
        if not dolphin_ok:
            all_ok = False
            veto_reasons.append(f"Dolphin: {dolphin_reason}")
        
        # Witness
        witness_ok = await self._verify_witness(proposal)
        checks["witness"] = witness_ok
        if not witness_ok:
            all_ok = False
            veto_reasons.append("Witness: Price divergence")
        
        # Auditor + Lawyer
        risk_fraction = self.cfg.risk_per_trade * proposal_data.get("risk_multiplier", 1.0)
        order = Order(
            symbol=proposal.symbol,
            side=proposal.side,
            quantity=proposal_data.get("quantity", 0) or 1,
            price=proposal.entry,
        )
        
        audit_reports = [self.auditor.audit(order), self.lawyer.check(order, risk_fraction)]
        checks["auditor"] = all(r.ok for r in audit_reports)
        if not checks["auditor"]:
            all_ok = False
            veto_reasons.append("Auditor/Lawyer: Failed")
        
        # AngryBird
        angry_ok = self._angry_bird_check(proposal, proposal_data)
        checks["angrybird"] = angry_ok
        if not angry_ok:
            all_ok = False
            veto_reasons.append("AngryBird: Anomaly")
        
        return type('Veto', (), {
            'allow': all_ok,
            'reason': "All checks passed" if all_ok else " | ".join(veto_reasons),
            'checks': checks,
            'details': {},
            'pid': pid,
            'timestamp': time.time(),
        })()


# ============================================================
#  Entry Point
# ============================================================

async def main_gamma(mode: str = "distributed") -> None:
    """Entry point for Core Gamma."""
    cfg = LiveConfig.from_env()
    cfg.ensure_dirs()
    
    if mode == "distributed":
        state_store = StateStore(cfg)
    else:
        from blackbird.v3.live.state_store import InMemoryStateStore
        state_store = InMemoryStateStore(cfg)
    
    gamma = CoreGamma(cfg, state_store, mode=mode)
    await gamma.initialize()
    
    try:
        await gamma.run()
    except KeyboardInterrupt:
        print("[Gamma] Interrupted")
    finally:
        await gamma.shutdown()


if __name__ == "__main__":
    import sys
    mode = sys.argv[1] if len(sys.argv) > 1 else "distributed"
    asyncio.run(main_gamma(mode))