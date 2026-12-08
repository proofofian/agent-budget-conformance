"""python -m budgetcheck.web [--port 8765] [--no-browser]"""

import argparse

from .server import serve


def main() -> None:
    parser = argparse.ArgumentParser(prog="budgetcheck.web", description="Local dashboard for the suite.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    args = parser.parse_args()
    serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
