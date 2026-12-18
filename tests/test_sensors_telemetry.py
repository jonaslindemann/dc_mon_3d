import pytest

from dcmodel import (
    BUILTIN_PROFILES,
    Aggregate,
    ChannelMapping,
    ReadingStatus,
    SensorProfile,
    SensorReading,
    TelemetryStore,
    Zone,
)

from .conftest import T0

DELL = BUILTIN_PROFILES["dell-idrac"]
GENERIC = BUILTIN_PROFILES["generic"]


@pytest.mark.parametrize(
    "sensor, channel",
    [
        # iDRAC over Redfish
        ("System Board Inlet Temp", "temp_front"),
        ("CPU1 Temp", "temp_internal"),
        ("CPU2 Temp", "temp_internal"),
        ("System Board Exhaust Temp", "temp_back"),
        ("System Board Pwr Consumption", "power_w"),
        ("System Board Fan1A", "fan_rpm"),
        ("System Board CPU Usage", "cpu_load_pct"),
        # ipmitool sdr on a PowerEdge (repeated "Temp" made unique by the source)
        ("Inlet Temp", "temp_front"),
        ("Exhaust Temp", "temp_back"),
        ("Temp", "temp_internal"),
        ("Temp #2", "temp_internal"),
        ("Pwr Consumption", "power_w"),
    ],
)
def test_dell_profile(sensor, channel):
    assert DELL.channel_of(sensor) == [channel]


@pytest.mark.parametrize(
    "sensor, channel",
    [
        ("Ambient Temp", "temp_front"),
        ("CPU1 Temp", "temp_internal"),
        ("Exhaust Temp", "temp_back"),
        ("Power Consumption", "power_w"),
        ("CPU Usage", "cpu_load_pct"),
        ("PSU1 Temp", None),
    ],
)
def test_generic_profile(sensor, channel):
    assert GENERIC.channel_of(sensor) == ([channel] if channel else [])


def test_aggregates():
    assert Aggregate.MAX([1.0, 3.0, 2.0]) == 3.0
    assert Aggregate.MIN([1.0, 3.0, 2.0]) == 1.0
    assert Aggregate.MEAN([1.0, 3.0, 2.0]) == 2.0
    assert ChannelMapping(patterns=["*INLET*"]).matches("system board inlet temp")


def r(server, sensor, value, seconds=0, status=ReadingStatus.OK, unit="C"):
    from datetime import timedelta

    return SensorReading(server, sensor, value, unit, T0 + timedelta(seconds=seconds), status)


def test_zones_from_dell_and_generic_names(small, clock):
    store = TelemetryStore(small, clock=clock)
    changed = store.ingest([
        r("s1", "System Board Inlet Temp", 22.0),
        r("s1", "CPU1 Temp", 60.0),
        r("s1", "CPU2 Temp", 64.0),
        r("s1", "System Board Exhaust Temp", 35.0),
        r("s2", "Ambient Temp", 23.0),
        r("s2", "CPU1 Temp", 55.0),
        r("s2", "Exhaust Temp", 33.0),
        r("unknown-server", "Inlet Temp", 99.0),
    ])
    assert changed == {"s1", "s2"}
    assert store.zone_temperatures("s1") == {Zone.FRONT: 22.0, Zone.INTERNAL: 64.0, Zone.BACK: 35.0}
    assert store.zone_temperatures("s2") == {Zone.FRONT: 23.0, Zone.INTERNAL: 55.0, Zone.BACK: 33.0}
    assert store.channel("s1", "temp_internal").sensors == ("CPU1 Temp", "CPU2 Temp")
    assert store.version == 1


def test_custom_profile_from_inventory(small_raw):
    from dcmodel import Inventory

    small_raw["sensor_profiles"] = {
        "lab": {"zones": {"front": {"patterns": ["front*"]}, "internal": {"patterns": ["board*"],
                "aggregate": "mean"}, "back": {"patterns": ["rear*"]}}}
    }
    small_raw["racks"][0]["servers"][1]["sensor_profile"] = "lab"
    inventory = Inventory.model_validate(small_raw)
    store = TelemetryStore(inventory)
    store.ingest([r("s2", "front sensor", 20.0), r("s2", "board 1", 40.0), r("s2", "board 2", 50.0)])
    assert store.zone_temperature("s2", Zone.FRONT) == 20.0
    assert store.zone_temperature("s2", Zone.INTERNAL) == 45.0
    assert store.zone_temperature("s2", Zone.BACK) is None


def test_missing_and_status(small):
    store = TelemetryStore(small)
    store.ingest([
        r("s1", "CPU1 Temp", None, status=ReadingStatus.MISSING),
        r("s1", "CPU2 Temp", 91.0, status=ReadingStatus.CRITICAL),
        r("s1", "Inlet Temp", None, status=ReadingStatus.ERROR),
    ])
    internal = store.channel("s1", "temp_internal")
    assert internal.value == 91.0 and internal.status is ReadingStatus.CRITICAL
    front = store.channel("s1", "temp_front")
    assert front.value is None and front.status is ReadingStatus.ERROR
    assert store.last_seen("s1") == T0


def test_old_readings_ignored_and_history(small):
    store = TelemetryStore(small, history_length=3)
    for i in range(5):
        store.ingest([r("s1", "Inlet Temp", 20.0 + i, seconds=10 * i)])
    store.ingest([r("s1", "Inlet Temp", 0.0, seconds=5)])  # older than the latest
    assert store.zone_temperature("s1", Zone.FRONT) == 24.0
    assert [v for _, v in store.history("s1", "temp_front")] == [22.0, 23.0, 24.0]


def test_staleness(small, clock):
    store = TelemetryStore(small, clock=clock, stale_factor=3.0)  # s1 polls every 10 s
    assert store.is_stale("s1")
    store.ingest([r("s1", "Inlet Temp", 21.0)])
    clock.advance(29)
    assert not store.is_stale("s1") and not store.is_stale("s1", "temp_front")
    assert store.is_stale("s1", "temp_back")  # never reported
    clock.advance(2)
    assert store.is_stale("s1")


def test_unknown_channel_profile_falls_back(small_raw):
    from dcmodel import Inventory

    inventory = Inventory.model_validate(small_raw)
    assert inventory.profile_name_for(inventory.server("s1")) == "dell-idrac"
    assert inventory.profile_name_for(inventory.server("s2")) == "generic"
    assert isinstance(inventory.profile_for(inventory.server("s2")), SensorProfile)
