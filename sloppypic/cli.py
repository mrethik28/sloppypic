import argparse
import os
import sys
import time
from pathlib import Path

from . import assets
from .pipeline import FIX_ROUNDS, STYLES, change, converse, make, remix


def main() -> None:
    parser = argparse.ArgumentParser(prog="sloppypic")
    commands = parser.add_subparsers(dest="command", required=True)

    new = commands.add_parser("make", help="turn a request into three posters")
    new.add_argument("request", nargs="?", help="what you want, in your own words")
    new.add_argument("--file", type=Path, help="read the request from a file")
    new.add_argument("--out", type=Path, help="folder for the result (default: runs/<time>)")
    new.add_argument(
        "--image", type=Path, action="append", default=[], help="your own picture (repeatable)"
    )
    new.add_argument(
        "--role",
        choices=assets.ROLES,
        default="auto",
        help="put the pictures on the poster (use), only take their mood (inspire), or decide",
    )
    new.add_argument("--style", choices=STYLES, default="", help="use this style for every poster")
    new.add_argument("--audience", default="", help="who the poster is for")
    new.add_argument(
        "--ask", action="store_true", help="ask questions first; the web app collects the answers"
    )
    new.add_argument("--fuse", action="store_true", help="fuse two styles in each poster")

    again = commands.add_parser("remix", help="make a new version of a finished poster")
    again.add_argument("poster", type=Path, help="its folder, such as runs/jazz/reducer")
    again.add_argument(
        "--style", nargs="+", default=[], choices=STYLES, help="one style, or two to fuse"
    )
    again.add_argument("--with", dest="other", type=Path, help="cross it with this poster's idea")

    for name, about in (
        ("change", "change finished posters; the web app uses this"),
        ("reply", "answer a chat message; the web app uses this"),
    ):
        command = commands.add_parser(name, help=about)
        command.add_argument("run", type=Path, help="the folder of the request")
        command.add_argument("id", help="the line to act on")

    for command in (new, again):
        command.add_argument(
            "--fixes", type=int, default=FIX_ROUNDS, help="most rounds of review fixes"
        )
    args = parser.parse_args()

    if args.command == "change":
        sys.exit(not change(args.run, args.id))
    if args.command == "reply":
        converse(args.run, args.id)
        return

    if args.command == "make":
        if bool(args.request) == bool(args.file):
            new.error("give either a request or --file")
        out = args.out or Path("runs") / time.strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True, exist_ok=True)
        library = os.environ.get("SLOPPYPIC_LIBRARY")
        for image in args.image:
            try:
                assets.add(out, image, image.name, args.role, Path(library) if library else None)
            except (OSError, ValueError) as error:
                new.error(f"{image} can't be used: {error}")
        results = make(
            args.request or args.file.read_text(),
            out,
            args.fuse,
            args.fixes,
            style=args.style,
            audience=args.audience,
            ask_client=args.ask,
        )
        sys.exit(any("error" in result for result in results))

    if not args.style and not args.other:
        again.error("give --style, --with, or both")
    if len(set(args.style)) != len(args.style) or len(args.style) > 2:
        again.error("--style takes one style, or two different ones")
    for folder in filter(None, (args.poster, args.other)):
        if not (folder / "brief.json").exists():
            again.error(f"no poster in {folder}")
    remix(args.poster, args.style, args.other, args.fixes)


if __name__ == "__main__":
    main()
