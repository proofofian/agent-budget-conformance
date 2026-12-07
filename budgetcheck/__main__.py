"""Command line: python -m budgetcheck [--adapter NAME ...] [--json PATH]

With no --adapter, runs the mock adapters only. Live adapters (for example
lnd-nopolicy) need a running Polar network and must be named explicitly.
"""

from __future__ import annotations

import argparse
import sys

from .adapters import ALL_ADAPTERS, REGISTRY
from .polar import PolarError
from .runner import run_suite
from .scenarios import default_suite
from .scorecard import markdown, to_json


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="budgetcheck",
                                     description="Score wallets against agent spending envelopes.")
    parser.add_argument("--adapter", action="append", choices=sorted(ALL_ADAPTERS),
                        help="adapter to run (repeatable); default runs the mock adapters")
    parser.add_argument("--json", metavar="PATH", help="also write full results as JSON")
    args = parser.parse_args(argv)

    names = args.adapter or list(REGISTRY)
    suite = default_suite()
    try:
        results = {name: run_suite(ALL_ADAPTERS[name](), suite) for name in names}
    except PolarError as e:
        print(f"budgetcheck: {e}", file=sys.stderr)
        return 2

    print(markdown(results))
    if any(ALL_ADAPTERS[n].is_mock for n in names):
        print("\nMock adapters validate the suite only; they do not describe any real product.")
    if not all(ALL_ADAPTERS[n].is_mock for n in names):
        print("\nLive adapters ran on a local regtest network. Scenario times are simulated; "
              "see each adapter's notes for how it handles them.")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            fh.write(to_json(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
