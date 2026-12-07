"""Command-line interface for local-storage-squared."""

import argparse
import sys


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-storage-squared",
        description="Back up iPhone photos and videos to a USB drive, verified by hash.",
    )
    subparsers = parser.add_subparsers(dest="command")

    # backup subcommand
    backup = subparsers.add_parser("backup", help="Copy new photos from the phone to the drive.")
    backup.add_argument("--drive", required=True, metavar="DRIVE", help="Drive letter or path, e.g. E:")
    backup.add_argument("--workers", type=int, default=3, metavar="N", help="Parallel copy workers (default: 3)")
    backup.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)

    # status subcommand
    status = subparsers.add_parser("status", help="Show backup status for a drive.")
    status.add_argument("--drive", required=True, metavar="DRIVE", help="Drive letter or path, e.g. E:")

    # device subcommand
    subparsers.add_parser("device", help="Print connected device name, item count and total size.")

    return parser


def main() -> None:  # pragma: no cover – thin entry point
    parser = _build_parser()
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    # Subcommand dispatch will be wired in A8.
    print(f"Command '{args.command}' is not yet implemented.")
    sys.exit(1)


if __name__ == "__main__":
    main()
