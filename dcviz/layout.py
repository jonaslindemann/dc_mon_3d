"""Where racks and servers go in the 3D scene. Pure numbers: no ivf2 here, so it can be tested.

World frame (ivf2): y is up. The floor plan's x is world x, and the floor plan's y is world -z,
which keeps the frame right-handed: seen from above, a positive rack rotation turns it
counter-clockwise in both.

Rack frame: origin at the centre of the footprint on the floor, y up, the front at local -z.
At rotation 0 the front faces floor plan +y (world -z), as dcmodel documents.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass

from dcmodel import Rack, Server

U_M = 0.04445  # one rack unit
RAIL_WIDTH_M = 0.4826  # 19 inch mounting width
CHASSIS_WIDTH_M = 0.434  # usual server body width between the ears
BASE_M = 0.10  # plinth and bottom panel below U1
TOP_M = 0.08  # above the top unit
FRONT_CLEARANCE_M = 0.10  # front door to front rails
GAP_M = 0.002  # gap between neighbouring servers, so edges show


def plan_to_world(x: float, y: float, height: float = 0.0) -> tuple[float, float, float]:
    return (x, height, -y)


def light_direction(azimuth_deg: float, elevation_deg: float) -> tuple[float, float, float]:
    """The world direction light travels in, for a light like the sun.

    azimuth_deg is where it comes from on the floor plan, as on a compass: 0 from plan +y
    ("north"), 90 from plan +x ("east"). elevation_deg is its height above the floor, 90 overhead.
    """
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    source = (math.sin(az) * math.cos(el), math.sin(el), -math.cos(az) * math.cos(el))  # plan y is world -z
    return tuple(-v for v in source)


def rack_height_m(rack: Rack) -> float:
    return BASE_M + rack.height_u * U_M + TOP_M


def unit_bottom_m(u: int) -> float:
    """Height above the floor of the bottom of unit u (counted from 1)."""
    return BASE_M + (u - 1) * U_M


@dataclass(frozen=True)
class RackPlacement:
    position: tuple[float, float, float]  # world, centre of the footprint on the floor
    yaw_deg: float  # rotation about world y
    width: float
    depth: float
    height: float

    def to_world(self, local: tuple[float, float, float]) -> tuple[float, float, float]:
        """A point in the rack frame, in world coordinates."""
        a = math.radians(self.yaw_deg)
        x, y, z = local
        wx = math.cos(a) * x + math.sin(a) * z
        wz = -math.sin(a) * x + math.cos(a) * z
        px, py, pz = self.position
        return (px + wx, py + y, pz + wz)

    @property
    def front_normal(self) -> tuple[float, float, float]:
        """World direction the rack front faces."""
        fx, _, fz = self.to_world((0.0, 0.0, -1.0))
        px, _, pz = self.position
        return (fx - px, 0.0, fz - pz)

    def to_local(self, world: tuple[float, float, float]) -> tuple[float, float, float]:
        a = math.radians(self.yaw_deg)
        px, py, pz = self.position
        dx, dy, dz = world[0] - px, world[1] - py, world[2] - pz
        return (math.cos(a) * dx - math.sin(a) * dz, dy, math.sin(a) * dx + math.cos(a) * dz)

    def contains(self, world: tuple[float, float, float], margin: float = 0.0) -> bool:
        """Whether a point is inside the rack's footprint (any height), grown by margin."""
        x, _, z = self.to_local(world)
        return abs(x) <= self.width / 2 + margin and abs(z) <= self.depth / 2 + margin


def place_rack(rack: Rack) -> RackPlacement:
    return RackPlacement(
        position=plan_to_world(*rack.position_m),
        yaw_deg=rack.rotation_deg,
        width=rack.width_mm / 1000.0,
        depth=rack.depth_mm / 1000.0,
        height=rack_height_m(rack),
    )


@dataclass(frozen=True)
class ServerBox:
    """A server's body in the rack frame: centre and size, front at the smaller z."""

    center: tuple[float, float, float]
    size: tuple[float, float, float]

    @property
    def front_z(self) -> float:
        return self.center[2] - self.size[2] / 2

    @property
    def back_z(self) -> float:
        return self.center[2] + self.size[2] / 2


def server_box(rack: Rack, server: Server) -> ServerBox:
    rack_depth = rack.depth_mm / 1000.0
    depth = min(server.depth_mm / 1000.0, rack_depth - FRONT_CLEARANCE_M - 0.02)
    height = server.height_u * U_M - GAP_M
    front_z = -rack_depth / 2 + FRONT_CLEARANCE_M
    y = unit_bottom_m(server.u_position) + GAP_M / 2 + height / 2
    return ServerBox(center=(0.0, y, front_z + depth / 2), size=(CHASSIS_WIDTH_M, height, depth))




def free_distance(
    placement: RackPlacement, side: str, obstacles: list[RackPlacement] | tuple = (), limit: float = 3.0
) -> float:
    """How far the floor is free in front of (side "front") or behind ("back") a rack, up to limit."""
    sign = -1.0 if side == "front" else 1.0
    others = [o for o in obstacles if o is not placement]
    step = 0.02
    distance = 0.0
    while distance + step <= limit:
        z = sign * (placement.depth / 2 + distance + step)
        if any(o.contains(placement.to_world((x * placement.width, 0.0, z)))
               for o in others for x in (-0.4, 0.0, 0.4)):
            return distance
        distance += step
    return limit


@dataclass(frozen=True)
class CameraView:
    position: tuple[float, float, float]
    target: tuple[float, float, float]
    blocking: tuple[int, ...] = ()  # indices into the obstacles that stand in the way


def _footprint_points(placement: RackPlacement, spacing: float = 0.05):
    """Points covering a rack's footprint on the floor, in world coordinates."""
    nx = max(1, math.ceil(placement.width / spacing))
    nz = max(1, math.ceil(placement.depth / spacing))
    for i in range(nx + 1):
        for j in range(nz + 1):
            x = (i / nx - 0.5) * placement.width
            z = (j / nz - 0.5) * placement.depth
            yield placement.to_world((x, 0.0, z))


def camera_view(
    placement: RackPlacement,
    side: str = "front",
    distance: float = 4.0,
    obstacles: list[RackPlacement] | tuple = (),
    tan_half_fov_x: float = 0.75,
    ignore: Collection[int] = (),
) -> CameraView:
    """Camera straight in front of (or behind) a rack, far enough to see all of it.

    Aisles are often narrower than that distance, so the camera may stand behind other racks:
    ``blocking`` lists the obstacles inside the camera's horizontal field of view between the
    rack face and the camera, for the viewer to hide while this view is shown. Obstacles whose
    indices are in ``ignore`` (e.g. the rest of the rack's own row) are never listed.
    """
    sign = -1.0 if side == "front" else 1.0
    middle = placement.height * 0.5
    target = placement.to_world((0.0, middle, 0.0))
    position = placement.to_world((0.0, middle + 0.5, sign * distance))
    face = placement.depth / 2

    def in_view(world) -> bool:
        x, _, z = placement.to_local(world)
        z *= sign  # distance out from the rack centre on the camera's side
        if not face < z < distance:
            return False
        return abs(x) < max(0.5 * placement.width, (distance - z) * tan_half_fov_x) - 1e-6

    blocking = []
    for index, other in enumerate(obstacles):
        if other is placement or index in ignore:
            continue
        if any(in_view(point) for point in _footprint_points(other)):
            blocking.append(index)
    return CameraView(position, target, tuple(blocking))
