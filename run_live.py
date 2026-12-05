#!/usr/bin/env python3
"""راه‌انداز زیرساخت زنده BlackBird (paper پیش‌فرض)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from blackbird.live.supervisor import Supervisor


def main():
    sup = Supervisor()
    sup.run()


if __name__ == "__main__":
    main()
