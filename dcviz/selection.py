"""What is selected or under the mouse, and the outline boxes that show it."""

from __future__ import annotations

from dataclasses import dataclass

import ivf2
from dcmodel import Inventory

from . import layout
from .scene_builder import SceneBuilder, _box


@dataclass(frozen=True)
class Selection:
    kind: str  # "server", "rack", "cooler" or "equipment"
    id: str


def identify(builder: SceneBuilder, node: ivf2.Node | None) -> Selection | None:
    """The model object a picked node belongs to, if any (floor and aisles give None)."""
    server_id = builder.server_id_of(node)
    if server_id is not None:
        return Selection("server", server_id)
    rack_id = builder.rack_id_of(node)
    if rack_id is not None:
        return Selection("cooler" if builder.inventory.rack(rack_id).is_cooling else "rack", rack_id)
    equipment_id = builder.equipment_id_of(node)
    if equipment_id is not None:
        return Selection("equipment", equipment_id)
    return None


def rack_id_of(inventory: Inventory, selection: Selection | None) -> str | None:
    """The rack to look at for a selection (a server's rack), or None for room equipment."""
    if selection is None or selection.kind == "equipment":
        return None
    if selection.kind == "server":
        return inventory.rack_of(selection.id).id
    return selection.id


def find_equipment(inventory: Inventory, equipment_id: str):
    for room in inventory.rooms:
        for item in room.equipment:
            if item.id == equipment_id:
                return item
    return None


class OutlineBox:
    """Twelve thin unlit bars along the edges of a box, placed in a rack's (or item's) frame."""

    def __init__(self, color, thickness: float, name: str) -> None:
        r, g, b = color
        self.material = ivf2.Material(diffuse=(r, g, b), ambient=(r, g, b), use_lighting=False)
        self.thickness = thickness
        self.node = ivf2.CompositeNode(name=name)
        self.node.visible = False
        self.shown: Selection | None = None

    def hide(self) -> None:
        self.node.visible = False
        self.shown = None

    def show(self, selection: Selection, position, yaw_deg: float, center, size) -> None:
        if selection == self.shown and self.node.visible:
            return
        self.node.clear()
        self.node.position = tuple(float(v) for v in position)
        self.node.euler_angles = (0.0, float(yaw_deg), 0.0)
        cx, cy, cz = center
        sx, sy, sz = (s / 2 for s in size)
        t = self.thickness
        name = self.node.name
        for y in (-sy, sy):
            for z in (-sz, sz):
                self.node.add(_box((2 * sx + t, t, t), position=(cx, cy + y, cz + z), material=self.material, name=name))
        for x in (-sx, sx):
            for z in (-sz, sz):
                self.node.add(_box((t, 2 * sy + t, t), position=(cx + x, cy, cz + z), material=self.material, name=name))
        for x in (-sx, sx):
            for y in (-sy, sy):
                self.node.add(_box((t, t, 2 * sz + t), position=(cx + x, cy + y, cz), material=self.material, name=name))
        self.node.visible = True
        self.shown = selection

    def show_selection(self, builder: SceneBuilder, selection: Selection | None, margin: float) -> None:
        """Outline a server, rack, cooler or equipment item."""
        if selection is None:
            self.hide()
            return
        inventory = builder.inventory
        if selection.kind == "server":
            view = builder.servers[selection.id]
            placement = builder.racks[view.rack_id].placement
            size = tuple(s + 2 * margin for s in view.box.size)
            self.show(selection, placement.position, placement.yaw_deg, view.box.center, size)
        elif selection.kind in ("rack", "cooler"):
            placement = builder.racks[selection.id].placement
            size = (placement.width + 2 * margin, placement.height + 2 * margin, placement.depth + 2 * margin)
            self.show(selection, placement.position, placement.yaw_deg, (0.0, placement.height / 2, 0.0), size)
        else:
            item = find_equipment(inventory, selection.id)
            if item is None:
                self.hide()
                return
            w, d = item.size_m
            size = (w + 2 * margin, item.height_m + 0.1 + 2 * margin, d + 2 * margin)
            position = layout.plan_to_world(*item.position_m)
            self.show(selection, position, item.rotation_deg, (0.0, size[1] / 2 - margin, 0.0), size)
