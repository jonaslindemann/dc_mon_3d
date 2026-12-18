"""Server properties the viewer can show and colour by.

Each PropertyDef describes one property: how to get its value for a server, what kind it is,
its unit and range, and its warning and critical levels. Inventory fields, telemetry channels and
the free-form ``extra`` keys of the JSON all appear here the same way, so the viewer needs no
special code for any of them:

* NUMERIC and BOOLEAN properties are coloured with a colormap over ``range``.
* CATEGORICAL properties are coloured with a discrete palette, one colour per value.
* TEXT and DATE properties are shown in the property window only.

default_registry() describes servers, rack_registry() server racks (totals over their servers)
and cooling_registry() cooling racks. Getters take
the device (a Server or a cooling Rack) and a PropertyContext.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum

from .entities import Inventory, Rack, Server, ServerStatus
from .sensors import Zone
from .telemetry import TelemetryStore, utc_now


class Kind(str, Enum):
    NUMERIC = "numeric"
    CATEGORICAL = "categorical"
    BOOLEAN = "boolean"
    DATE = "date"
    TEXT = "text"

    @property
    def colourable(self) -> bool:
        return self in (Kind.NUMERIC, Kind.CATEGORICAL, Kind.BOOLEAN)


class Level(str, Enum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass
class PropertyContext:
    inventory: Inventory
    store: TelemetryStore | None = None
    now: datetime = field(default_factory=utc_now)

    @property
    def today(self) -> date:
        return self.now.date()


Getter = Callable[[Server | Rack, PropertyContext], object]


@dataclass(frozen=True)
class PropertyDef:
    key: str
    label: str
    kind: Kind
    group: str
    getter: Getter
    unit: str = ""
    range: tuple[float, float] | None = None  # colour scale for NUMERIC
    warn: float | None = None
    crit: float | None = None
    colormap: str | None = None  # a hint for the viewer, e.g. "inferno"
    live: bool = False  # comes from telemetry, changes all the time

    def value(self, server: Server, context: PropertyContext) -> object:
        return self.getter(server, context)

    def level(self, value: object) -> Level:
        """Warning or critical level of a numeric value (higher is worse)."""
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return Level.OK
        if self.crit is not None and value >= self.crit:
            return Level.CRITICAL
        if self.warn is not None and value >= self.warn:
            return Level.WARNING
        return Level.OK

    def format(self, value: object) -> str:
        if value is None:
            return "–"
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, float):
            text = f"{value:.0f}" if value.is_integer() or abs(value) >= 1000 else f"{value:.1f}"
            return f"{text} {self.unit}".strip()
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Enum):
            return str(value.value)
        return f"{value} {self.unit}".strip() if self.unit else str(value)


class PropertyRegistry:
    def __init__(self, definitions: list[PropertyDef] | None = None) -> None:
        self._defs: dict[str, PropertyDef] = {}
        for definition in definitions or []:
            self.register(definition)

    def register(self, definition: PropertyDef) -> None:
        self._defs[definition.key] = definition

    def __getitem__(self, key: str) -> PropertyDef:
        return self._defs[key]

    def __contains__(self, key: str) -> bool:
        return key in self._defs

    def __iter__(self) -> Iterator[PropertyDef]:
        return iter(self._defs.values())

    def __len__(self) -> int:
        return len(self._defs)

    def colourable(self) -> list[PropertyDef]:
        return [d for d in self if d.kind.colourable]

    def groups(self) -> dict[str, list[PropertyDef]]:
        grouped: dict[str, list[PropertyDef]] = {}
        for definition in self:
            grouped.setdefault(definition.group, []).append(definition)
        return grouped

    def value(self, key: str, server: Server, context: PropertyContext) -> object:
        return self._defs[key].value(server, context)

    def categories(self, key: str, context: PropertyContext) -> list[str]:
        """The distinct values of a categorical property over the inventory, for a legend."""
        definition = self._defs[key]
        values = {definition.format(definition.value(s, context)) for s in context.inventory.servers()}
        return sorted(values)

    def discover_extras(self, inventory: Inventory) -> list[PropertyDef]:
        """Register a property for each key found in the servers' ``extra`` dictionaries."""
        kinds: dict[str, set[type]] = {}
        for server in inventory.servers():
            for name, value in server.extra.items():
                if value is not None:
                    kinds.setdefault(name, set()).add(type(value))
        added = []
        for name, types in sorted(kinds.items()):
            if types == {bool}:
                kind = Kind.BOOLEAN
            elif types <= {int, float}:
                kind = Kind.NUMERIC
            else:
                kind = Kind.CATEGORICAL
            values = [s.extra.get(name) for s in inventory.servers()]
            numbers = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
            value_range = (min(numbers), max(numbers)) if kind is Kind.NUMERIC and numbers else None
            definition = PropertyDef(
                key=f"extra.{name}",
                label=name.replace("_", " ").capitalize(),
                kind=kind,
                group="Custom",
                getter=_extra_getter(name, kind),
                range=value_range,
            )
            self.register(definition)
            added.append(definition)
        return added


def _extra_getter(name: str, kind: Kind) -> Getter:
    def get(server: Server, _: PropertyContext) -> object:
        value = server.extra.get(name)
        if kind is Kind.CATEGORICAL and value is not None:
            return str(value)
        return value

    return get


# --- Built-in properties -------------------------------------------------------------------


def _channel(key: str) -> Getter:
    def get(server: Server, context: PropertyContext) -> float | None:
        return context.store.value(server.id, key) if context.store else None

    return get


def _delta_t(server: Server, context: PropertyContext) -> float | None:
    if context.store is None:
        return None
    front = context.store.zone_temperature(server.id, Zone.FRONT)
    back = context.store.zone_temperature(server.id, Zone.BACK)
    return back - front if front is not None and back is not None else None


def _data_state(server: Server, context: PropertyContext) -> str:
    if server.status in (ServerStatus.OFFLINE, ServerStatus.DECOMMISSIONED):
        return "not monitored"
    if context.store is None or context.store.last_seen(server.id) is None:
        return "no data"
    return "stale" if context.store.is_stale(server.id) else "live"


def _warranty_state(server: Server, context: PropertyContext) -> str:
    if server.warranty_expiry is None:
        return "unknown"
    days = (server.warranty_expiry - context.today).days
    if days < 0:
        return "expired"
    return "expires < 90 days" if days < 90 else "valid"


def _age_years(server: Server, context: PropertyContext) -> float | None:
    if server.purchase_date is None:
        return None
    return (context.today - server.purchase_date).days / 365.25


def _attr(name: str) -> Getter:
    return lambda server, _: getattr(server, name)


def _rack_attr(name: str) -> Getter:
    return lambda server, context: getattr(context.inventory.rack_of(server.id), name)


def _ips(server: Server, _: PropertyContext) -> str | None:
    found = [f"{i.name}: {i.ip}" for i in server.interfaces if i.ip is not None]
    return ", ".join(found) or None


def builtin_properties() -> list[PropertyDef]:
    P, K = PropertyDef, Kind
    return [
        # Telemetry
        P("temp_front", "Front (inlet) temperature", K.NUMERIC, "Telemetry", _channel("temp_front"),
          "°C", (15.0, 35.0), warn=27.0, crit=32.0, colormap="inferno", live=True),
        P("temp_internal", "Internal temperature", K.NUMERIC, "Telemetry", _channel("temp_internal"),
          "°C", (30.0, 95.0), warn=80.0, crit=90.0, colormap="inferno", live=True),
        P("temp_back", "Back (exhaust) temperature", K.NUMERIC, "Telemetry", _channel("temp_back"),
          "°C", (20.0, 55.0), warn=45.0, crit=50.0, colormap="inferno", live=True),
        P("delta_t", "Temperature rise front to back", K.NUMERIC, "Telemetry", _delta_t,
          "°C", (0.0, 25.0), warn=18.0, crit=22.0, colormap="magma", live=True),
        P("power_w", "Power draw", K.NUMERIC, "Telemetry", _channel("power_w"),
          "W", (0.0, 1000.0), colormap="viridis", live=True),
        P("fan_rpm", "Fan speed (mean)", K.NUMERIC, "Telemetry", _channel("fan_rpm"),
          "RPM", (0.0, 18000.0), warn=14000.0, crit=16000.0, colormap="viridis", live=True),
        P("cpu_load_pct", "CPU load", K.NUMERIC, "Telemetry", _channel("cpu_load_pct"),
          "%", (0.0, 100.0), colormap="viridis", live=True),
        P("data_state", "Data", K.CATEGORICAL, "Telemetry", _data_state, live=True),
        # Identity
        P("name", "Name", K.TEXT, "Identity", _attr("name")),
        P("dns_name", "DNS name", K.TEXT, "Identity", _attr("dns_name")),
        P("role", "Role", K.CATEGORICAL, "Identity", _attr("role")),
        P("owner", "Owner", K.CATEGORICAL, "Identity", _attr("owner")),
        P("tags", "Tags", K.TEXT, "Identity", lambda s, _: ", ".join(s.tags) or None),
        # Network
        P("primary_ip", "Primary IP", K.TEXT, "Network", lambda s, _: s.primary_ip),
        P("ips", "Interfaces", K.TEXT, "Network", _ips),
        P("mgmt_host", "Management address", K.TEXT, "Network", lambda s, _: s.management.host),
        P("mgmt_protocol", "Management protocol", K.CATEGORICAL, "Network",
          lambda s, _: s.management.protocol.value),
        # Hardware
        P("vendor", "Vendor", K.CATEGORICAL, "Hardware", _attr("vendor")),
        P("model", "Model", K.CATEGORICAL, "Hardware", _attr("model")),
        P("service_tag", "Service tag", K.TEXT, "Hardware", _attr("service_tag")),
        P("serial_number", "Serial number", K.TEXT, "Hardware", _attr("serial_number")),
        P("asset_tag", "Asset tag", K.TEXT, "Hardware", _attr("asset_tag")),
        P("cpu_model", "CPU", K.CATEGORICAL, "Hardware", lambda s, _: s.cpu.model if s.cpu else None),
        P("cpu_cores", "CPU cores", K.NUMERIC, "Hardware",
          lambda s, _: float(s.cpu.total_cores) if s.cpu else None, range=(0.0, 256.0), colormap="viridis"),
        P("memory_gb", "Memory", K.NUMERIC, "Hardware", _attr("memory_gb"), "GB", (0.0, 2048.0),
          colormap="viridis"),
        P("storage_tb", "Storage", K.NUMERIC, "Hardware",
          lambda s, _: sum(d.capacity_gb * d.count for d in s.drives) / 1000 if s.drives else None,
          "TB", (0.0, 100.0), colormap="viridis"),
        P("gpu_count", "GPUs", K.NUMERIC, "Hardware", lambda s, _: float(len(s.gpus)), range=(0.0, 8.0),
          colormap="viridis"),
        P("psu", "Power supplies", K.TEXT, "Hardware",
          lambda s, _: f"{s.psu_count} × {s.psu_watts:g} W" if s.psu_count and s.psu_watts else None),
        # Placement
        P("rack", "Rack", K.CATEGORICAL, "Placement", _rack_attr("name")),
        P("row", "Row", K.CATEGORICAL, "Placement", _rack_attr("row")),
        P("room", "Room", K.CATEGORICAL, "Placement", _rack_attr("room")),
        P("u_position", "Lowest unit", K.NUMERIC, "Placement", _attr("u_position"), range=(1.0, 42.0)),
        P("height_u", "Height", K.NUMERIC, "Placement", _attr("height_u"), "U", (1.0, 4.0)),
        # Lifecycle
        P("status", "Status", K.CATEGORICAL, "Lifecycle", lambda s, _: s.status.value),
        P("os", "Operating system", K.CATEGORICAL, "Lifecycle", _attr("os")),
        P("firmware", "Firmware", K.TEXT, "Lifecycle",
          lambda s, _: ", ".join(f"{k} {v}" for k, v in s.firmware.items()) or None),
        P("purchase_date", "Purchased", K.DATE, "Lifecycle", _attr("purchase_date")),
        P("warranty_expiry", "Warranty until", K.DATE, "Lifecycle", _attr("warranty_expiry")),
        P("warranty_state", "Warranty", K.CATEGORICAL, "Lifecycle", _warranty_state),
        P("age_years", "Age", K.NUMERIC, "Lifecycle", _age_years, "years", (0.0, 8.0), warn=5.0, crit=7.0,
          colormap="viridis"),
    ]


def default_registry(inventory: Inventory | None = None) -> PropertyRegistry:
    """The built-in properties, plus the inventory's ``extra`` keys if one is given."""
    registry = PropertyRegistry(builtin_properties())
    if inventory is not None:
        registry.discover_extras(inventory)
    return registry


# --- Cooling racks -------------------------------------------------------------------------


def _cooling_delta_t(rack: Rack, context: PropertyContext) -> float | None:
    if context.store is None:
        return None
    supply = context.store.zone_temperature(rack.id, Zone.FRONT)
    returned = context.store.zone_temperature(rack.id, Zone.BACK)
    return returned - supply if supply is not None and returned is not None else None


def _cooling_utilisation(rack: Rack, context: PropertyContext) -> float | None:
    capacity = rack.cooling_unit.cooling_capacity_kw
    output = context.store.value(rack.id, "cooling_kw") if context.store else None
    return 100.0 * output / capacity if capacity and output is not None else None


def _cooling_data_state(rack: Rack, context: PropertyContext) -> str:
    if rack.cooling_unit.status in (ServerStatus.OFFLINE, ServerStatus.DECOMMISSIONED):
        return "not monitored"
    if context.store is None or context.store.last_seen(rack.id) is None:
        return "no data"
    return "stale" if context.store.is_stale(rack.id) else "live"


def _unit(name: str) -> Getter:
    return lambda rack, _: getattr(rack.cooling_unit, name)


def cooling_properties() -> list[PropertyDef]:
    P, K = PropertyDef, Kind
    return [
        # Telemetry
        P("temp_front", "Supply air", K.NUMERIC, "Telemetry", _channel("temp_front"),
          "°C", (14.0, 30.0), warn=24.0, crit=27.0, colormap="inferno", live=True),
        P("temp_back", "Return air", K.NUMERIC, "Telemetry", _channel("temp_back"),
          "°C", (20.0, 50.0), warn=40.0, crit=45.0, colormap="inferno", live=True),
        P("delta_t", "Air temperature difference", K.NUMERIC, "Telemetry", _cooling_delta_t,
          "°C", (0.0, 25.0), colormap="magma", live=True),
        P("cooling_kw", "Cooling output", K.NUMERIC, "Telemetry", _channel("cooling_kw"),
          "kW", (0.0, 50.0), colormap="viridis", live=True),
        P("cooling_pct", "Cooling utilisation", K.NUMERIC, "Telemetry", _cooling_utilisation,
          "%", (0.0, 100.0), warn=85.0, crit=95.0, colormap="viridis", live=True),
        P("fan_pct", "Fan speed", K.NUMERIC, "Telemetry", _channel("fan_pct"),
          "%", (0.0, 100.0), warn=90.0, colormap="viridis", live=True),
        P("water_in_c", "Water in", K.NUMERIC, "Telemetry", _channel("water_in_c"),
          "°C", (5.0, 30.0), colormap="viridis", live=True),
        P("water_out_c", "Water out", K.NUMERIC, "Telemetry", _channel("water_out_c"),
          "°C", (5.0, 35.0), colormap="viridis", live=True),
        P("valve_pct", "Valve", K.NUMERIC, "Telemetry", _channel("valve_pct"),
          "%", (0.0, 100.0), colormap="viridis", live=True),
        P("flow_lpm", "Water flow", K.NUMERIC, "Telemetry", _channel("flow_lpm"),
          "l/min", (0.0, 150.0), colormap="viridis", live=True),
        P("data_state", "Data", K.CATEGORICAL, "Telemetry", _cooling_data_state, live=True),
        # Identity and equipment
        P("name", "Name", K.TEXT, "Identity", lambda r, _: r.name),
        P("owner", "Owner", K.CATEGORICAL, "Identity", lambda r, _: r.owner),
        P("vendor", "Vendor", K.CATEGORICAL, "Equipment", _unit("vendor")),
        P("model", "Model", K.CATEGORICAL, "Equipment", _unit("model")),
        P("serial_number", "Serial number", K.TEXT, "Equipment", _unit("serial_number")),
        P("asset_tag", "Asset tag", K.TEXT, "Equipment", _unit("asset_tag")),
        P("medium", "Medium", K.CATEGORICAL, "Equipment", _unit("medium")),
        P("cooling_capacity_kw", "Capacity", K.NUMERIC, "Equipment", _unit("cooling_capacity_kw"),
          "kW", (0.0, 60.0), colormap="viridis"),
        P("airflow_m3h", "Air flow", K.NUMERIC, "Equipment", _unit("airflow_m3h"), "m³/h"),
        P("supply_setpoint_c", "Supply set point", K.NUMERIC, "Equipment", _unit("supply_setpoint_c"), "°C"),
        P("status", "Status", K.CATEGORICAL, "Equipment", lambda r, _: r.cooling_unit.status.value),
        P("firmware", "Firmware", K.TEXT, "Equipment",
          lambda r, _: ", ".join(f"{k} {v}" for k, v in r.cooling_unit.firmware.items()) or None),
        # Network and placement
        P("mgmt_host", "Management address", K.TEXT, "Network", lambda r, _: r.cooling_unit.management.host),
        P("mgmt_protocol", "Management protocol", K.CATEGORICAL, "Network",
          lambda r, _: r.cooling_unit.management.protocol.value),
        P("row", "Row", K.CATEGORICAL, "Placement", lambda r, _: r.row),
        P("room", "Room", K.CATEGORICAL, "Placement", lambda r, _: r.room),
    ]


def cooling_registry() -> PropertyRegistry:
    return PropertyRegistry(cooling_properties())


# --- Server racks: totals over their servers -----------------------------------------------

_ACTIVE = (ServerStatus.PRODUCTION, ServerStatus.STAGING, ServerStatus.MAINTENANCE)


def nominal_power_w(server: Server) -> float:
    """Planned draw of a server: its nominal power, else one power supply's rating."""
    if server.nominal_power_w is not None:
        return server.nominal_power_w
    return server.psu_watts or 0.0


def _calculated_kw(rack: Rack, _: PropertyContext) -> float:
    return sum(nominal_power_w(s) for s in rack.servers if s.status in _ACTIVE) / 1000.0


def _measured_kw(rack: Rack, context: PropertyContext) -> float | None:
    if context.store is None:
        return None
    values = [context.store.value(s.id, "power_w") for s in rack.servers]
    values = [v for v in values if v is not None]
    return sum(values) / 1000.0 if values else None


def _of_budget(kw: Getter) -> Getter:
    def get(rack: Rack, context: PropertyContext) -> float | None:
        value = kw(rack, context)
        return 100.0 * value / rack.max_power_kw if value is not None and rack.max_power_kw else None

    return get


def _hottest(key: str) -> Getter:
    def get(rack: Rack, context: PropertyContext) -> float | None:
        if context.store is None:
            return None
        values = [context.store.value(s.id, key) for s in rack.servers]
        values = [v for v in values if v is not None]
        return max(values) if values else None

    return get


def rack_properties() -> list[PropertyDef]:
    P, K = PropertyDef, Kind
    return [
        P("name", "Name", K.TEXT, "Identity", lambda r, _: r.name),
        P("owner", "Owner", K.CATEGORICAL, "Identity", lambda r, _: r.owner),
        P("row", "Row", K.CATEGORICAL, "Placement", lambda r, _: r.row),
        P("room", "Room", K.CATEGORICAL, "Placement", lambda r, _: r.room),
        P("cooling_zone", "Cooling zone", K.CATEGORICAL, "Placement", lambda r, _: r.cooling_zone),
        P("pdus", "PDUs", K.TEXT, "Power", lambda r, _: ", ".join(r.pdus) or None),
        # Space
        P("space", "Space", K.TEXT, "Space", lambda r, _: f"{r.used_units()} / {r.height_u} U"),
        P("space_pct", "Space used", K.NUMERIC, "Space", lambda r, _: 100.0 * r.fill_ratio,
          "%", (0.0, 100.0), warn=80.0, crit=90.0, colormap="viridis"),
        P("free_u", "Free units", K.NUMERIC, "Space", lambda r, _: float(len(r.free_units())),
          "U", (0.0, 42.0), colormap="viridis"),
        P("server_count", "Servers", K.NUMERIC, "Space", lambda r, _: float(len(r.servers)),
          range=(0.0, 42.0), colormap="viridis"),
        # Power
        P("max_power_kw", "Power budget", K.NUMERIC, "Power", lambda r, _: r.max_power_kw, "kW"),
        P("calculated_power_kw", "Calculated power", K.NUMERIC, "Power", _calculated_kw,
          "kW", (0.0, 30.0), colormap="viridis"),
        P("calculated_power_pct", "Calculated power of budget", K.NUMERIC, "Power", _of_budget(_calculated_kw),
          "%", (0.0, 120.0), warn=80.0, crit=100.0, colormap="viridis"),
        P("measured_power_kw", "Measured power", K.NUMERIC, "Power", _measured_kw,
          "kW", (0.0, 30.0), colormap="viridis", live=True),
        P("measured_power_pct", "Measured power of budget", K.NUMERIC, "Power", _of_budget(_measured_kw),
          "%", (0.0, 120.0), warn=80.0, crit=100.0, colormap="viridis", live=True),
        # Temperatures: the hottest server, since that is the one at risk
        P("inlet_c", "Inlet temperature (hottest)", K.NUMERIC, "Telemetry", _hottest("temp_front"),
          "°C", (15.0, 35.0), warn=27.0, crit=32.0, colormap="inferno", live=True),
        P("outlet_c", "Outlet temperature (hottest)", K.NUMERIC, "Telemetry", _hottest("temp_back"),
          "°C", (20.0, 55.0), warn=45.0, crit=50.0, colormap="inferno", live=True),
    ]


def rack_registry() -> PropertyRegistry:
    return PropertyRegistry(rack_properties())
