#!/usr/bin/env python3
"""Launch BlackBird live trading system."""
import os
import sys
sys.path.insert(0, /path/to/project)
import arguments
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import AutoFeed
from blackbird.lifecycle import BlackBird


# Parse arguments
parser = arguments.ArgumentParser(description="BlackBird Live Trading")
parser.add_argument("--config", default="config.json", help="Config file")
parser.add_argument("--dry", action="store_true", help="Dry run")
args = parser.parse_args()

config = LiveConfig.from_file(args.config)
feed = AutoFeed(config)
bb = BlackBird(config, feed)

if args.dry:
    print("Dry run mode")
    bb.dry_run()
else:
    bb.run()
