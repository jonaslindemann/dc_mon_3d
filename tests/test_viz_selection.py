"""Picking, selecting and the property window, offscreen. Skipped without ivf2 or OpenGL."""

import pytest

ivf2 = pytest.importorskip("ivf2")

from .conftest import ROOT  # noqa: E402

HALL = ROOT / "data" / "hall_layout.json"


@pytest.fixture(scope="module")
def window():
    from dcmodel import load_inventory
    from dcviz.app import DcMonitorWindow

    try:
        win = DcMonitorWindow(load_inventory(HALL), 800, 600, telemetry="simulated")
    except Exception as exc:  # no display or no OpenGL 3.3
        pytest.skip(f"no OpenGL window: {exc}")
    win.poller.stop()
    for _ in range(3):
        win.poll_now()
    yield win
    win.close()


def test_identify_maps_nodes_to_objects(window):
    from dcviz.selection import Selection, identify

    builder = window.builder
    server_id, view = next(iter(builder.servers.items()))
    assert identify(builder, view.node) == Selection("server", server_id)
    rack = next(r for r in window.inventory.racks if not r.is_cooling)
    assert identify(builder, builder.racks[rack.id].frame) == Selection("rack", rack.id)
    cooler = next(r for r in window.inventory.racks if r.is_cooling)
    assert identify(builder, builder.racks[cooler.id].frame) == Selection("cooler", cooler.id)
    assert identify(builder, None) is None


def test_rack_id_of(window):
    from dcviz.selection import Selection, rack_id_of

    inventory = window.inventory
    server = next(inventory.servers())
    assert rack_id_of(inventory, Selection("server", server.id)) == inventory.rack_of(server.id).id
    assert rack_id_of(inventory, Selection("rack", "G4")) == "G4"
    assert rack_id_of(inventory, Selection("equipment", "x")) is None
    assert rack_id_of(inventory, None) is None


def test_pick_in_rack_view_selects_something_in_that_rack(window):
    window.view_rack("E2", "front", animate=False)
    picked = window.pick_object(window.width / 2, window.height * 0.55)
    assert picked is not None
    from dcviz.selection import rack_id_of

    assert rack_id_of(window.inventory, picked) == "E2"


def test_select_shows_and_clears_the_outline(window):
    from dcviz.selection import Selection

    server = window.inventory.rack("G4").servers[0]
    window.view_overview(animate=False)
    selection = Selection("server", server.id)
    window.select(selection)
    assert window.selection == selection
    assert window.selection_box.node.visible
    assert window.current_rack == "G4"
    window.focus()
    window.render(800, 600, ui=False)
    window.select(None)
    assert not window.selection_box.node.visible
    assert window.current_rack == "G4"


@pytest.mark.parametrize("kind_id", ["server", "rack", "cooler", "equipment"])
def test_property_window_renders_for_every_kind(window, kind_id):
    from dcviz.selection import Selection

    inventory = window.inventory
    ids = {
        "server": next(inventory.servers()).id,
        "rack": "G4",
        "cooler": next(r for r in inventory.racks if r.is_cooling).id,
        "equipment": inventory.rooms[0].equipment[0].id,
    }
    window.select(Selection(kind_id, ids[kind_id]))
    for _ in range(2):
        window.render(800, 600, ui=True)
    window.select(None)


def test_search_rows_fit_the_window(window):
    window.set_search("10.1.")
    assert len(window.search_hits) > window.search_rows()
    window.render(800, 600, ui=True)
    window.set_search("")
    assert window.search_hits == []


def test_colour_modes_bar_and_colormap(window):
    from dcviz.coloring import ColorMode

    for mode in ColorMode:
        window.set_color_mode(mode)
        assert window.color_bar.visible == (mode is not ColorMode.STATUS)
        window.render(800, 600, ui=True)
    window.set_color_mode(ColorMode.BACK)
    window.set_colormap("viridis")
    assert window.color_bar.colormap.name == "viridis"
    window.set_fit_range(True)
    low, high = window.colorer.range
    assert 15 <= low < high <= 60
    server = next(window.inventory.servers())
    from dcviz.selection import Selection

    assert window.value_text(Selection("server", server.id)).startswith("back ")
    window.set_fit_range(False)
    window.set_colormap("turbo")
    window.set_color_mode(ColorMode.TEMPERATURE)


def test_property_colouring_in_the_window(window):
    window.set_color_property("server", "vendor")
    window.apply_colors(force=True)
    assert window.colorer.categorical and not window.color_bar.visible
    window.render(800, 600, ui=True)
    window.set_color_property("cooler", "cooling_pct")
    window.apply_colors(force=True)
    assert window.color_bar.visible
    cooler = next(r for r in window.inventory.racks if r.is_cooling)
    from dcviz.selection import Selection

    assert window.value_text(Selection("cooler", cooler.id)).endswith("%")
    assert window.value_text(Selection("server", next(window.inventory.servers()).id)) == ""
    window.render(800, 600, ui=True)
    window.set_color_mode("temperature")


def test_alerts_light_lamps_and_render(window):
    from dcmodel import Level

    assert window.alerts is not None
    window.poller.source.hotspots["F2"] = 13.0
    for _ in range(3):
        window.poll_now()
    assert window.markers.lit().get("F2") is Level.CRITICAL
    lamps = window.markers._lamps["F2"]
    assert lamps[Level.CRITICAL].visible and not lamps[Level.WARNING].visible
    window.show_alerts = True
    from dcviz.selection import Selection

    window.select(Selection("rack", "F2"))
    window.render(800, 600, ui=True)
    window.view_rack("F2", "front", animate=False)  # hides the row in front, and its lamps
    for rack_id in window.hidden_racks:
        assert not window.markers._groups[rack_id].visible
    window.poller.source.hotspots.clear()
    window.select(None)
    window.view_overview(animate=False)


def test_shadows_toggle_and_casters(window):
    import numpy as np

    builder = window.builder
    assert window.sun.cast_shadows and window.shadows
    assert not builder.floor.cast_shadows and not builder.aisles.cast_shadows
    assert not window.markers.root.cast_shadows and not window.selection_box.node.cast_shadows
    low, high = (np.asarray(v) for v in window.shadow_bounds)
    rack_low, rack_high = builder.extent()
    assert (low <= rack_low + 1e-4).all() and (high >= rack_high - 1e-4).all()

    window.view_overview(animate=False)
    window.set_shadows(False)
    plain = np.asarray(window.render(400, 300, ui=False), float)
    window.set_shadows(True)
    shaded = np.asarray(window.render(400, 300, ui=False), float)
    assert ((plain - shaded).mean(axis=2) > 6).sum() > 500  # shadows on the floor, in view


def test_light_direction_can_be_set(window):
    import numpy as np

    from dcviz.app import LIGHT_DEFAULT
    from dcviz.layout import light_direction

    assert (window.light_azimuth, window.light_elevation) == LIGHT_DEFAULT
    window.set_light(380, 120)  # wraps and clamps
    assert window.light_azimuth == 20 and window.light_elevation == 90
    window.set_light(200, 30)
    assert np.allclose(window.sun.direction, light_direction(200, 30), atol=1e-6)
    assert np.allclose(window.fill.direction, light_direction(20, 25), atol=1e-6)
    window.render(400, 300, ui=True)
    window.set_light(*LIGHT_DEFAULT)
