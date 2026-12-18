import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from dcmodel import Inventory, load_inventory

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data" / "sample_dc.json"

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

SMALL = {
    "schema_version": 1,
    "datacenter": {"id": "dc", "name": "Test DC"},
    "rooms": [{"id": "r1", "name": "Room 1"}],
    "racks": [
        {
            "id": "R1",
            "name": "Rack 1",
            "room": "r1",
            "height_u": 42,
            "servers": [
                {
                    "id": "s1", "name": "dell1", "vendor": "Dell", "u_position": 1, "height_u": 2,
                    "service_tag": "AAA1111",
                    "interfaces": [{"name": "eno1", "ip": "10.0.0.1"}],
                    "management": {"protocol": "idrac_redfish", "host": "10.0.100.1", "poll_interval_s": 10},
                    "purchase_date": "2021-01-01", "warranty_expiry": "2027-01-31",
                    "extra": {"cost_center": "CC-1", "rack_slot": 3, "gpu_ready": True},
                },
                {
                    "id": "s2", "name": "lenovo1", "vendor": "Lenovo", "u_position": 3,
                    "interfaces": [{"name": "eno1", "ip": "10.0.0.2"}],
                    "management": {"protocol": "ipmi", "host": "10.0.100.2"},
                    "warranty_expiry": "2025-06-01",
                    "extra": {"cost_center": "CC-2", "rack_slot": 7.5},
                },
            ],
        }
    ],
}


@pytest.fixture
def small_raw() -> dict:
    return copy.deepcopy(SMALL)


@pytest.fixture
def small(small_raw) -> Inventory:
    return Inventory.model_validate(small_raw)


@pytest.fixture
def small_json(small_raw) -> str:
    return json.dumps(small_raw)


@pytest.fixture
def sample() -> Inventory:
    return load_inventory(SAMPLE)


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> Clock:
    return Clock()
