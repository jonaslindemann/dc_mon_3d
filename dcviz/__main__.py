"""``python -m dcviz [inventory.json]``: open the monitor window.

``--screenshot FILE`` draws one frame to a PNG instead of opening the window.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dcmodel import InventoryError, load_inventory

from .coloring import ColorMode, parse_property

DEFAULT = Path(__file__).resolve().parents[1] / "data" / "hall_layout.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dcviz")
    parser.add_argument("inventory", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument("--screenshot", type=Path, help="write one frame to this PNG and exit")
    parser.add_argument("--view", default="overview", help="overview, top, or RACK:front / RACK:back")
    parser.add_argument("--size", default="1600x900", help="window size, WIDTHxHEIGHT")
    parser.add_argument("--ui", action="store_true", help="include the panels in the screenshot")
    parser.add_argument("--msaa", type=int, default=8, help="multisampling samples, 0 turns it off (default 8)")
    parser.add_argument("--fxaa", action="store_true", help="also smooth edges with FXAA")
    parser.add_argument("--no-shadows", action="store_true", help="draw without shadows")
    parser.add_argument("--light", metavar="AZ,EL",
                        help="where the main light comes from: compass degrees on the floor plan (0 from +y, "
                             "90 from +x) and degrees above the floor (default 305,55)")
    parser.add_argument("--telemetry", choices=("simulated", "none"), default="simulated",
                        help="where live values come from (default simulated)")
    parser.add_argument("--poll", type=float, default=2.0, help="seconds between telemetry polls (default 2)")
    parser.add_argument("--select", metavar="ID", help="select a server, rack, cooler or equipment item by id")
    parser.add_argument("--search", metavar="TEXT", help="start with this search")
    parser.add_argument("--color", metavar="MODE",
                        help="colour by: status, temperature (front to back), front, internal, back, rise, or a "
                             "property as SCOPE.KEY, e.g. server.cpu_load_pct, rack.space_pct, cooler.cooling_pct "
                             "(default temperature, status without telemetry)")
    parser.add_argument("--hotspot", action="append", default=[], metavar="RACK=DEG",
                        help="simulated: this many degrees more at the inlets of a rack (repeatable)")
    parser.add_argument("--colormap", default="turbo", help="turbo, inferno, plasma, viridis, coolwarm, ...")
    parser.add_argument("--fit-range", action="store_true", help="fit the colour range to the data")
    args = parser.parse_args(argv)

    try:
        inventory = load_inventory(args.inventory)
    except (InventoryError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1

    color_mode, color_property = None, None
    if args.color:
        if "." in args.color:
            try:
                color_property = parse_property(args.color)
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 1
        elif args.color in [m.value for m in ColorMode if m is not ColorMode.PROPERTY]:
            color_mode = args.color
        else:
            print(f"unknown colour mode '{args.color}'", file=sys.stderr)
            return 1
    hotspots = {}
    for item in args.hotspot:
        rack_id, _, degrees = item.partition("=")
        try:
            hotspots[rack_id] = float(degrees)
        except ValueError:
            print(f"--hotspot wants RACK=DEGREES, not '{item}'", file=sys.stderr)
            return 1

    light = None
    if args.light:
        try:
            azimuth, elevation = (float(v) for v in args.light.split(","))
        except ValueError:
            print(f"--light wants AZIMUTH,ELEVATION in degrees, not '{args.light}'", file=sys.stderr)
            return 1
        light = (azimuth, elevation)

    from .app import DcMonitorWindow  # ivf2 only when a window is wanted

    width, height = (int(v) for v in args.size.lower().split("x"))
    window = DcMonitorWindow(inventory, width, height, msaa=args.msaa, fxaa=args.fxaa,
                             telemetry="none" if args.screenshot and args.telemetry == "none" else args.telemetry,
                             poll_s=args.poll, color_mode=color_mode, colormap=args.colormap,
                             fit_range=args.fit_range, color_property=color_property, hotspots=hotspots,
                             shadows=not args.no_shadows,
                             **({"light": light} if light else {}))
    if args.view == "top":
        window.view_top(animate=False)
    elif ":" in args.view:
        rack_id, side = args.view.split(":", 1)
        window.view_rack(rack_id, side, animate=False)

    if args.select:
        from .selection import Selection, find_equipment

        if inventory.find_server(args.select):
            kind = "server"
        elif any(rack.id == args.select for rack in inventory.racks):
            kind = "cooler" if inventory.rack(args.select).is_cooling else "rack"
        elif find_equipment(inventory, args.select):
            kind = "equipment"
        else:
            print(f"nothing with id '{args.select}'", file=sys.stderr)
            window.close()
            return 1
        window.select(Selection(kind, args.select))

    if args.search:
        window.set_search(args.search)

    if args.screenshot:
        for _ in range(5):  # a little history for the plots
            window.poll_now()
        if window.poller is not None:
            window.poller.stop()
        if args.ui:
            for _ in range(3):  # panels size themselves in their first frames
                window.render(width, height, ui=True)
        window.save(args.screenshot, width, height, ui=args.ui)  # with the window's antialiasing
        return 0
    window.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
