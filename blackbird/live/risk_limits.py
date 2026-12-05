"""محدودیت‌های سخت ریسک."""

from __future__ import annotations

from dataclasses import dataclass

MAX_DAILY_LOSS_PCT = 0.04
MAX_TRADES_PER_DAY = 30
MAX_CONSECUTIVE_LOSSES = 4
COOLDOWN_AFTER_LOSS_MS = 600_000
KILL_SWITCH_DRAWDOWN_PCT = 0.12
MAX_OPEN_POSITIONS = 8
MAX_SYMBOL_EXPOSURE_PCT = 0.25
MAX_NET_EXPOSURE_PCT = 0.70
MIN_NOTIONAL_USD = 15.0
MAKER_FEE_BPS = 2.0
TAKER_FEE_BPS = 5.0
STALE_PRICE_MS = 20_000
INDEPENDENT_WITNESS_MAX_DIVERGENCE_BPS = 35.0


@dataclass
class RiskLimits:
    max_daily_loss_pct: float = MAX_DAILY_LOSS_PCT
    max_trades_per_day: int = MAX_TRADES_PER_DAY
    max_consecutive_losses: int = MAX_CONSECUTIVE_LOSSES
    cooldown_after_loss_ms: int = COOLDOWN_AFTER_LOSS_MS
    kill_switch_drawdown_pct: float = KILL_SWITCH_DRAWDOWN_PCT
    max_open_positions: int = MAX_OPEN_POSITIONS
    max_symbol_exposure_pct: float = MAX_SYMBOL_EXPOSURE_PCT
    max_net_exposure_pct: float = MAX_NET_EXPOSURE_PCT
    min_notional_usd: float = MIN_NOTIONAL_USD
    maker_fee_bps: float = MAKER_FEE_BPS
    taker_fee_bps: float = TAKER_FEE_BPS
    stale_price_ms: int = STALE_PRICE_MS
    independent_witness_max_divergence_bps: float = INDEPENDENT_WITNESS_MAX_DIVERGENCE_BPS

    @classmethod
    def from_account(cls, account) -> "RiskLimits":
        rl = cls()
        if hasattr(account, "daily_loss_limit"):
            rl.max_daily_loss_pct = account.daily_loss_limit
        if hasattr(account, "total_loss_limit"):
            rl.kill_switch_drawdown_pct = account.total_loss_limit
        return rl

    def check_daily_loss(self, start_of_day_equity: float, equity: float) -> bool:
        loss_pct = (start_of_day_equity - equity) / max(1e-9, start_of_day_equity)
        return loss_pct >= self.max_daily_loss_pct

    def check_drawdown(self, peak_equity: float, equity: float) -> bool:
        dd_pct = (peak_equity - equity) / max(1e-9, peak_equity)
        return dd_pct >= self.kill_switch_drawdown_pct

    def check_position_size(self, qty: float, price: float, equity: float) -> bool:
        notional = qty * price
        if notional < self.min_notional_usd:
            return False
        if qty > equity * self.max_symbol_exposure_pct / max(1e-9, price):
            return False
        return True


def evaluate_staleness(ts: float, now: float = None) -> bool:
    import time
    if now is None:
        now = time.time()
    return (now - ts) * 1000 > STALE_PRICE_MS
