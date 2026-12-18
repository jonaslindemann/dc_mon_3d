"""Inventory entities: data center, rooms, racks and servers.

These describe what is installed and where. They change rarely and are loaded from JSON (see
dcmodel.io). Live values (temperatures, power, ...) are not stored here but in
dcmodel.telemetry.TelemetryStore, keyed by server id.

Racks are of two kinds. Server racks hold servers. Cooling racks are in-row cooling units (such
as MCS units) that stand in a row like a rack; they hold no servers but have their own
management interface and sensors. Telemetry is kept per *device*: a server or a cooling rack.

Coordinates: a rack's ``position_m`` is the centre of its footprint on the room floor plan, in
metres (x, y). ``rotation_deg`` turns the rack about the vertical axis; at 0 the rack front faces
the +y direction of the floor plan. Rack units are counted from 1 at the bottom.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from enum import Enum
from ipaddress import IPv4Address, IPv6Address

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from .sensors import BUILTIN_PROFILES, SensorProfile

SCHEMA_VERSION = 1

# Values allowed in the free-form ``extra`` dictionaries
ExtraValue = str | int | float | bool | None


class _Model(BaseModel):
    """Base for all entities: unknown keys are errors, so typos in the JSON are caught."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class MgmtProtocol(str, Enum):
    """How the server's management controller (BMC) is reached for sensor data."""

    NONE = "none"
    IDRAC_REDFISH = "idrac_redfish"
    REDFISH = "redfish"
    IPMI = "ipmi"
    SNMP = "snmp"
    MODBUS = "modbus"
    BACNET = "bacnet"
    SIMULATED = "simulated"


class ServerStatus(str, Enum):
    PRODUCTION = "production"
    STAGING = "staging"
    MAINTENANCE = "maintenance"
    OFFLINE = "offline"
    DECOMMISSIONED = "decommissioned"


DeviceStatus = ServerStatus  # the same states apply to cooling units


class RackKind(str, Enum):
    SERVER = "server"
    COOLING = "cooling"


class NetworkInterface(_Model):
    name: str
    mac: str | None = Field(default=None, pattern=r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
    ip: IPv4Address | IPv6Address | None = None
    vlan: int | None = None


class ManagementInterface(_Model):
    """The server's BMC (iDRAC, iLO, XClarity, generic IPMI).

    Credentials are never stored in the inventory: ``credentials_ref`` names where a telemetry
    source finds them (an environment variable or keyring entry).
    """

    protocol: MgmtProtocol = MgmtProtocol.NONE
    host: str | None = None
    port: int | None = None
    credentials_ref: str | None = None
    poll_interval_s: float = Field(default=30.0, gt=0)


class CpuInfo(_Model):
    model: str
    sockets: int = Field(default=1, ge=1)
    cores_per_socket: int = Field(default=1, ge=1)

    @property
    def total_cores(self) -> int:
        return self.sockets * self.cores_per_socket


class Drive(_Model):
    kind: str = "ssd"  # ssd, nvme, hdd
    capacity_gb: float = Field(gt=0)
    count: int = Field(default=1, ge=1)


class Server(_Model):
    # Identity
    id: str
    name: str
    dns_name: str | None = None
    role: str | None = None
    owner: str | None = None
    tags: list[str] = Field(default_factory=list)

    # Hardware
    vendor: str | None = None
    model: str | None = None
    serial_number: str | None = None
    service_tag: str | None = None
    asset_tag: str | None = None
    cpu: CpuInfo | None = None
    memory_gb: float | None = Field(default=None, ge=0)
    drives: list[Drive] = Field(default_factory=list)
    gpus: list[str] = Field(default_factory=list)
    psu_count: int | None = Field(default=None, ge=0)
    psu_watts: float | None = Field(default=None, ge=0)
    nominal_power_w: float | None = Field(default=None, ge=0)  # planned draw; None: one PSU's rating

    # Network and management
    interfaces: list[NetworkInterface] = Field(default_factory=list)
    management: ManagementInterface = Field(default_factory=ManagementInterface)
    sensor_profile: str | None = None  # None: chosen by vendor, see Inventory.profile_for()

    # Placement in the rack
    u_position: int = Field(ge=1)  # lowest unit occupied
    height_u: int = Field(default=1, ge=1)
    depth_mm: float = Field(default=750.0, gt=0)

    # Lifecycle
    status: ServerStatus = ServerStatus.PRODUCTION
    os: str | None = None
    firmware: dict[str, str] = Field(default_factory=dict)  # e.g. {"bios": "2.1.4", "idrac": "7.00"}
    purchase_date: date | None = None
    warranty_expiry: date | None = None

    extra: dict[str, ExtraValue] = Field(default_factory=dict)

    @property
    def primary_ip(self) -> str | None:
        for interface in self.interfaces:
            if interface.ip is not None:
                return str(interface.ip)
        return None

    @property
    def top_u(self) -> int:
        """Highest unit occupied."""
        return self.u_position + self.height_u - 1

    @property
    def units(self) -> range:
        return range(self.u_position, self.u_position + self.height_u)


class CoolingUnit(_Model):
    """An in-row cooling unit: the equipment inside a cooling rack."""

    vendor: str | None = None
    model: str | None = "MCS"
    serial_number: str | None = None
    asset_tag: str | None = None
    medium: str | None = "water"  # water, refrigerant (DX), ...
    cooling_capacity_kw: float | None = Field(default=None, gt=0)
    airflow_m3h: float | None = Field(default=None, gt=0)
    supply_setpoint_c: float | None = None
    status: DeviceStatus = DeviceStatus.PRODUCTION
    management: ManagementInterface = Field(default_factory=ManagementInterface)
    sensor_profile: str | None = None  # None: chosen by vendor, else "inrow-cooler"
    firmware: dict[str, str] = Field(default_factory=dict)
    extra: dict[str, ExtraValue] = Field(default_factory=dict)


_DEFAULT_COOLING = CoolingUnit()


class Rack(_Model):
    id: str
    name: str
    kind: RackKind = RackKind.SERVER
    cooling: CoolingUnit | None = None  # for kind "cooling"
    room: str | None = None
    row: str | None = None
    position_m: tuple[float, float] = (0.0, 0.0)
    rotation_deg: float = 0.0
    height_u: int = Field(default=42, ge=1)
    width_mm: float = Field(default=600.0, gt=0)
    depth_mm: float = Field(default=1200.0, gt=0)
    max_power_kw: float | None = Field(default=None, ge=0)
    pdus: list[str] = Field(default_factory=list)
    cooling_zone: str | None = None
    owner: str | None = None
    notes: str | None = None
    extra: dict[str, ExtraValue] = Field(default_factory=dict)
    servers: list[Server] = Field(default_factory=list)

    @property
    def is_cooling(self) -> bool:
        return self.kind is RackKind.COOLING

    @property
    def cooling_unit(self) -> CoolingUnit:
        """The cooling unit of a cooling rack (defaults if the file gives none)."""
        return self.cooling if self.cooling is not None else _DEFAULT_COOLING

    def server_at(self, u: int) -> Server | None:
        for server in self.servers:
            if u in server.units:
                return server
        return None

    def used_units(self) -> int:
        occupied: set[int] = set()
        for server in self.servers:
            occupied.update(u for u in server.units if 1 <= u <= self.height_u)
        return len(occupied)

    def free_units(self) -> list[int]:
        occupied = {u for server in self.servers for u in server.units}
        return [u for u in range(1, self.height_u + 1) if u not in occupied]

    @property
    def fill_ratio(self) -> float:
        return self.used_units() / self.height_u


class EquipmentKind(str, Enum):
    FIRE_SUPPRESSION = "fire_suppression"  # extinguishing gas tubes and cylinders
    PILLAR = "pillar"
    CABINET = "cabinet"
    POWER = "power"  # UPS, distribution boards
    COOLING = "cooling"  # room cooling units (CRAC/CRAH)
    OTHER = "other"


class EquipmentShape(str, Enum):
    CYLINDER = "cylinder"
    BOX = "box"


class RoomEquipment(_Model):
    """Something standing in the room that is not a rack: fire suppression tubes, pillars, ..."""

    id: str
    name: str
    kind: EquipmentKind = EquipmentKind.OTHER
    shape: EquipmentShape = EquipmentShape.CYLINDER
    position_m: tuple[float, float]  # centre on the floor plan
    size_m: tuple[float, float] = (0.4, 0.4)  # width and depth; a cylinder's diameter is the width
    height_m: float = Field(default=1.8, gt=0)
    rotation_deg: float = 0.0
    notes: str | None = None
    extra: dict[str, ExtraValue] = Field(default_factory=dict)


class Room(_Model):
    id: str
    name: str
    size_m: tuple[float, float] | None = None  # floor plan extent (x, y)
    equipment: list[RoomEquipment] = Field(default_factory=list)
    extra: dict[str, ExtraValue] = Field(default_factory=dict)


class DataCenter(_Model):
    id: str
    name: str
    location: str | None = None
    extra: dict[str, ExtraValue] = Field(default_factory=dict)


class Inventory(_Model):
    """The root of an inventory file."""

    schema_version: int = SCHEMA_VERSION
    datacenter: DataCenter
    rooms: list[Room] = Field(default_factory=list)
    sensor_profiles: dict[str, SensorProfile] = Field(default_factory=dict)
    # Vendor name (case-insensitive) -> profile used when a server names none
    vendor_profiles: dict[str, str] = Field(default_factory=lambda: {"Dell": "dell-idrac"})
    # The same for the cooling units of cooling racks (a vendor makes both servers and coolers)
    cooling_vendor_profiles: dict[str, str] = Field(
        default_factory=lambda: {"Rittal": "rittal-mcs", "HP": "rittal-mcs", "HPE": "rittal-mcs"}
    )
    racks: list[Rack] = Field(default_factory=list)

    _servers: dict[str, Server] = PrivateAttr(default_factory=dict)
    _devices: dict[str, Server | Rack] = PrivateAttr(default_factory=dict)
    _racks: dict[str, Rack] = PrivateAttr(default_factory=dict)
    _rack_of: dict[str, Rack] = PrivateAttr(default_factory=dict)

    def model_post_init(self, __context: object) -> None:
        self.reindex()

    def reindex(self) -> None:
        """Rebuild the lookup tables; call after adding or removing racks or servers."""
        self._racks = {rack.id: rack for rack in self.racks}
        self._servers = {}
        self._rack_of = {}
        for rack in self.racks:
            for server in rack.servers:
                self._servers[server.id] = server
                self._rack_of[server.id] = rack
        self._devices = {rack.id: rack for rack in self.racks if rack.is_cooling}
        self._devices.update(self._servers)

    def servers(self) -> Iterator[Server]:
        for rack in self.racks:
            yield from rack.servers

    def server_racks(self) -> Iterator[Rack]:
        return (rack for rack in self.racks if not rack.is_cooling)

    def cooling_racks(self) -> Iterator[Rack]:
        return (rack for rack in self.racks if rack.is_cooling)

    def devices(self) -> Iterator[Server | Rack]:
        """Everything that reports telemetry: servers and cooling racks."""
        yield from self.servers()
        yield from self.cooling_racks()

    def find_device(self, device_id: str) -> Server | Rack | None:
        return self._devices.get(device_id)

    @staticmethod
    def management_of(device: Server | Rack) -> ManagementInterface:
        return device.cooling_unit.management if isinstance(device, Rack) else device.management

    @staticmethod
    def status_of(device: Server | Rack) -> DeviceStatus:
        return device.cooling_unit.status if isinstance(device, Rack) else device.status

    def server(self, server_id: str) -> Server:
        return self._servers[server_id]

    def find_server(self, server_id: str) -> Server | None:
        return self._servers.get(server_id)

    def rack(self, rack_id: str) -> Rack:
        return self._racks[rack_id]

    def rack_of(self, server_id: str) -> Rack:
        return self._rack_of[server_id]

    def room(self, room_id: str) -> Room | None:
        return next((room for room in self.rooms if room.id == room_id), None)

    def all_profiles(self) -> dict[str, SensorProfile]:
        """Built-in profiles, overridden or extended by those in the file."""
        return {**BUILTIN_PROFILES, **self.sensor_profiles}

    def profile_name_for(self, device: Server | Rack) -> str:
        if isinstance(device, Rack):
            unit = device.cooling_unit
            explicit, vendor, default, table = unit.sensor_profile, unit.vendor, "inrow-cooler", self.cooling_vendor_profiles
        else:
            explicit, vendor, default, table = device.sensor_profile, device.vendor, "generic", self.vendor_profiles
        if explicit:
            return explicit
        if vendor:
            for name, profile in table.items():
                if name.lower() == vendor.lower():
                    return profile
        return default

    def profile_for(self, device: Server | Rack) -> SensorProfile:
        profiles = self.all_profiles()
        fallback = "inrow-cooler" if isinstance(device, Rack) else "generic"
        return profiles.get(self.profile_name_for(device), profiles[fallback])
