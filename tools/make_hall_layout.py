"""Writes data/hall_layout.json: a machine hall with seven rows of racks and in-row MCS coolers.

The layout follows a floor plan drawing (about 8.5 mm per pixel):

* left column, rows C, B, A from north to south, numbered from the central corridor (east end)
* right column, rows G, F, E, D from north to south, numbered from the central corridor (west end)
* each row: server racks (600 x 1400 mm) with in-row coolers (300 x 1200 mm) between them, the
  coolers flush with the rack fronts
* hot aisles between rows B/C, F/G and D/E (their backs face each other)
* four fire extinguisher tubes along the north wall (the red circles)

The servers in the racks are made up (fixed seed), like data/sample_dc.json.
Run from the project folder:  python tools/make_hall_layout.py
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import make_sample_inventory as sample  # noqa: E402

from dcmodel import (  # noqa: E402
    CoolingUnit,
    DataCenter,
    EquipmentKind,
    EquipmentShape,
    Inventory,
    ManagementInterface,
    MgmtProtocol,
    Rack,
    RackKind,
    Room,
    RoomEquipment,
    ServerStatus,
    save_inventory,
    validate,
)

M_PER_PX = 0.0085
IMAGE_HEIGHT_PX = 1300  # the plan's y runs down the image; the floor plan's y runs north
WALL_LEFT_PX, WALL_TOP_PX, WALL_RIGHT_PX = 15, 8, 1405

RACK_W, RACK_D = 0.6, 1.4
COOLER_W, COOLER_D = 0.3, 1.2

# Row: (first element's left edge in px, front line in px, front faces "north" or "south",
#       elements west to east: "R<n>" server rack number n, "C<n>" cooler n, optional ":depth")
ROWS = {
    "A": (195, 995, "south", ["R4", "C2", "R3", "R2", "C1", "R1"]),
    "B": (195, 715, "south", ["R4", "C2", "R3", "R2", "C1", "R1"]),
    "C": (195, 260, "north", ["R4:1.2", "C2", "R3:1.2", "R2", "C1", "R1"]),
    "D": (843, 1172, "south", ["R1", "C1", "R2", "R3", "C2", "R4"]),
    "E": (843, 712, "north", ["R1", "C1", "R2", "R3", "C2", "R4"]),
    "F": (915, 610, "south", ["C1", "R1", "R2", "C2", "R3"]),
    "G": (843, 152, "north", ["R1", "C1", "R2", "R3", "C2", "R4"]),
}

# Server models per row (indices into make_sample_inventory.MODELS) and how full the racks are
ROW_MODELS = {
    "A": [1, 2], "B": [0, 1, 4], "C": [0, 2, 5], "D": [3, 1], "E": [0, 2], "F": [3, 0], "G": [1, 2, 0],
}

# The coolers are Rittal and HP MCS units (HP's are built by Rittal). Which is which is not known
# yet: give a cooler id ("A-MCS1") or a whole row ("A") a vendor here. Without one a cooler gets
# the generic in-row profile, which also understands the Rittal sensor names.
COOLER_VENDORS: dict[str, str] = {}

# Fire extinguisher tubes: centre in px and diameter in px, from the plan
FIRE_TUBES_PX = [(45, 35), (100, 35), (888, 35), (1375, 35)]
FIRE_TUBE_DIAMETER_PX = 48
FIRE_TUBE_HEIGHT_M = 1.75

rng = random.Random(7)


def plan_x(px: float) -> float:
    return (px - WALL_LEFT_PX) * M_PER_PX


def plan_y(py: float) -> float:
    return (IMAGE_HEIGHT_PX - py) * M_PER_PX


def build_racks() -> list[Rack]:
    racks: list[Rack] = []
    cooler_ip = 1
    for row, (left_px, front_px, facing, elements) in ROWS.items():
        x = plan_x(left_px)
        front_y = plan_y(front_px)
        rotation = 0.0 if facing == "north" else 180.0
        for element in elements:
            label, _, depth_text = element.partition(":")
            cooling = label.startswith("C")
            width = COOLER_W if cooling else RACK_W
            depth = float(depth_text) if depth_text else (COOLER_D if cooling else RACK_D)
            # The front is on the front line; the body reaches back from there
            center_y = front_y - depth / 2 if facing == "north" else front_y + depth / 2
            number = label[1:]
            common = dict(
                room="hall",
                row=row,
                position_m=(round(x + width / 2, 3), round(center_y, 3)),
                rotation_deg=rotation,
                width_mm=width * 1000,
                depth_mm=depth * 1000,
                cooling_zone=f"row-{row}",
            )
            if cooling:
                racks.append(
                    Rack(
                        id=f"{row}-MCS{number}",
                        name=f"MCS {row}{number}",
                        kind=RackKind.COOLING,
                        cooling=CoolingUnit(
                            vendor=COOLER_VENDORS.get(f"{row}-MCS{number}", COOLER_VENDORS.get(row)),
                            model="MCS",
                            serial_number=f"MCS-{rng.randrange(10**6):06d}",
                            asset_tag=f"AT-C{cooler_ip:03d}",
                            medium="water",
                            cooling_capacity_kw=30.0,
                            airflow_m3h=4800.0,
                            supply_setpoint_c=20.0,
                            management=ManagementInterface(
                                protocol=MgmtProtocol.SNMP, host=f"10.0.200.{cooler_ip}", poll_interval_s=30
                            ),
                        ),
                        **common,
                    )
                )
                cooler_ip += 1
            else:
                racks.append(
                    Rack(
                        id=f"{row}{number}",
                        name=f"{row}{number}",
                        max_power_kw=30.0 if row in "DF" else 20.0,
                        pdus=[f"pdu-{row.lower()}{number}-a", f"pdu-{row.lower()}{number}-b"],
                        owner="hpc",
                        **common,
                    )
                )
            x += width
    return racks


def fill_servers(racks: list[Rack]) -> None:
    n = 1
    for rack in racks:
        if rack.is_cooling:
            continue
        kinds = [sample.MODELS[i] for i in ROW_MODELS[rack.row]]
        target = 34 if rack.id == "G4" else rng.randrange(10, 24)
        n = sample.fill_rack(rack, n, kinds, target)

    # Addresses for more than 254 servers: eno1 in 10.1.0.0/16, ib0 in 10.2.0.0/16, BMC in 10.3.0.0/16
    for index, server in enumerate(s for rack in racks for s in rack.servers):
        high, low = divmod(index + 1, 250)
        server.interfaces[0].ip = f"10.1.{high}.{low + 1}"
        server.interfaces[1].ip = f"10.2.{high}.{low + 1}"
        server.management.host = f"10.3.{high}.{low + 1}"
        server.extra["rack_slot_label"] = f"{rack_of(racks, server.id)}-U{server.u_position:02d}"


def rack_of(racks: list[Rack], server_id: str) -> str:
    return next(rack.id for rack in racks if any(s.id == server_id for s in rack.servers))


def main() -> None:
    racks = build_racks()
    fill_servers(racks)
    inventory = Inventory(
        datacenter=DataCenter(id="hall-dc", name="Machine hall", location="Floor plan layout"),
        rooms=[
            Room(
                id="hall",
                name="Machine hall",
                size_m=(
                    round((WALL_RIGHT_PX - WALL_LEFT_PX) * M_PER_PX, 2),
                    round((IMAGE_HEIGHT_PX - WALL_TOP_PX) * M_PER_PX, 2),
                ),
                equipment=[
                    RoomEquipment(
                        id=f"fire-{i + 1}",
                        name=f"Fire extinguisher tube {i + 1}",
                        kind=EquipmentKind.FIRE_SUPPRESSION,
                        shape=EquipmentShape.CYLINDER,
                        position_m=(round(plan_x(px), 3), round(plan_y(py), 3)),
                        size_m=(FIRE_TUBE_DIAMETER_PX * M_PER_PX,) * 2,
                        height_m=FIRE_TUBE_HEIGHT_M,
                    )
                    for i, (px, py) in enumerate(FIRE_TUBES_PX)
                ],
            )
        ],
        racks=racks,
    )
    # G4 belongs to another owner, as in the drawing's tooltip
    inventory.rack("G4").owner = "Lunarc"
    # One cooler in maintenance, so the viewer has something to show
    inventory.rack("F-MCS1").cooling.status = ServerStatus.MAINTENANCE
    inventory.reindex()

    problems = validate(inventory)
    for problem in problems:
        print(problem)
    out = Path(__file__).resolve().parents[1] / "data" / "hall_layout.json"
    save_inventory(inventory, out)
    servers = sum(1 for _ in inventory.servers())
    print(f"wrote {out}: {len(list(inventory.server_racks()))} server racks, "
          f"{len(list(inventory.cooling_racks()))} coolers, {servers} servers")


if __name__ == "__main__":
    main()
