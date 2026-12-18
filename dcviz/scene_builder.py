"""Builds the ivf2 scene from an Inventory and keeps the links between nodes and model ids.

The scene reads the model and never changes it. Every server node is named with its server id
and every rack part with ``rack:<id>``, so a picked node leads straight back to the model.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

import ivf2
from dcmodel import EquipmentKind, EquipmentShape, Inventory, Rack, RoomEquipment, Server, ServerStatus

from . import layout
from .geometry import StationMesh, station_box

RACK_PREFIX = "rack:"
EQUIPMENT_PREFIX = "equipment:"


def material(rgb, *, alpha: float = 1.0, shininess: float = 20.0, vertex_color: bool = False) -> ivf2.Material:
    r, g, b = rgb
    return ivf2.Material(
        diffuse=(r, g, b),
        ambient=(0.35 * r, 0.35 * g, 0.35 * b),
        specular=(0.25, 0.25, 0.25),
        shininess=shininess,
        alpha=alpha,
        use_vertex_color=vertex_color,
    )


def _box(size, segments=(1, 1, 1), **kwargs) -> ivf2.Box:
    """ivf2.Box takes half extents; this takes the full size."""
    return ivf2.Box(tuple(float(v) / 2 for v in size), segments, **kwargs)


@dataclass(frozen=True)
class Style:
    floor: tuple = (0.36, 0.38, 0.41)
    cold_aisle: tuple = (0.30, 0.42, 0.60)
    hot_aisle: tuple = (0.62, 0.38, 0.30)
    rack_frame: tuple = (0.12, 0.13, 0.15)
    rack_panel: tuple = (0.25, 0.28, 0.32)
    rack_panel_alpha: float = 0.25
    label: tuple = (0.95, 0.95, 0.95)
    chassis: tuple = (0.42, 0.44, 0.47)
    chassis_inactive: tuple = (0.22, 0.22, 0.24)
    chassis_maintenance: tuple = (0.55, 0.50, 0.30)
    cooler_body: tuple = (0.62, 0.68, 0.74)
    cooler_maintenance: tuple = (0.70, 0.62, 0.38)
    cooler_grille: tuple = (0.16, 0.18, 0.20)
    cooler_fan: tuple = (0.30, 0.33, 0.36)
    cooler_display: tuple = (0.35, 0.75, 0.95)
    equipment: dict = field(default_factory=lambda: {
        EquipmentKind.FIRE_SUPPRESSION: (0.78, 0.10, 0.08),
        EquipmentKind.PILLAR: (0.55, 0.55, 0.52),
        EquipmentKind.CABINET: (0.45, 0.47, 0.50),
        EquipmentKind.POWER: (0.40, 0.45, 0.55),
        EquipmentKind.COOLING: (0.45, 0.65, 0.80),
        EquipmentKind.OTHER: (0.50, 0.50, 0.50),
    })
    cap_shade: float = 0.75  # front and back faces darker than the sides


@dataclass
class ServerView:
    server_id: str
    rack_id: str
    node: ivf2.MeshNode
    mesh: StationMesh
    box: layout.ServerBox

    def set_station_colors(self, front, middle, back, cap_shade: float = 1.0) -> None:
        self.node.update_vertices(colors=self.mesh.colors(front, middle, back, cap_shade=cap_shade))


@dataclass
class CoolerView:
    """The body of a cooling rack: one mesh with front, middle and back stations like a server."""

    rack_id: str
    node: ivf2.MeshNode
    mesh: StationMesh

    def set_station_colors(self, front, middle, back, cap_shade: float = 1.0) -> None:
        self.node.update_vertices(colors=self.mesh.colors(front, middle, back, cap_shade=cap_shade))


@dataclass
class RackView:
    rack_id: str
    placement: layout.RackPlacement
    group: ivf2.CompositeNode
    frame: ivf2.CompositeNode
    panels: ivf2.CompositeNode
    labels: ivf2.CompositeNode
    servers: dict[str, ServerView] = field(default_factory=dict)
    cooler: CoolerView | None = None
    roof: CoolerView | None = None  # server racks: coloured by the hottest server below in data modes


class SceneBuilder:
    def __init__(self, inventory: Inventory, style: Style | None = None) -> None:
        self.inventory = inventory
        self.style = style or Style()
        self.root = ivf2.CompositeNode(name="datacenter")
        self.floor = ivf2.CompositeNode(name="floor")
        self.aisles = ivf2.CompositeNode(name="aisles")
        self.equipment = ivf2.CompositeNode(name="equipment")
        self.racks: dict[str, RackView] = {}
        self.servers: dict[str, ServerView] = {}
        self.coolers: dict[str, CoolerView] = {}
        self.roofs: dict[str, CoolerView] = {}
        self._frame_material = material(self.style.rack_frame, shininess=40.0)
        self._panel_material = material(self.style.rack_panel, alpha=self.style.rack_panel_alpha)
        self._server_material = material((1.0, 1.0, 1.0), vertex_color=True, shininess=30.0)
        self._floor_material = material(self.style.floor, shininess=5.0)

    # --- Building ---------------------------------------------------------------------------

    def build(self) -> ivf2.CompositeNode:
        self.root.clear()
        self.racks.clear()
        self.servers.clear()
        self.coolers.clear()
        self.roofs.clear()
        self._build_floor()
        self.root.add(self.floor)
        self.root.add(self.aisles)
        self.equipment.clear()
        for room in self.inventory.rooms:
            for item in room.equipment:
                self.equipment.add(self._build_equipment(item))
        self.root.add(self.equipment)
        for rack in self.inventory.racks:
            view = self._build_rack(rack)
            self.racks[rack.id] = view
            self.root.add(view.group)
        return self.root

    def _floor_extent(self) -> tuple[float, float, float, float]:
        """x0, x1, y0, y1 of the floor plan: the room, or the racks with a margin."""
        rooms = [room for room in self.inventory.rooms if room.size_m]
        if rooms:
            sx, sy = rooms[0].size_m
            return 0.0, sx, 0.0, sy
        if not self.inventory.racks:
            return -2.0, 2.0, -2.0, 2.0
        xs = [rack.position_m[0] for rack in self.inventory.racks]
        ys = [rack.position_m[1] for rack in self.inventory.racks]
        return min(xs) - 2.5, max(xs) + 2.5, min(ys) - 2.5, max(ys) + 2.5

    def _build_floor(self) -> None:
        self.floor.clear()
        self.aisles.clear()
        x0, x1, y0, y1 = self._floor_extent()
        thickness = 0.04
        cx, _, cz = layout.plan_to_world((x0 + x1) / 2, (y0 + y1) / 2)
        self.floor.add(
            _box((x1 - x0, thickness, y1 - y0), (1, 1, 1), position=(cx, -thickness / 2, cz),
                     material=self._floor_material, name="floor")
        )
        # Floor tiles of 0.6 m, as on a raised floor
        lines = ivf2.CompositeNode(name="floor-tiles")
        tile = material((0.24, 0.25, 0.27), shininess=5.0)
        x = x0
        while x <= x1 + 1e-6:
            wx, _, wz = layout.plan_to_world(x, (y0 + y1) / 2)
            lines.add(_box((0.008, 0.002, y1 - y0), (1, 1, 1), position=(wx, 0.001, wz), material=tile))
            x += 0.6
        y = y0
        while y <= y1 + 1e-6:
            wx, _, wz = layout.plan_to_world((x0 + x1) / 2, y)
            lines.add(_box((x1 - x0, 0.002, 0.008), (1, 1, 1), position=(wx, 0.001, wz), material=tile))
            y += 0.6
        self.floor.add(lines)

        # Cold aisle strip in front of every rack, hot aisle strip behind it: up to 0.6 m, and
        # at most half the way to the next rack, so strips of facing rows do not overlap
        cold = material(self.style.cold_aisle, shininess=5.0)
        hot = material(self.style.hot_aisle, shininess=5.0)
        placements = [layout.place_rack(rack) for rack in self.inventory.racks]
        # Racks of a row have their fronts in line; a shallower one (such as a cooler) leaves a
        # notch at the back, which its strip fills before reaching as far as the row's strips
        row_depth: dict[tuple, float] = {}
        for rack, placement in zip(self.inventory.racks, placements):
            key = (rack.room, rack.row, round(placement.yaw_deg) % 360)
            row_depth[key] = max(row_depth.get(key, 0.0), placement.depth)
        for rack, placement in zip(self.inventory.racks, placements):
            notch = row_depth[(rack.room, rack.row, round(placement.yaw_deg) % 360)] - placement.depth
            for side, sign, mat in (("front", -1.0, cold), ("back", 1.0, hot)):
                free = layout.free_distance(placement, side, placements, limit=1.2 + notch)
                extra = notch if side == "back" and rack.row is not None else 0.0
                depth = extra + min(0.6, max(0.0, free - extra) / 2)
                if depth < 0.05:
                    continue
                center = placement.to_world((0.0, 0.003, sign * (placement.depth / 2 + depth / 2)))
                self.aisles.add(
                    _box((placement.width, 0.004, depth), (1, 1, 1), position=center,
                         euler_angles=(0.0, placement.yaw_deg, 0.0), material=mat,
                         name="aisle:cold" if side == "front" else "aisle:hot")
                )

    def _build_rack(self, rack: Rack) -> RackView:
        if rack.is_cooling:
            return self._build_cooler(rack)
        placement = layout.place_rack(rack)
        group = ivf2.CompositeNode(
            position=placement.position, euler_angles=(0.0, placement.yaw_deg, 0.0), name=RACK_PREFIX + rack.id
        )
        frame = ivf2.CompositeNode(name=RACK_PREFIX + rack.id)
        panels = ivf2.CompositeNode(name=RACK_PREFIX + rack.id)
        labels = ivf2.CompositeNode(name=RACK_PREFIX + rack.id)
        view = RackView(rack.id, placement, group, frame, panels, labels)

        w, d, h = placement.width, placement.depth, placement.height
        name = RACK_PREFIX + rack.id
        post = 0.04
        m = self._frame_material

        def part(size, position, mat=m, target=frame):
            target.add(_box(size, (1, 1, 1), position=position, material=mat, name=name))

        # Corner posts, top and bottom
        for sx in (-1, 1):
            for sz in (-1, 1):
                part((post, h, post), (sx * (w - post) / 2, h / 2, sz * (d - post) / 2))
        part((w, layout.BASE_M * 0.6, d), (0.0, layout.BASE_M * 0.3, 0.0))
        roof = station_box((w, 0.03, d), (0.0, h - 0.015, 0.0))
        roof_color = self.style.rack_frame
        roof_node = ivf2.MeshNode.from_arrays(
            roof.positions, roof.indices, normals=roof.normals,
            colors=roof.colors(roof_color, roof_color, roof_color), material=self._server_material, name=name,
        )
        frame.add(roof_node)
        roof_view = CoolerView(rack.id, roof_node, roof)
        # Mounting rails, front and back, just outside the server bodies
        rail_x = layout.RAIL_WIDTH_M / 2 + 0.01
        front_z = -d / 2 + layout.FRONT_CLEARANCE_M
        back_z = d / 2 - 0.08
        rail_h = rack.height_u * layout.U_M
        for z in (front_z - 0.01, back_z):
            for sx in (-1, 1):
                part((0.02, rail_h, 0.02), (sx * rail_x, layout.BASE_M + rail_h / 2, z))
        # Translucent side panels
        for sx in (-1, 1):
            part((0.01, h - 0.05, d - 0.02), (sx * (w / 2 - 0.006), h / 2, 0.0), self._panel_material, panels)

        # Header plates at the top of the front and back carry the name. They are opaque, so a
        # label is not seen mirrored through the rack from the other side.
        header = layout.TOP_M + 0.06
        for side, z, yaw in (("front", -d / 2, 180.0), ("back", d / 2, 0.0)):
            sign = -1.0 if side == "front" else 1.0
            part((w - 2 * post, header, 0.012), (0.0, h - header / 2, z - sign * 0.008))
            text = ivf2.TextNode(rack.name, size=0.075, color=self.style.label, align_x="center",
                                 align_y="middle", position=(0.0, h - header / 2, z + sign * 0.001),
                                 euler_angles=(0.0, yaw, 0.0), name=f"{name}:label-{side}")
            labels.add(text)

        view.roof = roof_view
        self.roofs[rack.id] = roof_view
        for server in rack.servers:
            server_view = self._build_server(rack, server)
            view.servers[server.id] = server_view
            self.servers[server.id] = server_view
            group.add(server_view.node)

        group.add(frame)
        group.add(labels)
        group.add(panels)  # last: transparent parts after the opaque ones
        return view

    def _build_cooler(self, rack: Rack) -> RackView:
        """An in-row cooling unit: a closed cabinet with fans behind a grille at the front."""
        placement = layout.place_rack(rack)
        name = RACK_PREFIX + rack.id
        group = ivf2.CompositeNode(position=placement.position, euler_angles=(0.0, placement.yaw_deg, 0.0), name=name)
        frame = ivf2.CompositeNode(name=name)
        panels = ivf2.CompositeNode(name=name)  # coolers have closed sides: nothing to hide
        labels = ivf2.CompositeNode(name=name)
        view = RackView(rack.id, placement, group, frame, panels, labels)
        w, d, h = placement.width, placement.depth, placement.height

        body_color = self.cooler_color(rack)
        mesh = station_box((w - 0.004, h - 0.002, d), (0.0, h / 2, 0.0))
        node = ivf2.MeshNode.from_arrays(
            mesh.positions, mesh.indices, normals=mesh.normals,
            colors=mesh.colors(body_color, body_color, body_color, cap_shade=self.style.cap_shade),
            material=self._server_material, name=name,
        )
        view.cooler = CoolerView(rack.id, node, mesh)
        self.coolers[rack.id] = view.cooler
        group.add(node)

        grille = material(self.style.cooler_grille, shininess=10.0)
        fan = material(self.style.cooler_fan, shininess=30.0)
        header = layout.TOP_M + 0.06
        for side in ("front", "back"):
            sign = -1.0 if side == "front" else 1.0
            z = sign * (d / 2 + 0.004)
            # Grille over most of the face
            grille_h = h - header - 0.25
            frame.add(_box((w - 0.05, grille_h, 0.006), position=(0.0, 0.15 + grille_h / 2, z),
                           material=grille, name=name))
            for i in range(14):  # slats
                y = 0.18 + i * (grille_h - 0.06) / 13
                frame.add(_box((w - 0.07, 0.008, 0.004), position=(0.0, y, z + sign * 0.004),
                               material=fan, name=name))
            if side == "front":
                # Three fans and a small display
                radius = min(0.11, (w - 0.08) / 2)
                for i in range(3):
                    y = 0.15 + grille_h * (i + 0.5) / 3
                    frame.add(ivf2.Disk(radius, radius * 0.35, 24, 1, position=(0.0, y, z + sign * 0.009),
                                        euler_angles=(-90.0, 0.0, 0.0), material=fan, name=name))
                frame.add(_box((w * 0.5, 0.06, 0.006), position=(0.0, h - header - 0.07, z),
                               material=material(self.style.cooler_display, shininess=60.0), name=name))
            # Header with the name
            frame.add(_box((w - 0.01, header, 0.006), position=(0.0, h - header / 2, z), material=self._frame_material,
                           name=name))
            labels.add(ivf2.TextNode(rack.name, size=0.045, color=self.style.label, align_x="center",
                                     align_y="middle", position=(0.0, h - header / 2, z + sign * 0.004),
                                     euler_angles=(0.0, 180.0 if side == "front" else 0.0, 0.0),
                                     name=f"{name}:label-{side}"))
        group.add(frame)
        group.add(labels)
        return view

    def _build_equipment(self, item: RoomEquipment) -> ivf2.Node:
        name = EQUIPMENT_PREFIX + item.id
        width, depth = item.size_m
        h = item.height_m
        color = self.style.equipment.get(item.kind, self.style.equipment[EquipmentKind.OTHER])
        group = ivf2.CompositeNode(position=layout.plan_to_world(*item.position_m),
                                   euler_angles=(0.0, item.rotation_deg, 0.0), name=name)
        body = material(color, shininess=60.0)
        if item.shape is EquipmentShape.CYLINDER:
            radius = width / 2
            group.add(ivf2.CappedCylinder(radius, h, 32, position=(0.0, h / 2, 0.0), material=body, name=name))
            if item.kind is EquipmentKind.FIRE_SUPPRESSION:
                # Valve head on top
                valve = material((0.25, 0.25, 0.27), shininess=80.0)
                group.add(ivf2.CappedCylinder(radius * 0.3, 0.10, 16, position=(0.0, h + 0.05, 0.0),
                                              material=valve, name=name))
        else:
            group.add(_box((width, h, depth), position=(0.0, h / 2, 0.0), material=body, name=name))
        return group

    def equipment_id_of(self, node: ivf2.Node | None) -> str | None:
        while node is not None:
            if node.name and node.name.startswith(EQUIPMENT_PREFIX):
                return node.name[len(EQUIPMENT_PREFIX):]
            node = node.parent
        return None

    def set_equipment_visible(self, visible: bool) -> None:
        self.equipment.visible = visible

    def cooler_color(self, rack: Rack) -> tuple:
        status = rack.cooling_unit.status
        if status in (ServerStatus.DECOMMISSIONED, ServerStatus.OFFLINE):
            return self.style.chassis_inactive
        if status is ServerStatus.MAINTENANCE:
            return self.style.cooler_maintenance
        return self.style.cooler_body

    def chassis_color(self, server: Server) -> tuple:
        if server.status in (ServerStatus.DECOMMISSIONED, ServerStatus.OFFLINE):
            return self.style.chassis_inactive
        if server.status is ServerStatus.MAINTENANCE:
            return self.style.chassis_maintenance
        return self.style.chassis

    def _build_server(self, rack: Rack, server: Server) -> ServerView:
        box = layout.server_box(rack, server)
        mesh = station_box(box.size, box.center)
        color = self.chassis_color(server)
        node = ivf2.MeshNode.from_arrays(
            mesh.positions,
            mesh.indices,
            normals=mesh.normals,
            colors=mesh.colors(color, color, color, cap_shade=self.style.cap_shade),
            material=self._server_material,
            name=server.id,
        )
        return ServerView(server.id, rack.id, node, mesh, box)

    # --- Lookups ----------------------------------------------------------------------------

    def server_id_of(self, node: ivf2.Node | None) -> str | None:
        """The server a picked node belongs to, if any."""
        while node is not None:
            if node.name in self.servers:
                return node.name
            node = node.parent
        return None

    def rack_id_of(self, node: ivf2.Node | None) -> str | None:
        """The rack a picked node belongs to (also when a server in it was picked)."""
        server_id = self.server_id_of(node)
        if server_id is not None:
            return self.servers[server_id].rack_id
        while node is not None:
            if node.name and node.name.startswith(RACK_PREFIX):
                return node.name[len(RACK_PREFIX):].split(":")[0]
            node = node.parent
        return None

    # --- Display options --------------------------------------------------------------------

    def set_panels_visible(self, visible: bool) -> None:
        for view in self.racks.values():
            view.panels.visible = visible

    def set_labels_visible(self, visible: bool) -> None:
        for view in self.racks.values():
            view.labels.visible = visible

    def set_aisles_visible(self, visible: bool) -> None:
        self.aisles.visible = visible

    def set_shadow_casters(self) -> None:
        """Only solid things cast shadows: not the floor, the aisle strips or the labels.

        (ivf2 leaves transparent parts, such as the glass side panels, out by itself.)
        """
        self.floor.cast_shadows = False
        self.aisles.cast_shadows = False
        for view in self.racks.values():
            view.labels.cast_shadows = False

    def room_bounds(self) -> tuple[np.ndarray, np.ndarray]:
        """World box of the floor and everything on it, for the shadow map."""
        x0, x1, y0, y1 = self._floor_extent()
        low, high = self.extent()
        top = max(float(high[1]), max((item.height_m + 0.2 for room in self.inventory.rooms
                                       for item in room.equipment), default=0.0)) + 0.3
        return (np.array([min(x0, low[0]), -0.1, min(-y1, low[2])]),
                np.array([max(x1, high[0]), top, max(-y0, high[2])]))

    def extent(self) -> tuple[np.ndarray, np.ndarray]:
        """World bounding box (min, max) of all racks."""
        corners = []
        for view in self.racks.values():
            p = view.placement
            for sx in (-0.5, 0.5):
                for sz in (-0.5, 0.5):
                    for y in (0.0, p.height):
                        corners.append(p.to_world((sx * p.width, y, sz * p.depth)))
        if not corners:
            return np.zeros(3), np.ones(3)
        array = np.asarray(corners)
        return array.min(axis=0), array.max(axis=0)
