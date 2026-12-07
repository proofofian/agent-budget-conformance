"""Command line: python -m budgetcheck [--adapter NAME ...] [--json PATH]"""

from __future__ import annotations

import argparse
import sys

from .adapters import REGISTRY
from .runner import run_suite
from .scenarios import default_suite
from .scorecard import markdown, to_json


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="budgetcheck",
                                     description="Score wallets against agent spending envelopes.")
    parser.add_argument("--adapter", action="append", choices=sorted(REGISTRY),
                        help="adapter to run (repeatable); default runs all")
    parser.add_argument("--json", metavar="PATH", help="also write full results as JSON")
    args = parser.parse_args(argv)

    names = args.adapter or list(REGISTRY)
    suite = default_suite()
    results = {name: run_suite(REGISTRY[name](), suite) for name in names}

    print(markdown(results))
    if any(REGISTRY[n].is_mock for n in names):
        print("\nMock adapters validate the suite only; they do not describe any real product.")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            fh.write(to_json(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
