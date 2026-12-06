#!/usr/bin/env python3
"""H2 — آزمون دومِ پیش‌ثبت‌شده روی ETHUSDT و SOLUSDT (پرپ).

سه مرحلهٔ اجباری و جدا:
  prepare   → فقط فایل پیش‌ثبت را می‌نویسد (تاریخ، قاعده، گرید، معیار حکم، شمار کانفیگ). بدون هیچ بک‌تست.
  validate  → فقط بازهٔ اعتبارسنجی را اجرا می‌کند و حکم را ذخیره می‌کند.
  holdout   → فقط اگر حکمِ اعتبارسنجی ACCEPT باشد، یک‌بار مجموعهٔ نگه‌داشته‌شده را باز می‌کند.

قاعده عیناً همان H2 است که روی BTC آزموده شد. هیچ پارامتری بعد از دیدن نتیجه تغییر نمی‌کند.
"""

from __future__ import annotations

import hashlib
import json
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import m3_lab as lab                      # noqa: E402
from blackbird.models import Side        # noqa: E402
from m3_lab import Costs, Signal, stats  # noqa: E402

SYMBOLS = ["ETHUSDT", "SOLUSDT"]
INTERVAL = "4h"
MARKET = "um"
COSTS = Costs(maker=0.0002, taker=0.0006, slip=0.0005)

# ---- هندسهٔ ثابت (همان H2 روی BTC) ----
WARMUP = 260
IS_BARS = 2190        # ۳۶۵ روز در ۴ ساعته
OOS_BARS = 548        # ۹۱ روز
STEP = 548
PURGE = 5
MAX_HOLD = 240        # ۴۰ روز
GRID: List[Tuple[int, float]] = [(20, 3.0), (20, 5.0), (55, 3.0), (55, 5.0)]
VAL_MONTHS = 24
SEEDS = 20

REPORTS = ROOT / "reports"
PREREG = REPORTS / "H2_PREREG.md"
VAL_JSON = REPORTS / "h2_validation.json"
HOLD_JSON = REPORTS / "h2_holdout.json"


# ---------------------------------------------------------------- داده
def fingerprint(symbol: str) -> dict:
    h = hashlib.sha256()
    files = []
    for sub, iv in ((f"{MARKET}/{symbol}/{INTERVAL}", INTERVAL),
                    (f"funding/{symbol}/funding", "funding")):
        d = lab.CACHE / sub
        for p in sorted(d.glob("*.zip")):
            h.update(p.name.encode())
            h.update(str(p.stat().st_size).encode())
            files.append(p.name)
    return {"files": len(files), "sha256": h.hexdigest()[:32],
            "first_file": files[0] if files else None,
            "last_file": files[-1] if files else None}


def load(symbol: str) -> Tuple[List, dict, Optional[tuple]]:
    candles, q = lab.klines(MARKET, symbol, INTERVAL)
    fund = lab.funding_series(symbol)
    return candles, q, fund


def plan(candles: List) -> dict:
    """بازهٔ اعتبارسنجی = ۲۴ ماه اول دادهٔ موجود؛ باقی = نگه‌داشته‌شده."""
    first = candles[0].ts
    cut = first + VAL_MONTHS * 30.44 * 86_400_000
    val_hi = len(candles)
    for i, c in enumerate(candles):
        if c.ts >= cut:
            val_hi = i
            break
    return {"all_bars": len(candles),
            "val": (0, val_hi),
            "hold": (val_hi, len(candles)),
            "val_dates": [lab._iso(candles[0].ts), lab._iso(candles[max(0, val_hi - 1)].ts)],
            "hold_dates": ([lab._iso(candles[val_hi].ts), lab._iso(candles[-1].ts)]
                           if val_hi < len(candles) else ["—", "—"])}


# ---------------------------------------------------------------- استراتژی (قاعدهٔ منجمدشده)
def context(candles: List) -> dict:
    closes = [c.close for c in candles]
    ret = lab.log_returns(closes)
    vol = lab.stdev_series(ret, 48)
    return {"closes": closes, "atrs": lab.atr(candles, 14),
            "vol": vol, "vol_mean": lab.sma(vol, 200),
            "sma200": lab.sma(closes, 200),
            "dc": {lb: lab.donchian_high(candles, lb) for lb in (20, 55)}}


def signals(ctx: dict, lookback: int, trail: float, a: int, b: int) -> List[Signal]:
    closes = ctx["closes"]
    out: List[Signal] = []
    for i in range(max(a, WARMUP), min(b, len(closes))):
        if not (ctx["vol"][i] < ctx["vol_mean"][i] > 0):
            continue
        if not (ctx["sma200"][i] > ctx["sma200"][i - 20] and closes[i] > 0):
            continue
        if closes[i] <= ctx["dc"][lookback][i]:
            continue
        out.append(Signal(i=i, side=Side.BUY,
                          stop=closes[i] - trail * ctx["atrs"][i], target=None))
    return out


def run_block(candles: List, ctx: dict, lo: int, hi: int, funding) -> dict:
    """همهٔ ۴ کانفیگ، تلفیق‌شده در OOS. هیچ انتخابِ درون‌نمونه‌ای وجود ندارد."""
    folds = []
    k = 0
    while True:
        a = lo + WARMUP + k * STEP
        b_ = a + IS_BARS
        c = b_ + PURGE + OOS_BARS
        if c > hi:
            break
        folds.append((a, b_, c))
        k += 1
    trades = []
    fold_rows = []
    for (a, b_, c) in folds:
        fold_sum = 0.0
        fold_n = 0
        for (lb, tr) in GRID:
            sig = signals(ctx, lb, tr, b_ + PURGE, c)
            r = lab.run_trades(candles, ctx["closes"], sig, COSTS, atrs=ctx["atrs"],
                              max_hold=MAX_HOLD, trail_mult=tr, funding=funding,
                              lo=b_ + PURGE, hi=c)
            trades.extend(r.trades)
            fold_sum += sum(t.r for t in r.trades)
            fold_n += len(r.trades)
        fold_rows.append({"fold": len(fold_rows),
                          "oos": [lab._iso(candles[b_ + PURGE].ts), lab._iso(candles[c - 1].ts)],
                          "trades": fold_n, "sum_r": round(fold_sum, 3)})
    return {"trades": trades, "folds": fold_rows, "n_folds": len(folds)}


def control_seeds(candles: List, ctx: dict, lo: int, hi: int, n_trades: int,
                  trail: float, funding) -> List[float]:
    donor = signals(ctx, 55, trail, lo, hi)
    if not donor or n_trades <= 0:
        return []
    closes = ctx["closes"]
    dists = [abs(closes[s.i] - s.stop) for s in donor if closes[s.i] > 0]
    out = []
    for sd in range(SEEDS):
        rng = random.Random(20260101 + sd)
        sigs = []
        for _ in range(n_trades):
            i = rng.randrange(lo + WARMUP, max(lo + WARMUP + 1, hi - 3))
            px = closes[i]
            d = rng.choice(dists)
            if d <= 0 or px <= 0:
                continue
            sigs.append(Signal(i=i, side=Side.BUY, stop=px - d))
        r = lab.run_trades(candles, closes, sorted(sigs, key=lambda s: s.i), COSTS,
                           atrs=ctx["atrs"], max_hold=MAX_HOLD, trail_mult=trail,
                           funding=funding, lo=lo, hi=hi)
        st = stats(r.trades)
        out.append(st["avg_r"])
    return out


def verdict_for(agg: dict, fold_rows: List[dict], dsr: Optional[float]) -> dict:
    """معیارهای منجمدشده در پیش‌ثبت."""
    total = sum(f["sum_r"] for f in fold_rows) or 0.0
    best = max((f["sum_r"] for f in fold_rows), default=0.0)
    share = (best / total) if total > 0 else 1.0
    med = statistics.median([f["sum_r"] for f in fold_rows]) if fold_rows else 0.0
    worst = min((f["sum_r"] for f in fold_rows), default=0.0)
    reasons = []
    if agg["trades"] < 30:
        return {"verdict": "INCONCLUSIVE", "why": f"فقط {agg['trades']} معامله (<۳۰)",
                "best_fold_share": round(share, 3), "fold_median_r": round(med, 3),
                "worst_fold_r": round(worst, 3), "reasons": ["R0: نمونهٔ ناکافی"]}
    if agg["avg_r"] <= 0:
        reasons.append("R1: انتظار تلفیقی ≤ ۰")
    if (agg.get("p_value") or 1.0) > 0.05:
        reasons.append(f"R2: p={agg.get('p_value')} > 0.05")
    if share > 0.40:
        reasons.append(f"R3: {share*100:.0f}٪ از R از یک فولد")
    if reasons:
        return {"verdict": "REJECT", "why": "؛ ".join(reasons),
                "best_fold_share": round(share, 3), "fold_median_r": round(med, 3),
                "worst_fold_r": round(worst, 3), "reasons": reasons}
    if dsr is None or dsr < 0.5:
        return {"verdict": "INCONCLUSIVE", "why": f"DSR={dsr} < 0.5 با وجود p≤0.05",
                "best_fold_share": round(share, 3), "fold_median_r": round(med, 3),
                "worst_fold_r": round(worst, 3), "reasons": ["R4: DSR < 0.5"]}
    return {"verdict": "ACCEPT", "why": "هیچ معیار رد برآورده نشد",
            "best_fold_share": round(share, 3), "fold_median_r": round(med, 3),
            "worst_fold_r": round(worst, 3), "reasons": []}


def evaluate(phase: str) -> dict:
    per_symbol = {}
    pooled = []
    pooled_folds = []
    n_trials = 0
    for sym in SYMBOLS:
        candles, q, fund = load(sym)
        p = plan(candles)
        lo, hi = p["val"] if phase == "validate" else p["hold"]
        if hi - lo < WARMUP + IS_BARS + OOS_BARS + PURGE:
            per_symbol[sym] = {"skipped": True, "why": f"{hi - lo} bars only", "plan": p}
            continue
        ctx = context(candles[:hi])
        block = run_block(candles[:hi], ctx, lo, hi, fund)
        st = stats(block["trades"], n_trials=1)
        ctrl = control_seeds(candles[:hi], ctx, lo, hi, len(block["trades"]), 5.0, fund)
        bh = lab.buy_and_hold(candles[:hi], hi - OOS_BARS * 4, hi, COSTS)
        per_symbol[sym] = {
            "window": p["val_dates"] if phase == "validate" else p["hold_dates"],
            "bars": hi - lo, "folds": block["n_folds"],
            "trades": st["trades"], "avg_r": st["avg_r"], "sum_r": st["sum_r"],
            "return_pct": st["return_pct"], "max_dd_pct": st["max_dd_pct"],
            "win_rate": st["win_rate"], "profit_factor": st["profit_factor"],
            "fees": st["fees"], "funding": st["funding"],
            "control_avg_r": round(statistics.fmean(ctrl), 4) if ctrl else None,
            "control_seeds": [round(x, 3) for x in ctrl],
            "buy_and_hold": bh,
            "fold_rows": block["folds"],
            "data_quality": q,
        }
        pooled.extend(block["trades"])
        for f in block["folds"]:
            pooled_folds.append({**f, "symbol": sym, "fold": f"{sym}#{f['fold']}"})
        n_trials += len(GRID) * max(1, block["n_folds"])

    agg = stats(pooled, n_trials=max(2, n_trials))
    # کنترل تصادفی تلفیقی: میانگین وزنیِ دو نماد در هر بذر
    ctrl_pooled = []
    seeds = [(per_symbol[s].get("control_seeds") or []) for s in SYMBOLS if s in per_symbol]
    if all(seeds):
        for i in range(min(len(x) for x in seeds)):
            ctrl_pooled.append(round(statistics.fmean([x[i] for x in seeds]), 4))
    p_perm = (sum(1 for x in ctrl_pooled if x >= agg["avg_r"]) / len(ctrl_pooled)) if ctrl_pooled else None
    v = verdict_for(agg, pooled_folds, agg.get("dsr"))
    return {
        "phase": phase, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "symbols": SYMBOLS, "grid": [{"lookback": a, "trail": b} for a, b in GRID],
        "configs_per_symbol": len(GRID), "dsr_trials": n_trials,
        "per_symbol": per_symbol,
        "pooled": agg, "pooled_folds": pooled_folds,
        "random_control": {"pooled_seeds": ctrl_pooled,
                           "avg": round(statistics.fmean(ctrl_pooled), 4) if ctrl_pooled else None,
                           "min": min(ctrl_pooled) if ctrl_pooled else None,
                           "max": max(ctrl_pooled) if ctrl_pooled else None,
                           "p_perm": round(p_perm, 3) if p_perm is not None else None},
        **v,
    }


# ---------------------------------------------------------------- پیش‌ثبت
def prepare() -> None:
    rows = []
    trials = 0
    for sym in SYMBOLS:
        candles, q, _f = load(sym)
        p = plan(candles)
        lo, hi = p["val"]
        folds = max(0, (hi - lo - WARMUP - IS_BARS - PURGE) // STEP + 1)
        trials += len(GRID) * folds
        rows.append(f"| {sym} | {q['candles']:,} | {q['first']} | {q['last']} | "
                    f"{p['val_dates'][0]} → {p['val_dates'][1]} | "
                    f"{p['hold_dates'][0]} → {p['hold_dates'][1]} | {folds} | "
                    f"{fingerprint(sym)['files']} فایل / {fingerprint(sym)['sha256']} |")

    md = f"""# H2 — پیش‌ثبت آزمون دوم (ETHUSDT و SOLUSDT)

- **زمان ثبت**: {time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime())}
- **وضعیت**: منجمد. هیچ پارامتر، فیلتر یا معیاری بعد از دیدن نتیجه تغییر نمی‌کند.
- **قاعده**: عیناً همان H2 که روی BTC آزموده شد (کد: `scripts/h2_prereg.py`).
- **شمار کانفیگ‌ها، از پیش اعلام‌شده**: {len(GRID)} کانفیگ در هر نماد
  (lookback ∈ {{20, 55}} × trail ∈ {{3.0, 5.0}}) → {len(GRID)*len(SYMBOLS)} جفت نماد-کانفیگ.
- **مجموع آزمون‌های وارد DSR**: `{trials}` (= ۴ کانفیگ × مجموع فولدهای دو نماد).

## پنجره‌ها (بر اساس دادهٔ موجود تعیین شده، نه بر اساس نتیجه)

| نماد | کندل 4h | شروع داده | پایان داده | اعتبارسنجی | نگه‌داشته‌شده | فولد اعتبارسنجی | اثر انگشت داده |
|---|---|---|---|---|---|---|---|
{chr(10).join(rows)}

بازهٔ اعتبارسنجی هر نماد = **۲۴ ماه اول دادهٔ موجود**؛ باقی داده **نگه‌داشته‌شده** است و
تا زمان نوشته‌شدن حکم اعتبارسنجی باز نمی‌شود.

## قاعدهٔ منجمدشده (بدون تغییر نسبت به BTC)

**ورود (فقط خرید، در بستهٔ کندل، market = taker + اسلیپیج):**
1. نوسان تحقق‌یافته: `pstdev(log-return های ۴۸ کندل)` < میانگین متحرک ۲۰۰ کندلیِ همان نوسان
2. شیب رژیم: `SMA200[i] > SMA200[i-20]` و `close > 0`
3. شکست دامنه: `close[i] > بیشترین high در lookback کندل قبل` (Donchian، بدون خود کندل)

**خروج (همیشه taker + اسلیپیج):** حد ضرر متحرک `trail × ATR14` که فقط با بستهٔ کندل‌ها
به‌روز می‌شود؛ بررسی لمس در کندل بعد (بدترین حالت اول: گپ، بعد حد ضرر).
سقف نگهداری: ۲۴۰ کندل ۴ ساعته (۴۰ روز).

**هزینه‌ها:** کارمزد taker ۰.۰۶٪ هر سمت، اسلیپیج ۰.۰۵٪ هر سمت،
funding برای هر تسویهٔ ۸ ساعتی که پوزیشن باز است (لانگ نرخ مثبت را می‌پردازد).
ریسک هر معامله: ۰.۵٪ سرمایهٔ ثابت (بدون compounding)؛ kill-switch اعمال نمی‌شود.

## روش

- هندسه: warmup ۲۶۰ کندل، IS ۲۱۹۰ کندل (۳۶۵ روز)، OOS ۵۴۸ کندل (۹۱ روز)،
  step ۵۴۸، purge ۵ کندل. مرز فولدها ثابت است.
- **بدون هیچ انتخاب درون‌نمونه‌ای**: هر ۴ کانفیگ در OOS تلفیق می‌شوند (سخت‌گیرانه‌تر از
  H2 روی BTC که lookback را روی IS انتخاب می‌کرد).
- حکم فقط روی دادهٔ خارج‌از‌نمونه. p-value یک‌طرفه (t-test روی R هر معامله).
- کنترل تصادفی: ۲۰ بذر، همان تعداد معامله، همان جهت، همان توزیع فاصلهٔ حد ضرر، ورود تصادفی.
  `p_perm` = نسبت بذرهایی که میانگین R آن‌ها ≥ استراتژی است.

## معیار حکم (منجمد)

**REJECT** اگر هر یک از این‌ها برقرار باشد:
- **R1**: انتظار تلفیقی R ≤ ۰ (پس از هزینه‌ها)
- **R2**: p-value > 0.05
- **R3**: بیش از **۴۰٪** کل R تلفیقی از یک فولد بیاید

**ACCEPT** اگر هیچ‌یک از R1–R3 برقرار نباشد **و** تعداد معاملات تلفیقی ≥ ۳۰ **و** DSR ≥ 0.5.

**INCONCLUSIVE** اگر معاملات < ۳۰، یا R1–R3 برقرار نباشد ولی DSR < 0.5.

## قاعدهٔ باز کردن مجموعهٔ نگه‌داشته‌شده

- فقط اگر حکم اعتبارسنجی **ACCEPT** باشد، یک‌بار و تنها یک‌بار `holdout` اجرا می‌شود.
- نتیجهٔ نگه‌داشته‌شده جداگانه گزارش می‌شود؛ با آن هیچ پارامتری تیون نمی‌شود.
- در هر حالت، این حکم پژوهشی است و مجوز ساخت M1/M2 نیست.
"""
    REPORTS.mkdir(parents=True, exist_ok=True)
    PREREG.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n[prereg saved] {PREREG}  trials={trials}")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "prepare"
    if cmd == "prepare":
        prepare()
        return
    if not PREREG.exists():
        raise SystemExit("پیش‌ثبت وجود ندارد؛ اول prepare.")
    if cmd == "validate":
        r = evaluate("validate")
        VAL_JSON.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: r[k] for k in ("verdict", "why", "configs_per_symbol",
                                           "dsr_trials", "random_control")},
                         ensure_ascii=False, indent=2))
        print("pooled:", {k: r["pooled"][k] for k in
                          ("trades", "avg_r", "sum_r", "return_pct", "max_dd_pct",
                           "p_value", "dsr", "mean_r_ci")})
        print("best_fold_share", r["best_fold_share"], "fold_median", r["fold_median_r"],
              "worst_fold", r["worst_fold_r"])
        for s in SYMBOLS:
            d = r["per_symbol"].get(s, {})
            print(f"  {s}: {d.get('window')} trades={d.get('trades')} avgR={d.get('avg_r')} "
                  f"ret={d.get('return_pct')}% dd={d.get('max_dd_pct')}% ctrl={d.get('control_avg_r')}")
        return
    if cmd == "holdout":
        if not VAL_JSON.exists():
            raise SystemExit("اول validate.")
        v = json.loads(VAL_JSON.read_text(encoding="utf-8"))
        if v.get("verdict") != "ACCEPT":
            raise SystemExit(f"مجموعهٔ نگه‌داشته‌شده باز نمی‌شود: حکم اعتبارسنجی {v.get('verdict')} است.")
        r = evaluate("holdout")
        HOLD_JSON.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"verdict": r["verdict"], "pooled": r["pooled"]},
                         ensure_ascii=False, indent=2))
        return
    raise SystemExit(f"دستور ناشناخته: {cmd}")


if __name__ == "__main__":
    main()
