"""Checks across the inventory that pydantic's per-field validation cannot do."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from enum import Enum

from .entities import Inventory


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class Issue:
    severity: Severity
    path: str  # e.g. "racks[A01].servers[srv-0003]"
    message: str

    def __str__(self) -> str:
        return f"{self.severity.value}: {self.path}: {self.message}"


def validate(inventory: Inventory) -> list[Issue]:
    issues: list[Issue] = []

    def error(path: str, message: str) -> None:
        issues.append(Issue(Severity.ERROR, path, message))

    def warning(path: str, message: str) -> None:
        issues.append(Issue(Severity.WARNING, path, message))

    room_ids = {room.id for room in inventory.rooms}
    if len(room_ids) != len(inventory.rooms):
        error("rooms", "duplicate room ids")
    for room in inventory.rooms:
        seen: set[str] = set()
        for item in room.equipment:
            path = f"rooms[{room.id}].equipment[{item.id}]"
            if item.id in seen:
                error(path, "equipment id used twice in the room")
            seen.add(item.id)
            if room.size_m and not all(0 <= v <= size for v, size in zip(item.position_m, room.size_m)):
                warning(path, f"position {item.position_m} is outside the room")
    profiles = inventory.all_profiles()
    for table, entries in (("vendor_profiles", inventory.vendor_profiles),
                           ("cooling_vendor_profiles", inventory.cooling_vendor_profiles)):
        for vendor, name in entries.items():
            if name not in profiles:
                error(f"{table}[{vendor}]", f"unknown sensor profile '{name}'")

    rack_ids: dict[str, int] = defaultdict(int)
    server_ids: dict[str, int] = defaultdict(int)
    ips: dict[str, list[str]] = defaultdict(list)
    service_tags: dict[str, list[str]] = defaultdict(list)

    for rack in inventory.racks:
        rack_path = f"racks[{rack.id}]"
        rack_ids[rack.id] += 1
        if rack.room is not None and rack.room not in room_ids:
            error(rack_path, f"unknown room '{rack.room}'")

        if rack.is_cooling:
            if rack.servers:
                error(rack_path, "a cooling rack holds no servers")
            if rack.cooling is None:
                warning(rack_path, "cooling rack without cooling unit details")
            unit = rack.cooling_unit
            if unit.sensor_profile and unit.sensor_profile not in profiles:
                error(rack_path, f"unknown sensor profile '{unit.sensor_profile}'")
            if unit.management.host:
                ips[unit.management.host].append(f"{rack_path}.cooling.management")
        elif rack.cooling is not None:
            warning(rack_path, "cooling unit details on a server rack are ignored")

        occupant: dict[int, str] = {}
        for server in rack.servers:
            path = f"{rack_path}.servers[{server.id}]"
            server_ids[server.id] += 1
            if server.top_u > rack.height_u:
                error(path, f"occupies U{server.u_position}-U{server.top_u}, the rack has {rack.height_u} U")
            for u in server.units:
                if u in occupant:
                    error(path, f"U{u} is already taken by '{occupant[u]}'")
                else:
                    occupant[u] = server.id
            if server.sensor_profile and server.sensor_profile not in profiles:
                error(path, f"unknown sensor profile '{server.sensor_profile}'")
            for interface in server.interfaces:
                if interface.ip is not None:
                    ips[str(interface.ip)].append(path)
            if server.management.host:
                ips[server.management.host].append(f"{path}.management")
            if server.service_tag:
                service_tags[server.service_tag.upper()].append(path)
            if server.management.protocol.value in ("idrac_redfish", "redfish", "ipmi") and not server.management.host:
                warning(path, f"management protocol '{server.management.protocol.value}' without a host")
            if (
                server.purchase_date
                and server.warranty_expiry
                and server.warranty_expiry < server.purchase_date
            ):
                warning(path, "warranty expires before the purchase date")

    for rack_id, count in rack_ids.items():
        if count > 1:
            error(f"racks[{rack_id}]", f"rack id used {count} times")
    for server_id, count in server_ids.items():
        if count > 1:
            error(f"servers[{server_id}]", f"server id used {count} times")
        if server_id in rack_ids:
            error(f"servers[{server_id}]", "server id is also a rack id (telemetry would be ambiguous)")
    for ip, paths in ips.items():
        if len(paths) > 1:
            error(paths[1], f"address {ip} is also used by {', '.join(paths[:1] + paths[2:])}")
    for tag, paths in service_tags.items():
        if len(paths) > 1:
            error(paths[1], f"service tag {tag} is also used by {', '.join(paths[:1] + paths[2:])}")
    return issues


def errors(issues: list[Issue]) -> list[Issue]:
    return [issue for issue in issues if issue.severity is Severity.ERROR]
