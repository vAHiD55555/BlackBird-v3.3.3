#!/usr/bin/env python3
"""موتور مشترک آزمایشگاه M3: دادهٔ واقعی، شبیه‌ساز معاملات، walk-forward، آمار.

قواعد ثابت (برای همهٔ فرضیه‌ها یکسان):
  * داده: آرشیو رسمی Binance Vision (klines + fundingRate). اگر نبود → شکست، نه سنتتیک.
  * خروج همیشه taker + اسلیپیج. ورود market → taker + اسلیپیج؛ ورود limit → maker
    و فقط اگر قیمت واقعاً لمس کند (حداکثر `fill_bars` کندل).
  * funding برای هر تسویهٔ ۸ ساعتی که پوزیشن باز باشد اعمال می‌شود (لانگ نرخ مثبت را می‌پردازد).
  * ریسک هر معامله ۰.۵٪ سرمایه، ثابت (بدون compounding) تا R بین فرضیه‌ها قابل‌مقایسه بماند.
  * محدودیت‌های kill-switch اعمال نمی‌شوند (آمار R را مخدوش می‌کنند) — در گزارش ذکر می‌شود.
  * walk-forward با فاصلهٔ purge بین IS و OOS تا نشتی نداشته باشیم.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import random
import statistics
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist
from typing import Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from blackbird.live.feeds import Candle          # noqa: E402
from blackbird.models import Side                # noqa: E402
from validate_m3 import load_candles             # noqa: E402

VISION = "https://data.binance.vision"
UA = "BlackBird-M3-lab/1.0"
CACHE = ROOT / "var" / "cache" / "m3lab"
REPORTS = ROOT / "reports"

IV_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
RISK_STAKE = 10_000.0 * 0.005          # ۵۰ دلار ریسک ثابت هر معامله
FUNDING_STEP_MS = 8 * 3_600_000        # تسویهٔ funding هر ۸ ساعت


# ---------------------------------------------------------------- داده
def _url(market: str, symbol: str, interval: str, y: int, m: int) -> str:
    if market == "funding":
        return (f"{VISION}/data/futures/um/monthly/fundingRate/{symbol}/"
                f"{symbol}-fundingRate-{y}-{m:02d}.zip")
    if market == "um":
        return (f"{VISION}/data/futures/um/monthly/klines/{symbol}/{interval}/"
                f"{symbol}-{interval}-{y}-{m:02d}.zip")
    return (f"{VISION}/data/spot/monthly/klines/{symbol}/{interval}/"
            f"{symbol}-{interval}-{y}-{m:02d}.zip")


def _months(start: Tuple[int, int], end: Tuple[int, int]):
    y, m = start
    while (y, m) <= end:
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1


def fetch(market: str, symbol: str, interval: str, start: Tuple[int, int],
          end: Tuple[int, int]) -> dict:
    d = CACHE / market / symbol / (interval or "funding")
    d.mkdir(parents=True, exist_ok=True)
    got = cached = 0
    missing = []
    for y, m in _months(start, end):
        name = (f"{symbol}-{interval}-{y}-{m:02d}.zip" if market != "funding"
                else f"{symbol}-fundingRate-{y}-{m:02d}.zip")
        dest = d / name
        if dest.exists() and dest.stat().st_size > 0:
            cached += 1
            continue
        try:
            req = urllib.request.Request(_url(market, symbol, interval, y, m),
                                         headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                blob = r.read()
        except urllib.error.HTTPError as exc:
            missing.append(f"{name}:HTTP{exc.code}")
            continue
        except Exception:
            missing.append(f"{name}:net")
            continue
        dest.write_bytes(blob)
        got += 1
    return {"market": market, "symbol": symbol, "interval": interval,
            "downloaded": got, "cached": cached,
            "missing": missing[:8], "missing_count": len(missing), "dir": str(d)}


def paths(market: str, symbol: str, interval: str) -> List[Path]:
    d = CACHE / market / symbol / (interval or "funding")
    return sorted(d.glob("*.zip")) if d.exists() else []


def klines(market: str, symbol: str, interval: str) -> Tuple[List[Candle], dict]:
    ps = paths(market, symbol, interval)
    if not ps:
        raise SystemExit(f"داده موجود نیست: {market} {symbol} {interval} — اول fetch کن.")
    return load_candles(ps, IV_MS[interval])


def funding_series(symbol: str) -> Tuple[List[int], List[float]]:
    """سری نرخ funding (ثانیه‌میلی‌ثانیه مرتب، بدون تکرار)."""
    rows: Dict[int, float] = {}
    for p in paths("funding", symbol, "funding"):
        try:
            with zipfile.ZipFile(p) as zf:
                inner = [n for n in zf.namelist() if n.endswith(".csv")]
                if not inner:
                    continue
                text = zf.read(inner[0]).decode("utf-8", "replace")
        except Exception:
            continue
        for line in text.splitlines():
            f = line.strip().split(",")
            if len(f) < 2:
                continue
            try:
                ts = int(float(f[0]))
                rate = float(f[-1])
            except ValueError:
                continue
            if ts > 10 ** 14:
                ts //= 1000
            rows[ts] = rate
    ts = sorted(rows)
    return ts, [rows[t] for t in ts]


# ---------------------------------------------------------------- اندیکاتور
def ema(vals: Sequence[float], period: int) -> List[float]:
    if not vals:
        return []
    k = 2.0 / (period + 1.0)
    out = [float(vals[0])]
    for v in vals[1:]:
        out.append(out[-1] + k * (float(v) - out[-1]))
    return out


def sma(vals: Sequence[float], period: int) -> List[float]:
    out = [0.0] * len(vals)
    run = 0.0
    for i, v in enumerate(vals):
        run += v
        if i >= period:
            run -= vals[i - period]
        out[i] = run / min(i + 1, period)
    return out


def atr(candles: Sequence[Candle], period: int = 14) -> List[float]:
    out = [0.0] * len(candles)
    trs: List[float] = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        trs.append(max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)))
        w = trs[-period:]
        out[i] = sum(w) / len(w)
    return out


def stdev_series(vals: Sequence[float], period: int) -> List[float]:
    out = [0.0] * len(vals)
    for i in range(period, len(vals)):
        w = vals[i - period + 1:i + 1]
        out[i] = statistics.pstdev(w)
    return out


def log_returns(closes: Sequence[float]) -> List[float]:
    out = [0.0]
    for a, b in zip(closes, closes[1:]):
        out.append(math.log(b / a) if a > 0 and b > 0 else 0.0)
    return out


def donchian_high(candles: Sequence[Candle], lookback: int) -> List[float]:
    """بیشترین high در `lookback` کندل قبل از i (بدون خود i)."""
    out = [0.0] * len(candles)
    for i in range(len(candles)):
        a = max(0, i - lookback)
        out[i] = max((c.high for c in candles[a:i]), default=0.0)
    return out


def rolling_mean(vals: Sequence[float], period: int) -> List[float]:
    return sma(vals, period)


# ---------------------------------------------------------------- هزینه و معامله
@dataclass
class Costs:
    maker: float = 0.0002
    taker: float = 0.0006
    slip: float = 0.0005
    name: str = "taker-out/real"

    def round_trip(self, maker_entry: bool = False) -> float:
        entry = self.maker if maker_entry else (self.taker + self.slip)
        exit_ = self.taker + self.slip
        return entry + exit_


@dataclass
class Signal:
    i: int
    side: Side
    stop: float
    target: Optional[float] = None
    limit: Optional[float] = None          # ورود limit (maker) با این قیمت
    note: str = ""


@dataclass
class Trade:
    entry_i: int
    exit_i: int
    entry_ts: int
    exit_ts: int
    side: str
    entry: float
    exit: float
    r: float
    pnl: float
    fees: float
    funding: float
    bars: int
    reason: str


@dataclass
class RunResult:
    trades: List[Trade] = field(default_factory=list)
    equity: float = 10_000.0
    max_dd: float = 0.0
    bars: int = 0

    @property
    def return_pct(self) -> float:
        return (self.equity / 10_000.0 - 1.0) * 100.0


def _funding_between(ts: Sequence[int], rates: Sequence[float],
                     a: int, b: int) -> float:
    if not ts:
        return 0.0
    lo = bisect.bisect_right(ts, a)
    hi = bisect.bisect_right(ts, b)
    return sum(rates[lo:hi])


def run_trades(candles: Sequence[Candle], closes: Sequence[float],
               signals: Sequence[Signal], costs: Costs, *,
               atrs: Optional[Sequence[float]] = None,
               max_hold: int = 10_000, trail_mult: float = 0.0,
               funding: Optional[Tuple[Sequence[int], Sequence[float]]] = None,
               fill_bars: int = 2,
               exit_cond: Optional[Callable[[int, Side], bool]] = None,
               lo: int = 0, hi: Optional[int] = None) -> RunResult:
    hi = len(candles) if hi is None else hi
    res = RunResult(bars=max(0, hi - lo))
    equity = 10_000.0
    peak = equity
    max_dd = 0.0
    next_free = lo

    for sig in signals:
        i = sig.i
        if i < next_free or i < lo or i >= hi - 2:
            continue
        side = sig.side

        # ---------- ورود ----------
        if sig.limit is not None:
            filled = None
            for j in range(i + 1, min(i + 1 + fill_bars, hi - 1)):
                b = candles[j]
                if side == Side.BUY and b.low <= sig.limit:
                    filled = (j, min(b.open, sig.limit))
                    break
                if side == Side.SELL and b.high >= sig.limit:
                    filled = (j, max(b.open, sig.limit))
                    break
            if filled is None:
                continue
            fill_i, entry = filled
            entry_fee, entry_slip = costs.maker, 0.0
        else:
            fill_i = i
            entry = closes[i]
            entry_fee, entry_slip = costs.taker, costs.slip

        entry_px = entry * (1 + entry_slip) if side == Side.BUY else entry * (1 - entry_slip)
        risk_unit = abs(entry_px - sig.stop)
        if risk_unit <= 0 or entry_px <= 0:
            continue
        qty = RISK_STAKE / risk_unit

        # ---------- خروج ----------
        stop = sig.stop
        target = sig.target
        extreme = entry_px
        exit_px: Optional[float] = None
        exit_i = fill_i
        reason = "time"
        last = min(fill_i + max_hold, hi - 1)
        j = fill_i + 1
        while j <= last:
            b = candles[j]
            if side == Side.BUY:
                if b.open <= stop:
                    exit_px, reason, exit_i = b.open, "stop_gap", j
                    break
                if b.low <= stop:
                    exit_px, reason, exit_i = stop, "stop", j
                    break
                if target is not None and b.high >= target:
                    exit_px, reason, exit_i = target, "target", j
                    break
            else:
                if b.open >= stop:
                    exit_px, reason, exit_i = b.open, "stop_gap", j
                    break
                if b.high >= stop:
                    exit_px, reason, exit_i = stop, "stop", j
                    break
                if target is not None and b.low <= target:
                    exit_px, reason, exit_i = target, "target", j
                    break
            if trail_mult and atrs is not None:
                a = atrs[j]
                if side == Side.BUY:
                    extreme = max(extreme, b.close)
                    stop = max(stop, extreme - trail_mult * a)
                else:
                    extreme = min(extreme, b.close)
                    stop = min(stop, extreme + trail_mult * a)
            if exit_cond is not None and exit_cond(j, side):
                exit_px, reason, exit_i = b.close, "rule_exit", j
                break
            j += 1
        if exit_px is None:
            exit_i = last
            exit_px = closes[last]
            reason = "time"

        fill_out = exit_px * (1 - costs.slip) if side == Side.BUY else exit_px * (1 + costs.slip)
        gross = (fill_out - entry_px) * qty if side == Side.BUY else (entry_px - fill_out) * qty
        fees = (entry_px * entry_fee + fill_out * costs.taker) * qty
        fund = 0.0
        if funding is not None:
            s = _funding_between(funding[0], funding[1],
                                 int(candles[fill_i].ts), int(candles[exit_i].ts))
            fund = s * qty * entry_px * (1 if side == Side.SELL else -1)
        pnl = gross - fees + fund
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)

        res.trades.append(Trade(
            entry_i=fill_i, exit_i=int(exit_i),
            entry_ts=int(candles[fill_i].ts), exit_ts=int(candles[exit_i].ts),
            side=side.value, entry=round(entry_px, 4), exit=round(fill_out, 4),
            r=round(pnl / RISK_STAKE, 4), pnl=round(pnl, 4),
            fees=round(fees, 4), funding=round(fund, 4),
            bars=int(exit_i - fill_i), reason=reason))
        next_free = exit_i + 1

    res.equity = equity
    res.max_dd = max_dd
    return res


# ---------------------------------------------------------------- آمار
def _p_value(rs: Sequence[float]) -> Optional[float]:
    n = len(rs)
    if n < 3:
        return None
    sd = statistics.pstdev(rs)
    if sd == 0:
        return None
    t = statistics.fmean(rs) / (sd / math.sqrt(n))
    return round(0.5 * math.erfc(t / math.sqrt(2)), 4)


def _bootstrap(rs: Sequence[float], iters: int = 2000, seed: int = 11) -> Optional[List[float]]:
    n = len(rs)
    if n < 3:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.fmean([rs[rng.randrange(n)] for _ in range(n)]) for _ in range(iters))
    return [round(means[int(0.025 * iters)], 4), round(means[int(0.975 * iters)], 4)]


def _moments(rs: Sequence[float]) -> Tuple[float, float]:
    n = len(rs)
    mu = statistics.fmean(rs)
    sd = statistics.pstdev(rs) or 1e-12
    g3 = sum(((x - mu) / sd) ** 3 for x in rs) / n
    g4 = sum(((x - mu) / sd) ** 4 for x in rs) / n
    return g3, g4


def deflated_sharpe(rs: Sequence[float], n_trials: int) -> Optional[float]:
    """احتمال اینکه شارپ مشاهده‌شده واقعی باشد، با جریمهٔ n_trials آزمون."""
    n = len(rs)
    if n < 10 or n_trials < 2:
        return None                      # با یک آزمون، جریمهٔ انتخاب معنا ندارد
    mu = statistics.fmean(rs)
    sd = statistics.pstdev(rs)
    if sd == 0:
        return None
    sr = mu / sd
    g3, g4 = _moments(rs)
    var = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr ** 2
    if var <= 0:
        return None
    e = math.e
    nd = NormalDist()
    def q(p: float) -> float:
        return nd.inv_cdf(min(1 - 1e-12, max(1e-12, p)))

    sr0 = math.sqrt(var) * ((1 - 0.5772156649) * q(1 - 1.0 / n_trials)
                            + 0.5772156649 * q(1 - 1.0 / (n_trials * e)))
    z = (sr - sr0) * math.sqrt(max(1, n - 1)) / math.sqrt(var)
    return round(nd.cdf(z), 4)


def stats(trades: Sequence[Trade], n_trials: int = 1) -> dict:
    n = len(trades)
    if n == 0:
        return {"trades": 0, "win_rate": 0.0, "avg_r": 0.0, "sum_r": 0.0,
                "profit_factor": 0.0, "p_value": None, "mean_r_ci": None,
                "dsr": None, "fees": 0.0, "funding": 0.0,
                "return_pct": 0.0, "max_dd_pct": 0.0,
                "avg_bars": 0.0, "longs": 0, "shorts": 0, "avg_notional_x": 0.0,
                "avg_r_long": 0.0, "avg_r_short": 0.0}
    rs = [t.r for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    gl = abs(sum(losses))
    pf = (sum(wins) / gl) if gl > 0 else 999.0
    eq = median_dd = 0.0
    curve = []
    for t in trades:
        curve.append(t.pnl)
    cum = 0.0
    peak = 0.0
    for p in curve:
        cum += p
        peak = max(peak, cum)
        median_dd = max(median_dd, peak - cum)
    return {
        "trades": n,
        "win_rate": round(len(wins) / n * 100, 1),
        "avg_r": round(statistics.fmean(rs), 4),
        "sum_r": round(sum(rs), 2),
        "profit_factor": round(pf, 3),
        "p_value": _p_value(rs),
        "mean_r_ci": _bootstrap(rs),
        "dsr": deflated_sharpe(rs, n_trials),
        "fees": round(sum(t.fees for t in trades), 2),
        "funding": round(sum(t.funding for t in trades), 2),
        "return_pct": round(cum / 100.0, 2),
        "max_dd_pct": round(median_dd / 100.0, 2),
        "avg_bars": round(statistics.fmean([t.bars for t in trades]), 1),
        "longs": sum(1 for t in trades if t.side == "BUY"),
        "shorts": sum(1 for t in trades if t.side == "SELL"),
        "avg_notional_x": round(statistics.fmean(
            [RISK_STAKE / abs(t.entry - 0) / 1 for t in trades]) / 1, 1) if trades else 0.0,
        "avg_r_long": round(statistics.fmean([t.r for t in trades if t.side == "BUY"]), 4)
        if any(t.side == "BUY" for t in trades) else 0.0,
        "avg_r_short": round(statistics.fmean([t.r for t in trades if t.side == "SELL"]), 4)
        if any(t.side == "SELL" for t in trades) else 0.0,
    }


def verdict(st: dict, min_trades: int = 30) -> str:
    """ACCEPT فقط با معناداری آماری؛ REJECT فقط اگر منفیِ معنادار باشد؛ وگرنه INCONCLUSIVE.

    پیش‌فرض INCONCLUSIVE است: نبودِ شاهد مثبت، شاهدِ نبودِ لبه نیست.
    """
    n = st.get("trades", 0)
    p = st.get("p_value")
    avg = st.get("avg_r", 0.0)
    ci = st.get("mean_r_ci") or [0, 0]
    if n < min_trades or p is None:
        return "INCONCLUSIVE"
    if avg > 0 and p < 0.05 and ci[0] > 0:
        return "ACCEPT"
    if avg < 0 and ci[1] < 0:
        return "REJECT"
    return "INCONCLUSIVE"


# ---------------------------------------------------------------- کنترل تصادفی
def random_control(candles: Sequence[Candle], closes: Sequence[float],
                   real: Sequence[Signal], costs: Costs, *,
                   atrs: Optional[Sequence[float]] = None,
                   max_hold: int = 10_000, trail_mult: float = 0.0,
                   funding=None, fill_bars: int = 2, seeds: int = 20,
                   lo: int = 0, hi: Optional[int] = None) -> dict:
    """همان تعداد معامله/هندسهٔ حد ضرر/جهت، ولی ورود تصادفی."""
    hi = len(candles) if hi is None else hi
    if not real:
        return {"seeds": 0, "avg_r_mean": None, "avg_r_min": None, "avg_r_max": None}
    dist = [abs(closes[s.i] - s.stop) / closes[s.i] for s in real if closes[s.i] > 0]
    sides = [s.side for s in real]
    has_target = sum(1 for s in real if s.target is not None) > len(real) / 2
    means = []
    for sd in range(seeds):
        rng = random.Random(4242 + sd)
        sigs = []
        for use_side in sides:
            i = rng.randrange(lo + 60, max(lo + 61, hi - 3))
            px = closes[i]
            d = rng.choice(dist) * px
            if d <= 0:
                continue
            if use_side == Side.BUY:
                stop, target = px - d, (px + 2 * d if has_target else None)
            else:
                stop, target = px + d, (px - 2 * d if has_target else None)
            sigs.append(Signal(i=i, side=use_side, stop=stop, target=target))
        res = run_trades(candles, closes, sorted(sigs, key=lambda s: s.i), costs,
                         atrs=atrs, max_hold=max_hold, trail_mult=trail_mult,
                         funding=funding, fill_bars=fill_bars, lo=lo, hi=hi)
        st = stats(res.trades)
        if st["trades"]:
            means.append(st["avg_r"])
    if not means:
        return {"seeds": 0, "avg_r_mean": None, "avg_r_min": None, "avg_r_max": None}
    return {"seeds": len(means), "avg_r_mean": round(statistics.fmean(means), 4),
            "avg_r_min": round(min(means), 4), "avg_r_max": round(max(means), 4)}


def buy_and_hold(candles: Sequence[Candle], lo: int, hi: int, costs: Costs,
                 funding=None) -> dict:
    if hi - lo < 2:
        return {"return_pct": 0.0}
    entry = candles[lo].close * (1 + costs.slip)
    exit_ = candles[hi - 1].close * (1 - costs.slip)
    gross = (exit_ - entry) / entry
    fees = costs.taker + costs.taker
    fund = 0.0
    if funding is not None:
        fund = _funding_between(funding[0], funding[1], int(candles[lo].ts),
                               int(candles[hi - 1].ts))
    return {"return_pct": round((gross - fees - fund) * 100, 2),
            "first": _iso(candles[lo].ts), "last": _iso(candles[hi - 1].ts)}


def _iso(ms: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000))


# ---------------------------------------------------------------- walk-forward
def walk_forward(candles: Sequence[Candle], closes: Sequence[float],
                 signal_fn: Callable[[dict, int, int], List[Signal]],
                 grid: List[dict], costs: Costs, *,
                 atrs=None, max_hold: int = 10_000, trail_mult: float = 0.0,
                 exit_cond: Callable[[int, Side], bool] | None = None,
                 funding=None, fill_bars: int = 2,
                 is_bars: int = 2000, oos_bars: int = 500, step_bars: int = 500,
                 purge_bars: int = 0, min_trades: int = 8) -> dict:
    """IS برای انتخاب پارامتر، OOS فقط برای اندازه‌گیری. purge بین آن‌ها."""
    n = len(candles)
    start = 60
    folds = []
    k = 0
    while True:
        a = start + k * step_bars
        b = a + is_bars
        c = b + purge_bars + oos_bars
        if c > n:
            break
        folds.append((a, b, c))
        k += 1

    oos: List[Trade] = []
    rows = []
    for (a, b, c) in folds:
        best, best_key, best_n = None, None, 0
        positive = 0
        for params in grid:
            sigs = signal_fn(params, a, b)
            res = run_trades(candles, closes, sigs, costs, atrs=atrs,
                             max_hold=max_hold, trail_mult=trail_mult, funding=funding,
                             fill_bars=fill_bars, exit_cond=exit_cond, lo=a, hi=b)
            st = stats(res.trades)
            if st["sum_r"] > 0:
                positive += 1
            key = (st["trades"] >= min_trades, st["sum_r"], st["trades"])
            if best_key is None or key > best_key:
                best, best_key, best_n = params, key, st["trades"]
        if best is None:
            continue
        sigs_oos = signal_fn(best, b + purge_bars, c)
        res_oos = run_trades(candles, closes, sigs_oos, costs, atrs=atrs,
                             max_hold=max_hold, trail_mult=trail_mult, funding=funding,
                             fill_bars=fill_bars, exit_cond=exit_cond,
                             lo=b + purge_bars, hi=c)
        st_oos = stats(res_oos.trades)
        oos.extend(res_oos.trades)
        rows.append({"is": [_iso(candles[a].ts), _iso(candles[b - 1].ts)],
                     "oos": [_iso(candles[b + purge_bars].ts), _iso(candles[c - 1].ts)],
                     "chosen": best, "is_trades": best_n,
                     "is_positive_configs": positive,
                     "oos_trades": st_oos["trades"], "oos_sum_r": st_oos["sum_r"],
                     "oos_avg_r": st_oos["avg_r"]})

    total = stats(oos, n_trials=max(1, len(grid) * max(1, len(folds))))
    return {"folds": rows, "folds_total": len(rows),
            "folds_profitable": sum(1 for r in rows if r["oos_sum_r"] > 0),
            "folds_with_10plus": sum(1 for r in rows if r["oos_trades"] >= 10),
            "configs_in_grid": len(grid),
            "configs_tested_total": len(grid) * max(1, len(folds)),
            "oos": total, "verdict": verdict(total)}


def save(name: str, payload: dict) -> Path:
    REPORTS.mkdir(parents=True, exist_ok=True)
    p = REPORTS / f"m3_{name}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def merge_json(name: str, payload: dict) -> None:
    """نتایج فرضیه‌ها را در یک فایل تجمعی نگه می‌دارد."""
    p = REPORTS / "m3_hypotheses.json"
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data[name] = payload
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
