"""Writes data/sample_dc.json: 4 racks in two rows around a hot aisle, about 60 servers.

The result is deterministic (fixed seed). Run from the project folder:
    python tools/make_sample_inventory.py
"""

from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dcmodel import (  # noqa: E402
    CpuInfo,
    DataCenter,
    Drive,
    Inventory,
    ManagementInterface,
    MgmtProtocol,
    NetworkInterface,
    Rack,
    Room,
    Server,
    ServerStatus,
    save_inventory,
    validate,
)

rng = random.Random(42)

# (vendor, model, height_u, cpu, sockets, cores, psu_watts, gpus)
MODELS = [
    ("Dell", "PowerEdge R660", 1, "Intel Xeon Gold 6430", 2, 32, 1100, 0),
    ("Dell", "PowerEdge R760", 2, "Intel Xeon Platinum 8468", 2, 48, 1400, 0),
    ("Dell", "PowerEdge R6625", 1, "AMD EPYC 9354", 2, 32, 1100, 0),
    ("Dell", "PowerEdge XE8640", 4, "Intel Xeon Platinum 8480+", 2, 56, 2800, 4),
    ("Lenovo", "ThinkSystem SR650 V3", 2, "Intel Xeon Gold 5418Y", 2, 24, 1100, 0),
    ("HPE", "ProLiant DL360 Gen11", 1, "Intel Xeon Silver 4410Y", 2, 12, 800, 0),
]
ROLES = {"PowerEdge XE8640": "gpu-compute", "ProLiant DL360 Gen11": "infrastructure"}
OWNERS = ["chemistry", "physics", "bioinformatics", "it-services"]


def service_tag() -> str:
    return "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(7))


def mac(n: int) -> str:
    return "52:54:00:{:02x}:{:02x}:{:02x}".format(rng.randrange(256), n // 256, n % 256)


def make_server(n: int, u: int, kind: tuple, rack_id: str) -> Server:
    vendor, model, height, cpu, sockets, cores, psu, gpus = kind
    purchased = date(2020, 1, 1) + timedelta(days=rng.randrange(5 * 365))
    dell = vendor == "Dell"
    # Addresses for small inventories; generators with more than 254 servers assign their own
    host = n if n < 255 else n % 250 + 1
    status = rng.choices(
        [ServerStatus.PRODUCTION, ServerStatus.MAINTENANCE, ServerStatus.STAGING],
        weights=[90, 5, 5],
    )[0]
    return Server(
        id=f"srv-{n:04d}",
        name=f"node{n:03d}",
        dns_name=f"node{n:03d}.dc.example.org",
        role=ROLES.get(model, "compute"),
        owner=rng.choice(OWNERS),
        tags=["hpc"] if ROLES.get(model, "compute") != "infrastructure" else ["infra"],
        vendor=vendor,
        model=model,
        serial_number=f"SN{rng.randrange(10**9):09d}",
        service_tag=service_tag() if dell else None,
        asset_tag=f"AT-{n:05d}",
        cpu=CpuInfo(model=cpu, sockets=sockets, cores_per_socket=cores),
        memory_gb=rng.choice([256, 512, 768, 1024]),
        drives=[Drive(kind="nvme", capacity_gb=rng.choice([1920, 3840, 7680]), count=rng.choice([1, 2, 4]))],
        gpus=["NVIDIA H100 SXM"] * gpus,
        psu_count=2,
        psu_watts=psu,
        interfaces=[
            NetworkInterface(name="eno1", mac=mac(n), ip=f"10.0.1.{host}", vlan=101),
            NetworkInterface(name="ib0", ip=f"10.0.2.{host}"),
        ],
        management=ManagementInterface(
            protocol=MgmtProtocol.IDRAC_REDFISH if dell else MgmtProtocol.IPMI,
            host=f"10.0.100.{host}",
            credentials_ref="IDRAC_DEFAULT" if dell else "BMC_DEFAULT",
            poll_interval_s=30,
        ),
        u_position=u,
        height_u=height,
        depth_mm=900 if height >= 4 else 750,
        status=status,
        os=rng.choice(["Rocky Linux 9.4", "Rocky Linux 9.5", "Ubuntu 24.04"]),
        firmware={"bios": f"2.{rng.randrange(1, 6)}.{rng.randrange(10)}", "bmc": "7.10.30.00" if dell else "3.1"},
        purchase_date=purchased,
        warranty_expiry=purchased + timedelta(days=rng.choice([3, 5]) * 365),
        extra={"cost_center": rng.choice(["CC-100", "CC-200", "CC-310"]), "rack_slot_label": f"{rack_id}-U{u:02d}"},
    )


def fill_rack(rack: Rack, start_n: int, kinds: list[tuple], target: int) -> int:
    """Stack servers from U2 upwards, leaving some gaps; returns the next server number."""
    n = start_n
    u = 2
    while u <= rack.height_u - 2 and len(rack.servers) < target:
        kind = rng.choice(kinds)
        height = kind[2]
        if u + height - 1 > rack.height_u - 2:
            break
        rack.servers.append(make_server(n, u, kind, rack.id))
        n += 1
        u += height + (1 if rng.random() < 0.15 else 0)
    return n


def main() -> None:
    inventory = Inventory(
        datacenter=DataCenter(id="dc1", name="Main Data Center", location="Building C, basement"),
        rooms=[Room(id="hall-a", name="Hall A", size_m=(12.0, 8.0))],
        racks=[],
    )
    # Row A (north) fronts face +y, row B (south) fronts face -y: backs meet in the hot aisle.
    layout = [
        ("A01", "A", (4.0, 5.0), 0.0, MODELS[:3]),
        ("A02", "A", (4.6, 5.0), 0.0, MODELS[:3] + [MODELS[4]]),
        ("B01", "B", (4.0, 2.6), 180.0, [MODELS[3]] + MODELS[:1]),
        ("B02", "B", (4.6, 2.6), 180.0, [MODELS[5], MODELS[4]]),
    ]
    n = 11
    for rack_id, row, position, rotation, kinds in layout:
        rack = Rack(
            id=rack_id,
            name=f"Rack {rack_id}",
            room="hall-a",
            row=row,
            position_m=position,
            rotation_deg=rotation,
            max_power_kw=25.0 if rack_id == "B01" else 12.0,
            pdus=[f"pdu-{rack_id.lower()}-a", f"pdu-{rack_id.lower()}-b"],
            cooling_zone=f"crac-{1 if row == 'A' else 2}",
            owner="it-services",
            extra={"contract": "colo-2024" if row == "B" else "owned"},
        )
        n = fill_rack(rack, n, kinds, target=18)
        inventory.racks.append(rack)

    # One retired machine, so the viewer has something that is not monitored
    inventory.racks[1].servers[-1].status = ServerStatus.DECOMMISSIONED
    inventory.reindex()

    problems = validate(inventory)
    for problem in problems:
        print(problem)
    out = Path(__file__).resolve().parents[1] / "data" / "sample_dc.json"
    out.parent.mkdir(exist_ok=True)
    save_inventory(inventory, out)
    print(f"wrote {out}: {len(inventory.racks)} racks, {sum(1 for _ in inventory.servers())} servers")


if __name__ == "__main__":
    main()
