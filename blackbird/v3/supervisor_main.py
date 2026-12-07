#!/usr/bin/env python3
"""Entry point for Supervisor v3 process."""

import sys
import asyncio

sys.path.insert(0, __file__)

from blackbird.v3.cores.supervisor import main_supervisor

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "distributed"
    asyncio.run(main_supervisor(mode))