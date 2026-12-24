"""grounded-screen CLI: screen text from stdin and print the result as JSON.

Exit code 0 for clean, 1 for injection, 2 for unscreened.
"""
from __future__ import annotations

import argparse
import json
import sys

from .client import SOURCES, screen_text


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="grounded-screen", description=__doc__)
    parser.add_argument("--source", choices=SOURCES, default=None)
    parser.add_argument("--max-chunks", type=int, default=10)
    args = parser.parse_args(argv)
    text = sys.stdin.read()
    result = screen_text(text, source=args.source, max_chunks=args.max_chunks)
    print(json.dumps(result.to_dict(), indent=1, sort_keys=True))
    if result.injection:
        return 1
    return 0 if result.clean else 2


if __name__ == "__main__":
    raise SystemExit(main())
