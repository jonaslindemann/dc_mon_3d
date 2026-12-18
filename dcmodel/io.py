"""Reading and writing inventory JSON files."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from .entities import SCHEMA_VERSION, Inventory
from .validation import Issue, errors, validate


class InventoryError(Exception):
    """The file could not be read, or it describes an inconsistent inventory."""

    def __init__(self, message: str, issues: list[Issue] | None = None) -> None:
        self.issues = issues or []
        details = "".join(f"\n  {issue}" for issue in self.issues)
        super().__init__(message + details)


def loads_inventory(text: str, *, strict: bool = True) -> Inventory:
    """Parse inventory JSON. With strict, validation errors (not warnings) raise InventoryError."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InventoryError(f"not valid JSON: {exc}") from exc
    version = raw.get("schema_version") if isinstance(raw, dict) else None
    if version != SCHEMA_VERSION:
        raise InventoryError(f"schema_version {version!r} is not supported (expected {SCHEMA_VERSION})")
    try:
        inventory = Inventory.model_validate(raw)
    except ValidationError as exc:
        raise InventoryError(f"invalid inventory:\n{exc}") from exc
    if strict:
        found = errors(validate(inventory))
        if found:
            raise InventoryError("inconsistent inventory:", found)
    return inventory


def load_inventory(path: str | Path, *, strict: bool = True) -> Inventory:
    return loads_inventory(Path(path).read_text(encoding="utf-8"), strict=strict)


def dumps_inventory(inventory: Inventory) -> str:
    return inventory.model_dump_json(indent=2, exclude_none=True)


def save_inventory(inventory: Inventory, path: str | Path) -> None:
    Path(path).write_text(dumps_inventory(inventory) + "\n", encoding="utf-8")


def inventory_json_schema() -> dict:
    """JSON Schema of the inventory format, e.g. for editor completion."""
    return Inventory.model_json_schema()
