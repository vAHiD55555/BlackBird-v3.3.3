#!/usr/bin/env python3
"""خلاصهٔ رتبه‌بندی‌شدهٔ فرضیه‌های M3 از فایل‌های JSON (بدون بازمحاسبه)."""

from __future__ import annotations

import json
from pathlib import Path

REPORTS = Path(__file__).resolve().parent.parent / "reports"


def load(name: str) -> dict:
    p = REPORTS / name
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _f(v, nd=3, suffix=""):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}{suffix}"
    return f"{v}{suffix}"


def row(label, verdict, st, rnd, bh, configs, folds=None, extra=""):
    return ("| " + " | ".join([
        label, verdict, str(st.get("trades", "—")),
        _f(st.get("avg_r"), 3), _f(st.get("return_pct"), 1, "%"),
        _f(st.get("p_value"), 3), _f(st.get("dsr"), 2),
        _f(rnd, 3), (bh if isinstance(bh, str) else "—"), str(configs), extra,
    ]) + " |")


def _h2_fragility(h2: dict) -> str:
    folds = (h2 or {}).get("folds") or []
    if not folds:
        return ""
    s = sorted(r["oos_sum_r"] for r in folds)
    tot = sum(s) or 1.0
    neg = sum(1 for x in s if x <= 0)
    return (f"- **شکنندگی H2 (آزمون تمرکز)**: میانهٔ فولدها {s[len(s) // 2]:+.2f}R؛ "
            f"{neg} از {len(s)} فولد منفی؛ بیشترین فولد تنهایی {s[-1] / tot * 100:.0f}٪ کل R را می‌سازد. "
            "این لبه یک روند چندبار-تکرارشونده نیست، بلکه چند فصل بزرگ است؛ "
            "با ۱۱۹ معامله چنین توزیعی شکننده است.")


def main() -> None:
    base = load("m3_validation.json")
    h = load("m3_hypotheses.json")

    lines = [
        "# M3 — رتبه‌بندی فرضیه‌ها (دادهٔ واقعی، خارج از نمونه)",
        "",
        "**قواعد ثابت آزمون**: دادهٔ Binance Vision؛ walk-forward با فاصلهٔ purge؛ انتخاب پارامتر فقط روی "
        "درون‌نمونه؛ اندازه‌گیری فقط روی خارج‌از‌نمونه؛ خروج همیشه taker + اسلیپیج ۰.۰۵٪؛ ورود market هم taker؛ "
        "ورود limit فقط با لمس واقعی قیمت و کارمزد maker؛ funding برای هر تسویهٔ ۸ ساعتی؛ "
        "ریسک ثابت ۰.۵٪ در هر معامله؛ کنترل ورود تصادفی با همان هندسه؛ p-value یک‌طرفه؛ "
        "جریمهٔ چندآزمونی با Deflated Sharpe (DSR).",
        "",
        "**حکم‌ها**: ACCEPT فقط با p<0.05 و CI مثبت؛ REJECT فقط با منفیِ معنادار؛ بقیه INCONCLUSIVE.",
        "",
        "## جدول ۱ — فرضیه‌های تک‌نمادی (BTCUSDT)",
        "",
        "| فرضیه | حکم | معامله | انتظار R | بازده OOS | p | DSR | تصادفی R | خرید‌ونگهداری | کانفیگ | فولد سودده |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    b = base.get("B_walk_forward_realistic_cost", {}).get("oos_aggregate", {})
    if b:
        lines.append(row("مبنا: RuleBook (اصلاح‌شده)", "REJECT", b,
                         base.get("E_benchmarks", {}).get("random_entry", {}).get("avg_r_mean"),
                         _f(base.get("E_benchmarks", {}).get("buy_and_hold", {}).get("return_pct"), 1, "%"),
                         base.get("grid_combos"), extra=""))
    for k, label in (("h1_4h", "H1 روند آرام 4h"), ("h1_1d", "H1 روند آرام 1d"),
                     ("h2", "H2 شکست + فیلتر رژیم 4h"), ("h4", "H4 بازگشت به میانگین 1h")):
        d = h.get(k)
        if not d:
            continue
        st = d.get("oos", {})
        lines.append(row(label, d.get("verdict", "—"), st,
                         d.get("random_control", {}).get("avg_r_mean"),
                         _f(d.get("buy_and_hold", {}).get("return_pct"), 1, "%"),
                         d.get("configs_tested_total"),
                         extra=f"{d.get('folds_profitable','—')}/{d.get('folds_total','—')}"))
    h2 = h.get("h2", {})
    if h2.get("ablation_oos"):
        st = h2["ablation_oos"]
        lines.append(row("H2 — ابلیشن (فقط فیلتر)", h2.get("verdict_ablation", "—"), st,
                         None, None, h2.get("configs_tested_total"), extra="بدون قاعدهٔ شکست"))

    lines += ["", "## جدول ۲ — فرضیهٔ پرتفویی (۸ پرپ، دلار-خنثی)", ""]
    h3 = h.get("h3", {})
    if h3:
        st = h3.get("oos", {})
        lines += [
            "| شاخص | مقدار |", "|---|---|",
            f"| حکم | **{h3.get('verdict')}** |",
            f"| روزهای خارج از نمونه | {st.get('days')} |",
            f"| ریبالانس | {st.get('rebalances')} |",
            f"| بازده روزانهٔ میانگین | {_f(st.get('avg_daily_pct'), 4, '%')} |",
            f"| بازده سالانه | {_f(st.get('ann_return_pct'), 2, '%')} |",
            f"| نوسان سالانه | {_f(st.get('ann_vol_pct'), 2, '%')} |",
            f"| شارپ | {_f(st.get('sharpe'), 2)} |",
            f"| t-stat / p دوطرفه | {_f(st.get('t_stat'), 2)} / {_f(st.get('p_value_two_sided'), 4)} |",
            f"| DSR (۱۱۲ آزمون) | {_f(st.get('dsr'), 3)} |",
            f"| بازده کل OOS | {_f(st.get('total_return_pct'), 2, '%')} |",
            f"| حداکثر دراوداون | {_f(st.get('max_dd_pct'), 2, '%')} |",
            f"| فولد سودده | {h3.get('folds_profitable')}/{h3.get('folds_total')} |",
            f"| کنترل تصادفی (میانگین روزانه) | {_f((h3.get('random_control') or {}).get('avg_daily_pct_mean'), 4, '%')} |",
            f"| خرید‌ونگهداری BTC | {_f((h3.get('buy_and_hold') or {}).get('return_pct'), 1, '%')} "
            f"(شارپ {_f((h3.get('buy_and_hold') or {}).get('sharpe'), 2)}) |",
        ]

    lines += [
        "",
        "## آنچه این آزمون‌ها اثبات کردند",
        "",
        "- **H4 مرد.** ۸۳۹ معامله، انتظار −۰.۲۵R، p≈۱، و کنترل تصادفی دقیقاً همان (−۰.۲۵R). "
        "با هزینهٔ واقعی، بازگشت به میانگین در ۱ ساعت روی BTC هیچ چیزی جز کارمزد تولید نمی‌کند.",
        "- **H1 زنده نیست.** انتظار مثبت است (+۰.۰۵R در 4h، +۰.۲۴R در 1d) ولی با p=۰.۳۰ و ۰.۰۹۸ "
        "غیرمعنادار؛ و در 1d حتی از ورود تصادفی بدتر است (+۰.۲۴ در برابر +۰.۲۶) چون کل سود، بتای بازار است. "
        "خرید‌ونگهداری در همان بازه +۱۱۳٪ و +۵۹۸٪ بود.",
        "- **H3 جهت درست را دارد ولی شاهد کافی نیست.** +۱۴.۵٪ سالانه با شارپ ۰.۶۳ در برابر "
        "ورود تصادفی −۵٪ سالانه (یعنی سیگنال funding واقعاً اطلاعات دارد) اما t=۱.۱۶ و p دوطرفه ۰.۲۴؛ "
        "و شارپ پایین‌تر از فقط نگه‌داشتن BTC (۰.۹۷). حکم: INCONCLUSIVE.",
        "- **H2 تنها بازماندهٔ آماری است، با قید مهم.** ۱۱۹ معامله، +۰.۵۵R، p=۰.۰۱۶، بازده +۳۳٪ با "
        "دراوداون ۵.۷٪، و بالاتر از کل بازهٔ کنترل تصادفی (حداکثر +۰.۳۰R). ابلیشن نشان می‌دهد فیلتر رژیم "
        "به‌تنهایی ضعیف‌تر است (+۰.۱۱R، p=۰.۱۳)، پس ترکیب شکست+رژیم چیزی اضافه می‌کند. "
        "**اما DSR با ۱۳۲ آزمون صفر است**: با این تعداد ترکیب، یک t≈۲.۲ دقیقاً همان چیزی است که از شانس انتظار می‌رود.",
        "",
        _h2_fragility(h2),
        "## محدودیت‌های مشترک",
        "",
        "- شورای AI (beta/gamma) بک‌تست نشده؛ این آزمون‌ها فقط هستهٔ قطعی/قاعده‌محور را می‌سنجند.",
        "- kill-switch و محدودیت ضرر روزانه اعمال نشده (آمار R را مخدوش می‌کنند)؛ سرمایه بدون compounding فرض شده.",
        "- اسلیپیج ثابت ۰.۰۵٪؛ در شوک‌ها بدتر است. اجرا ایده‌آل (بدون رد سفارش/قطعی).",
        "- شورت‌ها در H1/H2 اعمال نشدند (فقط خرید)؛ H3 شورت پرپ دارد و funding آن مدل شده.",
        "- هیچ‌کدام از این نتایج برای اجرا با پول واقعی کافی نیست؛ H2 تنها کاندید تست دوم است.",
    ]

    out = REPORTS / "M3_HYPOTHESES.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
