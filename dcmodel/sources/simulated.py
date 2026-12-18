"""A toy thermal model that reports sensors like a real BMC would.

Dell servers get the sensor names iDRAC uses over Redfish, other vendors common generic names,
so the sensor profiles are exercised exactly as they will be with real hardware.

The model: each server's load follows a random walk. The inlet temperature rises slowly with the
height in the rack, plus a per-rack offset (``hotspots``). CPU temperature follows inlet and load,
power follows load, and the exhaust temperature is the inlet plus a rise that grows with power.

Cooling racks (in-row units) report supply and return air, cooling output, fan speed, water
temperatures and valve position. Their load is their share of the power drawn by the servers in
the same row, and their return air follows those servers' exhaust.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import datetime

from ..entities import Inventory, Rack, Server, ServerStatus
from ..telemetry import ReadingStatus, SensorReading, utc_now

_NOT_POLLED = (ServerStatus.OFFLINE, ServerStatus.DECOMMISSIONED)

# Cooler sensor names: supply, return, output, fans, water in, water out, valve, flow
_GENERIC_COOLER_NAMES = ("Supply Air Temp", "Return Air Temp", "Cooling Output", "Fan Speed",
                         "Water Inlet Temp", "Water Outlet Temp", "Valve Position", "Water Flow")
_RITTAL_NAMES = ("Server-In Temperature", "Server-Out Temperature", "Cooling Output", "Fan Speed",
                 "Water-In Temperature", "Water-Out Temperature", "Valve Opening", "Water Flow")


class SimulatedSource:
    name = "simulated"

    def __init__(
        self,
        inventory: Inventory,
        *,
        seed: int | None = 0,
        hotspots: dict[str, float] | None = None,
        failure_rate: float = 0.0,
        fans: int = 6,
    ) -> None:
        self.inventory = inventory
        self.random = random.Random(seed)
        self.hotspots = dict(hotspots or {})  # rack id -> extra inlet °C
        self.failure_rate = failure_rate
        self.fans = fans
        self._load: dict[str, float] = {}
        self._power: dict[str, float] = {}  # last power of each server, W
        self._exhaust: dict[str, float] = {}  # last exhaust temperature of each server

    def poll(self, devices: Sequence[Server | Rack] | None = None, now: datetime | None = None) -> list[SensorReading]:
        now = now or utc_now()
        devices = list(self.inventory.devices()) if devices is None else list(devices)
        # Servers first, so the coolers see this round's heat
        devices.sort(key=lambda device: isinstance(device, Rack))
        readings: list[SensorReading] = []
        for device in devices:
            if self.inventory.status_of(device) in _NOT_POLLED:
                continue
            if self.failure_rate and self.random.random() < self.failure_rate:
                sensor = "Controller connection" if isinstance(device, Rack) else "BMC connection"
                readings.append(SensorReading(device.id, sensor, None, "", now, ReadingStatus.ERROR, self.name))
                continue
            if isinstance(device, Rack):
                readings.extend(self._read_cooler(device, now))
            else:
                readings.extend(self._read(device, now))
        return readings

    def _step_load(self, server: Server) -> float:
        base = 0.15 if server.status is ServerStatus.MAINTENANCE else 0.5
        load = self._load.get(server.id, base + self.random.uniform(-0.3, 0.3))
        load += 0.15 * (base - load) + self.random.gauss(0.0, 0.05)
        load = min(1.0, max(0.02, load))
        self._load[server.id] = load
        return load

    def _read(self, server: Server, now: datetime) -> list[SensorReading]:
        rng = self.random
        rack = self.inventory.rack_of(server.id)
        load = self._step_load(server)

        inlet = 20.5 + 0.09 * server.u_position + self.hotspots.get(rack.id, 0.0) + rng.gauss(0.0, 0.25)
        psu = server.psu_watts or 750.0
        power = 0.18 * psu + load * 0.55 * psu * (1 + 0.15 * len(server.gpus)) + rng.gauss(0.0, 5.0)
        sockets = server.cpu.sockets if server.cpu else 2
        cpus = [inlet + 17.0 + 48.0 * load + rng.gauss(0.0, 1.0) + 1.5 * i for i in range(sockets)]
        exhaust = inlet + 3.0 + power / (55.0 * server.height_u) + rng.gauss(0.0, 0.3)
        fan = 4800.0 + 6500.0 * load + max(0.0, inlet - 24.0) * 450.0
        self._power[server.id] = power
        self._exhaust[server.id] = exhaust

        dell = (server.vendor or "").lower() == "dell"
        prefix = "System Board " if dell else ""

        def reading(sensor: str, value: float, unit: str, warn: float | None = None,
                    crit: float | None = None) -> SensorReading:
            status = ReadingStatus.OK
            if crit is not None and value >= crit:
                status = ReadingStatus.CRITICAL
            elif warn is not None and value >= warn:
                status = ReadingStatus.WARNING
            return SensorReading(server.id, sensor, round(value, 2), unit, now, status, self.name)

        out = [
            reading(f"{prefix}Inlet Temp" if dell else "Ambient Temp", inlet, "C", 38.0, 42.0),
            reading(f"{prefix}Exhaust Temp" if dell else "Exhaust Temp", exhaust, "C", 70.0, 75.0),
            reading(f"{prefix}Pwr Consumption" if dell else "Power Consumption", power, "W"),
            reading(f"{prefix}CPU Usage", load * 100.0, "%"),
        ]
        out += [reading(f"CPU{i + 1} Temp", t, "C", 88.0, 95.0) for i, t in enumerate(cpus)]
        for i in range(self.fans):
            name = f"{prefix}Fan{i + 1}A" if dell else f"Fan{i + 1}"
            out.append(reading(name, fan + rng.gauss(0.0, 120.0), "RPM"))
        return out

    def _row_heat(self, cooler: Rack) -> tuple[float, float | None]:
        """This cooler's share of its row's server power (W), and the mean exhaust there."""
        row = [rack for rack in self.inventory.racks if rack.row == cooler.row and rack.room == cooler.room]
        coolers = [rack for rack in row if rack.is_cooling] or [cooler]
        servers = [s.id for rack in row if not rack.is_cooling for s in rack.servers if s.id in self._power]
        power = sum(self._power[s] for s in servers)
        exhaust = sum(self._exhaust[s] for s in servers) / len(servers) if servers else None
        return power / len(coolers), exhaust

    def _read_cooler(self, rack: Rack, now: datetime) -> list[SensorReading]:
        rng = self.random
        unit = rack.cooling_unit
        capacity = (unit.cooling_capacity_kw or 30.0) * 1000.0
        heat, exhaust = self._row_heat(rack)
        share = min(1.0, heat / capacity)
        setpoint = unit.supply_setpoint_c if unit.supply_setpoint_c is not None else 20.0
        # Above full load the supply air can no longer be held at the set point
        supply = setpoint + max(0.0, heat / capacity - 1.0) * 6.0 + self.hotspots.get(rack.id, 0.0) + rng.gauss(0, 0.15)
        returned = (exhaust - 1.5) if exhaust is not None else supply + 10.0 * share
        returned += rng.gauss(0, 0.3)
        water_in = 15.0 + rng.gauss(0, 0.1)
        flow = 20.0 + 100.0 * share  # l/min
        water_out = water_in + (heat / 1000.0) / (0.0697 * flow) if flow else water_in  # 4.18 kJ/kgK
        rittal = (unit.vendor or "").lower() in ("rittal", "hp", "hpe")
        names = _RITTAL_NAMES if rittal else _GENERIC_COOLER_NAMES
        values = [
            (names[0], supply, "C"),
            (names[1], returned, "C"),
            (names[2], min(heat, capacity) / 1000.0 + rng.gauss(0, 0.1), "kW"),
            (names[3], 30.0 + 65.0 * share + rng.gauss(0, 1.0), "%"),
            (names[4], water_in, "C"),
            (names[5], water_out, "C"),
            (names[6], 100.0 * share, "%"),
            (names[7], flow, "l/min"),
        ]
        out = []
        for sensor, value, unit_name in values:
            status = ReadingStatus.OK
            if sensor == names[0] and value > setpoint + 4:
                status = ReadingStatus.WARNING
            out.append(SensorReading(rack.id, sensor, round(value, 2), unit_name, now, status, self.name))
        return out
