"""Room equipment, the Rittal / HP MCS profile and the rack totals."""

import json

import pytest

from dcmodel import (
    BUILTIN_PROFILES,
    EquipmentKind,
    Inventory,
    Level,
    PropertyContext,
    TelemetryStore,
    Zone,
    load_inventory,
    loads_inventory,
    rack_registry,
    validate,
)
from dcmodel.sources import SimulatedSource

from .conftest import ROOT, T0

HALL = ROOT / "data" / "hall_layout.json"


def test_hall_fire_tubes():
    hall = load_inventory(HALL)
    tubes = [item for item in hall.rooms[0].equipment if item.kind is EquipmentKind.FIRE_SUPPRESSION]
    assert len(tubes) == 4
    width, depth = hall.rooms[0].size_m
    assert all(item.position_m[1] > depth - 0.6 for item in tubes)  # along the north wall


def test_equipment_validation(small_raw):
    small_raw["rooms"][0]["size_m"] = [10, 8]
    small_raw["rooms"][0]["equipment"] = [
        {"id": "t1", "name": "Tube", "kind": "fire_suppression", "position_m": [1, 7.8]},
        {"id": "t1", "name": "Tube", "kind": "fire_suppression", "position_m": [12, 1]},
    ]
    issues = [str(i) for i in validate(loads_inventory(json.dumps(small_raw), strict=False))]
    assert any("equipment id used twice" in i for i in issues)
    assert any("outside the room" in i for i in issues)
    small_raw["rooms"][0]["equipment"][0]["kind"] = "spaceship"
    with pytest.raises(Exception, match="kind"):
        loads_inventory(json.dumps(small_raw))


@pytest.mark.parametrize(
    "sensor, channel",
    [
        ("Server-In Temperature", "temp_front"),
        ("Server-Out Temperature", "temp_back"),
        ("Water-In Temperature", "water_in_c"),
        ("Water-Out Temperature", "water_out_c"),
        ("Valve Opening", "valve_pct"),
        ("Water Flow", "flow_lpm"),
        ("Cooling Output", "cooling_kw"),
        ("Fan Speed", "fan_pct"),
    ],
)
def test_rittal_mcs_profile(sensor, channel):
    assert BUILTIN_PROFILES["rittal-mcs"].channel_of(sensor) == [channel]
    assert BUILTIN_PROFILES["inrow-cooler"].channel_of(sensor) == [channel]  # the fallback reads them too


def test_vendor_tables_are_separate(small_raw):
    """An HPE server keeps the server profile; an HP cooler gets the MCS profile."""
    small_raw["racks"][0]["servers"][1]["vendor"] = "HPE"
    small_raw["racks"].append({"id": "M1", "name": "MCS 1", "kind": "cooling", "cooling": {"vendor": "HP"}})
    inventory = Inventory.model_validate(small_raw)
    assert inventory.profile_name_for(inventory.server("s2")) == "generic"
    assert inventory.profile_name_for(inventory.rack("M1")) == "rittal-mcs"
    store = TelemetryStore(inventory, clock=lambda: T0)
    store.ingest(SimulatedSource(inventory, seed=1).poll(now=T0))
    assert "Server-In Temperature" in store.sensors("M1")
    assert store.zone_temperature("M1", Zone.FRONT) == pytest.approx(20.0, abs=1.0)


def test_rack_totals(small):
    store = TelemetryStore(small, clock=lambda: T0)
    store.ingest(SimulatedSource(small, seed=1).poll(now=T0))
    rack = small.rack("R1")
    rack.max_power_kw = 2.0
    small.server("s1").psu_watts = 1100
    small.server("s2").nominal_power_w = 400
    registry = rack_registry()
    context = PropertyContext(small, store, now=T0)

    assert registry.value("space", rack, context) == "3 / 42 U"
    assert registry.value("free_u", rack, context) == 39
    assert registry.value("calculated_power_kw", rack, context) == pytest.approx(1.5)
    assert registry.value("calculated_power_pct", rack, context) == pytest.approx(75.0)
    measured = registry.value("measured_power_kw", rack, context)
    assert measured == pytest.approx((store.value("s1", "power_w") + store.value("s2", "power_w")) / 1000)
    inlet = registry.value("inlet_c", rack, context)
    assert inlet == max(store.zone_temperature(s, Zone.FRONT) for s in ("s1", "s2"))
    assert registry["space_pct"].level(93.0) is Level.CRITICAL  # 39 of 42 U, as in the floor plan tool
    assert "humidity" not in " ".join(d.key for d in registry)


def test_rack_totals_without_telemetry(small):
    registry = rack_registry()
    context = PropertyContext(small, None, now=T0)
    rack = small.rack("R1")
    assert registry.value("measured_power_kw", rack, context) is None
    assert registry.value("inlet_c", rack, context) is None
    assert registry.value("calculated_power_pct", rack, context) is None  # no budget given


def test_viewer_draws_equipment():
    pytest.importorskip("ivf2")
    from dcviz.scene_builder import SceneBuilder

    hall = load_inventory(HALL)
    builder = SceneBuilder(hall)
    builder.build()
    found = {builder.equipment_id_of(builder.equipment[i]) for i in range(len(builder.equipment))}
    assert found == {f"fire-{n}" for n in range(1, 5)}
    assert builder.equipment_id_of(builder.equipment) is None
