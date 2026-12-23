"""Prepare and publish only custom artwork. See THUMBNAILS.md."""
import argparse
import json
from pathlib import Path

from src.config import get_settings
from src.thumbnails import ThumbnailQueue


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("pending")
    commands.add_parser("flush")
    commands.add_parser("auto")
    stage = commands.add_parser("stage")
    stage.add_argument("run")
    stage.add_argument("file", type=Path)
    for command in ("apply", "verify"):
        commands.add_parser(command).add_argument("ids", nargs="+")
    args = parser.parse_args()
    queue = ThumbnailQueue(get_settings())
    if args.action == "pending":
        print(json.dumps(queue.jobs(), indent=2))
    elif args.action == "auto":
        print(json.dumps({"generated": queue.generate_for_pending(), "flushed": queue.flush()}))
    elif args.action == "flush":
        try:
            print(json.dumps(queue.flush()))
        except Exception as e:
            print(str(e) if type(e) in (RuntimeError, ValueError) else type(e).__name__)
            return 1
    elif args.action == "stage":
        print(queue.stage(args.run, args.file))
    else:
        failed = False
        for key in args.ids:
            try:
                result = queue.apply(key) if args.action == "apply" else queue.verify(key)
                print(key, result)
            except Exception as e:
                # Avoid leaking signed URLs or OAuth response bodies.
                print(key, str(e) if type(e) in (RuntimeError, ValueError) else type(e).__name__)
                failed = True
        return int(failed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
