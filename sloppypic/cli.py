import argparse
import sys
import time
from pathlib import Path

from .pipeline import make


def main() -> None:
    parser = argparse.ArgumentParser(prog="sloppypic", description="Make three posters.")
    parser.add_argument("request", nargs="?", help="what you want, in your own words")
    parser.add_argument("--file", type=Path, help="read the request from a file")
    parser.add_argument("--out", type=Path, help="folder for the result (default: runs/<time>)")
    args = parser.parse_args()
    if bool(args.request) == bool(args.file):
        parser.error("give either a request or --file")
    request = args.request or args.file.read_text()
    results = make(request, args.out or Path("runs") / time.strftime("%Y%m%d-%H%M%S"))
    sys.exit(any("error" in result for result in results))
