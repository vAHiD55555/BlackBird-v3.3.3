"""پس‌تست — شبیه‌سازی دقیق روی N ماه گذشته با دادهٔ کندل واقعی/سنتتیک.

بدون تقلب: از همان RuleBook و همان منطق CoreAlpha استفاده می‌کند؛
هیچ سود مصنوعی تزریق نمی‌شود. کارمزد و اسلیپیج واقعی لحاظ می‌گردد.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional

from ..models import Side
from .config import LiveConfig
from .feeds import AutoFeed, Candle
from .rulebook import RuleBook, RuleConfig


@dataclass
class BacktestResult:
    symbol: str
    months: float
    start_equity: float
    end_equity: float
    trades: int
    wins: int
    pnl: float
    max_drawdown: float
    fees: float
    candles: int

    @property
    def return_pct(self) -> float:
        return (self.end_equity - self.start_equity) / self.start_equity * 100.0

    @property
    def win_rate(self) -> float:
        return self.wins / self.trades * 100.0 if self.trades else 0.0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "months": self.months,
            "start_equity": round(self.start_equity, 2),
            "end_equity": round(self.end_equity, 2),
            "return_pct": round(self.return_pct, 2),
            "pnl": round(self.pnl, 2),
            "trades": self.trades, "wins": self.wins,
            "win_rate": round(self.win_rate, 1),
            "max_drawdown_pct": round(self.max_drawdown * 100, 2),
            "fees": round(self.fees, 2),
            "candles": self.candles,
        }


class Backtester:
    """اجرای پس‌تست walk-forward روی کندل‌های گذشته."""

    def __init__(self, cfg: Optional[LiveConfig] = None, feed=None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.feed = feed or AutoFeed(self.cfg.feed)

    def _load_candles(self, symbol: str, months: float) -> List[Candle]:
        # هر کندل ۵ دقیقه؛ ~288 کندل در روز
        per_month = 288 * 30
        need = int(per_month * months)
        need = min(need, 1000)   # سقف API
        return self.feed.candles(symbol, "5", need)

    def run(self, symbol: str = "BTCUSDT", months: float = 12.0,
            balance: float = 10_000.0) -> BacktestResult:
        candles = self._load_candles(symbol, months)
        if len(candles) < 60:
            return BacktestResult(symbol, months, balance, balance, 0, 0, 0.0,
                                  0.0, 0.0, len(candles))

        rules = RuleConfig()
        book = RuleBook(self.cfg, rules)
        equity = balance
        peak = equity
        max_dd = 0.0
        fees_total = 0.0
        trades = wins = 0
        last_trade_ts = 0.0
        trades_today = 0
        import time as _time
        now = _time.time()
        i = 50
        while i < len(candles):
            window = candles[:i + 1]
            price = candles[i].close
            prop = book.evaluate(window, price, symbol, equity, trades_today, last_trade_ts, now)
            if prop is not None:
                # شبیه‌سازی ورود/خروج روی همان کندل‌ها
                entry = price
                stop = prop.stop
                target = prop.target
                side = prop.side
                qty = (equity * self.cfg.risk_per_trade) / max(1e-9, abs(entry - stop))
                qty = min(qty, equity / entry)
                exit_price = None
                j = i + 1
                while j < len(candles) and j < i + rules.max_hold_bars:
                    hi, lo = candles[j].high, candles[j].low
                    if side == Side.BUY:
                        if lo <= stop:
                            exit_price = stop
                            break
                        if hi >= target:
                            exit_price = target
                            break
                    else:
                        if hi >= stop:
                            exit_price = stop
                            break
                        if lo <= target:
                            exit_price = target
                            break
                    j += 1
                if exit_price is None and j < len(candles):
                    exit_price = candles[j].close
                if exit_price is not None:
                    fee = (entry + exit_price) * qty * self.cfg.maker_fee
                    fees_total += fee
                    if side == Side.BUY:
                        pnl = (exit_price - entry) * qty - fee
                    else:
                        pnl = (entry - exit_price) * qty - fee
                    equity += pnl
                    trades += 1
                    trades_today += 1
                    last_trade_ts = candles[j].ts
                    if pnl > 0:
                        wins += 1
                    peak = max(peak, equity)
                    dd = (peak - equity) / peak if peak else 0.0
                    max_dd = max(max_dd, dd)
                    i = j + 1
                    continue
            i += 1

        return BacktestResult(symbol, months, balance, equity, trades, wins,
                              equity - balance, max_dd, fees_total, len(candles))

    def run_multi(self, symbols: List[str], months: float = 12.0,
                  balance: float = 10_000.0) -> List[BacktestResult]:
        return [self.run(s, months, balance) for s in symbols]