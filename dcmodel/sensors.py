"""Mapping of raw BMC sensors to the values the monitor shows.

A telemetry source reports sensors under the names the management controller uses, such as
"System Board Inlet Temp" (iDRAC over Redfish) or "Inlet Temp" (IPMI). A SensorProfile maps
those names to *channels*:

* the three temperature zones, ``temp_front``, ``temp_internal`` and ``temp_back``
* other metrics such as ``power_w``, ``fan_rpm`` and ``cpu_load_pct``

Patterns are shell-style (``fnmatch``), matched case-insensitively. When several sensors match a
channel they are combined with the channel's aggregate (max, min or mean).

Sensor names must be unique per server. Sources for protocols that repeat names (IPMI reports
both CPU temperatures as "Temp" on many Dell systems) must make them unique, e.g. "Temp #1".
"""

from __future__ import annotations

from enum import Enum
from fnmatch import fnmatchcase
from statistics import fmean

from pydantic import BaseModel, ConfigDict, Field


class Zone(str, Enum):
    """The three temperature zones of a server, front to back."""

    FRONT = "front"
    INTERNAL = "internal"
    BACK = "back"

    @property
    def channel(self) -> str:
        return f"temp_{self.value}"


class Aggregate(str, Enum):
    MAX = "max"
    MIN = "min"
    MEAN = "mean"

    def __call__(self, values: list[float]) -> float:
        if self is Aggregate.MAX:
            return max(values)
        if self is Aggregate.MIN:
            return min(values)
        return fmean(values)


class ChannelMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patterns: list[str] = Field(min_length=1)
    aggregate: Aggregate = Aggregate.MAX
    unit: str | None = None

    def matches(self, sensor: str) -> bool:
        name = sensor.lower()
        return any(fnmatchcase(name, pattern.lower()) for pattern in self.patterns)


class SensorProfile(BaseModel):
    """Which sensors feed which channel, for one kind of server."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = None
    zones: dict[Zone, ChannelMapping] = Field(default_factory=dict)
    metrics: dict[str, ChannelMapping] = Field(default_factory=dict)

    def channels(self) -> dict[str, ChannelMapping]:
        """All channels by key: temp_front, temp_internal, temp_back and the metrics."""
        return {**{zone.channel: mapping for zone, mapping in self.zones.items()}, **self.metrics}

    def channel_of(self, sensor: str) -> list[str]:
        """The channels a sensor feeds (usually zero or one)."""
        return [key for key, mapping in self.channels().items() if mapping.matches(sensor)]


def _m(*patterns: str, aggregate: Aggregate = Aggregate.MAX, unit: str | None = None) -> ChannelMapping:
    return ChannelMapping(patterns=list(patterns), aggregate=aggregate, unit=unit)


# Dell PowerEdge with iDRAC. Covers the Redfish names (Thermal/Power resources and
# "System Board ..." sensors) and the names ipmitool reports for the same sensors.
DELL_IDRAC = SensorProfile(
    description="Dell PowerEdge, iDRAC over Redfish or IPMI",
    zones={
        Zone.FRONT: _m("*inlet temp*", unit="C"),
        Zone.INTERNAL: _m("cpu* temp", "temp", "temp #*", unit="C"),
        Zone.BACK: _m("*exhaust temp*", unit="C"),
    },
    metrics={
        "power_w": _m("*pwr consumption*", "*powerconsumedwatts*", unit="W"),
        "fan_rpm": _m("*fan*", aggregate=Aggregate.MEAN, unit="RPM"),
        "cpu_load_pct": _m("*cpu usage*", unit="%"),
    },
)

GENERIC = SensorProfile(
    description="Common sensor names of most BMCs",
    zones={
        Zone.FRONT: _m("*inlet*", "*ambient*", "*front panel*", unit="C"),
        Zone.INTERNAL: _m("*cpu*temp*", "*processor*temp*", unit="C"),
        Zone.BACK: _m("*exhaust*", "*outlet*", unit="C"),
    },
    metrics={
        "power_w": _m("*power consumption*", "*pwr consumption*", "*input power*", "*powerconsumed*", unit="W"),
        "fan_rpm": _m("*fan*", aggregate=Aggregate.MEAN, unit="RPM"),
        "cpu_load_pct": _m("*cpu usage*", "*cpu util*", unit="%"),
    },
)

# In-row cooling unit (MCS and similar). The zones are the air sides of the unit: it blows cold
# supply air out of its front into the cold aisle and takes warm return air in at the back.
INROW_COOLER = SensorProfile(
    description="In-row cooling unit: supply air at the front, return air at the back",
    zones={
        Zone.FRONT: _m("*supply air*", "*air supply*", "*air out*", "*outlet air*", "*server-in*", "*server in*",
                       unit="C"),
        Zone.BACK: _m("*return air*", "*air return*", "*air in*", "*inlet air*", "*server-out*", "*server out*",
                      unit="C"),
    },
    metrics={
        "cooling_kw": _m("*cooling output*", "*cooling capacity*", "*cooling power*", unit="kW"),
        "fan_pct": _m("*fan*", aggregate=Aggregate.MEAN, unit="%"),
        "water_in_c": _m("*water in*", "*water-in*", "*water supply*", "*supply water*", unit="C"),
        "water_out_c": _m("*water out*", "*water-out*", "*water return*", "*return water*", unit="C"),
        "valve_pct": _m("*valve*", unit="%"),
        "flow_lpm": _m("*water flow*", "*flow rate*", unit="l/min"),
    },
)

# Rittal LCP and HP MCS units (HP's Modular Cooling System is built by Rittal). The controller
# names the air sides after the servers: "Server-In" is the cold air the servers take in (the
# unit's supply), "Server-Out" the warm air they blow out (the unit's return). The names follow
# the Rittal controller; check them against an SNMP walk of a real unit.
RITTAL_MCS = SensorProfile(
    description="Rittal LCP / HP MCS in-row cooling unit",
    zones={
        Zone.FRONT: _m("*server-in*", "*server in*", "*supply air*", unit="C"),
        Zone.BACK: _m("*server-out*", "*server out*", "*return air*", unit="C"),
    },
    metrics={
        "cooling_kw": _m("*cooling output*", "*cooling power*", "*cooling capacity*", unit="kW"),
        "fan_pct": _m("*fan*", aggregate=Aggregate.MEAN, unit="%"),
        "water_in_c": _m("*water-in*", "*water in*", unit="C"),
        "water_out_c": _m("*water-out*", "*water out*", unit="C"),
        "valve_pct": _m("*valve*", unit="%"),
        "flow_lpm": _m("*flow*", unit="l/min"),
    },
)

BUILTIN_PROFILES: dict[str, SensorProfile] = {
    "dell-idrac": DELL_IDRAC,
    "generic": GENERIC,
    "inrow-cooler": INROW_COOLER,
    "rittal-mcs": RITTAL_MCS,
}
