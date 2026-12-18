"""The interface every telemetry source implements."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from ..entities import Rack, Server
from ..telemetry import SensorReading


@runtime_checkable
class TelemetrySource(Protocol):
    """Reads sensors from devices: servers and cooling racks.

    poll() reads the given devices once and returns their readings under the device's own sensor
    names (SensorReading.server_id is the device id); the TelemetryStore maps them to zones and
    metrics. A source reports a failed read as a reading with status ERROR (or MISSING) rather
    than raising, so one unreachable device does not stop the others. poll() may block (network I/O); run it with a Poller, not on the UI thread.

    Planned implementations: IdracRedfishSource (Redfish Thermal/Power resources) and IpmiSource
    (``ipmitool sdr`` or pyghmi) for servers, and SNMP or Modbus sources for cooling units, chosen by
    the device's management protocol (Inventory.management_of()).
    """

    name: str

    def poll(self, devices: Sequence[Server | Rack], now: datetime | None = None) -> list[SensorReading]: ...
