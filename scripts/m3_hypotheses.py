#!/usr/bin/env python3
"""آزمون چهار فرضیهٔ M3 با موتور مشترک. هر فرضیه یک‌بار، با گرید اعلام‌شده، بدون تیون بعد از دیدن نتیجه.

  h1  روند آرام در تایم‌فریم بالا (4h و 1d، فقط خرید، ATR trailing)
  h2  شکست دامنهٔ نوسان با فیلتر رژیم + آزمون حذفی (ابلیشن) خودِ فیلتر
  h3  کریِ funding به‌صورت کراس‌سکشنال و دلار-خنثی (چند نماد، funding مدل‌شده)
  h4  بازگشت به میانگین با فیلتر رژیم کم‌نوسان و ورود maker

اجرا: python3 scripts/m3_hypotheses.py h1|h2|h3|h4|all
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import m3_lab as lab                       # noqa: E402
from blackbird.models import Side         # noqa: E402
from m3_lab import Costs, Signal, stats   # noqa: E402

# هزینهٔ واقع‌گرایانهٔ پایه: taker ۰.۰۶٪ + اسلیپیج ۰.۰۵٪ هر سمت
COSTS = Costs(maker=0.0002, taker=0.0006, slip=0.0005)


# ============================================================ H1 — روند آرام
class H1:
    name = "H1_slow_trend"

    def __init__(self, market: str, interval: str) -> None:
        self.market, self.interval = market, interval
        self.candles, self.quality = lab.klines(market, "BTCUSDT", interval)
        self.closes = [c.close for c in self.candles]
        self.atrs = lab.atr(self.candles, 14)
        self.grid = [{"ma": ma, "trail": tr} for ma in (100, 200) for tr in (3.0, 5.0)]

    def sma_of(self, n: int) -> List[float]:
        return lab.sma(self.closes, n)

    def signals(self, params: dict, a: int, b: int) -> List[Signal]:
        ma_n, trail = params["ma"], params["trail"]
        mas = self._ma(ma_n)
        out: List[Signal] = []
        start = max(a, ma_n + 40, 60)
        for i in range(start, b):
            px, m = self.closes[i], mas[i]
            if px <= 0 or m <= 0:
                continue
            if px > m and m > mas[i - 30]:                       # رژیم صعودی
                out.append(Signal(i=i, side=Side.BUY,
                                  stop=px - trail * self.atrs[i],
                                  target=None, note="trend"))
        return out

    def _ma(self, n: int) -> List[float]:
        cache = getattr(self, "_macache", None)
        if cache is None:
            cache = self._macache = {}
        if n not in cache:
            cache[n] = lab.sma(self.closes, n)
        return cache[n]

    def run(self) -> dict:
        g = self.grid
        ma_long = max(p["ma"] for p in g)
        all_trades = {}
        # خروج روی شکست رژیم: قیمت زیر MA
        for params in g:
            pass
        # walk-forward با exit_cond وابسته به MA هر پارامتر → اجرای دستی
        n = len(self.candles)
        is_bars, oos_bars, step, purge = (
            (730, 365, 365, 10) if self.interval == "1d" else (2190, 548, 548, 5))
        folds = []
        k = 0
        while True:
            a = 200 + k * step
            b_ = a + is_bars
            c = b_ + purge + oos_bars
            if c > n:
                break
            folds.append((a, b_, c))
            k += 1

        oos_trades = []
        rows = []
        for (a, b_, c) in folds:
            best, best_key, best_n, positive = None, None, 0, 0
            for params in g:
                mas = self._ma(params["ma"])
                cond = lambda j, side, m=mas: self.closes[j] < m[j]   # noqa: E731
                sigs = self.signals(params, a, b_)
                res = lab.run_trades(self.candles, self.closes, sigs, COSTS,
                                     atrs=self.atrs, max_hold=240, trail_mult=params["trail"],
                                     exit_cond=cond, lo=a, hi=b_)
                st = stats(res.trades)
                if st["sum_r"] > 0:
                    positive += 1
                key = (st["trades"] >= 2, st["sum_r"], st["trades"])
                if best_key is None or key > best_key:
                    best, best_key, best_n = params, key, st["trades"]
            if best is None:
                continue
            mas = self._ma(best["ma"])
            cond = lambda j, side, m=mas: self.closes[j] < m[j]        # noqa: E731
            sigs = self.signals(best, b_ + purge, c)
            res = lab.run_trades(self.candles, self.closes, sigs, COSTS,
                                 atrs=self.atrs, max_hold=240, trail_mult=best["trail"],
                                 exit_cond=cond, lo=b_ + purge, hi=c)
            st = stats(res.trades)
            oos_trades.extend(res.trades)
            rows.append({"is": [lab._iso(self.candles[a].ts), lab._iso(self.candles[b_ - 1].ts)],
                         "oos": [lab._iso(self.candles[b_ + purge].ts), lab._iso(self.candles[c - 1].ts)],
                         "chosen": best, "is_trades": best_n,
                         "is_positive_configs": positive,
                         "oos_trades": st["trades"], "oos_avg_r": st["avg_r"],
                         "oos_sum_r": st["sum_r"]})

        agg = stats(oos_trades, n_trials=max(1, len(g) * max(1, len(folds))))
        first_oos = (200 + is_bars + purge) if folds else n - 2000
        ctrl = lab.random_control(self.candles, self.closes,
                                 self.signals(g[0], first_oos, n), COSTS,
                                 atrs=self.atrs, max_hold=240,
                                 trail_mult=g[0]["trail"], lo=first_oos, hi=n)
        bh = lab.buy_and_hold(self.candles, first_oos, n, COSTS)
        return {
            "hypothesis": self.name, "market": self.market, "interval": self.interval,
            "symbol": "BTCUSDT", "data": self.quality,
            "grid": g, "configs_in_grid": len(g),
            "configs_tested_total": len(g) * max(1, len(folds)),
            "folds": rows, "folds_total": len(rows),
            "folds_profitable": sum(1 for r in rows if r["oos_sum_r"] > 0),
            "folds_with_10plus": sum(1 for r in rows if r["oos_trades"] >= 10),
            "oos": agg, "random_control": ctrl, "buy_and_hold": bh,
            "verdict": lab.verdict(agg, min_trades=20),
            "notes": "فقط خرید (روی spot عملی). خروج: ATR trailing + شکست رژیم. "
                     "بدون target؛ افق نگهداری هفته‌ها. محدودیت kill-switch اعمال نشده.",
        }


# ============================================================ H2 — شکست با فیلتر رژیم
class H2:
    name = "H2_vol_breakout"

    def __init__(self, interval: str = "4h", market: str = "um") -> None:
        self.market, self.interval = market, interval
        self.candles, self.quality = lab.klines(market, "BTCUSDT", interval)
        self.closes = [c.close for c in self.candles]
        self.atrs = lab.atr(self.candles, 14)
        self.ret = lab.log_returns(self.closes)
        self.vol = lab.stdev_series(self.ret, 48)
        self.vol_mean = lab.sma(self.vol, 200)
        self.sma200 = lab.sma(self.closes, 200)
        self.dc = {lb: lab.donchian_high(self.candles, lb) for lb in (20, 55)}
        self.grid = [{"lookback": lb, "trail": tr} for lb in (20, 55) for tr in (3.0, 5.0)]

    def regime_ok(self, i: int) -> bool:
        return (self.vol[i] < self.vol_mean[i] and self.vol_mean[i] > 0
                and self.sma200[i] > self.sma200[i - 20] and self.closes[i] > 0)

    def signals(self, params: dict, a: int, b: int, breakout: bool = True) -> List[Signal]:
        lb, trail = params["lookback"], params["trail"]
        out: List[Signal] = []
        for i in range(max(a, 260), b):
            if not self.regime_ok(i):
                continue
            if breakout and self.closes[i] <= self.dc[lb][i]:
                continue
            out.append(Signal(i=i, side=Side.BUY,
                              stop=self.closes[i] - trail * self.atrs[i],
                              target=None, note="breakout" if breakout else "regime_only"))
        return out

    def _wf_trail(self, breakout: bool, trail: float) -> dict:
        grid = [{"lookback": lb} for lb in ((20, 55) if breakout else (55,))]
        n = len(self.candles)
        is_bars, oos_bars, step, purge = 2190, 548, 548, 5
        folds, k = [], 0
        while True:
            a = 260 + k * step
            b_ = a + is_bars
            c = b_ + purge + oos_bars
            if c > n:
                break
            folds.append((a, b_, c))
            k += 1
        oos_trades, rows = [], []
        for (a, b_, c) in folds:
            best, best_key, best_n, positive = None, None, 0, 0
            for params in grid:
                sigs = self.signals({**params, "trail": trail}, a, b_, breakout)
                r = lab.run_trades(self.candles, self.closes, sigs, COSTS, atrs=self.atrs,
                                   max_hold=240, trail_mult=trail, lo=a, hi=b_)
                st = stats(r.trades)
                if st["sum_r"] > 0:
                    positive += 1
                key = (st["trades"] >= 5, st["sum_r"], st["trades"])
                if best_key is None or key > best_key:
                    best, best_key, best_n = params, key, st["trades"]
            if best is None:
                continue
            sigs = self.signals({**best, "trail": trail}, b_ + purge, c, breakout)
            r = lab.run_trades(self.candles, self.closes, sigs, COSTS, atrs=self.atrs,
                               max_hold=240, trail_mult=trail, lo=b_ + purge, hi=c)
            st = stats(r.trades)
            oos_trades.extend(r.trades)
            rows.append({"is": [lab._iso(self.candles[a].ts), lab._iso(self.candles[b_ - 1].ts)],
                         "oos": [lab._iso(self.candles[b_ + purge].ts), lab._iso(self.candles[c - 1].ts)],
                         "chosen": {**best, "trail": trail}, "is_trades": best_n,
                         "is_positive_configs": positive,
                         "oos_trades": st["trades"], "oos_avg_r": st["avg_r"],
                         "oos_sum_r": st["sum_r"]})
        agg = stats(oos_trades, n_trials=max(1, len(grid) * max(1, len(folds))))
        return {"folds": rows, "folds_total": len(rows),
                "folds_profitable": sum(1 for r in rows if r["oos_sum_r"] > 0),
                "folds_with_10plus": sum(1 for r in rows if r["oos_trades"] >= 10),
                "configs_in_grid": len(grid), "configs_tested_total": len(grid) * max(1, len(folds)),
                "oos": agg, "verdict": lab.verdict(agg, min_trades=20),
                "trades_list": oos_trades}

    def run(self) -> dict:
        # هر دو trail از پیش اعلام شده‌اند و OOS آن‌ها تلفیق می‌شود
        # (هیچ تنظیمی بعد از دیدن OOS انتخاب نمی‌شود).
        full = {tr: self._wf_trail(True, tr) for tr in (3.0, 5.0)}
        abla = {tr: self._wf_trail(False, tr) for tr in (3.0, 5.0)}
        pooled = [t for d in full.values() for t in d["trades_list"]]
        pooled_ab = [t for d in abla.values() for t in d["trades_list"]]
        n_trials = sum(d["configs_tested_total"] for d in full.values())
        agg = stats(pooled, n_trials=n_trials)
        agg_ab = stats(pooled_ab, n_trials=n_trials)
        rows = []
        for a_, b_ in zip(full[3.0]["folds"], full[5.0]["folds"]):
            rows.append({"is": a_["is"], "oos": a_["oos"],
                         "oos_trades": a_["oos_trades"] + b_["oos_trades"],
                         "oos_sum_r": round(a_["oos_sum_r"] + b_["oos_sum_r"], 3)})
        first_oos = 260 + 2190 + 5
        n = len(self.candles)
        ctrl = lab.random_control(
            self.candles, self.closes,
            self.signals({"lookback": 55, "trail": 5.0}, first_oos, n, True),
            COSTS, atrs=self.atrs, max_hold=240, trail_mult=5.0,
            lo=first_oos, hi=n)
        bh = lab.buy_and_hold(self.candles, first_oos, n, COSTS)
        for d in list(full.values()) + list(abla.values()):
            d.pop("trades_list", None)
        return {
            "hypothesis": self.name, "market": self.market, "interval": self.interval,
            "symbol": "BTCUSDT", "data": self.quality,
            "with_breakout": {str(k): v for k, v in full.items()},
            "ablation_filter_only": {str(k): v for k, v in abla.items()},
            "configs_in_grid": 4,
            "configs_tested_total": n_trials + sum(d["configs_tested_total"] for d in abla.values()),
            "folds_total": len(rows),
            "folds_profitable": sum(1 for r in rows if r["oos_sum_r"] > 0),
            "folds_with_10plus": sum(1 for r in rows if r["oos_trades"] >= 10),
            "folds": rows,
            "oos": agg, "random_control": ctrl, "buy_and_hold": bh,
            "ablation_oos": agg_ab,
            "verdict": lab.verdict(agg, min_trades=20),
            "verdict_ablation": lab.verdict(agg_ab, min_trades=20),
            "notes": "فقط خرید. فیلتر رژیم: نوسان تحقق‌یافته زیر میانگین ۲۰۰ کندل + شیب SMA200 مثبت. "
                     "ابلیشن: همین فیلتر بدون قاعدهٔ شکست. OOS دو trail (۳ و ۵) تلفیق شده؛ "
                     "هیچ پارامتری روی OOS انتخاب نشده. محدودیت kill-switch اعمال نشده.",
        }


# ============================================================ H4 — بازگشت به میانگین
class H4:
    name = "H4_mean_reversion"

    def __init__(self, interval: str = "1h", market: str = "um") -> None:
        self.market, self.interval = market, interval
        self.candles, self.quality = lab.klines(market, "BTCUSDT", interval)
        self.closes = [c.close for c in self.candles]
        self.atrs = lab.atr(self.candles, 14)
        self.sma48 = lab.sma(self.closes, 48)
        self.sd48 = lab.stdev_series(self.closes, 48)
        self.ret = lab.log_returns(self.closes)
        self.vol = lab.stdev_series(self.ret, 48)
        self.vol_mean = lab.sma(self.vol, 720)
        self.grid = [{"z": z, "off": o} for z in (2.0, 2.5) for o in (0.0, 0.3)]

    def signals(self, params: dict, a: int, b: int) -> List[Signal]:
        zt, off = params["z"], params["off"]
        out: List[Signal] = []
        for i in range(max(a, 800), b):
            sd = self.sd48[i]
            if sd <= 0 or self.vol_mean[i] <= 0 or self.vol[i] >= self.vol_mean[i]:
                continue                                    # فقط رژیم کم‌نوسان
            z = (self.closes[i] - self.sma48[i]) / sd
            a_px = self.atrs[i]
            if a_px <= 0:
                continue
            if z <= -zt:                                    # لانگ با limit پایین‌تر (maker)
                px = self.closes[i]
                out.append(Signal(i=i, side=Side.BUY,
                                  stop=px - 1.5 * a_px, target=self.sma48[i],
                                  limit=px - off * a_px, note="mr_long"))
            elif z >= zt:
                px = self.closes[i]
                out.append(Signal(i=i, side=Side.SELL,
                                  stop=px + 1.5 * a_px, target=self.sma48[i],
                                  limit=px + off * a_px, note="mr_short"))
        return out

    def run(self) -> dict:
        wf = lab.walk_forward(self.candles, self.closes, self.signals, self.grid, COSTS,
                              atrs=self.atrs, max_hold=24, fill_bars=3,
                              is_bars=8760, oos_bars=2190, step_bars=2190, purge_bars=24,
                              min_trades=10)
        n = len(self.candles)
        first_oos = 60 + 8760 + 24
        ctrl = lab.random_control(self.candles, self.closes,
                                 self.signals(self.grid[0], first_oos, n), COSTS,
                                 atrs=self.atrs, max_hold=24, lo=first_oos, hi=n, fill_bars=3)
        bh = lab.buy_and_hold(self.candles, first_oos, n, COSTS)
        return {
            "hypothesis": self.name, "market": self.market, "interval": self.interval,
            "symbol": "BTCUSDT", "data": self.quality,
            "grid": self.grid, **{k: v for k, v in wf.items() if k != "verdict"},
            "oos": wf["oos"], "random_control": ctrl, "buy_and_hold": bh,
            "verdict": wf["verdict"],
            "notes": "ورود maker با limit (فقط اگر لمس شود، حداکثر ۳ کندل)؛ خروج همیشه taker. "
                     "هدف = بازگشت به SMA48. فیلتر رژیم: نوسان زیر میانگین ۷۲۰ کندل. "
                     "محدودیت kill-switch اعمال نشده.",
        }


# ============================================================ H3 — کری funding
H3_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT",
              "DOGEUSDT", "BNBUSDT", "ADAUSDT", "LINKUSDT"]


def _daily_panel(symbol: str) -> Tuple[Dict[str, dict], List[int]]:
    candles, _q = lab.klines("spot", symbol, "1d")
    fts, frates = lab.funding_series(symbol)
    days: Dict[str, dict] = {}
    for c in candles:
        d = lab._iso(c.ts)
        days[d] = {"close": c.close, "ts": int(c.ts), "funding": 0.0}
    for t, r in zip(fts, frates):
        d = lab._iso(t)
        if d in days:
            days[d]["funding"] += r
    return days, [int(c.ts) for c in candles]


def h3_main(lookbacks=(3, 7), legs=(2, 3), rebalances=(1, 3)) -> dict:
    data = {}
    for s in H3_SYMBOLS:
        days, _ts = _daily_panel(s)
        data[s] = days
        print(f"  {s}: {len(days)} روز، funding {'دارد' if any(v['funding'] for v in days.values()) else 'ندارد'}",
              file=sys.stderr)
    dates = sorted(set.intersection(*[set(d) for d in data.values()]))
    if len(dates) < 400:
        raise SystemExit(f"روزهای مشترک کم است: {len(dates)}")
    # سری روزانه: بازده هر روز + funding همان روز
    px: Dict[str, List[float]] = {s: [data[s][d]["close"] for d in dates] for s in H3_SYMBOLS}
    fu: Dict[str, List[float]] = {s: [data[s][d]["funding"] for d in dates] for s in H3_SYMBOLS}
    n = len(dates)

    def portfolio(a: int, b: int, lb: int, kk: int, reb: int, rng: Optional[random.Random] = None):
        """شبیه‌سازی دلار-خنثی روی [a,b). خروجی: سری بازده روزانه و تعداد ریبالانس."""
        w: Dict[str, float] = {s: 0.0 for s in H3_SYMBOLS}
        rets: List[float] = []
        turn_total = 0.0
        rebals = 0
        for i in range(a, b - 1):
            if (i - a) % reb == 0:
                fam = {s: sum(fu[s][max(0, i - lb + 1):i + 1]) for s in H3_SYMBOLS}
                if rng is None:
                    order = sorted(H3_SYMBOLS, key=lambda s: fam[s])
                else:
                    order = H3_SYMBOLS[:]
                    rng.shuffle(order)
                new = {s: 0.0 for s in H3_SYMBOLS}
                for s in order[:kk]:
                    new[s] = 0.5 / kk
                for s in order[-kk:]:
                    new[s] = -0.5 / kk
                turn_total += sum(abs(new[s] - w[s]) for s in H3_SYMBOLS)
                w = new
                rebals += 1
            # بازده روز بعد
            pnl = 0.0
            for s in H3_SYMBOLS:
                if w[s] == 0.0:
                    continue
                r = px[s][i + 1] / px[s][i] - 1.0 if px[s][i] else 0.0
                pnl += w[s] * r
                pnl += -w[s] * fu[s][i + 1]        # لانگ نرخ مثبت را می‌پردازد
            rets.append(pnl)
        cost = turn_total * (COSTS.taker + COSTS.slip)
        if rets:
            rets[0] -= cost
        return rets, rebals

    def summarize(rets: List[float], rebals: int, n_trials: int) -> dict:
        if not rets:
            return {"days": 0}
        mu = statistics.fmean(rets)
        sd = statistics.pstdev(rets) or 1e-12
        t = mu / (sd / math.sqrt(len(rets)))
        eq = 1.0
        peak = 1.0
        dd = 0.0
        for r in rets:
            eq *= (1 + r)
            peak = max(peak, eq)
            dd = max(dd, (peak - eq) / peak)
        return {"days": len(rets), "rebalances": rebals,
                "avg_daily_pct": round(mu * 100, 4),
                "ann_return_pct": round(((1 + mu) ** 365 - 1) * 100, 2),
                "ann_vol_pct": round(sd * math.sqrt(365) * 100, 2),
                "sharpe": round(mu / sd * math.sqrt(365), 2),
                "t_stat": round(t, 2),
                "p_value": round(0.5 * math.erfc(t / math.sqrt(2)), 4),
                "p_value_two_sided": round(math.erfc(abs(t) / math.sqrt(2)), 4),
                "total_return_pct": round((eq - 1) * 100, 2),
                "max_dd_pct": round(dd * 100, 2),
                "dsr": lab.deflated_sharpe(rets, n_trials)}

    grid = [(lb, kk, rb) for lb in lookbacks for kk in legs for rb in rebalances]
    is_days, oos_days, step_days, purge = 365, 91, 91, 5
    folds = []
    i = 0
    while True:
        a = 60 + i * step_days
        b_ = a + is_days
        c = b_ + purge + oos_days
        if c > n:
            break
        folds.append((a, b_, c))
        i += 1

    oos_rets: List[float] = []
    rows = []
    for (a, b_, c) in folds:
        best, best_key, best_sh = None, None, 0.0
        for (lb, kk, rb) in grid:
            rets, _ = portfolio(a, b_, lb, kk, rb)
            if not rets:
                continue
            mu = statistics.fmean(rets)
            key = (len(rets) >= 60, mu)
            if best_key is None or key > best_key:
                best, best_key, best_sh = (lb, kk, rb), key, mu
        if best is None:
            continue
        rets, rebals = portfolio(b_ + purge, c, *best)
        oos_rets.extend(rets)
        rows.append({"oos": [dates[b_ + purge], dates[c - 1]], "chosen": best,
                     "rebalances": rebals,
                     "oos_sum_pct": round(sum(rets) * 100, 2),
                     "oos_sharpe": round(statistics.fmean(rets) / (statistics.pstdev(rets) or 1e-12)
                                         * math.sqrt(365), 2) if len(rets) > 2 else None})

    agg = summarize(oos_rets, sum(r.get("rebalances", 0) for r in rows),
                    n_trials=len(grid) * max(1, len(folds)))
    # کنترل تصادفی: همان مکانیک، انتخاب لگ تصادفی
    rng = random.Random(99)
    ctrl_means = []
    for _ in range(20):
        rets, _ = portfolio(folds[0][1] + purge if folds else 60, n, 3, 2, 3, rng=rng)
        if rets:
            ctrl_means.append(statistics.fmean(rets) * 100)
    # خرید و نگهداری BTC در همان بازهٔ OOS
    first_oos = folds[0][1] + purge if folds else 60
    bh = (px["BTCUSDT"][n - 1] / px["BTCUSDT"][first_oos] - 1) * 100 if n > first_oos else 0.0
    btc_rets = [px["BTCUSDT"][i + 1] / px["BTCUSDT"][i] - 1 for i in range(first_oos, n - 1)]
    bh_sharpe = (statistics.fmean(btc_rets) / (statistics.pstdev(btc_rets) or 1e-12)
                 * math.sqrt(365)) if len(btc_rets) > 2 else None
    return {
        "hypothesis": "H3_funding_carry", "symbols": H3_SYMBOLS,
        "universe_note": f"{len(H3_SYMBOLS)} نماد، {dates[0]} → {dates[-1]} ({n} روز مشترک)، "
                         f"منبع funding: Binance UM fundingRate",
        "grid": grid, "configs_in_grid": len(grid),
        "configs_tested_total": len(grid) * max(1, len(folds)),
        "folds_total": len(folds),
        "folds": rows,
        "folds_profitable": sum(1 for r in rows if (r["oos_sum_pct"] or 0) > 0),
        "oos": agg,
        "random_control": {"seeds": len(ctrl_means),
                           "avg_daily_pct_mean": round(statistics.fmean(ctrl_means), 4)
                           if ctrl_means else None,
                           "avg_daily_pct_min": round(min(ctrl_means), 4) if ctrl_means else None,
                           "avg_daily_pct_max": round(max(ctrl_means), 4) if ctrl_means else None},
        "buy_and_hold": {"return_pct": round(bh, 2),
                         "sharpe": round(bh_sharpe, 2) if bh_sharpe is not None else None,
                         "first": dates[first_oos] if n > first_oos else None, "last": dates[-1]},
        "verdict": "ACCEPT" if (agg.get("p_value_two_sided") is not None
                                and agg["p_value_two_sided"] < 0.05
                                and agg["avg_daily_pct"] > 0 and agg["dsr"] and agg["dsr"] > 0.95)
        else ("REJECT" if (agg.get("p_value_two_sided") is not None
                         and agg["p_value_two_sided"] >= 0.05
                         and agg["avg_daily_pct"] is not None and agg["avg_daily_pct"] < 0)
              else "INCONCLUSIVE"),
        "notes": "دلار-خنثی: لانگ کمترین funding، شورت بیشترین. بازده = تغییر قیمت + funding، "
                 "منهای کارمزد taker روی گردش واقعی هر ریبالانس. funding مدل‌شده، نه تقریبی.",
    }


# ============================================================ CLI
def _print_block(title: str, r: dict) -> None:
    st = r["oos"]
    print(f"\n### {title}")
    print(f"  trades={st.get('trades')} avgR={st.get('avg_r')} sumR={st.get('sum_r')} "
          f"win={st.get('win_rate')}% p={st.get('p_value')} dsr={st.get('dsr')} "
          f"ret={st.get('return_pct')}% dd={st.get('max_dd_pct')}%")
    print(f"  folds={r.get('folds_total')} profitable={r.get('folds_profitable')} "
          f"configs_tested={r.get('configs_tested_total')} verdict={r.get('verdict')}")
    print(f"  random={r.get('random_control')} bh={r.get('buy_and_hold')}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("which", choices=["h1", "h2", "h3", "h4", "all"])
    a = ap.parse_args()
    which = ["h1", "h2", "h3", "h4"] if a.which == "all" else [a.which]

    for w in which:
        t0 = time.time()
        if w == "h1":
            for iv in ("4h", "1d"):
                r = H1("um" if iv == "4h" else "spot", iv).run()
                lab.merge_json(f"h1_{iv}", r)
                _print_block(f"H1 slow trend {iv}", r)
        elif w == "h2":
            r = H2().run()
            lab.merge_json("h2", r)
            _print_block("H2 vol breakout 4h", r)
            print("  ablation(filter only):", r["ablation_oos"])
        elif w == "h3":
            r = h3_main()
            lab.merge_json("h3", r)
            print(f"\n### H3 funding carry  oos={r['oos']}")
            print(f"  folds={r['folds_total']} profitable={r['folds_profitable']} "
                  f"configs={r['configs_tested_total']} verdict={r['verdict']}")
            print(f"  random={r['random_control']} bh={r['buy_and_hold']}")
        elif w == "h4":
            r = H4().run()
            lab.merge_json("h4", r)
            _print_block("H4 mean reversion 1h", r)
        print(f"  [{w} done in {round(time.time() - t0, 1)}s]", file=sys.stderr)


if __name__ == "__main__":
    main()
