"""Finding servers, racks, coolers and room equipment by name, address or tag."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from .entities import Inventory

KIND_ORDER = {"server": 0, "rack": 1, "cooler": 2, "equipment": 3}


@dataclass(frozen=True)
class SearchHit:
    kind: str  # "server", "rack", "cooler" or "equipment"
    id: str
    label: str  # what to show first, e.g. the server name
    detail: str  # where it is, e.g. "A3 U12"
    field: str  # which field matched, e.g. "IP"
    value: str  # the matching value
    score: int  # 0 exact, 1 prefix, 2 anywhere


def _fields(inventory: Inventory) -> Iterator[tuple[str, str, str, str, str, str]]:
    """(kind, id, label, detail, field, value) for everything searchable."""
    for rack in inventory.racks:
        if rack.is_cooling:
            unit = rack.cooling_unit
            detail = f"row {rack.row}" if rack.row else "cooling rack"
            for field, value in (("name", rack.name), ("id", rack.id), ("serial", unit.serial_number),
                                 ("asset tag", unit.asset_tag), ("management", unit.management.host),
                                 ("model", unit.model), ("vendor", unit.vendor)):
                yield "cooler", rack.id, rack.name, detail, field, value
            continue
        detail = f"row {rack.row}" if rack.row else "rack"
        for field, value in (("name", rack.name), ("id", rack.id), ("owner", rack.owner)):
            yield "rack", rack.id, rack.name, detail, field, value
        for server in rack.servers:
            where = f"{rack.name} U{server.u_position}"
            values = [("name", server.name), ("id", server.id), ("DNS", server.dns_name),
                      ("service tag", server.service_tag), ("serial", server.serial_number),
                      ("asset tag", server.asset_tag), ("management", server.management.host),
                      ("model", server.model), ("role", server.role), ("owner", server.owner)]
            for interface in server.interfaces:
                if interface.ip is not None:
                    values.append(("IP", str(interface.ip)))
                if interface.mac:
                    values.append(("MAC", interface.mac))
            for field, value in values:
                yield "server", server.id, server.name, where, field, value
    for room in inventory.rooms:
        for item in room.equipment:
            for field, value in (("name", item.name), ("id", item.id)):
                yield "equipment", item.id, item.name, room.name, field, value


def search(inventory: Inventory, query: str, limit: int = 20) -> list[SearchHit]:
    """Everything whose name, address, tag (and so on) contains the query, ignoring case.

    Each object appears once, with its best match: exact before prefix before anywhere.
    """
    needle = query.strip().lower()
    if not needle:
        return []
    best: dict[tuple[str, str], SearchHit] = {}
    for kind, object_id, label, detail, field, value in _fields(inventory):
        if not value:
            continue
        text = str(value).lower()
        if needle not in text:
            continue
        score = 0 if text == needle else 1 if text.startswith(needle) else 2
        key = (kind, object_id)
        if key not in best or score < best[key].score:
            best[key] = SearchHit(kind, object_id, label, detail, field, str(value), score)
    hits = sorted(best.values(), key=lambda h: (h.score, KIND_ORDER[h.kind], h.label.lower()))
    return hits[:limit]
