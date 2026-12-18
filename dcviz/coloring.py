"""Colouring servers and cooling units by temperature. NumPy only (no ivf2 import).

Every server and cooler body is a mesh with three colour stations: front, middle and back (see
dcviz.geometry). A colour mode says which value goes to each station:

* temperature: the front, internal and back temperatures, on one shared scale, so the colour runs
  from the cold front through the warm inside to the hot back of each server
* front, internal, back: one zone's temperature over the whole body, on a scale for that zone
* rise: back minus front, how much the server heats the air
* status: no data, the chassis colours (maintenance, offline and so on)
* property: any colourable property of the registries (dcmodel.properties) of servers, racks
  (shown on the rack's roof) or cooling units. Numeric values use the colormap, categories and
  yes/no values a palette with a legend. What the property does not apply to keeps its status
  colour.

Cooling units have a front (supply air) and a back (return air) but no inside; in the temperature
mode their middle is the mean of the two, in the internal mode they have no value.

Missing and stale values are NaN, and the colormap draws NaN in its nan_color.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

import numpy as np

from dcmodel import Kind, PropertyContext, PropertyDef, PropertyRegistry, TelemetryStore, Zone

NAN = float("nan")
NO_DATA_COLOR = (0.17, 0.17, 0.19)


class ColorMode(str, Enum):
    STATUS = "status"
    TEMPERATURE = "temperature"
    FRONT = "front"
    INTERNAL = "internal"
    BACK = "back"
    RISE = "rise"
    PROPERTY = "property"


@dataclass(frozen=True)
class ModeInfo:
    label: str  # in the mode list
    title: str  # over the colour bar
    unit: str
    range: tuple[float, float]  # default scale


MODES: dict[ColorMode, ModeInfo] = {
    ColorMode.STATUS: ModeInfo("Status", "", "", (0.0, 1.0)),
    ColorMode.TEMPERATURE: ModeInfo("Temperature, front to back", "Temperature (°C)", "°C", (15.0, 75.0)),
    ColorMode.FRONT: ModeInfo("Front (inlet)", "Front (inlet) temperature (°C)", "°C", (18.0, 35.0)),
    ColorMode.INTERNAL: ModeInfo("Internal", "Internal temperature (°C)", "°C", (30.0, 90.0)),
    ColorMode.BACK: ModeInfo("Back (exhaust)", "Back (exhaust) temperature (°C)", "°C", (20.0, 50.0)),
    ColorMode.RISE: ModeInfo("Rise front to back", "Temperature rise front to back (K)", "K", (0.0, 20.0)),
    ColorMode.PROPERTY: ModeInfo("Property", "", "", (0.0, 1.0)),
}

MODE_ORDER = [m for m in ColorMode if m is not ColorMode.PROPERTY]  # what the C key cycles through
SCOPES = {"server": "Server", "rack": "Rack", "cooler": "Cooling"}

# Categories: distinct colours, none of them grey (grey is for "not coloured")
PALETTE = [
    (0.12, 0.47, 0.71), (1.00, 0.50, 0.05), (0.17, 0.63, 0.17), (0.84, 0.15, 0.16), (0.58, 0.40, 0.74),
    (0.55, 0.34, 0.29), (0.89, 0.47, 0.76), (0.74, 0.74, 0.13), (0.09, 0.75, 0.81), (0.68, 0.78, 0.91),
]


def next_mode(mode: ColorMode, step: int = 1) -> ColorMode:
    if mode not in MODE_ORDER:
        return MODE_ORDER[0]
    return MODE_ORDER[(MODE_ORDER.index(mode) + step) % len(MODE_ORDER)]


def parse_property(text: str) -> tuple[str, str]:
    """ "server.cpu_load_pct" -> ("server", "cpu_load_pct")."""
    scope, _, key = text.partition(".")
    if scope not in SCOPES or not key:
        raise ValueError(f"'{text}' is not SCOPE.KEY with a scope of {', '.join(SCOPES)}")
    return scope, key


@dataclass(frozen=True)
class LegendEntry:
    label: str
    color: tuple[float, float, float]
    count: int


def _zone(store: TelemetryStore, device_id: str, zone: Zone) -> float:
    """A zone temperature, or NaN when it is missing or stale."""
    channel = store.channel(device_id, zone.channel)
    if channel is None or channel.value is None or store.is_stale(device_id, zone.channel):
        return NAN
    return float(channel.value)


def station_values(store: TelemetryStore | None, device_id: str, mode: ColorMode,
                   cooler: bool = False) -> tuple[float, float, float]:
    """The values at the front, middle and back of one server or cooler (NaN for no data)."""
    if store is None or mode in (ColorMode.STATUS, ColorMode.PROPERTY):
        return (NAN, NAN, NAN)
    front = _zone(store, device_id, Zone.FRONT)
    back = _zone(store, device_id, Zone.BACK)
    inside = NAN if cooler else _zone(store, device_id, Zone.INTERNAL)
    if mode is ColorMode.TEMPERATURE:
        if cooler:
            known = [v for v in (front, back) if not math.isnan(v)]
            inside = sum(known) / len(known) if known else NAN
        return (front, inside, back)
    one = {ColorMode.FRONT: front, ColorMode.INTERNAL: inside, ColorMode.BACK: back,
           ColorMode.RISE: back - front}[mode]
    return (one, one, one)


def value_at(store: TelemetryStore | None, device_id: str, mode: ColorMode, cooler: bool = False) -> float:
    """The one number to show for a device in a mode (the hottest station for temperature)."""
    values = [v for v in station_values(store, device_id, mode, cooler) if not math.isnan(v)]
    if not values:
        return NAN
    return max(values) if mode is ColorMode.TEMPERATURE else values[0]


def nice_range(values: np.ndarray, fallback: tuple[float, float]) -> tuple[float, float]:
    """A range around the finite values, widened to whole steps (1, 2 or 5 times a power of ten)."""
    finite = np.asarray(values, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return fallback
    low, high = float(finite.min()), float(finite.max())
    span = max(high - low, 1e-9)
    raw = span / 8
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 5, 10) if m * power >= raw)
    low = math.floor(low / step) * step
    high = math.ceil(high / step) * step
    if high <= low:
        high = low + step
    return (low, high)


def roof_values(values: np.ndarray, rack_of_row: list[str | None], rack_ids: list[str]) -> np.ndarray:
    """(len(rack_ids), 3): per station, the hottest of the rack's rows; NaN where none has data."""
    masked = np.where(np.isnan(values), -np.inf, values)
    out = np.full((len(rack_ids), 3), -np.inf, dtype=np.float32)
    index = {rack_id: i for i, rack_id in enumerate(rack_ids)}
    for row, rack_id in enumerate(rack_of_row):
        if rack_id in index:
            np.maximum(out[index[rack_id]], masked[row], out=out[index[rack_id]])
    out[np.isinf(out)] = np.nan
    return out


class Colorer:
    """Colours the server and cooler meshes of a SceneBuilder for a mode.

    colormap is anything with a settable ``range`` and ``nan_color`` that maps an array of values
    to colours with a last dimension of 3 or 4 (ivf2.vis.Colormap in the viewer).
    """

    def __init__(self, builder, colormap, mode: ColorMode | None = None, *,
                 fit_range: bool = False, registries: dict[str, PropertyRegistry] | None = None,
                 property: tuple[str, str] | None = None) -> None:
        self.builder = builder
        self.colormap = colormap
        if mode is None:  # a property alone means: colour by it
            mode = ColorMode.PROPERTY if property is not None else ColorMode.TEMPERATURE
        self.mode = ColorMode(mode)
        self.fit_range = fit_range
        self.registries = registries or {}
        self.property = property  # (scope, key) for the property mode
        self.range = MODES[self.mode].range
        self.legend: list[LegendEntry] = []  # categories of the property mode
        self.categorical = False
        self._applied: tuple | None = None
        colormap.nan_color = NO_DATA_COLOR
        if self.mode is ColorMode.PROPERTY and self.property is None:
            raise ValueError("the property mode needs a property")
        if self.property is not None:
            self.definition_of(*self.property)

    def set_mode(self, mode: ColorMode) -> None:
        mode = ColorMode(mode)
        if mode is ColorMode.PROPERTY and self.property is None:
            choices = self.property_choices()
            if not choices:
                return
            self.property = choices[0]
        self.mode = mode

    def set_property(self, scope: str, key: str) -> None:
        self.definition_of(scope, key)  # raises for an unknown property
        self.property = (scope, key)
        self.mode = ColorMode.PROPERTY

    def definition_of(self, scope: str, key: str) -> PropertyDef:
        registry = self.registries.get(scope)
        if registry is None or key not in registry:
            raise KeyError(f"no {scope} property '{key}'")
        definition = registry[key]
        if not definition.kind.colourable:
            raise ValueError(f"{scope} property '{key}' is {definition.kind.value}, which is not coloured")
        return definition

    def property_choices(self) -> list[tuple[str, str]]:
        """(scope, key) of every colourable property, servers first."""
        return [(scope, d.key) for scope in SCOPES if scope in self.registries
                for d in self.registries[scope].colourable()]

    def property_label(self, scope: str, key: str) -> str:
        return f"{SCOPES[scope]}: {self.registries[scope][key].label}"

    @property
    def definition(self) -> PropertyDef | None:
        return self.definition_of(*self.property) if self.property else None

    def title(self) -> str:
        """For the colour bar."""
        if self.mode is not ColorMode.PROPERTY:
            return MODES[self.mode].title
        definition = self.definition
        return f"{definition.label} ({definition.unit})" if definition.unit else definition.label

    def unit(self) -> str:
        return self.definition.unit if self.mode is ColorMode.PROPERTY else MODES[self.mode].unit

    def devices(self) -> list[tuple[str, object, bool]]:
        """(id, view, is_cooler) for every coloured body, servers first."""
        items = [(server_id, view, False) for server_id, view in self.builder.servers.items()]
        items += [(rack_id, view, True) for rack_id, view in self.builder.coolers.items()]
        return items

    def values(self, store: TelemetryStore | None) -> np.ndarray:
        """(n, 3) station values in the order of devices()."""
        devices = self.devices()
        table = np.full((len(devices), 3), NAN, dtype=np.float32)
        for row, (device_id, _view, cooler) in enumerate(devices):
            table[row] = station_values(store, device_id, self.mode, cooler)
        return table

    def apply(self, store: TelemetryStore | None, *, force: bool = False) -> bool:
        """Recolour if the mode, the range settings, the colormap or the data changed."""
        version = store.version if store is not None else -1
        key = (self.mode, self.property, self.fit_range, getattr(self.colormap, "name", None),
               getattr(self.colormap, "reversed", None), version)
        if not force and key == self._applied:
            return False
        self._applied = key
        self.legend = []
        self.categorical = False
        if self.mode is ColorMode.STATUS:
            self._status_colors()
            return True
        if self.mode is ColorMode.PROPERTY:
            self._property_colors(store)
            return True
        values = self.values(store)
        self.range = nice_range(values, MODES[self.mode].range) if self.fit_range else MODES[self.mode].range
        self.colormap.range = self.range
        colors = np.asarray(self.colormap(values), dtype=np.float32)[..., :3]
        devices = self.devices()
        for row, (_device_id, view, _cooler) in enumerate(devices):
            view.set_station_colors(colors[row, 0], colors[row, 1], colors[row, 2])
        roofs = getattr(self.builder, "roofs", {})
        if roofs:
            rack_ids = list(roofs)
            tops = roof_values(values, [None if cooler else view.rack_id for _i, view, cooler in devices], rack_ids)
            roof_colors = np.asarray(self.colormap(tops), dtype=np.float32)[..., :3]
            for row, rack_id in enumerate(rack_ids):
                roofs[rack_id].set_station_colors(*roof_colors[row])
        return True

    # --- Property mode ----------------------------------------------------------------------

    def targets(self, scope: str) -> list[tuple[str, object, object]]:
        """(id, view, model object) of what a scope colours."""
        builder, inventory = self.builder, self.builder.inventory
        if scope == "server":
            return [(i, view, inventory.server(i)) for i, view in builder.servers.items()]
        if scope == "cooler":
            return [(i, view, inventory.rack(i)) for i, view in builder.coolers.items()]
        return [(i, view, inventory.rack(i)) for i, view in getattr(builder, "roofs", {}).items()]

    def property_values(self, store: TelemetryStore | None) -> list[object]:
        """The property's value for each of targets(scope); None when unknown or stale."""
        scope, _key = self.property
        definition = self.definition
        context = PropertyContext(self.builder.inventory, store)
        values = []
        for device_id, _view, obj in self.targets(scope):
            value = definition.value(obj, context)
            if definition.live and scope != "rack" and (store is None or store.is_stale(device_id)):
                value = None
            values.append(value)
        return values

    def _property_colors(self, store: TelemetryStore | None) -> None:
        self._status_colors()  # what the property does not apply to
        scope, _key = self.property
        definition = self.definition
        targets = self.targets(scope)
        values = self.property_values(store)
        if definition.kind is Kind.NUMERIC:
            numbers = np.array([float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else NAN
                                for v in values], dtype=np.float32)
            fallback = definition.range or nice_range(numbers, (0.0, 1.0))
            self.range = nice_range(numbers, fallback) if self.fit_range or definition.range is None else fallback
            self.colormap.range = self.range
            colors = np.asarray(self.colormap(numbers), dtype=np.float32)[..., :3]
            for row, (_i, view, _obj) in enumerate(targets):
                view.set_station_colors(colors[row], colors[row], colors[row])
            if scope == "server" and getattr(self.builder, "roofs", None):
                rack_ids = list(self.builder.roofs)
                tops = roof_values(np.repeat(numbers[:, None], 3, axis=1), [v.rack_id for _i, v, _o in targets],
                                   rack_ids)
                roof_colors = np.asarray(self.colormap(tops), dtype=np.float32)[..., :3]
                for row, rack_id in enumerate(rack_ids):
                    self.builder.roofs[rack_id].set_station_colors(*roof_colors[row])
            return
        # Categories and yes/no: one palette colour per value, in a legend
        self.categorical = True
        labels = [None if v is None else definition.format(v) for v in values]
        counts: dict[str, int] = {}
        for label in labels:
            if label is not None:
                counts[label] = counts.get(label, 0) + 1
        order = sorted(counts, key=lambda c: (-counts[c], c))
        color_of = {label: PALETTE[i % len(PALETTE)] for i, label in enumerate(order)}
        self.legend = [LegendEntry(label, color_of[label], counts[label]) for label in order]
        if None in labels:
            self.legend.append(LegendEntry("no value", NO_DATA_COLOR, labels.count(None)))
        for label, (_i, view, _obj) in zip(labels, targets):
            color = color_of.get(label, NO_DATA_COLOR)
            view.set_station_colors(color, color, color)

    def _status_colors(self) -> None:
        builder = self.builder
        shade = builder.style.cap_shade
        inventory = builder.inventory
        for server_id, view in builder.servers.items():
            color = builder.chassis_color(inventory.server(server_id))
            view.set_station_colors(color, color, color, cap_shade=shade)
        for rack_id, view in builder.coolers.items():
            color = builder.cooler_color(inventory.rack(rack_id))
            view.set_station_colors(color, color, color, cap_shade=shade)
        frame = builder.style.rack_frame
        for view in getattr(builder, "roofs", {}).values():
            view.set_station_colors(frame, frame, frame)
