"""Builds the ivf2 scene and draws one frame offscreen. Skipped without ivf2 or OpenGL."""

import numpy as np
import pytest

ivf2 = pytest.importorskip("ivf2")


@pytest.fixture(scope="module")
def window():
    from dcmodel import load_inventory
    from dcviz.app import DcMonitorWindow

    from .conftest import SAMPLE

    try:
        win = DcMonitorWindow(load_inventory(SAMPLE), 640, 360, telemetry="none")
    except Exception as exc:  # no display or no OpenGL 3.3
        pytest.skip(f"no OpenGL window: {exc}")
    yield win
    win.close()


def test_every_server_has_a_node(window):
    builder = window.builder
    ids = {server.id for server in window.inventory.servers()}
    assert set(builder.servers) == ids
    for server_id, view in builder.servers.items():
        assert view.node.name == server_id
        assert builder.server_id_of(view.node) == server_id
        assert builder.rack_id_of(view.node) == window.inventory.rack_of(server_id).id


def test_rack_parts_lead_to_rack(window):
    view = window.builder.racks["B01"]
    assert window.builder.rack_id_of(view.frame) == "B01"
    assert window.builder.server_id_of(view.frame) is None


def test_renders(window):
    image = window.render()
    assert image.ndim == 3 and image.shape[2] == 3
    assert image.std() > 5  # not one flat colour


def test_pick_server_from_front(window):
    """Through the middle of the screen in front of a rack, the first hit is one of its servers."""
    rack = next(r for r in window.inventory.racks if r.servers)
    window.view_rack(rack.id, "front", animate=False)
    hit = window.pick(window.width / 2, window.height * 0.55, include_transparent=False)
    assert hit is not None
    assert window.builder.rack_id_of(hit.node) == rack.id


def test_station_colors_update(window):
    view = next(iter(window.builder.servers.values()))
    view.set_station_colors((1, 0, 0), (0, 1, 0), (0, 0, 1))
    window.render()
    assert np.isfinite(view.mesh.positions).all()


def test_antialiasing(window):
    """MSAA only works with render_to_texture; set_antialiasing switches both."""
    window.view_rack("B01", "front", animate=False)

    def edge_pixels():
        window.render()
        a = window.render().astype(int)
        left = np.abs(a[:, 1:-1] - a[:, :-2]).sum(-1)
        right = np.abs(a[:, 1:-1] - a[:, 2:]).sum(-1)
        return int(((left > 6) & (right > 6)).sum())

    window.set_antialiasing(0, False)
    assert not window.render_to_texture
    plain = edge_pixels()
    window.set_antialiasing(4)
    assert window.render_to_texture and window.msaa_samples == 4
    assert edge_pixels() > 1.5 * plain
    window.set_antialiasing(8)


def test_hall_with_coolers():
    from dcmodel import load_inventory
    from dcviz.scene_builder import SceneBuilder

    from .conftest import ROOT

    hall = load_inventory(ROOT / "data" / "hall_layout.json")
    builder = SceneBuilder(hall)
    builder.build()
    assert set(builder.coolers) == {rack.id for rack in hall.cooling_racks()}
    for rack_id, cooler in builder.coolers.items():
        assert builder.rack_id_of(cooler.node) == rack_id
        assert builder.server_id_of(cooler.node) is None
        assert not builder.racks[rack_id].servers
    view = builder.coolers["A-MCS1"]
    view.set_station_colors((0, 0, 1), (0.5, 0.5, 0.5), (1, 0, 0))
