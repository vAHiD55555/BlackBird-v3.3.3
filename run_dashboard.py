#!/usr/bin/env python3
"""راه‌انداز داشبورد BlackBird."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from blackbird.server import serve


def main():
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "20089"))
    serve(host=host, port=port)


if __name__ == "__main__":
    main()
