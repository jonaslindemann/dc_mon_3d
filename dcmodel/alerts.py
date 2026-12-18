"""Alerts: live values over their warning or critical level, and devices that stopped reporting.

The AlertMonitor looks at every live NUMERIC property with a warn or crit level in the server,
rack and cooling registries (see dcmodel.properties), so a new property with levels raises alerts
without code here. It also passes on what the BMC itself flags (a reading with status warning or
critical), and raises "No data" for a polled device that has not reported for a while.

An alert drops to a lower level only when its value is clearly below the threshold (hysteresis),
so a value that hovers around a level does not flap. Every change (raised, changed level,
cleared) is kept in a bounded log.

The rack temperatures are the hottest of their servers, which alert themselves, so they are left
out (RACK_KEYS_SKIPPED).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .entities import Inventory, Rack, Server, ServerStatus
from .properties import (
    Kind,
    Level,
    PropertyContext,
    PropertyDef,
    PropertyRegistry,
    cooling_registry,
    default_registry,
    rack_registry,
)
from .telemetry import ReadingStatus, TelemetryStore, utc_now

RANK = {Level.OK: 0, Level.WARNING: 1, Level.CRITICAL: 2}
NO_DATA = "no_data"
SENSOR_PREFIX = "sensor:"
RACK_KEYS_SKIPPED = {"inlet_c", "outlet_c"}
_NOT_POLLED = (ServerStatus.OFFLINE, ServerStatus.DECOMMISSIONED)
_SENSOR_LEVELS = {ReadingStatus.WARNING: Level.WARNING, ReadingStatus.CRITICAL: Level.CRITICAL}


@dataclass(frozen=True)
class Alert:
    kind: str  # "server", "rack" or "cooler"
    device_id: str
    key: str  # property key, NO_DATA, or SENSOR_PREFIX + the BMC's sensor name
    label: str
    level: Level
    value: float | None
    unit: str
    threshold: float | None  # the level that was crossed
    since: datetime  # when it was raised (a change of level keeps it)
    updated: datetime

    @property
    def id(self) -> tuple[str, str]:
        return (self.device_id, self.key)

    def value_text(self) -> str:
        if self.value is None:
            return ""
        text = f"{self.value:.1f} {self.unit}".strip()
        if self.threshold is not None:
            text += f" (limit {self.threshold:g})"
        return text


@dataclass(frozen=True)
class AlertEvent:
    time: datetime
    kind: str
    device_id: str
    key: str
    label: str
    old: Level  # OK when raised
    new: Level  # OK when cleared
    value: float | None
    unit: str

    @property
    def action(self) -> str:
        if self.old is Level.OK:
            return "raised"
        if self.new is Level.OK:
            return "cleared"
        return "rose" if RANK[self.new] > RANK[self.old] else "fell"


def alert_rules(registry: PropertyRegistry, skip: set[str] = frozenset()) -> list[PropertyDef]:
    """The properties of a registry that can raise alerts: live, numeric and with levels."""
    return [d for d in registry
            if d.live and d.kind is Kind.NUMERIC and (d.warn is not None or d.crit is not None) and d.key not in skip]


class AlertMonitor:
    def __init__(
        self,
        inventory: Inventory,
        *,
        servers: PropertyRegistry | None = None,
        racks: PropertyRegistry | None = None,
        coolers: PropertyRegistry | None = None,
        hysteresis: float = 0.03,
        no_data_grace_s: float = 60.0,
        sensor_alerts: bool = True,
        log_length: int = 500,
    ) -> None:
        self.inventory = inventory
        self.rules = {
            "server": alert_rules(servers or default_registry(inventory)),
            "rack": alert_rules(racks or rack_registry(), RACK_KEYS_SKIPPED),
            "cooler": alert_rules(coolers or cooling_registry()),
        }
        self.hysteresis = hysteresis  # as a fraction of a property's range
        self.no_data_grace = timedelta(seconds=no_data_grace_s)
        self.sensor_alerts = sensor_alerts
        self.active: dict[tuple[str, str], Alert] = {}
        self.log: deque[AlertEvent] = deque(maxlen=log_length)
        self.version = 0  # grows with every change of the active alerts
        self._started: datetime | None = None

    # --- Evaluation ---------------------------------------------------------------------------

    def _devices(self) -> Iterator[tuple[str, Server | Rack]]:
        for rack in self.inventory.racks:
            if rack.is_cooling:
                yield "cooler", rack
            else:
                yield "rack", rack
                for server in rack.servers:
                    yield "server", server

    def _margin(self, definition: PropertyDef) -> float:
        if definition.range is not None:
            return self.hysteresis * (definition.range[1] - definition.range[0])
        return 0.5

    def _level(self, definition: PropertyDef, value: float, previous: Level) -> tuple[Level, float | None]:
        level = definition.level(value)
        if RANK[level] < RANK[previous]:
            # Keep the higher level until the value is clearly below its threshold
            threshold = definition.crit if previous is Level.CRITICAL else definition.warn
            if threshold is not None and value > threshold - self._margin(definition):
                level = previous
        threshold = {Level.CRITICAL: definition.crit, Level.WARNING: definition.warn}.get(level)
        return level, threshold

    def evaluate(self, store: TelemetryStore | None, now: datetime | None = None) -> list[AlertEvent]:
        """Check everything once; returns what changed (also added to the log)."""
        now = now or (store.clock() if store is not None else utc_now())
        if self._started is None:
            self._started = now
        context = PropertyContext(self.inventory, store, now)
        found: dict[tuple[str, str], tuple] = {}

        for kind, device in self._devices():
            polled = kind != "rack"
            if polled and self.inventory.status_of(device) in _NOT_POLLED:
                continue
            if polled and store is not None and store.is_stale(device.id):
                seen = store.last_seen(device.id)
                if seen is not None or now - self._started >= self.no_data_grace:
                    found[(device.id, NO_DATA)] = (kind, "No data", Level.WARNING, None, "", None)
                continue  # old values raise nothing more
            for definition in self.rules[kind]:
                value = definition.value(device, context)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                previous = self.active.get((device.id, definition.key))
                level, threshold = self._level(definition, float(value), previous.level if previous else Level.OK)
                if level is not Level.OK:
                    found[(device.id, definition.key)] = (kind, definition.label, level, float(value),
                                                         definition.unit, threshold)
            if polled and self.sensor_alerts and store is not None:
                for name, reading in store.sensors(device.id).items():
                    level = _SENSOR_LEVELS.get(reading.status)
                    if level is not None:
                        found[(device.id, SENSOR_PREFIX + name)] = (kind, f"{name} (BMC)", level, reading.value,
                                                                   reading.unit, None)
        return self._update(found, now)

    def _update(self, found: dict, now: datetime) -> list[AlertEvent]:
        events: list[AlertEvent] = []
        for key, (kind, label, level, value, unit, threshold) in found.items():
            old = self.active.get(key)
            if old is None:
                self.active[key] = Alert(kind, key[0], key[1], label, level, value, unit, threshold, now, now)
                events.append(AlertEvent(now, kind, key[0], key[1], label, Level.OK, level, value, unit))
            else:
                self.active[key] = replace(old, level=level, value=value, threshold=threshold, updated=now)
                if level is not old.level:
                    events.append(AlertEvent(now, kind, key[0], key[1], label, old.level, level, value, unit))
        for key in [k for k in self.active if k not in found]:
            old = self.active.pop(key)
            events.append(AlertEvent(now, old.kind, old.device_id, old.key, old.label, old.level, Level.OK,
                                     old.value, old.unit))
        if events:
            self.log.extend(events)
            self.version += 1
        return events

    # --- Questions ----------------------------------------------------------------------------

    def alerts(self) -> list[Alert]:
        """Active alerts, critical first, then the oldest first."""
        return sorted(self.active.values(), key=lambda a: (-RANK[a.level], a.since, a.device_id, a.key))

    def counts(self) -> dict[Level, int]:
        counts = {Level.WARNING: 0, Level.CRITICAL: 0}
        for alert in self.active.values():
            counts[alert.level] += 1
        return counts

    def for_device(self, device_id: str) -> list[Alert]:
        return [a for a in self.alerts() if a.device_id == device_id]

    def rack_level(self, rack_id: str) -> Level:
        """The worst level of a rack, its servers or a cooling rack."""
        rack = self.inventory.rack(rack_id)
        ids = {rack.id} | {s.id for s in rack.servers}
        worst = Level.OK
        for alert in self.active.values():
            if alert.device_id in ids and RANK[alert.level] > RANK[worst]:
                worst = alert.level
        return worst

    def rack_levels(self) -> dict[str, Level]:
        """The worst level of every rack that has an alert (also through its servers)."""
        levels: dict[str, Level] = {}
        for alert in self.active.values():
            rack_id = alert.device_id if alert.kind != "server" else self.inventory.rack_of(alert.device_id).id
            if RANK[alert.level] > RANK[levels.get(rack_id, Level.OK)]:
                levels[rack_id] = alert.level
        return levels
