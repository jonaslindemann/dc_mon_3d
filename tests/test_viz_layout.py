"""Layout and mesh code of the viewer: NumPy only, no window."""

import numpy as np
import pytest

from dcviz import layout
from dcviz.geometry import BACK, BACK_CAP, FRONT, FRONT_CAP, MIDDLE, SIDE, station_box


def test_world_frame_and_rotation(small):
    rack = small.rack("R1")
    rack.position_m = (2.0, 3.0)
    placement = layout.place_rack(rack)
    assert placement.position == (2.0, 0.0, -3.0)
    # Rotation 0: the front faces floor plan +y, which is world -z
    assert np.allclose(placement.front_normal, (0, 0, -1))
    rack.rotation_deg = 180.0
    assert np.allclose(layout.place_rack(rack).front_normal, (0, 0, 1))
    rack.rotation_deg = 90.0  # counter-clockwise seen from above: front faces plan -x
    assert np.allclose(layout.place_rack(rack).front_normal, (-1, 0, 0))


def test_to_local_inverts_to_world(small):
    rack = small.rack("R1")
    rack.position_m, rack.rotation_deg = (1.5, -2.0), 37.0
    placement = layout.place_rack(rack)
    point = (0.1, 0.5, -0.3)
    assert np.allclose(placement.to_local(placement.to_world(point)), point)
    assert placement.contains(placement.to_world((0.29, 1.0, 0.59)))
    assert not placement.contains(placement.to_world((0.0, 1.0, 0.7)))


def test_server_boxes(small):
    rack = small.rack("R1")
    s1, s2 = small.server("s1"), small.server("s2")  # U1-U2 and U3
    b1, b2 = layout.server_box(rack, s1), layout.server_box(rack, s2)
    assert b1.size[1] == pytest.approx(2 * layout.U_M - layout.GAP_M)
    assert b1.center[1] - b1.size[1] / 2 >= layout.BASE_M
    assert b1.center[1] + b1.size[1] / 2 < b2.center[1] - b2.size[1] / 2  # stacked, not touching
    assert b1.front_z == pytest.approx(-rack.depth_mm / 2000 + layout.FRONT_CLEARANCE_M)
    assert b1.back_z < rack.depth_mm / 2000
    top = layout.unit_bottom_m(rack.height_u + 1)
    assert top < layout.rack_height_m(rack)


def test_camera_view_lists_blocking_racks(sample):
    ids = [rack.id for rack in sample.racks]
    placements = [layout.place_rack(rack) for rack in sample.racks]
    a01 = placements[ids.index("A01")]
    # Row A faces north into open floor; its back faces row B across the hot aisle
    front = layout.camera_view(a01, "front", obstacles=placements)
    assert front.blocking == ()
    back = layout.camera_view(a01, "back", obstacles=placements)
    assert {ids[i] for i in back.blocking} == {"B01", "B02"}  # the whole opposite row is in view
    narrow = layout.camera_view(a01, "back", obstacles=placements, tan_half_fov_x=0.0)
    assert {ids[i] for i in narrow.blocking} == {"B01"}
    assert np.allclose(np.subtract(back.position, a01.position)[[0, 2]], (0, 4.0))


def test_station_box():
    mesh = station_box((0.4, 0.1, 0.8), center=(1.0, 2.0, 3.0))
    lo, hi = mesh.positions.min(axis=0), mesh.positions.max(axis=0)
    assert np.allclose(lo, (0.8, 1.95, 2.6)) and np.allclose(hi, (1.2, 2.05, 3.4))
    # Stations follow z: front at the smallest z
    z = mesh.positions[:, 2]
    assert np.allclose(z[mesh.station == FRONT], 2.6)
    assert np.allclose(z[mesh.station == MIDDLE], 3.0)
    assert np.allclose(z[mesh.station == BACK], 3.4)
    assert set(np.unique(mesh.part)) == {SIDE, FRONT_CAP, BACK_CAP}
    # Every triangle winds counter-clockwise seen from outside (along its vertex normals)
    p = mesh.positions[mesh.indices]
    face_normals = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    assert np.all(np.einsum("ij,ij->i", face_normals, mesh.normals[mesh.indices[:, 0]]) > 0)


def test_station_colors():
    mesh = station_box((1, 1, 1))
    colors = mesh.colors((1, 0, 0), (0, 1, 0), (0, 0, 1), cap_shade=0.5)
    assert colors.shape == (len(mesh.positions), 3)
    sides = mesh.part == SIDE
    assert np.allclose(colors[sides & (mesh.station == MIDDLE)], (0, 1, 0))
    assert np.allclose(colors[mesh.part == FRONT_CAP], (0.5, 0, 0))
    assert np.allclose(colors[mesh.part == BACK_CAP], (0, 0, 0.5))


def test_light_direction_compass():
    import math

    from dcviz.layout import light_direction

    def close(a, b):
        return all(math.isclose(x, y, abs_tol=1e-9) for x, y in zip(a, b))

    assert close(light_direction(0, 90), (0, -1, 0))  # overhead
    # From plan +y, which is world -z, the light travels towards world +z
    assert close(light_direction(0, 0), (0, 0, 1))
    # From plan +x (east), it travels towards world -x
    assert close(light_direction(90, 0), (-1, 0, 0))
    d = light_direction(305, 55)
    assert math.isclose(sum(v * v for v in d), 1.0)
    assert d[0] > 0 and d[1] < 0 and d[2] > 0  # the default: towards +x and +z, downwards
