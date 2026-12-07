"""اجرای زیرساخت زندهٔ BlackBird.

  python run_live.py                 # سه هسته، حالت کاغذی (پیش‌فرض)
  python run_live.py --once          # یک چرخهٔ کامل، بدون فرآیند جدا
  BLACKBIRD_MODE=live python run_live.py   # ورود واقعی (نیازمند کلید)
"""

from __future__ import annotations

import argparse
import json

from blackbird.live.config import LiveConfig
from blackbird.cores.supervisor import Supervisor, run_once, run_simulation


def main() -> None:
    ap = argparse.ArgumentParser(description="BlackBird live infrastructure")
    ap.add_argument("--mode", default=None, help="paper | live")
    ap.add_argument("--symbol", default=None)
    ap.add_argument("--balance", type=float, default=None)
    ap.add_argument("--broker", default=None, help="auto | paper | bybit | binance")
    ap.add_argument("--feed", default=None,
                    help="auto | bybit | okx | bitget | mexc | binance | synthetic")
    ap.add_argument("--interval", default=None)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--simulate", type=int, default=0,
                    help="n چرخهٔ سریالی با یک فید واحد")
    args = ap.parse_args()

    cfg = LiveConfig.from_env()
    if args.mode:
        cfg.mode = args.mode
    if args.symbol:
        cfg.symbol = args.symbol
    if args.balance:
        cfg.balance = args.balance
    if args.broker:
        cfg.broker = args.broker
    if args.feed:
        cfg.feed = args.feed
    if args.interval:
        cfg.interval = args.interval
    cfg.ensure_dirs()

    print("BlackBird config:", json.dumps(cfg.redacted(), ensure_ascii=False))
    from blackbird.live.feeds import AutoFeed
    AutoFeed(cfg.feed, cfg.interval).log_startup()

    if args.once:
        print(json.dumps(run_once(cfg), ensure_ascii=False, indent=2))
        return
    if args.simulate:
        print(json.dumps(run_simulation(cfg, args.simulate),
                         ensure_ascii=False, indent=2))
        return
    Supervisor(cfg).run_forever()


if __name__ == "__main__":
    main()