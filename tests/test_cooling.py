"""Cooling racks (in-row MCS units): model, sensors, simulation, properties and the hall layout."""

import json

import pytest

from dcmodel import (
    BUILTIN_PROFILES,
    Inventory,
    PropertyContext,
    RackKind,
    ServerStatus,
    TelemetryStore,
    Zone,
    cooling_registry,
    load_inventory,
    loads_inventory,
    validate,
)
from dcmodel.sources import SimulatedSource

from .conftest import ROOT, T0

HALL = ROOT / "data" / "hall_layout.json"


@pytest.fixture
def with_cooler(small_raw) -> dict:
    small_raw["racks"][0]["row"] = "A"
    small_raw["racks"].append({
        "id": "C1", "name": "MCS 1", "kind": "cooling", "room": "r1", "row": "A",
        "width_mm": 300, "depth_mm": 1200,
        "cooling": {"cooling_capacity_kw": 30, "supply_setpoint_c": 20,
                    "management": {"protocol": "snmp", "host": "10.0.200.1"}},
    })
    return small_raw


def test_cooling_rack_is_a_device(with_cooler):
    inventory = Inventory.model_validate(with_cooler)
    cooler = inventory.rack("C1")
    assert cooler.kind is RackKind.COOLING and cooler.is_cooling
    assert cooler.cooling_unit.model == "MCS"
    assert [r.id for r in inventory.cooling_racks()] == ["C1"]
    assert [r.id for r in inventory.server_racks()] == ["R1"]
    assert {d.id for d in inventory.devices()} == {"s1", "s2", "C1"}
    assert inventory.find_device("C1") is cooler
    assert inventory.management_of(cooler).protocol.value == "snmp"
    assert inventory.profile_name_for(cooler) == "inrow-cooler"
    assert validate(inventory) == []


def test_cooling_validation(with_cooler):
    cooler = with_cooler["racks"][1]
    cooler["servers"] = [{"id": "s9", "name": "x", "u_position": 1}]
    cooler["cooling"]["management"]["host"] = "10.0.100.1"  # s1's BMC
    with_cooler["racks"][0]["servers"][0]["id"] = "C1"  # same id as the cooler
    issues = [str(i) for i in validate(loads_inventory(json.dumps(with_cooler), strict=False))]
    assert any("a cooling rack holds no servers" in i for i in issues)
    assert any("address 10.0.100.1" in i for i in issues)
    assert any("also a rack id" in i for i in issues)


def test_cooling_without_details_warns(with_cooler):
    del with_cooler["racks"][1]["cooling"]
    inventory = Inventory.model_validate(with_cooler)
    assert [i.message for i in validate(inventory)] == ["cooling rack without cooling unit details"]
    assert inventory.rack("C1").cooling is None  # reading the defaults does not add them
    inventory.rack("C1").cooling_unit
    assert inventory.rack("C1").cooling is None


@pytest.mark.parametrize(
    "sensor, channel",
    [
        ("Supply Air Temp", "temp_front"),
        ("Return Air Temp", "temp_back"),
        ("Cooling Output", "cooling_kw"),
        ("Fan Speed", "fan_pct"),
        ("Water Inlet Temp", "water_in_c"),
        ("Supply Water Temp", "water_in_c"),
        ("Water Outlet Temp", "water_out_c"),
        ("Valve Position", "valve_pct"),
        ("Water Flow", "flow_lpm"),
    ],
)
def test_cooler_profile(sensor, channel):
    assert BUILTIN_PROFILES["inrow-cooler"].channel_of(sensor) == [channel]


def test_simulated_cooler_follows_row_heat(with_cooler):
    inventory = Inventory.model_validate(with_cooler)
    store = TelemetryStore(inventory, clock=lambda: T0)
    source = SimulatedSource(inventory, seed=2)
    for _ in range(3):
        store.ingest(source.poll(now=T0))
    supply = store.zone_temperature("C1", Zone.FRONT)
    returned = store.zone_temperature("C1", Zone.BACK)
    assert supply == pytest.approx(20.0, abs=1.0)
    assert returned > supply + 3
    row_power = sum(store.value(s, "power_w") for s in ("s1", "s2")) / 1000
    assert store.value("C1", "cooling_kw") == pytest.approx(row_power, abs=0.5)
    assert store.value("C1", "water_out_c") > store.value("C1", "water_in_c")
    assert not store.is_stale("C1")


def test_cooler_properties(with_cooler):
    inventory = Inventory.model_validate(with_cooler)
    store = TelemetryStore(inventory, clock=lambda: T0)
    store.ingest(SimulatedSource(inventory, seed=2).poll(now=T0))
    registry = cooling_registry()
    context = PropertyContext(inventory, store, now=T0)
    cooler = inventory.rack("C1")
    assert registry.value("model", cooler, context) == "MCS"
    assert registry.value("mgmt_protocol", cooler, context) == "snmp"
    assert registry.value("data_state", cooler, context) == "live"
    utilisation = registry.value("cooling_pct", cooler, context)
    assert utilisation == pytest.approx(100 * store.value("C1", "cooling_kw") / 30)
    assert registry.value("delta_t", cooler, context) > 0


def test_cooler_in_maintenance_is_still_polled(with_cooler):
    with_cooler["racks"][1]["cooling"]["status"] = "offline"
    inventory = Inventory.model_validate(with_cooler)
    readings = SimulatedSource(inventory).poll(now=T0)
    assert not any(r.server_id == "C1" for r in readings)
    inventory.rack("C1").cooling.status = ServerStatus.MAINTENANCE
    assert any(r.server_id == "C1" for r in SimulatedSource(inventory).poll(now=T0))


def test_hall_layout():
    hall = load_inventory(HALL)
    assert validate(hall) == []
    rows = {}
    for rack in hall.racks:
        rows.setdefault(rack.row, []).append(rack)
    assert sorted(rows) == list("ABCDEFG")
    assert len(list(hall.cooling_racks())) == 14
    assert len(list(hall.server_racks())) == 27
    # Row A from west to east, as in the floor plan: A4, MCS, A3, A2, MCS, A1
    west_to_east = sorted(rows["A"], key=lambda r: r.position_m[0])
    assert [r.id for r in west_to_east] == ["A4", "A-MCS2", "A3", "A2", "A-MCS1", "A1"]
    # Racks of a row stand side by side without overlapping, fronts in line
    for racks in rows.values():
        racks.sort(key=lambda r: r.position_m[0])
        for left, right in zip(racks, racks[1:]):
            gap = (right.position_m[0] - right.width_mm / 2000) - (left.position_m[0] + left.width_mm / 2000)
            assert gap == pytest.approx(0.0, abs=1e-3)
        fronts = [r.position_m[1] + (1 if r.rotation_deg == 0 else -1) * r.depth_mm / 2000 for r in racks]
        assert max(fronts) - min(fronts) < 2e-3  # positions are rounded to mm
    assert hall.rack("G4").owner == "Lunarc"


def test_rack_view_hides_narrow_coolers_in_the_way():
    from dcviz import layout

    hall = load_inventory(HALL)
    ids = [rack.id for rack in hall.racks]
    placements = [layout.place_rack(rack) for rack in hall.racks]
    row_d = {i for i, rack in enumerate(hall.racks) if rack.row == "D"}
    view = layout.camera_view(placements[ids.index("D-MCS2")], "back", obstacles=placements, tan_half_fov_x=0.73,
                              ignore=row_d)
    hidden = {ids[i] for i in view.blocking}
    assert {"E-MCS1", "E2", "E-MCS2"} <= hidden
    assert "E1" not in hidden  # beside the field of view
    assert not any(ids[i].startswith("D") for i in view.blocking)
