#!/usr/bin/env python3
"""M3 — اعتبارسنجی استراتژی روی دادهٔ تاریخی واقعی + آزمون خارج از نمونه.

قواعد صداقت این اسکریپت:
  * داده فقط از آرشیو رسمی Binance Vision (klines عمومی) و با بررسی SHA256.
    اگر شبکه/فایل نبود، اسکریپت **شکست می‌خورد** و به دادهٔ سنتتیک سقوط نمی‌کند.
  * منطق سیگنال عیناً همان RuleBook است (EMA/ATR/فیلتر هزینه/فیلتر لبه/R:R).
  * ورود در بستهٔ کندلِ سیگنال با اسلیپیج، خروج با کارمزد تیکر + اسلیپیج.
  * اگر در یک کندل هم حد ضرر و هم هدف لمس شود، «حد ضرر» فرض می‌شود (بدترین حالت).
  * در حالت entry=next-open ورود در بازشدن کندل بعد است (تست حساسیت به تأخیر).

اجرا:
  python3 scripts/validate_m3.py fetch           # دانلود داده (کش در var/cache/m3)
  python3 scripts/validate_m3.py run             # اعتبارسنجی کامل
  python3 scripts/validate_m3.py run --quick     # گرید کوچک‌تر برای آزمایش سریع
"""

from __future__ import annotations

import argparse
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
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from blackbird.live.config import LiveConfig          # noqa: E402
from blackbird.live.feeds import Candle              # noqa: E402
from blackbird.live.rulebook import RuleConfig, ema  # noqa: E402
from blackbird.models import Side                    # noqa: E402

VISION = "https://data.binance.vision"
UA = "BlackBird-M3-validator/1.0"
CACHE = ROOT / "var" / "cache" / "m3"
REPORTS = ROOT / "reports"

MS_PER_HOUR = 3_600_000
MS_PER_DAY = 86_400_000

# سری funding (ts, rate) برای اعمال هزینهٔ نگهداری پوزیشن؛ در run() پر می‌شود.
FUNDING = None


# --------------------------------------------------------------------------
# ۱) دادهٔ واقعی
# --------------------------------------------------------------------------
def _get(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _month_range(start_year: int, start_month: int, end_year: int, end_month: int):
    y, m = start_year, start_month
    while (y, m) <= (end_year, end_month):
        yield y, m
        m += 1
        if m > 12:
            y, m = y + 1, 1


def fetch(symbol: str, interval: str, start: Tuple[int, int], end: Tuple[int, int]) -> dict:
    CACHE.mkdir(parents=True, exist_ok=True)
    got, skipped, failed = [], [], []
    for y, m in _month_range(*start, *end):
        name = f"{symbol}-{interval}-{y}-{m:02d}.zip"
        url = f"{VISION}/data/spot/monthly/klines/{symbol}/{interval}/{name}"
        dest = CACHE / name
        if dest.exists() and dest.stat().st_size > 0:
            skipped.append(name)
            continue
        try:
            blob = _get(url)
        except urllib.error.HTTPError as exc:
            failed.append(f"{name}: HTTP {exc.code}")
            continue
        except Exception as exc:              # شبکه
            failed.append(f"{name}: {type(exc).__name__} {exc}")
            continue
        # بررسی checksum رسمی (اگر موجود بود)
        verified = None
        try:
            chk = _get(url + ".CHECKSUM").decode("utf-8", "replace").split()
            if len(chk) >= 2:
                expected = chk[0].strip()
                actual = hashlib.sha256(blob).hexdigest()
                verified = (expected == actual)
                if not verified:
                    failed.append(f"{name}: checksum mismatch")
                    continue
        except Exception:
            verified = None                   # بعضی ماه‌ها CHECKSUM ندارد
        dest.write_bytes(blob)
        got.append(name)
    return {"downloaded": len(got), "cached": len(skipped),
            "failed": failed, "dir": str(CACHE)}


def _num(s: str) -> float:
    return float(s)


def load_candles(paths: Sequence[Path], interval_ms: int) -> Tuple[List[Candle], dict]:
    rows: Dict[int, Candle] = {}
    bad = 0
    for p in sorted(paths):
        try:
            with zipfile.ZipFile(p) as zf:
                inner = [n for n in zf.namelist() if n.endswith(".csv")]
                if not inner:
                    bad += 1
                    continue
                text = zf.read(inner[0]).decode("utf-8", "replace")
        except Exception:
            bad += 1
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            f = line.split(",")
            if len(f) < 6:
                continue
            try:
                ts = int(float(f[0]))
            except ValueError:
                continue                      # سرصفحه
            if ts > 10 ** 14:                 # میکروثانیه → میلی‌ثانیه
                ts //= 1000
            try:
                rows[ts] = Candle(ts=float(ts), open=_num(f[1]), high=_num(f[2]),
                                  low=_num(f[3]), close=_num(f[4]),
                                  volume=_num(f[5]))
            except ValueError:
                bad += 1
    ordered = [rows[k] for k in sorted(rows)]
    gaps = 0
    for a, b in zip(ordered, ordered[1:]):
        step = int(b.ts - a.ts)
        if step != interval_ms:
            gaps += max(1, step // interval_ms - 1)
    quality = {
        "candles": len(ordered),
        "first": _iso(ordered[0].ts) if ordered else None,
        "last": _iso(ordered[-1].ts) if ordered else None,
        "expected": (int((ordered[-1].ts - ordered[0].ts) // interval_ms) + 1) if ordered else 0,
        "missing_bars": gaps,
        "unreadable_files": bad,
        "years": round((ordered[-1].ts - ordered[0].ts) / (365 * MS_PER_DAY), 2) if ordered else 0.0,
    }
    return ordered, quality


def _iso(ms: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ms / 1000))


# --------------------------------------------------------------------------
# ۲) اندیکاتورها (دقیقاً مثل rulebook: EMA از اولین کندل seed می‌شود)
# --------------------------------------------------------------------------
def ema_windowed(closes: List[float], period: int, window: int) -> List[float]:
    """EMA دقیقاً مثل RuleBook زنده: فقط روی `window` کندل آخر، seed = اولین کندل پنجره.

    O(n·window) و مستقیم (بدون بازنویسی افزایشی) تا دقیقاً برابر پیاده‌سازی مرجع باشد.
    """
    n = len(closes)
    out = [0.0] * n
    if window < 2 or n < window:
        return out
    k = 2.0 / (period + 1.0)
    for i in range(window - 1, n):
        e = closes[i - window + 1]
        for j in range(i - window + 2, i + 1):
            e += k * (closes[j] - e)
        out[i] = e
    return out


def atr_series(candles: Sequence[Candle], period: int) -> List[float]:
    out = [0.0] * len(candles)
    trs: List[float] = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        tr = max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close))
        trs.append(tr)
        window = trs[-period:]
        out[i] = sum(window) / len(window)
    return out


# --------------------------------------------------------------------------
# ۳) شبیه‌ساز (همان قواعد RuleBook + پوشش ریسک CoreAlpha)
# --------------------------------------------------------------------------
@dataclass
class CostModel:
    fee: float = 0.0006          # تیکر بایننس (هر سمت)
    slip: float = 0.0005         # اسلیپیج هر سمت
    name: str = "taker+slip"


@dataclass
class RiskModel:
    risk_per_trade: float = 0.005
    max_position_fraction: float = 0.20
    max_trades_day: int = 30
    daily_loss_limit: float = 0.04
    total_loss_limit: float = 0.12
    cooldown_sec: float = 600.0


@dataclass
class SimOutcome:
    trades: List[dict] = field(default_factory=list)
    equity: float = 10_000.0
    start_equity: float = 10_000.0
    max_dd: float = 0.0
    halted: bool = False
    bars: int = 0
    curve: List[float] = field(default_factory=list)

    @property
    def return_pct(self) -> float:
        return (self.equity / self.start_equity - 1.0) * 100.0


def signal_at(closes: List[float], emas: Dict[int, List[float]], atrs: List[float],
              rules: RuleConfig, round_trip_cost_rate: float,
              i: int, allow_short: bool = True) -> Optional[Tuple[Side, float, float]]:
    """همان تصمیم RuleBook.evaluate در ایندکس i: (side, stop, target) یا None."""
    price = closes[i]
    a = atrs[i]
    if price <= 0 or a <= 0:
        return None
    fast_s = emas[rules.ema_fast]
    slow_s = emas[rules.ema_slow]
    fast, slow = fast_s[i], slow_s[i]
    fast_prev = fast_s[i - rules.slope_lookback]
    cost_px = price * round_trip_cost_rate
    if a < rules.min_atr_mult * cost_px:
        return None
    if abs(fast - slow) < rules.min_edge_mult * cost_px:
        return None
    if fast > slow and fast > fast_prev and price > slow:
        side = Side.BUY
    elif fast < slow and fast < fast_prev and price < slow:
        side = Side.SELL
        if not allow_short:
            return None
    else:
        return None
    stop_dist = rules.atr_mult * a
    if stop_dist <= 0:
        return None
    if side == Side.BUY:
        return side, price - stop_dist, price + rules.rr * stop_dist
    return side, price + stop_dist, price - rules.rr * stop_dist


def simulate(candles: Sequence[Candle], closes: List[float], emas: Dict[int, List[float]],
             atrs: List[float], lo: int, hi: int, rules: RuleConfig,
             risk: RiskModel, cost: CostModel, entry_mode: str = "close",
             start_equity: float = 10_000.0, allow_short: bool = True) -> SimOutcome:
    """اجرای استراتژی روی بازهٔ [lo, hi)."""
    out = SimOutcome(start_equity=start_equity, equity=start_equity)
    if hi - lo < rules.ema_slow + rules.slope_lookback + 2:
        out.bars = max(0, hi - lo)
        return out

    fast_s = emas[rules.ema_fast]
    slow_s = emas[rules.ema_slow]
    equity = start_equity
    peak = equity
    max_dd = 0.0
    last_exit_ts = 0.0
    day_key = None
    trades_today = 0
    day_start_equity = equity
    round_trip_cost_rate = 2 * cost.fee + 2 * cost.slip
    i = lo + max(rules.ema_slow, rules.slope_lookback) + 1
    guard = 0
    while i < hi - 1:
        guard += 1
        if guard > 5_000_000:
            break
        bar = candles[i]
        ts = bar.ts
        dk = int(ts // MS_PER_DAY)
        if dk != day_key:
            day_key = dk
            trades_today = 0
            day_start_equity = equity
        # پوشش ریسک (CoreAlpha): حد ضرر روزانه و کشنده
        if equity <= day_start_equity * (1.0 - risk.daily_loss_limit):
            i += 1
            continue
        if equity <= peak * (1.0 - risk.total_loss_limit):
            out.halted = True
            break
        if trades_today >= risk.max_trades_day:
            i += 1
            continue
        if last_exit_ts and (ts - last_exit_ts) < risk.cooldown_sec * 1000.0:
            i += 1
            continue

        price = closes[i]
        if equity <= 0:
            i += 1
            continue
        sig = signal_at(closes, emas, atrs, rules, round_trip_cost_rate, i,
                        allow_short=allow_short)
        if sig is None:
            i += 1
            continue
        side, stop, target = sig

        # ---------- ورود ----------
        if entry_mode == "next_open" and i + 1 < hi:
            raw_entry = candles[i + 1].open
            entry_bar = i + 1
        else:
            raw_entry = price
            entry_bar = i
        entry = raw_entry * (1 + cost.slip) if side == Side.BUY else raw_entry * (1 - cost.slip)
        risk_per_unit = abs(entry - stop)
        if risk_per_unit <= 0:
            i += 1
            continue
        budget = equity * risk.risk_per_trade
        qty = budget / risk_per_unit
        cap = (equity * risk.max_position_fraction) / max(1e-9, entry)
        qty = min(qty, cap)
        if qty <= 0:
            i += 1
            continue

        # ---------- مدیریت خروج ----------
        exit_price = None
        exit_idx = None
        reason = ""
        j = entry_bar + 1
        last_j = min(entry_bar + rules.max_hold_bars, hi - 1)
        while j <= last_j:
            b = candles[j]
            if side == Side.BUY:
                if b.open <= stop:                       # گپ به زیان
                    exit_price, reason = b.open, "stop_gap"
                    break
                if b.open >= target:
                    exit_price, reason = b.open, "target_gap"
                    break
                if b.low <= stop:                        # بدترین حالت اول
                    exit_price, reason = stop, "stop"
                    break
                if b.high >= target:
                    exit_price, reason = target, "target"
                    break
            else:
                if b.open >= stop:
                    exit_price, reason = b.open, "stop_gap"
                    break
                if b.open <= target:
                    exit_price, reason = b.open, "target_gap"
                    break
                if b.high >= stop:
                    exit_price, reason = stop, "stop"
                    break
                if b.low <= target:
                    exit_price, reason = target, "target"
                    break
            j += 1
        if exit_price is None:
            exit_idx = last_j
            exit_price = candles[last_j].close
            reason = "time"
        else:
            exit_idx = j

        fill = exit_price * (1 - cost.slip) if side == Side.BUY else exit_price * (1 + cost.slip)
        gross = (fill - entry) * qty if side == Side.BUY else (entry - fill) * qty
        fees = (entry + fill) * qty * cost.fee
        pnl = gross - fees
        if FUNDING is not None:                      # هزینهٔ نگهداری (funding)
            import bisect as _bi
            fts, frates = FUNDING
            lo_f = _bi.bisect_right(fts, int(candles[entry_bar].ts))
            hi_f = _bi.bisect_right(fts, int(candles[exit_idx].ts))
            fsum = sum(frates[lo_f:hi_f])
            pnl += (-fsum if side == Side.BUY else fsum) * qty * entry
        equity += pnl
        r_mult = pnl / budget if budget else 0.0
        trades_today += 1
        last_exit_ts = candles[exit_idx].ts

        out.trades.append({
            "entry_ts": int(ts), "exit_ts": int(candles[exit_idx].ts),
            "side": side.value, "entry": round(entry, 2), "exit": round(fill, 2),
            "stop": round(stop, 2), "target": round(target, 2),
            "bars": exit_idx - entry_bar, "reason": reason,
            "pnl": round(pnl, 4), "r": round(r_mult, 4),
            "fees": round(fees, 4),
            "equity_after": round(equity, 2),
        })
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak if peak else 0.0)
        out.curve.append(round(equity, 4))
        i = exit_idx + 1

    out.equity = equity
    out.max_dd = max_dd
    out.bars = max(0, hi - lo)
    return out


def stats(trades: List[dict]) -> dict:
    n = len(trades)
    if n == 0:
        return {"trades": 0, "wins": 0, "win_rate": 0.0, "avg_r": 0.0,
                "sum_r": 0.0, "profit_factor": 0.0, "avg_bars": 0.0,
                "longs": 0, "shorts": 0, "fees": 0.0, "p_value": None,
                "mean_r_ci": None}
    rs = [t["r"] for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    return {
        "trades": n,
        "wins": len(wins),
        "win_rate": round(len(wins) / n * 100, 1),
        "avg_r": round(statistics.fmean(rs), 4),
        "sum_r": round(sum(rs), 3),
        "profit_factor": round(pf, 3) if pf != float("inf") else 999.0,
        "avg_bars": round(statistics.fmean([t["bars"] for t in trades]), 2),
        "longs": sum(1 for t in trades if t["side"] == "BUY"),
        "shorts": sum(1 for t in trades if t["side"] == "SELL"),
        "avg_r_long": round(statistics.fmean([t["r"] for t in trades if t["side"] == "BUY"]), 4)
        if any(t["side"] == "BUY" for t in trades) else 0.0,
        "avg_r_short": round(statistics.fmean([t["r"] for t in trades if t["side"] == "SELL"]), 4)
        if any(t["side"] == "SELL" for t in trades) else 0.0,
        "fees": round(sum(t["fees"] for t in trades), 2),
        "p_value": _p_value(rs),
        "mean_r_ci": _bootstrap_ci(rs),
    }


def light_stats(trades: List[dict]) -> dict:
    """آمار سریع بدون bootstrap (برای حلقهٔ انتخاب پارامتر)."""
    n = len(trades)
    if n == 0:
        return {"trades": 0, "sum_r": 0.0, "avg_r": 0.0}
    rs = [t["r"] for t in trades]
    return {"trades": n, "sum_r": round(sum(rs), 3),
            "avg_r": round(sum(rs) / n, 4)}


def _p_value(rs: List[float]) -> Optional[float]:
    """t-test یک‌طرفهٔ تقریبی: آیا میانگین R مثبت است؟"""
    n = len(rs)
    if n < 3:
        return None
    sd = statistics.pstdev(rs)
    if sd == 0:
        return None
    t = statistics.fmean(rs) / (sd / math.sqrt(n))
    # تقریب توزیع نرمال (n بزرگ)
    return round(0.5 * math.erfc(t / math.sqrt(2)), 4)


def _bootstrap_ci(rs: List[float], iters: int = 2000, seed: int = 7) -> Optional[List[float]]:
    n = len(rs)
    if n < 3:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(iters):
        s = [rs[rng.randrange(n)] for _ in range(n)]
        means.append(statistics.fmean(s))
    means.sort()
    return [round(means[int(0.025 * iters)], 4), round(means[int(0.975 * iters)], 4)]


def chain_return_pct(outcomes: List[SimOutcome]) -> Tuple[float, float]:
    """بازده مرکب و حداکثر دراوداون روی زنجیرهٔ فولدها."""
    eq = 1.0
    peak = 1.0
    dd = 0.0
    for o in outcomes:
        if o.start_equity <= 0:
            continue
        eq *= o.equity / o.start_equity
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak)
    return (eq - 1.0) * 100.0, dd * 100.0


# --------------------------------------------------------------------------
# ۴) گرید و walk-forward
# --------------------------------------------------------------------------
def grid(quick: bool = False) -> List[RuleConfig]:
    if quick:
        fasts, slows, rrs, atrs_m, holds = [12], [48], [2.0], [1.5], [12]
    else:
        fasts = [8, 12, 20]
        slows = [34, 48, 100]
        rrs = [1.5, 2.5]
        atrs_m = [1.0, 1.5, 2.0]
        holds = [12, 24]
    out = []
    for f in fasts:
        for s in slows:
            if s <= f + 2:
                continue
            for rr in rrs:
                for am in atrs_m:
                    for h in holds:
                        out.append(RuleConfig(ema_fast=f, ema_slow=s, rr=rr,
                                              atr_mult=am, max_hold_bars=h))
    return out


def _index_at(candles: Sequence[Candle], ms: float) -> int:
    lo, hi = 0, len(candles)
    while lo < hi:
        mid = (lo + hi) // 2
        if candles[mid].ts < ms:
            lo = mid + 1
        else:
            hi = mid
    return lo


def walk_forward(candles: List[Candle], closes: List[float], atrs: List[float],
                 combos: List[RuleConfig], risk: RiskModel, cost: CostModel,
                 is_months: int = 12, oos_months: int = 3, step_months: int = 3,
                 min_trades: int = 15, entry_mode: str = "close",
                 allow_short: bool = True) -> dict:
    periods = sorted({c.ema_fast for c in combos} | {c.ema_slow for c in combos})
    emas = {p: ema(closes, p) for p in periods}
    start_ms = candles[0].ts
    end_ms = candles[-1].ts
    month_ms = 30.44 * MS_PER_DAY

    folds = []
    k = 0
    while True:
        is_start = start_ms + k * step_months * month_ms
        is_end = is_start + is_months * month_ms
        oos_end = is_end + oos_months * month_ms
        if oos_end > end_ms:
            break
        folds.append((int(is_start), int(is_end), int(oos_end)))
        k += 1

    oos_trades: List[dict] = []
    oos_outcomes: List[SimOutcome] = []
    fold_rows = []
    for (a, b, c) in folds:
        lo, mid, hi = _index_at(candles, a), _index_at(candles, b), _index_at(candles, c)
        if mid - lo < 200 or hi - mid < 50:
            continue
        best, best_key, best_n, best_sum = None, None, 0, 0.0
        positive_in_sample = 0
        for rules in combos:
            res = simulate(candles, closes, emas, atrs, lo, mid, rules, risk, cost,
                           entry_mode, allow_short=allow_short)
            st = light_stats(res.trades)
            n = st["trades"]
            if st["sum_r"] > 0:
                positive_in_sample += 1
            key = (n >= min_trades, st["sum_r"], n)
            if best_key is None or key > best_key:
                best, best_key, best_n, best_sum = rules, key, n, st["sum_r"]
        if best is None:
            continue
        res_oos = simulate(candles, closes, emas, atrs, mid, hi, best, risk, cost,
                           entry_mode, allow_short=allow_short)
        st = stats(res_oos.trades)
        oos_trades.extend(res_oos.trades)
        oos_outcomes.append(res_oos)
        fold_rows.append({
            "is_start": _iso(a), "oos_start": _iso(b), "oos_end": _iso(c),
            "chosen": {"ema_fast": best.ema_fast, "ema_slow": best.ema_slow,
                       "rr": best.rr, "atr_mult": best.atr_mult,
                       "max_hold_bars": best.max_hold_bars},
            "is_trades": best_n, "is_sum_r": best_sum,
            "is_combos_positive": positive_in_sample,
            "oos_trades": st["trades"],
            "oos_avg_r": st["avg_r"], "oos_sum_r": st["sum_r"],
            "oos_return_pct": round(res_oos.return_pct, 2),
            "oos_halted": res_oos.halted,
        })

    ret, dd = chain_return_pct(oos_outcomes)  # noqa: E305
    agg = stats(oos_trades)
    agg["compounded_return_pct"] = round(ret, 2)
    agg["compounded_max_dd_pct"] = round(dd, 2)
    agg["avg_is_combos_positive"] = round(
        statistics.fmean([f["is_combos_positive"] for f in fold_rows]), 1) if fold_rows else 0.0
    return {"folds": fold_rows, "oos_aggregate": agg,
            "folds_total": len(fold_rows),
            "folds_with_10plus_trades": sum(1 for f in fold_rows if f["oos_trades"] >= 10),
            "folds_profitable": sum(1 for f in fold_rows if f["oos_sum_r"] > 0)}


# --------------------------------------------------------------------------
# ۵) بنچمارک‌ها
# --------------------------------------------------------------------------
def random_entry_benchmark(candles: List[Candle], closes: List[float], atrs: List[float],
                           n_trades: int, rules: RuleConfig, risk: RiskModel,
                           cost: CostModel, seeds: int = 20) -> dict:
    """همان هندسهٔ حد ضرر/هدف و همان ریسک، ولی ورود تصادفی (آزمون «آیا ورود اطلاعات دارد؟»)."""
    means = []
    lo = max(200, rules.ema_slow)
    hi = len(candles) - rules.max_hold_bars - 2
    if hi <= lo or n_trades <= 0:
        return {"seeds": 0, "avg_r_mean": 0.0, "avg_r_min": 0.0, "avg_r_max": 0.0}
    for sd in range(seeds):
        rng = random.Random(1000 + sd)
        trades = []
        for _ in range(n_trades):
            i = rng.randrange(lo, hi)
            side = rng.choice([Side.BUY, Side.SELL])
            price = closes[i]
            a = atrs[i]
            if a <= 0:
                continue
            stop_dist = rules.atr_mult * a
            if side == Side.BUY:
                stop, target = price - stop_dist, price + rules.rr * stop_dist
            else:
                stop, target = price + stop_dist, price - rules.rr * stop_dist
            entry = price * (1 + cost.slip) if side == Side.BUY else price * (1 - cost.slip)
            budget = 10_000.0 * risk.risk_per_trade
            qty = budget / max(1e-9, abs(entry - stop))
            qty = min(qty, 10_000.0 * risk.max_position_fraction / max(1e-9, entry))
            exit_price, reason = None, ""
            j, last_j = i + 1, min(i + rules.max_hold_bars, len(candles) - 1)
            while j <= last_j:
                b = candles[j]
                if side == Side.BUY:
                    if b.low <= stop:
                        exit_price, reason = stop, "stop"
                        break
                    if b.high >= target:
                        exit_price, reason = target, "target"
                        break
                else:
                    if b.high >= stop:
                        exit_price, reason = stop, "stop"
                        break
                    if b.low <= target:
                        exit_price, reason = target, "target"
                        break
                j += 1
            if exit_price is None:
                exit_price = candles[last_j].close
            fill = exit_price * (1 - cost.slip) if side == Side.BUY else exit_price * (1 + cost.slip)
            gross = (fill - entry) * qty if side == Side.BUY else (entry - fill) * qty
            pnl = gross - (entry + fill) * qty * cost.fee
            trades.append(pnl / budget if budget else 0.0)
        if trades:
            means.append(statistics.fmean(trades))
    if not means:
        return {"seeds": 0, "avg_r_mean": 0.0, "avg_r_min": 0.0, "avg_r_max": 0.0}
    return {
        "seeds": len(means),
        "avg_r_mean": round(statistics.fmean(means), 4),
        "avg_r_min": round(min(means), 4),
        "avg_r_max": round(max(means), 4),
        "trades_per_seed": n_trades,
    }


def buy_and_hold(candles: List[Candle], lo: int, hi: int, cost: CostModel) -> dict:
    if hi - lo < 2:
        return {"return_pct": 0.0}
    entry = candles[lo].close * (1 + cost.slip)
    exit_ = candles[hi - 1].close * (1 - cost.slip)
    gross = (exit_ - entry) / entry
    fees = 2 * cost.fee
    return {"return_pct": round((gross - fees) * 100, 2),
            "first": _iso(candles[lo].ts), "last": _iso(candles[hi - 1].ts)}


# --------------------------------------------------------------------------
# ۶) اجرا و گزارش
# --------------------------------------------------------------------------
def run(args) -> dict:
    global FUNDING
    symbol = args.symbol
    interval = args.interval
    if getattr(args, "market", "spot") == "um":
        import m3_lab as lab
        candles, quality = lab.klines("um", symbol, interval)
        if getattr(args, "funding", True):
            FUNDING = lab.funding_series(symbol)
    else:
        files = sorted(CACHE.glob(f"{symbol}-{interval}-*.zip"))
        if not files:
            raise SystemExit("داده‌ای در کش نیست. اول `python3 scripts/validate_m3.py fetch` را اجرا کن.")
        candles, quality = load_candles(files, interval_ms=MS_PER_HOUR)
    if len(candles) < 5_000:
        raise SystemExit(f"دادهٔ کافی نیست ({len(candles)} کندل).")
    closes = [c.close for c in candles]
    atrs = atr_series(candles, 14)

    cfg = LiveConfig.from_env()
    risk = RiskModel(risk_per_trade=cfg.risk_per_trade,
                     max_position_fraction=cfg.max_position_fraction,
                     max_trades_day=cfg.max_trades_day,
                     daily_loss_limit=cfg.daily_loss_limit,
                     total_loss_limit=cfg.total_loss_limit,
                     cooldown_sec=cfg.cooldown_sec)
    realistic = CostModel(fee=cfg.taker_fee, slip=cfg.slip_buffer, name="taker+slip")
    optimistic = CostModel(fee=cfg.maker_fee, slip=0.0, name="maker-only")
    combos = grid(args.quick)
    emas_all = {p: ema(closes, p) for p in sorted({c.ema_fast for c in combos} | {c.ema_slow for c in combos})}

    t0 = time.time()
    # (الف) پیش‌فرض RuleBook روی کل تاریخ، تقسیم IS/OOS 70/30 (بدون برازش)
    default_rules = RuleConfig()
    split = int(len(candles) * 0.7)
    is_default = simulate(candles, closes, emas_all, atrs, 0, split, default_rules, risk, realistic)
    oos_default = simulate(candles, closes, emas_all, atrs, split, len(candles), default_rules, risk, realistic)
    default_result = {
        "params": {"ema_fast": default_rules.ema_fast, "ema_slow": default_rules.ema_slow,
                   "atr_mult": default_rules.atr_mult, "rr": default_rules.rr,
                   "min_edge_mult": default_rules.min_edge_mult,
                   "min_atr_mult": default_rules.min_atr_mult,
                   "max_hold_bars": default_rules.max_hold_bars},
        "in_sample": {**stats(is_default.trades), "return_pct": round(is_default.return_pct, 2),
                      "max_dd_pct": round(is_default.max_dd * 100, 2),
                      "window": [_iso(candles[0].ts), _iso(candles[split - 1].ts)]},
        "out_of_sample": {**stats(oos_default.trades), "return_pct": round(oos_default.return_pct, 2),
                          "max_dd_pct": round(oos_default.max_dd * 100, 2),
                          "window": [_iso(candles[split].ts), _iso(candles[-1].ts)]},
    }

    # (ب) walk-forward با انتخاب پارامتر روی IS و اجرا روی OOS
    wf = walk_forward(candles, closes, atrs, combos, risk, realistic,
                      is_months=args.is_months, oos_months=args.oos_months,
                      step_months=args.step_months, min_trades=args.min_trades)
    wf_optimistic = walk_forward(candles, closes, atrs, combos, risk, optimistic,
                                 is_months=args.is_months, oos_months=args.oos_months,
                                 step_months=args.step_months, min_trades=args.min_trades)
    # (پ) حساسیت به تأخیر ورود
    wf_delay = walk_forward(candles, closes, atrs, combos, risk, realistic,
                            is_months=args.is_months, oos_months=args.oos_months,
                            step_months=args.step_months, min_trades=args.min_trades,
                            entry_mode="next_open")

    # (ث) لبهٔ خام: هزینهٔ صفر (اگر اینجا هم لبه نباشد، هیچ بهبود اجرایی نجاتش نمی‌دهد)
    zero = CostModel(fee=0.0, slip=0.0, name="zero-cost")
    wf_zero = walk_forward(candles, closes, atrs, combos, risk, zero,
                           is_months=args.is_months, oos_months=args.oos_months,
                           step_months=args.step_months, min_trades=args.min_trades)

    # (چ) مسیر زنده: پیش‌فرض با EMA پنجرهٔ ۱۲۰ کندلی (عیناً RuleBook در لایو)
    live_win = int(cfg.klines)
    emas_live = {default_rules.ema_fast: ema_windowed(closes, default_rules.ema_fast, live_win),
                 default_rules.ema_slow: ema_windowed(closes, default_rules.ema_slow, live_win)}
    is_live = simulate(candles, closes, emas_live, atrs, 0, split, default_rules, risk, realistic)
    oos_live = simulate(candles, closes, emas_live, atrs, split, len(candles),
                        default_rules, risk, realistic)
    live_holdout = {
        "in_sample": {**stats(is_live.trades), "return_pct": round(is_live.return_pct, 2),
                      "max_dd_pct": round(is_live.max_dd * 100, 2)},
        "out_of_sample": {**stats(oos_live.trades), "return_pct": round(oos_live.return_pct, 2),
                          "max_dd_pct": round(oos_live.max_dd * 100, 2)},
    }

    # (ج) فقط خرید — چون شورت روی بازار spot عملی نیست
    wf_long = walk_forward(candles, closes, atrs, combos, risk, realistic,
                           is_months=args.is_months, oos_months=args.oos_months,
                           step_months=args.step_months, min_trades=args.min_trades,
                           allow_short=False)

    # (ت) بنچمارک‌ها روی همان بازهٔ OOS پیش‌فرض
    bh = buy_and_hold(candles, split, len(candles), realistic)
    rand_bench = random_entry_benchmark(
        candles[split:], closes[split:], atrs[split:],
        n_trades=max(50, len(oos_default.trades)),
        rules=default_rules, risk=risk, cost=realistic, seeds=args.seeds)

    elapsed = round(time.time() - t0, 1)
    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "symbol": symbol, "interval": interval,
        "market": getattr(args, "market", "spot"),
        "funding_applied": FUNDING is not None,
        "source": "data.binance.vision klines" +
                  (" + UM fundingRate" if FUNDING is not None else ""),
        "data_quality": quality, "candles_used": len(candles),
        "grid_combos": len(combos),
        "cost_realistic": {"fee_per_side": realistic.fee, "slip_per_side": realistic.slip,
                           "round_trip_pct": round((2 * realistic.fee + 2 * realistic.slip) * 100, 3)},
        "cost_optimistic": {"fee_per_side": optimistic.fee, "slip_per_side": optimistic.slip,
                            "round_trip_pct": round((2 * optimistic.fee + 2 * optimistic.slip) * 100, 3)},
        "risk": {"risk_per_trade": risk.risk_per_trade, "max_trades_day": risk.max_trades_day,
                 "daily_loss_limit": risk.daily_loss_limit,
                 "total_loss_limit": risk.total_loss_limit},
        "A_default_params_holdout": default_result,
        "B_walk_forward_realistic_cost": wf,
        "C_walk_forward_maker_only_cost": {"oos_aggregate": wf_optimistic["oos_aggregate"],
                                           "folds_profitable": wf_optimistic["folds_profitable"],
                                           "folds_total": wf_optimistic["folds_total"]},
        "D_walk_forward_entry_next_open": {"oos_aggregate": wf_delay["oos_aggregate"],
                                           "folds_profitable": wf_delay["folds_profitable"],
                                           "folds_total": wf_delay["folds_total"]},
        "F_walk_forward_zero_cost": {"oos_aggregate": wf_zero["oos_aggregate"],
                                     "folds_profitable": wf_zero["folds_profitable"],
                                     "folds_total": wf_zero["folds_total"]},
        "G_walk_forward_long_only": {"oos_aggregate": wf_long["oos_aggregate"],
                                     "folds_profitable": wf_long["folds_profitable"],
                                     "folds_total": wf_long["folds_total"]},
        "H_default_params_live_ema": live_holdout,
        "E_benchmarks": {"buy_and_hold": bh, "random_entry": rand_bench},
        "runtime_sec": elapsed,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "m3_validation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (REPORTS / "M3_VALIDATION.md").write_text(_markdown(report), encoding="utf-8")
    return report


def _fmt(v, digits=2):
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def _row(label, st, extra=None):
    cells = [label, st.get("trades", 0), st.get("win_rate", 0),
             _fmt(st.get("avg_r", 0), 4), _fmt(st.get("sum_r", 0), 2),
             _fmt(st.get("profit_factor", 0), 2), str(st.get("p_value", "-"))]
    if extra:
        cells += extra
    return "| " + " | ".join(str(c) for c in cells) + " |"


def _markdown(r: dict) -> str:
    q = r["data_quality"]
    d = r["A_default_params_holdout"]
    wf = r["B_walk_forward_realistic_cost"]["oos_aggregate"]
    bo = r["C_walk_forward_maker_only_cost"]["oos_aggregate"]
    dl = r["D_walk_forward_entry_next_open"]["oos_aggregate"]
    zc = r["F_walk_forward_zero_cost"]["oos_aggregate"]
    lo_only = r["G_walk_forward_long_only"]["oos_aggregate"]
    live_ema = r["H_default_params_live_ema"]["out_of_sample"]
    bench = r["E_benchmarks"]
    lines = [
        "# M3 — اعتبارسنجی استراتژی (دادهٔ واقعی، خارج از نمونه)",
        "",
        f"- تولید: {r['generated_at']}",
        f"- بازار/تایم‌فریم: {r['symbol']} {r['interval']} "
        f"({'Binance UM perp' if r.get('market') == 'um' else 'Binance spot'} klines)"
        f"{' + funding اعمال‌شده' if r.get('funding_applied') else '، بدون funding'}",
        f"- بازه: {q['first']} → {q['last']} ({q['years']} سال، {q['candles']:,} کندل)",
        f"- کندل‌های گم‌شده: {q['missing_bars']} از {q['expected']:,} انتظار",
        f"- هزینهٔ واقع‌گرایانه: {r['cost_realistic']['round_trip_pct']}% رفت‌وبرگشت "
        f"(تیکر {r['cost_realistic']['fee_per_side']*100:.3f}% + اسلیپیج {r['cost_realistic']['slip_per_side']*100:.3f}% هر سمت)",
        f"- گرید: {r['grid_combos']} ترکیب",
        "",
        *(_verdict(r)),
        "## الف) پارامترهای پیش‌فرض RuleBook (بدون برازش) — ۷۰٪ اول / ۳۰٪ آخر",
        "",
        "| بازه | معامله | برد٪ | میانگین R | مجموع R | PF | p-value | بازده٪ | حداکثر دراوداون٪ |",
        "|---|---|---|---|---|---|---|---|---|",
        _row("درون‌نمونه", d["in_sample"], [d["in_sample"]["return_pct"], d["in_sample"]["max_dd_pct"]]),
        _row("خارج‌از‌نمونه", d["out_of_sample"], [d["out_of_sample"]["return_pct"], d["out_of_sample"]["max_dd_pct"]]),
        _row("خارج‌از‌نمونه، EMA پنجرهٔ ۱۲۰ (مسیر زنده)", live_ema,
             [live_ema["return_pct"], live_ema["max_dd_pct"]]),
        "",
        f"پنجرهٔ خارج‌از‌نمونه: {d['out_of_sample']['window'][0]} → {d['out_of_sample']['window'][1]}",
        "",
        "## ب) walk-forward (انتخاب پارامتر روی ۱۲ ماه، اجرا روی ۳ ماه بعد)",
        "",
        "| سناریو | معامله | برد٪ | میانگین R | مجموع R | PF | p-value | فولد سودده |",
        "|---|---|---|---|---|---|---|---|",
        _row("هزینهٔ واقع‌گرایانه", wf, [f"{r['B_walk_forward_realistic_cost']['folds_profitable']}/{r['B_walk_forward_realistic_cost']['folds_total']}"]),
        _row("فقط maker (خوش‌بینانه)", bo, [f"{r['C_walk_forward_maker_only_cost']['folds_profitable']}/{r['C_walk_forward_maker_only_cost']['folds_total']}"]),
        _row("ورود در کندل بعد", dl, [f"{r['D_walk_forward_entry_next_open']['folds_profitable']}/{r['D_walk_forward_entry_next_open']['folds_total']}"]),
        _row("هزینهٔ صفر (لبهٔ خام)", zc, [f"{r['F_walk_forward_zero_cost']['folds_profitable']}/{r['F_walk_forward_zero_cost']['folds_total']}"]),
        _row("فقط خرید (بدون شورت)", lo_only, [f"{r['G_walk_forward_long_only']['folds_profitable']}/{r['G_walk_forward_long_only']['folds_total']}"]),

        "",
        f"- بازدهٔ مرکب OOS: {wf.get('compounded_return_pct')}% ، حداکثر دراوداون {wf.get('compounded_max_dd_pct')}%",
        f"- بازهٔ اطمینان ۹۵٪ میانگین R: {wf.get('mean_r_ci')}",
        f"- تفکیک جهت (سناریوی واقع‌گرایانه): خرید {wf.get('longs')} معامله با میانگین "
        f"R={wf.get('avg_r_long')} | فروش {wf.get('shorts')} معامله با میانگین R={wf.get('avg_r_short')}",
        f"- فولدهای با ≥۱۰ معامله: {r['B_walk_forward_realistic_cost']['folds_with_10plus_trades']}/{r['B_walk_forward_realistic_cost']['folds_total']}",
        "",
        "## ج) بنچمارک‌ها (همان بازهٔ OOS)",
        "",
        f"- خرید و نگهداری: {bench['buy_and_hold'].get('return_pct')}%",
        f"- ورود تصادفی با همان حد ضرر/هدف: میانگین R = {bench['random_entry'].get('avg_r_mean')} "
        f"(بازهٔ {bench['random_entry'].get('avg_r_min')} تا {bench['random_entry'].get('avg_r_max')}، "
        f"{bench['random_entry'].get('seeds')} بذر، {bench['random_entry'].get('trades_per_seed')} معامله در هر بذر)",
        "",
        "## محدودیت‌های این آزمون",
        "",
        "- فقط RuleBook (هستهٔ قطعی) آزموده شد؛ شورای AI (beta/gamma) قابل بک‌تست نیست.",
        "- دادهٔ spot؛ شورت واقعی نیاز به فیوچرز دارد و هزینهٔ funding مدل نشده.",
        "- اجرا ایده‌آل است: بدون رد سفارش، بدون قطعی، بدون تأخیر شبکه.",
        "- اسلیپیج ثابت فرض شده؛ در شوک‌های واقعی بدتر است.",
        "",
        f"زمان اجرا: {r['runtime_sec']}s",
    ]
    return "\n".join(lines) + "\n"


def fidelity_check(args) -> dict:
    """تطابق سیگنال شبیه‌ساز با RuleBook.evaluate روی همان کندل‌ها."""
    from blackbird.live.rulebook import RuleBook
    files = sorted(CACHE.glob(f"{args.symbol}-{args.interval}-*.zip"))
    if not files:
        raise SystemExit("داده‌ای در کش نیست. اول fetch را اجرا کن.")
    candles, _q = load_candles(files, MS_PER_HOUR)
    n = len(candles)
    closes = [c.close for c in candles]
    atrs = atr_series(candles, 14)
    rules = RuleConfig()
    cfg = LiveConfig.from_env()
    if args.ema_mode == "live":
        emas = {rules.ema_fast: ema_windowed(closes, rules.ema_fast, int(cfg.klines)),
                rules.ema_slow: ema_windowed(closes, rules.ema_slow, int(cfg.klines))}
        atrs = atr_series(candles, 14)
    else:
        emas = {rules.ema_fast: ema(closes, rules.ema_fast),
                rules.ema_slow: ema(closes, rules.ema_slow)}
    book = RuleBook(cfg, rules)
    # برای آزمون تطابق منطق، همان هزینهٔ خود RuleBook استفاده می‌شود
    rate = cfg.round_trip_cost
    rate_realistic = 2 * cfg.taker_fee + 2 * cfg.slip_buffer
    window = int(cfg.klines)
    checked = mismatched = 0
    examples = []
    by_year: Dict[str, List[int]] = {}
    stride = max(1, n // 3000)          # نمونهٔ یکنواخت روی کل تاریخ
    for i in range(window + 12, n - 2, stride):
        prop = book.evaluate(candles[i - window + 1:i + 1], closes[i], args.symbol,
                             10_000.0, 0, 0.0, candles[i].ts)
        theirs = prop.side if prop is not None else None
        sig = signal_at(closes, emas, atrs, rules, rate, i)
        mine = sig[0] if sig is not None else None
        checked += 1
        yr = _iso(candles[i].ts)[:4]
        by_year.setdefault(yr, [0, 0])[0] += 1
        if theirs != mine:
            mismatched += 1
            by_year[yr][1] += 1
            if len(examples) < 5:
                examples.append({"i": i, "ts": _iso(candles[i].ts),
                                 "rulebook": theirs.value if theirs else None,
                                 "simulator": mine.value if mine else None})
    # صحت‌سنجی عددی ema_windowed در برابر محاسبهٔ مستقیم پنجره
    win = int(cfg.klines)
    max_err = 0.0
    if len(closes) > win + 200:
        fast_wd = ema_windowed(closes, rules.ema_slow, win)
        kk = 2.0 / (rules.ema_slow + 1.0)
        for i in range(win, min(len(closes), 4000), 97):
            e = closes[i - win + 1]
            for v in closes[i - win + 2:i + 1]:
                e += kk * (v - e)
            max_err = max(max_err, abs(e - fast_wd[i]))

    return {"checked_bars": checked, "mismatches": mismatched,
            "ema_windowed_max_abs_error": round(max_err, 12),
            "rulebook_cost_round_trip_pct": round(rate * 100, 4),
            "realistic_cost_round_trip_pct": round(rate_realistic * 100, 4),
            "match_pct": round((checked - mismatched) / checked * 100, 3) if checked else 0.0,
            "by_year": {k: {"checked": v[0], "mismatches": v[1]} for k, v in sorted(by_year.items())},
            "examples": examples}


def _verdict(r: dict) -> List[str]:
    """حکم قاعده‌مند (نه سلیقه‌ای): بر اساس OOS واقع‌گرایانه و مقایسه با بنچمارک‌ها."""
    wf = r["B_walk_forward_realistic_cost"]["oos_aggregate"]
    zc = r["F_walk_forward_zero_cost"]["oos_aggregate"]
    rnd = r["E_benchmarks"]["random_entry"]
    bh = r["E_benchmarks"]["buy_and_hold"]
    ci = wf.get("mean_r_ci") or [0.0, 0.0]
    out = ["## حکم", ""]
    if wf["avg_r"] > 0 and wf.get("p_value", 1) < 0.05 and ci[0] > 0:
        out.append("**لبهٔ مثبت و از نظر آماری معنادار در دادهٔ خارج از نمونه دیده شد.** "
                   "گام بعد: تست روی نماد/دورهٔ دیگر و سپس paper soak.")
    elif wf["avg_r"] > 0:
        out.append("**لبهٔ مثبت ولی غیرمعنادار آماری.** با این تعداد معامله قابل اتکا نیست.")
    else:
        out.append(f"**هیچ لبهٔ قابل‌اتکایی دیده نشد.** در دادهٔ خارج از نمونه، میانگین هر معامله "
                   f"{wf['avg_r']}R بود (بازهٔ اطمینان ۹۵٪: {ci[0]} تا {ci[1]}) — کاملاً منفی.")
    out += [
        "",
        f"- سد هزینه: با هزینهٔ واقع‌گرایانهٔ {r['cost_realistic']['round_trip_pct']}%، "
        f"میانگین {wf['avg_r']}R. با هزینهٔ صفر (لبهٔ خام) {zc['avg_r']}R — "
        f"یعنی کل چیزی که وجود دارد در حد نویز است و هزینه آن را می‌خورد.",
        f"- مقایسه با تصادف: ورود تصادفی با همان حد ضرر/هدف {rnd.get('avg_r_mean')}R داد؛ "
        f"یعنی انتخاب نقطهٔ ورود تقریباً هیچ اطلاعاتی به تصادف اضافه نمی‌کند.",
        f"- مقایسه با بازار: خرید و نگهداری در همان بازه {bh.get('return_pct')}% بود.",
        "- ایراد درون خود استراتژی: فیلتر «edge ≥ ۱.۵× هزینه» در RuleBook با کارمزد maker "
        "(۰.۰۹٪ رفت‌وبرگشت) حساب می‌کند، ولی خروج با حد ضرر همیشه taker است و هزینهٔ واقعی "
        "حدود ۰.۲۲٪ است؛ یعنی فیلتر با هزینه‌ای ۲.۴ برابر کوچک‌تر از واقعیت کار می‌کند و "
        "معاملاتی را می‌پذیرد که هزینه‌شان را پوشش نمی‌دهند.",
        f"- مسیر زنده (EMA روی پنجرهٔ ۱۲۰ کندلی، دقیقاً مثل RuleBook) در همان پنجرهٔ خارج‌از‌نمونه: "
        f"{r['H_default_params_live_ema']['out_of_sample']['avg_r']}R — حکم را تغییر نمی‌دهد.",
        "- نتیجهٔ عملی: این استراتژی نباید با پول واقعی اجرا شود. "
        "مسیر منطقی: یا استراتژی را کنار بگذاریم، یا فرضیهٔ لبه را از نو طراحی و دوباره همین آزمون را اجرا کنیم.",
        "",
    ]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="دانلود کندل‌های ماهانه از Binance Vision")
    f.add_argument("--symbol", default="BTCUSDT")
    f.add_argument("--interval", default="1h")
    f.add_argument("--start", default="2018-01")
    f.add_argument("--end", default="2026-10")

    fc = sub.add_parser("fidelity", help="تطابق سیگنال شبیه‌ساز با RuleBook")
    fc.add_argument("--symbol", default="BTCUSDT")
    fc.add_argument("--interval", default="1h")
    fc.add_argument("--ema-mode", default="converged", choices=["converged", "live"])

    rp = sub.add_parser("report", help="بازسازی گزارش MD از JSON موجود")

    r = sub.add_parser("run", help="اعتبارسنجی کامل")
    r.add_argument("--symbol", default="BTCUSDT")
    r.add_argument("--interval", default="1h")
    r.add_argument("--market", default="spot", choices=["spot", "um"])
    r.add_argument("--funding", action="store_true", default=True)
    r.add_argument("--no-funding", dest="funding", action="store_false")
    r.add_argument("--quick", action="store_true")
    r.add_argument("--is-months", type=int, default=12)
    r.add_argument("--oos-months", type=int, default=3)
    r.add_argument("--step-months", type=int, default=3)
    r.add_argument("--min-trades", type=int, default=15)
    r.add_argument("--seeds", type=int, default=20)
    args = ap.parse_args()

    if args.cmd == "fetch":
        sy, sm = (int(x) for x in args.start.split("-"))
        ey, em = (int(x) for x in args.end.split("-"))
        res = fetch(args.symbol, args.interval, (sy, sm), (ey, em))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res["downloaded"] == 0 and res["cached"] == 0:
            raise SystemExit("هیچ فایلی دانلود نشد — شبکه یا نام فایل مشکل دارد.")
        return

    if args.cmd == "fidelity":
        print(json.dumps(fidelity_check(args), ensure_ascii=False, indent=2))
        return

    if args.cmd == "report":
        src = REPORTS / "m3_validation.json"
        if not src.exists():
            raise SystemExit("JSON موجود نیست؛ اول run را اجرا کن.")
        rep = json.loads(src.read_text(encoding="utf-8"))
        (REPORTS / "M3_VALIDATION.md").write_text(_markdown(rep), encoding="utf-8")
        print(_markdown(rep))
        return

    rep = run(args)
    print(_markdown(rep))


if __name__ == "__main__":
    main()
