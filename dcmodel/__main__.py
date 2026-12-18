"""Command line: ``python -m dcmodel validate FILE`` and ``python -m dcmodel schema [FILE]``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .io import InventoryError, inventory_json_schema, load_inventory
from .validation import Severity, validate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dcmodel")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("validate", help="check an inventory file")
    check.add_argument("file", type=Path)
    schema = commands.add_parser("schema", help="write the JSON Schema of inventory files")
    schema.add_argument("file", type=Path, nargs="?")
    args = parser.parse_args(argv)

    if args.command == "schema":
        text = json.dumps(inventory_json_schema(), indent=2)
        if args.file:
            args.file.write_text(text + "\n", encoding="utf-8")
        else:
            print(text)
        return 0

    try:
        inventory = load_inventory(args.file, strict=False)
    except InventoryError as exc:
        print(exc, file=sys.stderr)
        return 1
    issues = validate(inventory)
    for issue in issues:
        print(issue)
    racks = len(inventory.racks)
    servers = sum(1 for _ in inventory.servers())
    failed = any(issue.severity is Severity.ERROR for issue in issues)
    print(f"{args.file}: {racks} racks, {servers} servers, {len(issues)} issues")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
