"""Server body mesh with colour stations along its depth. NumPy only.

The body is a box split at three *stations* along z: front (0), middle (1) and back (2). Each
vertex records its station, so the viewer colours a server by giving one colour per station: the
front, internal and back temperatures then blend smoothly along the body. The end caps record
whether they are the front or the back face, so they can be drawn in a different shade.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

FRONT, MIDDLE, BACK = 0, 1, 2
SIDE, FRONT_CAP, BACK_CAP = 0, 1, 2


@dataclass(frozen=True)
class StationMesh:
    positions: np.ndarray  # (n, 3) float32
    normals: np.ndarray  # (n, 3) float32
    indices: np.ndarray  # (m, 3) uint32
    station: np.ndarray  # (n,) 0, 1, 2 (front, middle, back)
    part: np.ndarray  # (n,) SIDE, FRONT_CAP or BACK_CAP

    def colors(self, front, middle, back, *, cap_shade: float = 1.0) -> np.ndarray:
        """Vertex colours (n, 3) from one RGB colour per station.

        cap_shade scales the end caps, e.g. 0.8 to show the front and back faces a bit darker.
        """
        table = np.asarray([front, middle, back], dtype=np.float32)[:, :3]
        colors = table[self.station]
        if cap_shade != 1.0:
            colors = colors.copy()
            colors[self.part != SIDE] *= cap_shade
        return colors


def station_box(size: tuple[float, float, float], center: tuple[float, float, float] = (0, 0, 0)) -> StationMesh:
    """A box of the given size; its front is at -z, its back at +z."""
    sx, sy, sz = (s / 2 for s in size)
    zs = (-sz, 0.0, sz)  # stations front, middle, back

    positions, normals, stations, parts, triangles = [], [], [], [], []

    def quad_strip(corners_at, normal):
        """Side face: two vertices at each station, joined into 2 quads."""
        base = len(positions)
        for station, z in enumerate(zs):
            for corner in corners_at(z):
                positions.append(corner)
                normals.append(normal)
                stations.append(station)
                parts.append(SIDE)
        for i in range(2):
            a, b, c, d = base + 2 * i, base + 2 * i + 1, base + 2 * i + 2, base + 2 * i + 3
            triangles.extend([(a, b, d), (a, d, c)])

    quad_strip(lambda z: [(-sx, sy, z), (sx, sy, z)], (0, 1, 0))  # top
    quad_strip(lambda z: [(sx, -sy, z), (-sx, -sy, z)], (0, -1, 0))  # bottom
    quad_strip(lambda z: [(sx, sy, z), (sx, -sy, z)], (1, 0, 0))  # right
    quad_strip(lambda z: [(-sx, -sy, z), (-sx, sy, z)], (-1, 0, 0))  # left

    def cap(z, normal, station, part, corners):
        base = len(positions)
        for corner in corners:
            positions.append((corner[0], corner[1], z))
            normals.append(normal)
            stations.append(station)
            parts.append(part)
        triangles.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])

    cap(-sz, (0, 0, -1), FRONT, FRONT_CAP, [(-sx, -sy), (-sx, sy), (sx, sy), (sx, -sy)])
    cap(sz, (0, 0, 1), BACK, BACK_CAP, [(-sx, -sy), (sx, -sy), (sx, sy), (-sx, sy)])

    p = np.asarray(positions, dtype=np.float32) + np.asarray(center, dtype=np.float32)
    n = np.asarray(normals, dtype=np.float32)
    tris = np.asarray(triangles, dtype=np.uint32)
    # Wind every triangle counter-clockwise seen from outside, i.e. along its normal
    corners = p[tris]
    facing = np.einsum("ij,ij->i", np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]),
                       n[tris[:, 0]])
    tris[facing < 0] = tris[facing < 0][:, [0, 2, 1]]
    return StationMesh(
        positions=p,
        normals=n,
        indices=tris,
        station=np.asarray(stations, dtype=np.int8),
        part=np.asarray(parts, dtype=np.int8),
    )
