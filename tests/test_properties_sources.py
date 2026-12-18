import time

from dcmodel import (
    Kind,
    Level,
    PropertyContext,
    ServerStatus,
    TelemetryStore,
    Zone,
    default_registry,
)
from dcmodel.sources import Poller, SimulatedSource, TelemetrySource

from .conftest import T0


def test_registry_contents(small):
    registry = default_registry(small)
    for key in ("temp_front", "temp_internal", "temp_back", "vendor", "service_tag", "warranty_state"):
        assert key in registry
    assert {"Telemetry", "Identity", "Network", "Hardware", "Placement", "Lifecycle", "Custom"} <= set(
        registry.groups()
    )
    assert all(d.kind.colourable for d in registry.colourable())
    assert registry["service_tag"].kind is Kind.TEXT


def test_extras_discovered(small):
    registry = default_registry(small)
    assert registry["extra.cost_center"].kind is Kind.CATEGORICAL
    assert registry["extra.rack_slot"].kind is Kind.NUMERIC
    assert registry["extra.rack_slot"].range == (3.0, 7.5)
    assert registry["extra.gpu_ready"].kind is Kind.BOOLEAN
    context = PropertyContext(small, now=T0)
    assert registry.value("extra.gpu_ready", small.server("s2"), context) is None
    assert registry.categories("extra.cost_center", context) == ["CC-1", "CC-2"]


def test_inventory_values(small):
    registry = default_registry(small)
    context = PropertyContext(small, now=T0)  # 2026-12-18
    s1, s2 = small.server("s1"), small.server("s2")
    assert registry.value("vendor", s1, context) == "Dell"
    assert registry.value("rack", s1, context) == "Rack 1"
    assert registry.value("mgmt_protocol", s2, context) == "ipmi"
    assert registry.value("warranty_state", s1, context) == "expires < 90 days"
    assert registry.value("warranty_state", s2, context) == "expired"
    assert round(registry.value("age_years", s1, context), 1) == 6.0
    assert registry["age_years"].level(6.0) is Level.WARNING
    assert registry.value("data_state", s1, context) == "no data"


def test_live_values(small):
    store = TelemetryStore(small, clock=lambda: T0)
    source = SimulatedSource(small, seed=1)
    store.ingest(source.poll(now=T0))
    registry = default_registry(small)
    context = PropertyContext(small, store, now=T0)
    s1 = small.server("s1")
    front = registry.value("temp_front", s1, context)
    back = registry.value("temp_back", s1, context)
    assert registry.value("delta_t", s1, context) == back - front
    assert registry.value("data_state", s1, context) == "live"
    assert registry["temp_front"].format(21.25) == "21.2 °C"
    assert registry["temp_internal"].level(95.0) is Level.CRITICAL


def test_simulated_source_feeds_all_zones(sample):
    source = SimulatedSource(sample, seed=3)
    assert isinstance(source, TelemetrySource)
    store = TelemetryStore(sample, clock=lambda: T0)
    for step in range(5):
        store.ingest(source.poll(now=T0.replace(second=step)))
    for server in sample.servers():
        temps = store.zone_temperatures(server.id)
        if server.status is ServerStatus.DECOMMISSIONED:
            assert temps == {zone: None for zone in Zone}
            continue
        assert None not in temps.values(), server.id
        assert 15 < temps[Zone.FRONT] < temps[Zone.BACK] < 70
        assert temps[Zone.FRONT] < temps[Zone.INTERNAL] < 100
        assert store.value(server.id, "power_w") > 0
        assert len(store.history(server.id, "temp_front")) == 5


def test_simulated_is_deterministic_and_hotspots(sample):
    first = SimulatedSource(sample, seed=7).poll(now=T0)
    second = SimulatedSource(sample, seed=7).poll(now=T0)
    assert first == second
    hot = SimulatedSource(sample, seed=7, hotspots={"A01": 8.0}).poll(now=T0)
    store_cool, store_hot = TelemetryStore(sample), TelemetryStore(sample)
    store_cool.ingest(first)
    store_hot.ingest(hot)
    server = sample.rack("A01").servers[0]
    cool_front = store_cool.zone_temperature(server.id, Zone.FRONT)
    assert store_hot.zone_temperature(server.id, Zone.FRONT) > cool_front + 6


def test_failures_become_stale(small):
    source = SimulatedSource(small, seed=0, failure_rate=1.0)
    store = TelemetryStore(small)
    store.ingest(source.poll())
    assert store.zone_temperature("s1", Zone.FRONT) is None
    assert store.is_stale("s1")


def test_poller(small):
    store = TelemetryStore(small)
    poller = Poller(SimulatedSource(small, seed=0), lambda: list(small.servers()), interval_s=0.01)
    poller.start()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not poller.queue.qsize():
        time.sleep(0.01)
    poller.stop()
    assert poller.drain(store) == {"s1", "s2"}
    assert store.zone_temperature("s1", Zone.INTERNAL) is not None
