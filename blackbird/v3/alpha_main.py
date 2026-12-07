#!/usr/bin/env python3
"""Entry point for Core Alpha v3 process."""

import sys
import asyncio

sys.path.insert(0, __file__)

from blackbird.v3.cores.core_alpha import main_alpha

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "distributed"
    asyncio.run(main_alpha(mode))