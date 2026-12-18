"""Live sensor values.

Sources (simulated now, iDRAC/IPMI and the cooling units' SNMP/Modbus later) produce
SensorReadings under the device's own sensor names. A device is a server or a cooling rack; its
id is the server id or the rack id. The TelemetryStore keeps the latest reading of each sensor,
maps them to channels with the device's SensorProfile (see dcmodel.sensors) and keeps a bounded history of every channel.

``version`` grows whenever something changes, so a viewer can check it each frame. The store is
safe to feed from a background thread, but a viewer should normally drain a queue on its own
thread and call ingest() there (see dcmodel.sources.Poller).
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from .entities import Inventory
from .sensors import Zone


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ReadingStatus(str, Enum):
    """The health a BMC reports for a sensor, plus states for failed reads.

    Ordered by severity: OK < WARNING < CRITICAL. MISSING and ERROR carry no value.
    """

    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"
    MISSING = "missing"  # sensor absent or not readable
    ERROR = "error"  # the read itself failed (timeout, auth, ...)

    @property
    def has_value(self) -> bool:
        return self in (ReadingStatus.OK, ReadingStatus.WARNING, ReadingStatus.CRITICAL)

    @property
    def severity(self) -> int:
        return {"ok": 0, "warning": 1, "critical": 2, "missing": 3, "error": 4}[self.value]


@dataclass(frozen=True, slots=True)
class SensorReading:
    server_id: str  # the device id: a server id or the id of a cooling rack
    sensor: str  # the name the BMC uses, unique per server
    value: float | None
    unit: str
    timestamp: datetime
    status: ReadingStatus = ReadingStatus.OK
    source: str = ""


@dataclass(frozen=True, slots=True)
class ChannelValue:
    """A channel (zone temperature or metric) worked out from one or more sensors."""

    value: float | None
    unit: str
    timestamp: datetime | None
    status: ReadingStatus
    sensors: tuple[str, ...] = ()


@dataclass
class _ServerState:
    sensors: dict[str, SensorReading] = field(default_factory=dict)
    channels: dict[str, ChannelValue] = field(default_factory=dict)
    history: dict[str, deque[tuple[datetime, float]]] = field(default_factory=dict)
    last_seen: datetime | None = None


class TelemetryStore:
    def __init__(
        self,
        inventory: Inventory,
        *,
        history_length: int = 360,
        stale_factor: float = 3.0,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.inventory = inventory
        self.history_length = history_length
        self.stale_factor = stale_factor
        self.clock = clock
        self.version = 0
        self._state: dict[str, _ServerState] = defaultdict(_ServerState)
        self._lock = threading.RLock()

    # --- Writing ----------------------------------------------------------------------------

    def ingest(self, readings: Iterable[SensorReading]) -> set[str]:
        """Add readings; returns the ids of the servers whose channels were recomputed.

        Readings for servers that are not in the inventory are ignored. A reading older than the
        one already stored for the same sensor is ignored, too.
        """
        changed: set[str] = set()
        with self._lock:
            for reading in readings:
                if self.inventory.find_device(reading.server_id) is None:
                    continue
                state = self._state[reading.server_id]
                previous = state.sensors.get(reading.sensor)
                if previous is not None and previous.timestamp > reading.timestamp:
                    continue
                state.sensors[reading.sensor] = reading
                if reading.status.has_value and (state.last_seen is None or reading.timestamp > state.last_seen):
                    state.last_seen = reading.timestamp
                changed.add(reading.server_id)
            for server_id in changed:
                self._recompute(server_id)
            if changed:
                self.version += 1
        return changed

    def clear(self, server_id: str | None = None) -> None:
        with self._lock:
            if server_id is None:
                self._state.clear()
            else:
                self._state.pop(server_id, None)
            self.version += 1

    def _recompute(self, server_id: str) -> None:
        device = self.inventory.find_device(server_id)
        state = self._state[server_id]
        for key, mapping in self.inventory.profile_for(device).channels().items():
            matched = [r for r in state.sensors.values() if mapping.matches(r.sensor)]
            if not matched:
                continue
            usable = [r for r in matched if r.status.has_value and r.value is not None]
            unit = mapping.unit or matched[0].unit
            if not usable:
                worst = max(matched, key=lambda r: r.status.severity).status
                newest = max(r.timestamp for r in matched)
                state.channels[key] = ChannelValue(None, unit, newest, worst, tuple(r.sensor for r in matched))
                continue
            value = mapping.aggregate([r.value for r in usable])
            timestamp = max(r.timestamp for r in usable)
            status = max((r.status for r in usable), key=lambda s: s.severity)
            state.channels[key] = ChannelValue(value, unit, timestamp, status, tuple(r.sensor for r in usable))
            history = state.history.setdefault(key, deque(maxlen=self.history_length))
            if not history or history[-1][0] < timestamp:
                history.append((timestamp, value))

    # --- Reading ----------------------------------------------------------------------------

    def sensors(self, server_id: str) -> dict[str, SensorReading]:
        with self._lock:
            return dict(self._state[server_id].sensors) if server_id in self._state else {}

    def channel(self, server_id: str, key: str) -> ChannelValue | None:
        with self._lock:
            state = self._state.get(server_id)
            return state.channels.get(key) if state else None

    def channels(self, server_id: str) -> dict[str, ChannelValue]:
        with self._lock:
            state = self._state.get(server_id)
            return dict(state.channels) if state else {}

    def value(self, server_id: str, key: str) -> float | None:
        channel = self.channel(server_id, key)
        return channel.value if channel else None

    def zone_temperature(self, server_id: str, zone: Zone) -> float | None:
        return self.value(server_id, zone.channel)

    def zone_temperatures(self, server_id: str) -> dict[Zone, float | None]:
        return {zone: self.zone_temperature(server_id, zone) for zone in Zone}

    def history(self, server_id: str, key: str) -> list[tuple[datetime, float]]:
        with self._lock:
            state = self._state.get(server_id)
            return list(state.history.get(key, ())) if state else []

    def last_seen(self, server_id: str) -> datetime | None:
        with self._lock:
            state = self._state.get(server_id)
            return state.last_seen if state else None

    def stale_after_s(self, server_id: str) -> float:
        device = self.inventory.find_device(server_id)
        return self.stale_factor * self.inventory.management_of(device).poll_interval_s

    def is_stale(self, server_id: str, key: str | None = None) -> bool:
        """True if there is no recent data for the server, or for one of its channels."""
        if key is None:
            seen = self.last_seen(server_id)
        else:
            channel = self.channel(server_id, key)
            seen = channel.timestamp if channel and channel.value is not None else None
        if seen is None:
            return True
        return (self.clock() - seen).total_seconds() > self.stale_after_s(server_id)
