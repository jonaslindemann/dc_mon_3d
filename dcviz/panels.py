"""The property window: everything known about the selected server, rack, cooler or item.

The values come from the property registries of dcmodel, so a property added there appears here
without changes. Values over their warning or critical level are coloured.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from dcmodel import Kind, Level, PropertyContext, PropertyRegistry, ReadingStatus
from ivf2 import ui

from .selection import Selection, find_equipment

if TYPE_CHECKING:
    from .app import DcMonitorWindow

GREY = (0.6, 0.6, 0.6)
LEVEL_COLORS = {Level.WARNING: (1.0, 0.78, 0.25), Level.CRITICAL: (1.0, 0.38, 0.32)}
STATUS_COLORS = {
    ReadingStatus.WARNING: LEVEL_COLORS[Level.WARNING],
    ReadingStatus.CRITICAL: LEVEL_COLORS[Level.CRITICAL],
    ReadingStatus.MISSING: GREY,
    ReadingStatus.ERROR: LEVEL_COLORS[Level.CRITICAL],
}
OPEN_GROUPS = {"Identity", "Telemetry", "Network", "Space", "Power", "Equipment"}
KIND_TITLES = {"server": "Server", "rack": "Rack", "cooler": "Cooling unit", "equipment": "Room equipment"}

LEVEL_TAGS = {Level.WARNING: "WARN", Level.CRITICAL: "CRIT"}


def _value_line(definition, value, context: PropertyContext, device_id: str | None) -> None:
    text = f"{definition.label}: {definition.format(value)}"
    color = LEVEL_COLORS.get(definition.level(value))
    if value is None:
        color = GREY
    elif definition.live and device_id and context.store is not None and context.store.is_stale(device_id):
        color, text = GREY, text + " (stale)"
    ui.text(text, color=color) if color else ui.text(text)


def _registry_sections(registry: PropertyRegistry, obj, context: PropertyContext, device_id: str | None) -> None:
    for group, definitions in registry.groups().items():
        if not ui.section(group, open=group in OPEN_GROUPS):
            continue
        for definition in definitions:
            value = definition.value(obj, context)
            if value is None and definition.kind is Kind.TEXT:
                continue  # empty identity fields add nothing
            _value_line(definition, value, context, device_id)


def history_series(window: DcMonitorWindow, registry: PropertyRegistry, device_id: str):
    """(definition, values, seconds covered) of every live numeric property with a history."""
    store = window.store
    if store is None:
        return []
    out = []
    for definition in registry:
        if not definition.live or definition.kind is not Kind.NUMERIC:
            continue
        points = store.history(device_id, definition.key)
        if len(points) < 2:
            continue
        seconds = (points[-1][0] - points[0][0]).total_seconds()
        out.append((definition, np.asarray([v for _, v in points], dtype=np.float32), seconds))
    return out


def _span(seconds: float) -> str:
    return f"{seconds / 60:.0f} min" if seconds >= 120 else f"{seconds:.0f} s"


def _history(window: DcMonitorWindow, registry: PropertyRegistry, device_id: str) -> None:
    series = history_series(window, registry, device_id)
    if not series:
        return
    longest = max(seconds for _d, _v, seconds in series)
    if not ui.section(f"History (last {_span(longest)})", open=True):
        return
    with ui.group(f"history-{device_id}"):
        for definition, values, _seconds in series:
            last = float(values[-1])
            color = LEVEL_COLORS.get(definition.level(last))
            text = (f"{definition.label}: {definition.format(last)}   "
                    f"min {values.min():.1f}, max {values.max():.1f}")
            ui.text(text, color=color) if color else ui.text(text)
            ui.plot_lines(f"##{definition.key}", values, height=36)


def _alerts(window: DcMonitorWindow, device_ids: set[str]) -> None:
    monitor = window.alerts
    if monitor is None:
        return
    alerts = [a for a in monitor.alerts() if a.device_id in device_ids]
    if not alerts or not ui.section(f"Alerts ({len(alerts)})", open=True):
        return
    for alert in alerts:
        who = "" if len(device_ids) == 1 else f"{window.describe_device(alert.device_id)}: "
        since = alert.since.astimezone().strftime("%H:%M:%S")
        ui.text(f"{LEVEL_TAGS[alert.level]} {who}{alert.label} {alert.value_text()}, since {since}",
                color=LEVEL_COLORS[alert.level], wrap=True)


def _sensors(window: DcMonitorWindow, device_id: str) -> None:
    store = window.store
    if store is None:
        return
    readings = store.sensors(device_id)
    if not readings or not ui.section(f"Sensors ({len(readings)})", open=False):
        return
    for name in sorted(readings):
        reading = readings[name]
        value = "–" if reading.value is None else f"{reading.value:g} {reading.unit}".strip()
        text = f"{name}: {value}"
        if reading.status is not ReadingStatus.OK:
            text += f" ({reading.status.value})"
        color = STATUS_COLORS.get(reading.status)
        ui.text(text, color=color) if color else ui.text(text)


def property_window(window: DcMonitorWindow) -> None:
    selection: Selection | None = window.selection
    if selection is None:
        return
    inventory = window.inventory
    context = window.property_context()
    height = window.properties_height()
    with ui.window("Properties", placement="top_right", size=(430, height), closable=True) as panel:
        if panel.closed:
            window.select(None)
            return
        title = KIND_TITLES[selection.kind]
        if selection.kind == "equipment":
            item = find_equipment(inventory, selection.id)
            ui.text(f"{title}: {item.name if item else selection.id}")
        elif selection.kind == "server":
            server = inventory.server(selection.id)
            rack = inventory.rack_of(server.id)
            ui.text(f"{title}: {server.name}")
            ui.text(f"{rack.name}, U{server.u_position}" + (f"-U{server.top_u}" if server.height_u > 1 else ""),
                    color=GREY)
        else:
            ui.text(f"{title}: {inventory.rack(selection.id).name}")

        # Actions
        if selection.kind != "equipment":
            if ui.button("Front view"):
                window.focus(selection, side="front")
            ui.same_line()
            if ui.button("Back view"):
                window.focus(selection, side="back")
            ui.same_line()
        if selection.kind == "server":
            if ui.button("Select rack"):
                window.select(Selection("rack", inventory.rack_of(selection.id).id))
                return
            ui.same_line()
        if ui.button("Clear"):
            window.select(None)
            return
        ui.separator()

        if selection.kind == "rack":
            _alerts(window, {selection.id} | {s.id for s in inventory.rack(selection.id).servers})
        elif selection.kind != "equipment":
            _alerts(window, {selection.id})

        if selection.kind == "server":
            server = inventory.server(selection.id)
            _registry_sections(window.server_properties, server, context, server.id)
            _history(window, window.server_properties, server.id)
            _sensors(window, server.id)
        elif selection.kind == "cooler":
            rack = inventory.rack(selection.id)
            _registry_sections(window.cooler_properties, rack, context, rack.id)
            _history(window, window.cooler_properties, rack.id)
            _sensors(window, rack.id)
        elif selection.kind == "rack":
            rack = inventory.rack(selection.id)
            _registry_sections(window.rack_properties, rack, context, None)
            if rack.servers and ui.section(f"Servers ({len(rack.servers)})", open=True):
                with ui.group(f"servers-{rack.id}"):
                    for server in sorted(rack.servers, key=lambda s: -s.u_position):
                        if ui.button(f"U{server.u_position:02d}  {server.name}"):
                            window.select(Selection("server", server.id))
        else:
            item = find_equipment(inventory, selection.id)
            if item is not None:
                ui.text(f"Kind: {item.kind.value.replace('_', ' ')}")
                ui.text(f"Shape: {item.shape.value}")
                ui.text(f"Size: {item.size_m[0]:.2f} x {item.size_m[1]:.2f} m, height {item.height_m:.2f} m")
                ui.text(f"Position: ({item.position_m[0]:.2f}, {item.position_m[1]:.2f}) m")
                if item.notes:
                    ui.text(item.notes, wrap=True)
