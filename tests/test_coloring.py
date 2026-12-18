"""Station values, ranges and the Colorer, without OpenGL."""

import math
from datetime import timedelta

import numpy as np
import pytest

from dcmodel import SensorReading, TelemetryStore, load_inventory
from dcviz.coloring import MODES, ColorMode, Colorer, nice_range, next_mode, station_values, value_at

from .conftest import ROOT, T0

HALL = ROOT / "data" / "hall_layout.json"


def reading(device, sensor, value, seconds=0.0):
    return SensorReading(device, sensor, value, "C", T0 + timedelta(seconds=seconds))


@pytest.fixture
def store(small, clock):
    store = TelemetryStore(small, clock=clock)
    store.ingest([
        reading("s1", "System Board Inlet Temp", 22.0),
        reading("s1", "CPU1 Temp", 61.0),
        reading("s1", "System Board Exhaust Temp", 35.0),
        reading("s2", "Ambient Temp", 24.0),  # no internal or back sensor
    ])
    return store


def nan_equal(a, b):
    return all((math.isnan(x) and math.isnan(y)) or x == y for x, y in zip(a, b))


def test_temperature_mode_gives_front_internal_back(store):
    assert station_values(store, "s1", ColorMode.TEMPERATURE) == (22.0, 61.0, 35.0)
    assert value_at(store, "s1", ColorMode.TEMPERATURE) == 61.0  # the hottest


@pytest.mark.parametrize("mode, expected", [
    (ColorMode.FRONT, 22.0), (ColorMode.INTERNAL, 61.0), (ColorMode.BACK, 35.0), (ColorMode.RISE, 13.0),
])
def test_single_value_modes_colour_the_whole_body(store, mode, expected):
    assert station_values(store, "s1", mode) == (expected,) * 3
    assert value_at(store, "s1", mode) == expected


def test_missing_values_are_nan(store):
    assert nan_equal(station_values(store, "s2", ColorMode.TEMPERATURE), (24.0, math.nan, math.nan))
    assert math.isnan(value_at(store, "s2", ColorMode.RISE))
    assert all(math.isnan(v) for v in station_values(None, "s1", ColorMode.FRONT))
    assert all(math.isnan(v) for v in station_values(store, "s1", ColorMode.STATUS))


def test_stale_values_are_nan(store, clock):
    clock.advance(3600)
    assert all(math.isnan(v) for v in station_values(store, "s1", ColorMode.TEMPERATURE))


def test_cooler_middle_is_the_mean_and_has_no_internal_value(clock):
    inventory = load_inventory(HALL)
    cooler = next(rack for rack in inventory.cooling_racks())
    store = TelemetryStore(inventory, clock=clock)
    store.ingest([reading(cooler.id, "Supply Air Temp", 20.0), reading(cooler.id, "Return Air Temp", 32.0)])
    assert station_values(store, cooler.id, ColorMode.TEMPERATURE, cooler=True) == (20.0, 26.0, 32.0)
    assert math.isnan(value_at(store, cooler.id, ColorMode.INTERNAL, cooler=True))
    assert value_at(store, cooler.id, ColorMode.RISE, cooler=True) == 12.0


def test_nice_range():
    assert nice_range(np.array([22.3, 61.7]), (0, 1)) == (20.0, 65.0)
    assert nice_range(np.array([np.nan, np.nan]), (15.0, 75.0)) == (15.0, 75.0)
    low, high = nice_range(np.array([30.0, 30.0]), (0, 1))
    assert low <= 30.0 < high


def test_modes_cycle_through_all_but_property():
    from dcviz.coloring import MODE_ORDER

    seen = {ColorMode.STATUS}
    mode = ColorMode.STATUS
    for _ in range(len(MODE_ORDER) - 1):
        mode = next_mode(mode)
        seen.add(mode)
    assert seen == set(ColorMode) - {ColorMode.PROPERTY}
    assert next_mode(mode) is ColorMode.STATUS
    assert next_mode(ColorMode.PROPERTY) is MODE_ORDER[0]
    assert all(MODES[m].range[0] < MODES[m].range[1] for m in ColorMode)


class FakeColormap:
    """Grey levels from the range; NaN in nan_color."""

    name = "fake"
    reversed = False

    def __init__(self):
        self.range = (0.0, 1.0)
        self.nan_color = (0.0, 0.0, 0.0)

    def __call__(self, values):
        values = np.asarray(values, dtype=float)
        t = np.clip((values - self.range[0]) / (self.range[1] - self.range[0]), 0, 1)
        out = np.repeat(t[..., None], 3, axis=-1)
        out[np.isnan(values)] = self.nan_color
        return out


class FakeView:
    def __init__(self, rack_id="R1"):
        self.rack_id = rack_id
        self.colors = None
        self.cap_shade = None

    def set_station_colors(self, front, middle, back, cap_shade=1.0):
        self.colors = (tuple(front), tuple(middle), tuple(back))
        self.cap_shade = cap_shade


class FakeBuilder:
    def __init__(self, inventory):
        from dcviz.scene_builder import Style  # needs ivf2 only for its import

        self.inventory = inventory
        self.style = Style()
        self.servers = {"s1": FakeView(), "s2": FakeView()}
        self.coolers = {}
        self.roofs = {"R1": FakeView()}
        self.racks = {}

    def chassis_color(self, server):
        return (0.5, 0.5, 0.5)

    def cooler_color(self, rack):
        return (0.6, 0.6, 0.6)


@pytest.fixture
def builder(small):
    pytest.importorskip("ivf2")
    return FakeBuilder(small)


def test_colorer_colours_by_station_and_marks_no_data(builder, store):
    colorer = Colorer(builder, FakeColormap(), ColorMode.TEMPERATURE)
    assert colorer.apply(store)
    low, high = MODES[ColorMode.TEMPERATURE].range
    front, middle, back = builder.servers["s1"].colors
    assert front[0] == pytest.approx((22.0 - low) / (high - low))
    assert middle[0] > back[0] > front[0]
    assert builder.servers["s2"].colors[2] == pytest.approx((0.17, 0.17, 0.19))  # no back sensor
    # The roof shows the hottest server per station
    roof = builder.roofs["R1"].colors
    assert roof[0][0] == pytest.approx((24.0 - low) / (high - low))  # s2's front is the warmer one
    assert roof[1] == builder.servers["s1"].colors[1]
    assert roof[2] == builder.servers["s1"].colors[2]


def test_colorer_only_recolours_on_change(builder, store):
    colorer = Colorer(builder, FakeColormap(), ColorMode.FRONT)
    assert colorer.apply(store)
    assert not colorer.apply(store)
    store.ingest([reading("s1", "System Board Inlet Temp", 23.0, seconds=1)])
    assert colorer.apply(store)
    colorer.set_mode(ColorMode.BACK)
    assert colorer.apply(store)


def test_colorer_fit_range_and_status(builder, store):
    colorer = Colorer(builder, FakeColormap(), ColorMode.TEMPERATURE, fit_range=True)
    colorer.apply(store)
    assert colorer.range == (20.0, 65.0)
    assert colorer.colormap.range == (20.0, 65.0)
    colorer.set_mode(ColorMode.STATUS)
    colorer.apply(store)
    assert builder.servers["s1"].colors == ((0.5, 0.5, 0.5),) * 3
    assert builder.servers["s1"].cap_shade == builder.style.cap_shade
    assert builder.roofs["R1"].colors == (tuple(builder.style.rack_frame),) * 3


def test_roof_values():
    from dcviz.coloring import roof_values

    values = np.array([[20, 60, 35], [25, np.nan, 30], [np.nan, np.nan, np.nan]], dtype=np.float32)
    tops = roof_values(values, ["A", "A", "B"], ["A", "B", "C"])
    assert tops[0].tolist() == [25, 60, 35]
    assert np.isnan(tops[1]).all() and np.isnan(tops[2]).all()


def test_works_with_the_ivf2_colormap(builder, store):
    vis = pytest.importorskip("ivf2.vis")
    colorer = Colorer(builder, vis.Colormap("turbo"), ColorMode.TEMPERATURE)
    colorer.apply(store)
    assert all(len(c) == 3 for c in builder.servers["s1"].colors)
    assert builder.servers["s2"].colors[1] == pytest.approx((0.17, 0.17, 0.19), abs=1e-3)


def test_parse_property():
    from dcviz.coloring import parse_property

    assert parse_property("server.cpu_load_pct") == ("server", "cpu_load_pct")
    assert parse_property("server.extra.gpu_ready") == ("server", "extra.gpu_ready")
    with pytest.raises(ValueError):
        parse_property("disk.size")
    with pytest.raises(ValueError):
        parse_property("server")


@pytest.fixture
def registries(small):
    from dcmodel import cooling_registry, default_registry, rack_registry

    return {"server": default_registry(small), "rack": rack_registry(), "cooler": cooling_registry()}


def test_property_mode_numeric(builder, store, registries):
    colorer = Colorer(builder, FakeColormap(), registries=registries, property=("server", "temp_front"))
    assert colorer.mode is ColorMode.PROPERTY
    colorer.apply(store)
    assert colorer.range == (15.0, 35.0)  # the property's own scale
    assert builder.servers["s1"].colors[0][0] == pytest.approx((22.0 - 15) / 20)
    assert builder.servers["s1"].colors[0] == builder.servers["s1"].colors[2]  # one colour per body
    assert builder.roofs["R1"].colors[0][0] == pytest.approx((24.0 - 15) / 20)  # the hottest front
    assert not colorer.categorical and colorer.title() == "Front (inlet) temperature (°C)"


def test_property_mode_categories_and_yes_no(builder, store, registries):
    colorer = Colorer(builder, FakeColormap(), registries=registries, property=("server", "vendor"))
    colorer.apply(store)
    assert colorer.categorical
    assert [(e.label, e.count) for e in colorer.legend] == [("Dell", 1), ("Lenovo", 1)]
    assert builder.servers["s1"].colors[0] == pytest.approx(colorer.legend[0].color)
    colorer.set_property("server", "extra.gpu_ready")
    colorer.apply(store)
    assert [(e.label, e.count) for e in colorer.legend] == [("yes", 1), ("no value", 1)]
    assert builder.roofs["R1"].colors == (tuple(builder.style.rack_frame),) * 3  # roofs not coloured


def test_property_mode_rack_scope_colours_roofs_only(builder, store, registries):
    colorer = Colorer(builder, FakeColormap(), registries=registries, property=("rack", "space_pct"))
    colorer.apply(store)
    assert builder.servers["s1"].colors == ((0.5, 0.5, 0.5),) * 3  # status colour
    assert builder.roofs["R1"].colors[0] != tuple(builder.style.rack_frame)


def test_property_choices_and_errors(builder, registries):
    colorer = Colorer(builder, FakeColormap(), registries=registries)
    choices = colorer.property_choices()
    assert ("server", "vendor") in choices and ("rack", "space_pct") in choices
    assert ("cooler", "cooling_pct") in choices and ("server", "name") not in choices
    assert colorer.property_label("cooler", "cooling_pct") == "Cooling: Cooling utilisation"
    colorer.set_mode(ColorMode.PROPERTY)
    assert colorer.property == choices[0]
    with pytest.raises(KeyError):
        colorer.set_property("server", "nothing")
    with pytest.raises(ValueError):
        colorer.set_property("server", "name")  # text is not coloured
