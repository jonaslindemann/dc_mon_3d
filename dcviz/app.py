"""The data center monitor window."""

from __future__ import annotations

import math
import time

import numpy as np

import ivf2
from dcmodel import (
    AlertMonitor,
    Inventory,
    Level,
    PropertyContext,
    TelemetryStore,
    cooling_registry,
    default_registry,
    rack_registry,
)
from dcmodel.search import SearchHit, search
from dcmodel.sources import Poller, SimulatedSource
from ivf2 import ui, vis

from . import layout
from .alert_markers import AlertMarkers
from .coloring import MODES, SCOPES, ColorMode, Colorer, next_mode, value_at
from .panels import LEVEL_COLORS, LEVEL_TAGS, property_window
from .scene_builder import SceneBuilder, Style
from .selection import OutlineBox, Selection, find_equipment, identify, rack_id_of

CAMERA_SECONDS = 0.8
FOV = 45.0
TOP_FOV = 12.0  # nearly orthographic, so tall racks do not lean outwards
MSAA_CHOICES = (0, 2, 4, 8)
HOVER_INTERVAL_S = 0.05  # at most this often a pick for the object under the mouse
SELECTION_COLOR = (1.0, 0.80, 0.15)
HOVER_COLOR = (0.80, 0.90, 1.0)
# The main light: compass direction on the floor plan it comes from, and height above the floor.
# By default from the far left of the overview, so the shadows fall towards the camera.
LIGHT_DEFAULT = (305.0, 55.0)
FILL_ELEVATION = 25.0  # the fill light comes from the other side, low: rack fronts and backs both get light
COLORMAPS = ("turbo", "inferno", "plasma", "viridis", "coolwarm", "magma", "cividis")
LEGEND_ROWS = 8  # categories listed in the panel
ALERTS_SIZE = (470, 240)


class DcMonitorWindow(ivf2.SceneWindow):
    def __init__(
        self,
        inventory: Inventory,
        width: int = 1600,
        height: int = 900,
        style: Style | None = None,
        *,
        msaa: int = 8,
        fxaa: bool = False,
        telemetry: str = "simulated",
        poll_s: float = 2.0,
        color_mode: str | ColorMode | None = None,
        colormap: str = "turbo",
        fit_range: bool = False,
        color_property: tuple[str, str] | None = None,
        hotspots: dict[str, float] | None = None,
        shadows: bool = True,
        light: tuple[float, float] = LIGHT_DEFAULT,
    ):
        super().__init__(width, height, f"Data center monitor - {inventory.datacenter.name}")
        self.inventory = inventory
        self.builder = SceneBuilder(inventory, style)
        self.rack_ids = [rack.id for rack in inventory.racks]
        self.current_rack = self.rack_ids[0] if self.rack_ids else None
        self.show_panels = True
        self.show_labels = True
        self.show_aisles = True
        self.show_equipment = True
        self.hidden_racks: set[str] = set()

        # Properties and telemetry
        self.server_properties = default_registry(inventory)
        self.rack_properties = rack_registry()
        self.cooler_properties = cooling_registry()
        self.store: TelemetryStore | None = None
        self.poller: Poller | None = None
        if telemetry == "simulated":
            self.store = TelemetryStore(inventory)
            source = SimulatedSource(inventory, seed=None, hotspots=hotspots)
            self.poller = Poller(source, lambda: list(inventory.devices()), poll_s)
        elif telemetry != "none":
            raise ValueError(f"unknown telemetry source '{telemetry}' (simulated or none)")

        # Selection, hover and search
        self.selection: Selection | None = None
        self.hovered: Selection | None = None
        self.selection_box = OutlineBox(SELECTION_COLOR, 0.012, "selection-outline")
        self.hover_box = OutlineBox(HOVER_COLOR, 0.006, "hover-outline")
        self._mouse: tuple[float, float] | None = None
        self._hover_due = False
        self._last_hover_pick = 0.0
        self.search_text = ""
        self.search_hits: list[SearchHit] = []

        self.clear_color = (0.10, 0.11, 0.13)
        self.set_antialiasing(msaa, fxaa)
        self.clear_lights()
        self.sun = self.add_directional_light(
            direction=(0.0, -1.0, 0.0), diffuse=(0.80, 0.80, 0.78), ambient=(0.30, 0.30, 0.33),
            specular=(0.3, 0.3, 0.3), cast_shadows=True, shadow_map_size=4096, shadow_filter="pcf",
            shadow_softness=1.5, shadow_strength=0.55, shadow_normal_bias=1.0,
        )
        self.fill = self.add_directional_light(direction=(0.0, -1.0, 0.0), diffuse=(0.45, 0.47, 0.52),
                                               ambient=(0, 0, 0))
        self.set_light(*light)
        self.add(self.builder.build())
        self.builder.set_shadow_casters()
        self.selection_box.node.cast_shadows = False
        self.hover_box.node.cast_shadows = False
        self.add(self.selection_box.node)
        self.add(self.hover_box.node)
        self.set_shadows(shadows)

        # Colouring by temperature, with a colour bar at the bottom
        if color_property is not None:
            color_mode = ColorMode.PROPERTY
        elif color_mode is None:
            color_mode = ColorMode.TEMPERATURE if self.store is not None else ColorMode.STATUS
        self.colormap = vis.Colormap(colormap)
        registries = {"server": self.server_properties, "rack": self.rack_properties, "cooler": self.cooler_properties}
        self.colorer = Colorer(self.builder, self.colormap, ColorMode(color_mode), fit_range=fit_range,
                               registries=registries, property=color_property)
        self.color_bar = vis.ColorBar(self.colormap, title="", placement="bottom", length=0.45, thickness=14,
                                      text_size=15, tick_count=7)
        self.add(self.color_bar)
        self.apply_colors(force=True)

        # Alerts: lamps on the racks and a list
        self.alerts: AlertMonitor | None = None
        if self.store is not None:
            self.alerts = AlertMonitor(inventory, servers=self.server_properties, racks=self.rack_properties,
                                       coolers=self.cooler_properties)
        self.markers = AlertMarkers(self.builder)
        self.markers.root.cast_shadows = False
        self.add(self.markers.root)
        self.markers.set_hidden(self.hidden_racks)
        self.show_alerts = self.alerts is not None
        self.camera.near = 0.05
        self.camera.far = 500.0
        self.view_overview(animate=False)

        for key, text in (("Click", "Select a server, rack, cooler or item"), ("Double-click", "Look at it"),
                          ("O", "Overview"), ("T", "Top view"),
                          ("F / B", "Front / back of the selected or current rack"),
                          ("[ / ]", "Previous / next rack"), ("C", "Next colour mode"), ("A", "Alerts"),
                          ("P", "Side panels"), ("L", "Labels"),
                          ("Esc", "Clear the selection, or quit")):
            self.add_shortcut_help(key, text)
        if self.poller is not None:
            self.poller.start()

    # --- Rendering ------------------------------------------------------------------------

    def set_antialiasing(self, msaa: int, fxaa: bool | None = None) -> None:
        """Multisampling with msaa samples (0 or 1: off), optionally FXAA on top.

        ivf2 applies msaa_samples only when the scene is drawn to an offscreen image first, so
        that is switched on with it. The driver may give fewer samples than asked for.
        """
        self.msaa_samples = max(0, int(msaa))
        if fxaa is not None:
            self.fxaa = fxaa
        self.render_to_texture = self.msaa_samples > 1 or self.fxaa

    def set_shadows(self, on: bool) -> None:
        """Shadows of the main light, over the room only so they stay sharp."""
        self.shadows = bool(on)
        self.sun.cast_shadows = self.shadows
        low, high = self.builder.room_bounds()
        self.shadow_bounds = (tuple(low), tuple(high))

    def set_light(self, azimuth: float, elevation: float) -> None:
        """Where the main light comes from: compass degrees on the floor plan (0 from +y, 90 from +x)
        and degrees above the floor. The fill light comes from the opposite side."""
        self.light_azimuth = float(azimuth) % 360.0
        self.light_elevation = min(90.0, max(1.0, float(elevation)))
        self.sun.direction = layout.light_direction(self.light_azimuth, self.light_elevation)
        self.fill.direction = layout.light_direction(self.light_azimuth + 180.0, FILL_ELEVATION)

    def _light_section(self) -> None:
        if not ui.section("Light", open=False):
            return
        azimuth = ui.slider("From (compass)", self.light_azimuth, 0.0, 360.0, digits=0)
        elevation = ui.slider("Height", self.light_elevation, 5.0, 90.0, digits=0)
        if (azimuth, elevation) != (self.light_azimuth, self.light_elevation):
            self.set_light(azimuth, elevation)
        if ui.button("Default"):
            self.set_light(*LIGHT_DEFAULT)
        ui.same_line()
        if ui.button("Overhead"):
            self.set_light(self.light_azimuth, 90.0)

    # --- Colouring ---------------------------------------------------------------------------

    def apply_colors(self, force: bool = False) -> None:
        """Recolour the servers and coolers if the data or the settings changed."""
        if self.colorer.apply(self.store, force=force) or force:
            mode = self.colorer.mode
            self.color_bar.visible = mode is not ColorMode.STATUS and not self.colorer.categorical
            self.color_bar.title = self.colorer.title()

    def set_color_mode(self, mode: str | ColorMode) -> None:
        self.colorer.set_mode(ColorMode(mode))
        self.apply_colors(force=True)

    def set_colormap(self, name: str) -> None:
        self.colormap = vis.Colormap(name, nan_color=self.colormap.nan_color)
        self.colorer.colormap = self.colormap
        self.color_bar.colormap = self.colormap
        self.apply_colors(force=True)

    def set_color_property(self, scope: str, key: str) -> None:
        self.colorer.set_property(scope, key)
        self.apply_colors(force=True)

    def set_fit_range(self, fit: bool) -> None:
        self.colorer.fit_range = fit
        self.apply_colors(force=True)

    def value_text(self, selection: Selection | None) -> str:
        """The coloured value of a server or cooler, e.g. "34.2 °C", or "" without one."""
        mode = self.colorer.mode
        if selection is None or mode is ColorMode.STATUS:
            return ""
        if mode is ColorMode.PROPERTY:
            scope, _key = self.colorer.property
            if selection.kind != scope:
                return ""
            definition = self.colorer.definition
            obj = self.inventory.server(selection.id) if scope == "server" else self.inventory.rack(selection.id)
            return definition.format(definition.value(obj, self.property_context()))
        if selection.kind not in ("server", "cooler"):
            return ""
        value = value_at(self.store, selection.id, mode, cooler=selection.kind == "cooler")
        if math.isnan(value):
            return "no data"
        what = "hottest" if mode is ColorMode.TEMPERATURE else MODES[mode].label.split(" ")[0].lower()
        return f"{what} {value:.1f} {MODES[mode].unit}"

    def _color_section(self) -> None:
        if not ui.section("Colour", open=True):
            return
        colorer = self.colorer
        mode = colorer.mode
        labels = [MODES[m].label for m in ColorMode]
        chosen = ui.combo("Colour by", MODES[mode].label, labels)
        if chosen != MODES[mode].label:
            self.set_color_mode(list(ColorMode)[labels.index(chosen)])
        if colorer.mode is ColorMode.STATUS:
            ui.text("Grey: in production, yellow: maintenance, dark: offline", color=(0.7, 0.7, 0.7), wrap=True)
            return
        if colorer.mode is ColorMode.PROPERTY:
            choices = colorer.property_choices()
            names = [colorer.property_label(*c) for c in choices]
            current = colorer.property_label(*colorer.property)
            chosen = ui.combo("Property", current, names)
            if chosen != current:
                self.set_color_property(*choices[names.index(chosen)])
            if colorer.categorical:
                for entry in colorer.legend[:LEGEND_ROWS]:
                    ui.text(f"{entry.label}  ({entry.count})", color=entry.color)
                if len(colorer.legend) > LEGEND_ROWS:
                    ui.text(f"... {len(colorer.legend) - LEGEND_ROWS} more", color=(0.6, 0.6, 0.6))
                return
        name = self.colormap.name
        chosen = ui.combo("Colormap", name, list(COLORMAPS) if name in COLORMAPS else [name, *COLORMAPS])
        if chosen != name:
            self.set_colormap(chosen)
        fit = ui.checkbox("Fit the range to the data", self.colorer.fit_range)
        if fit != self.colorer.fit_range:
            self.set_fit_range(fit)
        low, high = self.colorer.range
        unit = self.colorer.unit()
        ui.text(f"Range {low:g} to {high:g} {unit}, dark: no data", color=(0.7, 0.7, 0.7))

    # --- Telemetry --------------------------------------------------------------------------

    def property_context(self) -> PropertyContext:
        return PropertyContext(self.inventory, self.store)

    def poll_now(self) -> None:
        """Read the source once on this thread (for screenshots and tests)."""
        if self.poller is not None and self.store is not None:
            self.store.ingest(self.poller.source.poll(list(self.inventory.devices())))
            self.data_changed()

    def data_changed(self) -> None:
        self.apply_colors()
        self.update_alerts()

    def update_alerts(self) -> None:
        if self.alerts is not None:
            self.alerts.evaluate(self.store)
            self.markers.update(self.alerts.rack_levels())

    def on_update(self, dt: float) -> None:
        if self.poller is not None and self.store is not None:
            if self.poller.drain(self.store):
                self.data_changed()
        now = time.monotonic()
        if self._hover_due and now - self._last_hover_pick >= HOVER_INTERVAL_S:
            self._hover_due = False
            self._last_hover_pick = now
            self._update_hover()

    def on_close(self) -> None:
        if self.poller is not None:
            self.poller.stop()

    def close(self) -> None:
        if self.poller is not None:
            self.poller.stop()
        super().close()

    # --- Selection --------------------------------------------------------------------------

    def pick_object(self, x: float, y: float) -> Selection | None:
        """The server, rack, cooler or item at a window position (through the glass side panels)."""
        hit = self.pick(x, y, skip=[self.selection_box.node, self.hover_box.node], include_transparent=False)
        return identify(self.builder, hit.node) if hit else None

    def select(self, selection: Selection | None) -> None:
        self.selection = selection
        self.selection_box.show_selection(self.builder, selection, margin=0.008)
        rack_id = rack_id_of(self.inventory, selection)
        if rack_id is not None:
            self.current_rack = rack_id
        if self.hovered == selection:
            self.hover_box.hide()

    def focus(self, selection: Selection | None = None, side: str = "front") -> None:
        """Move the camera to look at a selection (the current one by default)."""
        selection = selection or self.selection
        if selection is None:
            return
        rack_id = rack_id_of(self.inventory, selection)
        if rack_id is not None:
            self.view_rack(rack_id, side)
            return
        item = find_equipment(self.inventory, selection.id)
        if item is not None:
            self.set_hidden_racks(set())
            target = np.array(layout.plan_to_world(*item.position_m, item.height_m / 2))
            self.move_camera(target + np.array([2.5, 2.0, 3.0]), target)

    def _update_hover(self) -> None:
        hovered = self.pick_object(*self._mouse) if self._mouse else None
        self.hovered = hovered
        if hovered is None or hovered == self.selection:
            self.hover_box.hide()
        else:
            self.hover_box.show_selection(self.builder, hovered, margin=0.004)

    def describe(self, selection: Selection | None) -> str:
        if selection is None:
            return ""
        if selection.kind == "server":
            server = self.inventory.server(selection.id)
            rack = self.inventory.rack_of(server.id)
            return f"{server.name}  ({rack.name} U{server.u_position})"
        if selection.kind == "equipment":
            item = find_equipment(self.inventory, selection.id)
            return item.name if item else selection.id
        return self.inventory.rack(selection.id).name

    # --- Camera -----------------------------------------------------------------------------

    def move_camera(self, position, target, animate: bool = True, fov: float = FOV) -> None:
        if abs(self.camera.fov - fov) > 1e-3:
            animate = False  # a jump in the field of view would make a tween look odd
            self.camera.fov = fov
        position = tuple(float(v) for v in position)
        target = tuple(float(v) for v in target)
        if animate:
            self.tween(self.camera, "position", position, CAMERA_SECONDS)
            self.tween(self.camera, "target", target, CAMERA_SECONDS)
        else:
            self.camera.position = position
            self.camera.target = target

    def view_overview(self, animate: bool = True) -> None:
        self.set_hidden_racks(set())
        low, high = self.builder.extent()
        center = (low + high) / 2
        size = float(np.linalg.norm(high - low))
        distance = max(4.0, 1.35 * size)
        # From the south-east, above: plan (+x, -y) is world (+x, +z)
        direction = np.array([0.55, 0.65, 0.95])
        direction /= np.linalg.norm(direction)
        self.move_camera(center + direction * distance, center, animate)

    def view_top(self, animate: bool = True) -> None:
        self.set_hidden_racks(set())
        low, high = self.builder.extent()
        center = (low + high) / 2
        aspect = self.width / max(1, self.height)
        span = float(max((high[0] - low[0]) / aspect, high[2] - low[2]))
        height = max(5.0, span / (2 * math.tan(math.radians(TOP_FOV / 2))) * 1.15)
        # A little off vertical, so the orbit camera keeps its up direction
        self.move_camera(center + np.array([0.0, height, 0.01]), center, animate, fov=TOP_FOV)

    def view_rack(self, rack_id: str | None = None, side: str = "front", animate: bool = True) -> None:
        """Look straight at a rack's front or back, hiding the racks in between."""
        rack_id = rack_id or self.current_rack
        if rack_id is None:
            return
        self.current_rack = rack_id
        ids = list(self.builder.racks)
        placements = [self.builder.racks[i].placement for i in ids]
        tan_x = math.tan(math.radians(FOV / 2)) * self.width / max(1, self.height)
        rack = self.inventory.rack(rack_id)
        same_row = {i for i, other in enumerate(ids)
                    if rack.row is not None and self.inventory.rack(other).row == rack.row
                    and self.inventory.rack(other).room == rack.room}
        view = layout.camera_view(self.builder.racks[rack_id].placement, side, obstacles=placements,
                                  tan_half_fov_x=tan_x, ignore=same_row)
        self.set_hidden_racks({ids[i] for i in view.blocking})
        self.move_camera(view.position, view.target, animate)

    def set_hidden_racks(self, rack_ids: set[str]) -> None:
        self.hidden_racks = set(rack_ids)
        for rack_id, view in self.builder.racks.items():
            view.group.visible = rack_id not in self.hidden_racks
        markers = getattr(self, "markers", None)  # not yet built for the first view
        if markers is not None:
            markers.set_hidden(self.hidden_racks)

    def step_rack(self, step: int) -> None:
        if not self.rack_ids:
            return
        index = self.rack_ids.index(self.current_rack) if self.current_rack in self.rack_ids else 0
        self.view_rack(self.rack_ids[(index + step) % len(self.rack_ids)])

    # --- Events -----------------------------------------------------------------------------

    def on_mouse_move(self, event) -> None:
        self._mouse = (event.x, event.y)
        self._hover_due = True

    def on_click(self, event) -> None:
        if event.button is not ivf2.MouseButton.LEFT:
            return
        self.select(self.pick_object(event.x, event.y))

    def on_double_click(self, event) -> None:
        if event.button is ivf2.MouseButton.LEFT and self.selection is not None:
            self.focus()

    def on_key(self, event) -> None:
        key = event.key
        K = ivf2.Key
        if key is K.ESCAPE:
            if self.selection is not None:
                self.select(None)
            else:
                self.close()
        elif key is K.O:
            self.view_overview()
        elif key is K.T:
            self.view_top()
        elif key in (K.F, K.B):
            side = "front" if key is K.F else "back"
            if rack_id_of(self.inventory, self.selection):
                self.focus(side=side)
            else:
                self.view_rack(side=side)
        elif key is K.LEFT_BRACKET:
            self.step_rack(-1)
        elif key is K.RIGHT_BRACKET:
            self.step_rack(1)
        elif key is K.C:
            self.set_color_mode(next_mode(self.colorer.mode))
        elif key is K.A:
            self.show_alerts = not self.show_alerts
        elif key is K.P:
            self.show_panels = not self.show_panels
            self.builder.set_panels_visible(self.show_panels)
        elif key is K.L:
            self.show_labels = not self.show_labels
            self.builder.set_labels_visible(self.show_labels)

    # --- Panels -----------------------------------------------------------------------------

    def set_search(self, text: str) -> None:
        self.search_text = text
        self.search_hits = search(self.inventory, text, limit=200)

    def search_rows(self) -> int:
        """How many result buttons fit: ivf2 panels do not scroll, and an auto-sized
        panel taller than the window is not drawn at all."""
        reserve = 700
        if self.colorer.mode is ColorMode.PROPERTY:
            reserve += 32 + 26 * min(len(self.colorer.legend), LEGEND_ROWS + 1)
        return max(3, min(15, (self.height - reserve) // 32))

    def _search_section(self) -> None:
        if not ui.section("Search", open=True):
            return
        text = ui.text_input("##search", self.search_text, hint="name, IP, service tag, ...")
        if text != self.search_text:
            self.set_search(text)
        if self.search_text.strip() and not self.search_hits:
            ui.text("Nothing found", color=(0.6, 0.6, 0.6))
        shown = self.search_hits[: self.search_rows()]
        with ui.group("search-results"):
            for hit in shown:
                matched = "" if hit.field in ("name", "id") else f", {hit.field} {hit.value}"
                if ui.button(f"{hit.label}  ({hit.detail}{matched})"):
                    selection = Selection(hit.kind, hit.id)
                    self.select(selection)
                    self.focus(selection)
        more = len(self.search_hits) - len(shown)
        if more > 0:
            more_text = f"{more} more" if len(self.search_hits) < 200 else "more"
            ui.text(f"... {more_text}, refine the search", color=(0.6, 0.6, 0.6))

    def on_ui(self) -> None:
        inventory = self.inventory
        with ui.window("Data center", placement="top_left"):
            servers = sum(1 for _ in inventory.servers())
            ui.text(inventory.datacenter.name)
            if inventory.datacenter.location:
                ui.text(inventory.datacenter.location, color=(0.7, 0.7, 0.7))
            ui.text(f"{len(inventory.racks)} racks, {servers} servers")
            if self.store is not None:
                ui.text("Telemetry: simulated", color=(0.6, 0.75, 0.6))
            if self.alerts is not None:
                counts = self.alerts.counts()
                crit, warn = counts[Level.CRITICAL], counts[Level.WARNING]
                text = f"Alerts: {crit} critical, {warn} warnings" if crit or warn else "Alerts: none"
                color = LEVEL_COLORS[Level.CRITICAL] if crit else LEVEL_COLORS[Level.WARNING] if warn else (0.6, 0.75, 0.6)
                ui.text(text, color=color)
                ui.same_line()
                if ui.button("Hide" if self.show_alerts else "Show"):
                    self.show_alerts = not self.show_alerts
            under = self.describe(self.hovered)
            value = self.value_text(self.hovered)
            if value:
                under = f"{under}, {value}"
            ui.text(f"Under the mouse: {under}" if under else "Under the mouse: -", color=(0.7, 0.7, 0.7))

            self._color_section()
            self._search_section()

            if ui.section("View", open=True):
                if ui.button("Overview"):
                    self.view_overview()
                ui.same_line()
                if ui.button("Top"):
                    self.view_top()
                if self.rack_ids:
                    names = {rack.id: rack.name for rack in inventory.racks}
                    labels = [names[i] for i in self.rack_ids]
                    current = names.get(self.current_rack, labels[0])
                    chosen = ui.combo("Rack", current, labels)
                    if chosen != current:
                        self.view_rack(self.rack_ids[labels.index(chosen)])
                    if ui.button("Front"):
                        self.view_rack(side="front")
                    ui.same_line()
                    if ui.button("Back"):
                        self.view_rack(side="back")

            self._light_section()

            if ui.section("Display", open=False):
                panels = ui.checkbox("Side panels", self.show_panels)
                if panels != self.show_panels:
                    self.show_panels = panels
                    self.builder.set_panels_visible(panels)
                labels_on = ui.checkbox("Rack labels", self.show_labels)
                if labels_on != self.show_labels:
                    self.show_labels = labels_on
                    self.builder.set_labels_visible(labels_on)
                aisles = ui.checkbox("Aisles", self.show_aisles)
                if aisles != self.show_aisles:
                    self.show_aisles = aisles
                    self.builder.set_aisles_visible(aisles)
                equipment = ui.checkbox("Room equipment", self.show_equipment)
                if equipment != self.show_equipment:
                    self.show_equipment = equipment
                    self.builder.set_equipment_visible(equipment)
                labels = {0: "Off", 2: "MSAA 2x", 4: "MSAA 4x", 8: "MSAA 8x"}
                current = labels.get(self.msaa_samples, f"MSAA {self.msaa_samples}x")
                chosen = ui.combo("Antialiasing", current, [labels[n] for n in MSAA_CHOICES])
                if chosen != current:
                    self.set_antialiasing(next(n for n, text in labels.items() if text == chosen))
                shadows = ui.checkbox("Shadows", self.shadows)
                if shadows != self.shadows:
                    self.set_shadows(shadows)
                fxaa = ui.checkbox("FXAA", self.fxaa)
                if fxaa != self.fxaa:
                    self.set_antialiasing(self.msaa_samples, fxaa)

            if self.hidden_racks:
                names = ", ".join(sorted(self.inventory.rack(i).name for i in self.hidden_racks))
                ui.text(f"Hidden for this view: {names}", color=(0.8, 0.7, 0.5), wrap=True)
                if ui.button("Show all racks"):
                    self.set_hidden_racks(set())

        self._fit_color_bar()
        self._alerts_window()
        property_window(self)

    def properties_height(self) -> float:
        """The property window leaves room for the alert list below it."""
        height = self.height - 40
        if self.alerts is not None and self.show_alerts:
            height -= ALERTS_SIZE[1] + 12
        return max(300, height)

    def _fit_color_bar(self) -> None:
        """Between the panel on the left and the alert list on the right, title included."""
        free = self.width - 2 * (ALERTS_SIZE[0] + 30)
        length = min(0.45, max(0.15, (free - 260) / max(1, self.width)))
        if abs(self.color_bar.length - length) > 1e-3:
            self.color_bar.length = length

    def describe_device(self, device_id: str) -> str:
        server = self.inventory.find_server(device_id)
        if server is not None:
            return server.name
        return self.inventory.rack(device_id).name

    def _alerts_window(self) -> None:
        if self.alerts is None or not self.show_alerts:
            return
        with ui.window("Alerts", placement="bottom_right", size=ALERTS_SIZE, closable=True) as panel:
            if panel.closed:
                self.show_alerts = False
                return
            alerts = self.alerts.alerts()
            if not alerts:
                ui.text("No active alerts", color=(0.6, 0.75, 0.6))
            with ui.group("alert-list"):
                for alert in alerts:
                    ui.text(LEVEL_TAGS[alert.level], color=LEVEL_COLORS[alert.level])
                    ui.same_line()
                    if ui.button(f"{self.describe_device(alert.device_id)}: {alert.label} {alert.value_text()}"):
                        selection = Selection(alert.kind, alert.device_id)
                        self.select(selection)
                        self.focus(selection)
            log = list(self.alerts.log)[-40:]
            if log and ui.section(f"Recent events ({len(self.alerts.log)})", open=False):
                for event in reversed(log):
                    time_text = event.time.astimezone().strftime("%H:%M:%S")
                    level = event.new if event.new is not Level.OK else event.old
                    what = event.action if event.action != "rose" and event.action != "fell" else f"{event.action} to {event.new.value}"
                    value = f" {event.value:.1f} {event.unit}".rstrip() if event.value is not None else ""
                    color = (0.6, 0.75, 0.6) if event.new is Level.OK else LEVEL_COLORS[level]
                    ui.text(f"{time_text} {self.describe_device(event.device_id)} {event.label} {what}{value}",
                            color=color)
