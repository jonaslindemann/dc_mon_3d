"""Alert lamps on top of the racks: amber for a warning, a pulsing red for a critical alert.

A rack shows the worst alert of itself and its servers; a cooling rack its own.
"""

from __future__ import annotations

import ivf2
from dcmodel import Level

from .scene_builder import RACK_PREFIX, SceneBuilder, _box

WARNING_COLOR = (1.0, 0.72, 0.10)
CRITICAL_COLOR = (1.0, 0.12, 0.08)


class AlertMarkers:
    def __init__(self, builder: SceneBuilder) -> None:
        self.builder = builder
        self.root = ivf2.CompositeNode(name="alert-markers")
        self._lamps: dict[str, dict[Level, ivf2.Node]] = {}
        self._groups: dict[str, ivf2.CompositeNode] = {}
        self.levels: dict[str, Level] = {}
        warn = ivf2.Material(diffuse=WARNING_COLOR, ambient=WARNING_COLOR, use_lighting=False)
        crit = ivf2.Material(diffuse=CRITICAL_COLOR, ambient=CRITICAL_COLOR, use_lighting=False)
        for rack_id, view in builder.racks.items():
            placement = view.placement
            size = min(0.18, 0.6 * placement.width)
            name = RACK_PREFIX + rack_id  # a click on a lamp selects the rack
            group = ivf2.CompositeNode(position=placement.position, euler_angles=(0.0, placement.yaw_deg, 0.0),
                                       name=name)
            lamps = {}
            for level, mat in ((Level.WARNING, warn), (Level.CRITICAL, crit)):
                lamp = _box((size, 0.08, size), position=(0.0, placement.height + 0.06, 0.0), material=mat, name=name)
                lamp.visible = False
                if level is Level.CRITICAL:
                    lamp.add_behavior(ivf2.PulseBehavior(0.75, 1.35, 1.5))
                group.add(lamp)
                lamps[level] = lamp
            self.root.add(group)
            self._lamps[rack_id] = lamps
            self._groups[rack_id] = group

    def update(self, levels: dict[str, Level]) -> None:
        """levels: rack id -> worst level; racks not in it are quiet."""
        self.levels = dict(levels)
        for rack_id, lamps in self._lamps.items():
            level = levels.get(rack_id, Level.OK)
            for lamp_level, lamp in lamps.items():
                lamp.visible = lamp_level is level

    def set_hidden(self, rack_ids: set[str]) -> None:
        """Racks hidden for a view hide their lamps too."""
        for rack_id, group in self._groups.items():
            group.visible = rack_id not in rack_ids

    def lit(self) -> dict[str, Level]:
        return {r: level for r, level in self.levels.items() if level is not Level.OK}
