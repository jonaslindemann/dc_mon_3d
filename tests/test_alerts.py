"""The alert monitor: thresholds, hysteresis, BMC flags, missing data and the log."""

from datetime import timedelta

import pytest

from dcmodel import AlertMonitor, Level, ReadingStatus, SensorReading, TelemetryStore, load_inventory
from dcmodel.alerts import NO_DATA, SENSOR_PREFIX, alert_rules
from dcmodel.properties import default_registry, rack_registry

from .conftest import ROOT, T0

HALL = ROOT / "data" / "hall_layout.json"


@pytest.fixture
def setup(small, clock):
    store = TelemetryStore(small, clock=clock)
    monitor = AlertMonitor(small, no_data_grace_s=60)
    return store, monitor


def feed(store, clock, inlet, status=ReadingStatus.OK, device="s1"):
    clock.advance(1)
    store.ingest([
        SensorReading(device, "System Board Inlet Temp", inlet, "C", clock(), status),
        SensorReading(device, "CPU1 Temp", 50.0, "C", clock()),
        SensorReading(device, "System Board Exhaust Temp", inlet + 10, "C", clock()),
    ])


def test_rules_are_live_numeric_properties_with_levels():
    keys = {d.key for d in alert_rules(default_registry())}
    assert {"temp_front", "temp_internal", "temp_back", "delta_t", "fan_rpm"} <= keys
    assert "age_years" not in keys  # has levels, but is not live
    assert "power_w" not in keys  # live, but no levels
    assert "inlet_c" not in {d.key for d in AlertMonitor(load_inventory(HALL)).rules["rack"]}
    assert "measured_power_pct" in {d.key for d in alert_rules(rack_registry())}


def test_raise_escalate_and_clear(setup, clock):
    store, monitor = setup
    feed(store, clock, 22.0)
    assert monitor.evaluate(store) == []
    feed(store, clock, 28.0)
    events = monitor.evaluate(store)
    assert [(e.device_id, e.key, e.action, e.new) for e in events] == [("s1", "temp_front", "raised", Level.WARNING)]
    alert = monitor.active[("s1", "temp_front")]
    assert alert.threshold == 27.0 and alert.value == 28.0 and alert.kind == "server"
    feed(store, clock, 33.0)
    events = monitor.evaluate(store)
    assert [(e.action, e.new) for e in events] == [("rose", Level.CRITICAL)]
    assert monitor.active[("s1", "temp_front")].since == alert.since  # the same alert, now critical
    feed(store, clock, 20.0)
    events = monitor.evaluate(store)
    assert [(e.action, e.old) for e in events] == [("cleared", Level.CRITICAL)]
    assert monitor.active == {}
    assert [e.action for e in monitor.log] == ["raised", "rose", "cleared"]


def test_hysteresis_keeps_a_level_near_its_threshold(setup, clock):
    store, monitor = setup
    feed(store, clock, 33.0)
    monitor.evaluate(store)
    assert monitor.active[("s1", "temp_front")].level is Level.CRITICAL
    feed(store, clock, 31.8)  # below 32, but within 3 % of the 15..35 range
    assert monitor.evaluate(store) == []
    assert monitor.active[("s1", "temp_front")].level is Level.CRITICAL
    feed(store, clock, 31.0)
    events = monitor.evaluate(store)
    assert [(e.action, e.new) for e in events] == [("fell", Level.WARNING)]


def test_bmc_flags_become_alerts(setup, clock):
    store, monitor = setup
    feed(store, clock, 22.0, status=ReadingStatus.CRITICAL)
    monitor.evaluate(store)
    alert = monitor.active[("s1", SENSOR_PREFIX + "System Board Inlet Temp")]
    assert alert.level is Level.CRITICAL and "(BMC)" in alert.label


def test_no_data_after_reporting_and_after_the_grace_time(setup, clock):
    store, monitor = setup
    feed(store, clock, 22.0)
    monitor.evaluate(store)
    assert ("s2", NO_DATA) not in monitor.active  # never seen, still in the grace time
    clock.advance(3600)
    monitor.evaluate(store)
    assert monitor.active[("s1", NO_DATA)].level is Level.WARNING  # stopped reporting
    assert ("s2", NO_DATA) in monitor.active  # grace time over
    assert ("s1", "temp_front") not in monitor.active


def test_offline_devices_raise_nothing(small, clock):
    from dcmodel import ServerStatus

    small.server("s2").status = ServerStatus.OFFLINE
    store = TelemetryStore(small, clock=clock)
    monitor = AlertMonitor(small, no_data_grace_s=0)
    clock.advance(3600)
    monitor.evaluate(store)
    assert {a.device_id for a in monitor.alerts()} == {"s1"}


def test_counts_order_and_rack_levels(setup, clock):
    store, monitor = setup
    feed(store, clock, 28.0)
    monitor.evaluate(store)
    feed(store, clock, 28.0)
    store.ingest([SensorReading("s1", "CPU1 Temp", 92.0, "C", clock())])
    monitor.evaluate(store)
    alerts = monitor.alerts()
    assert alerts[0].level is Level.CRITICAL and alerts[0].key == "temp_internal"
    assert monitor.counts() == {Level.CRITICAL: 1, Level.WARNING: 1}
    assert monitor.rack_levels() == {"R1": Level.CRITICAL}
    assert monitor.rack_level("R1") is Level.CRITICAL
    assert [a.key for a in monitor.for_device("s1")] == ["temp_internal", "temp_front"]
    assert monitor.version >= 1


def test_simulated_hall_raises_alerts_with_a_hotspot():
    from dcmodel.sources import SimulatedSource

    inventory = load_inventory(HALL)
    store = TelemetryStore(inventory)
    monitor = AlertMonitor(inventory)
    source = SimulatedSource(inventory, seed=3, hotspots={"F2": 13.0})
    for _ in range(5):
        store.ingest(source.poll())
        monitor.evaluate(store)
    levels = monitor.rack_levels()
    assert levels.get("F2") is Level.CRITICAL
    assert all(a.value is not None for a in monitor.alerts() if a.key != NO_DATA)
    assert timedelta(0) <= monitor.alerts()[0].updated - monitor.alerts()[0].since
