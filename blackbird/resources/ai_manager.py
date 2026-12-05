"""مجرای هوش مصنوعی — برنامه‌ریز → انتخاب مدل → محاسبه هزینه → اجرا (یا قاعده‌محور)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class AIResult:
    used_ai: bool
    model_id: str
    model_name: str
    provider: str
    output: str
    cost_usd: float
    within_free_tier: bool
    reason: str

    def to_dict(self) -> dict:
        return {
            "used_ai": self.used_ai,
            "model_id": self.model_id,
            "model_name": self.model_name,
            "provider": self.provider,
            "output": self.output,
            "cost_usd": self.cost_usd,
            "within_free_tier": self.within_free_tier,
            "reason": self.reason,
        }


class AIManager:
    """ orchestrator: TaskPlanner → ModelSelector → CostCalculator → اجرا """

    def __init__(self) -> None:
        from .task_planner import TaskPlanner
        from .model_selector import ModelSelector
        from .cost_calculator import CostCalculator
        self.planner = TaskPlanner()
        self.selector = ModelSelector()
        self.cost = CostCalculator()

    def handle(self, task_text: str, context: Optional[dict] = None) -> AIResult:
        spec = self.planner.plan(task_text, context)

        # اگر نیازی به AI نیست → قاعده‌محور
        if not spec.needs_ai:
            out = self._rule_based_fallback(spec)
            return AIResult(
                used_ai=False, model_id="local-rule", model_name="قاعده‌محور",
                provider="local", output=out, cost_usd=0.0,
                within_free_tier=True, reason="بدون مدل AI (قاعده‌محور)",
            )

        # انتخاب مدل رایگان مناسب
        pick = self.selector.select(
            features=spec.ai_features,
            min_context=spec.min_context_window,
            max_cost_usd=spec.max_cost_per_call_usd,
        )
        if pick is None:
            # هیچ مدل رایگان مناسبی نیست → قاعده‌محور
            out = self._rule_based_fallback(spec)
            return AIResult(
                used_ai=False, model_id="local-rule", model_name="قاعده‌محور",
                provider="local", output=out, cost_usd=0.0,
                within_free_tier=True, reason="هیچ مدل رایگان مناسبی یافت نشد",
            )

        # تخمین هزینه
        est = self.cost.estimate(
            model_cost_per_1k=pick.model.cost_per_1k_tokens_usd,
            tokens_in=len(spec.text.split()) * 2,
            tokens_out=200,
            model_id=pick.model.id,
        )
        if not est.recommended:
            out = self._rule_based_fallback(spec)
            return AIResult(
                used_ai=False, model_id="local-rule", model_name="قاعده‌محور",
                provider="local", output=out, cost_usd=0.0,
                within_free_tier=True, reason=est.reason + " → قاعده‌محور",
            )

        # اجرا (در این نسخه محاکاة شده؛ در لایو فراخوانی واقعی API می‌شود)
        self.cost.record(pick.model.id, est.tokens_in, est.tokens_out, est.cost_usd)
        out = f"[نمونه خروجی مدل {pick.model.name}] کار '{spec.text[:60]}...' در domen {spec.domain.value} انجام شد."
        return AIResult(
            used_ai=True, model_id=pick.model.id, model_name=pick.model.name,
            provider=pick.model.provider, output=out, cost_usd=est.cost_usd,
            within_free_tier=est.within_free_tier, reason=est.reason,
        )

    def _rule_based_fallback(self, spec) -> str:
        return f"[قاعده‌محور] کار در domen {spec.domain.value} بدون مدل AI انجام شد."

    def snapshot(self) -> dict:
        return {
            "planner": self.planner.snapshot(),
            "selector": self.selector.snapshot(),
            "cost": self.cost.snapshot(),
        }