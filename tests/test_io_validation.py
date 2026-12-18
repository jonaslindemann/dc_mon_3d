import json

import pytest

from dcmodel import (
    InventoryError,
    ServerStatus,
    Severity,
    dumps_inventory,
    inventory_json_schema,
    load_inventory,
    loads_inventory,
    save_inventory,
    validate,
)
from dcmodel.__main__ import main as cli

from .conftest import SAMPLE


def test_sample_loads_without_issues(sample):
    assert len(sample.racks) == 4
    assert sum(1 for _ in sample.servers()) > 50
    assert validate(sample) == []


def test_round_trip(sample, tmp_path):
    path = tmp_path / "copy.json"
    save_inventory(sample, path)
    again = load_inventory(path)
    assert again == sample
    assert dumps_inventory(again) == dumps_inventory(sample)


def test_lookups(small):
    assert small.server("s1").name == "dell1"
    assert small.rack_of("s2").id == "R1"
    assert small.find_server("nope") is None
    assert small.server("s1").primary_ip == "10.0.0.1"
    assert small.server("s1").top_u == 2
    rack = small.rack("R1")
    assert rack.server_at(2).id == "s1"
    assert rack.server_at(4) is None
    assert rack.used_units() == 3
    assert rack.free_units()[0] == 4


def test_enums_parse(small):
    assert small.server("s1").status is ServerStatus.PRODUCTION
    assert small.server("s2").management.protocol.value == "ipmi"


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda raw: raw.update(schema_version=99), "schema_version"),
        (lambda raw: raw["racks"][0]["servers"][0].update(colour="red"), "colour"),
        (lambda raw: raw["racks"][0]["servers"][0]["interfaces"][0].update(ip="10.0.0.300"), "ip"),
        (lambda raw: raw["racks"][0]["servers"][0].update(u_position=0), "u_position"),
    ],
)
def test_parse_errors(small_raw, change, message):
    change(small_raw)
    with pytest.raises(InventoryError, match=message):
        loads_inventory(json.dumps(small_raw))


def test_not_json():
    with pytest.raises(InventoryError, match="not valid JSON"):
        loads_inventory("{")


def _issues(raw):
    inventory = loads_inventory(json.dumps(raw), strict=False)
    return [str(issue) for issue in validate(inventory)]


def test_overlap_and_out_of_range(small_raw):
    servers = small_raw["racks"][0]["servers"]
    servers[1]["u_position"] = 2  # s1 holds U1-U2
    servers.append({"id": "s3", "name": "tall", "u_position": 41, "height_u": 4})
    issues = _issues(small_raw)
    assert any("U2 is already taken by 's1'" in i for i in issues)
    assert any("U41-U44" in i for i in issues)


def test_duplicates(small_raw):
    servers = small_raw["racks"][0]["servers"]
    servers[1]["id"] = "s1"
    servers[1]["interfaces"][0]["ip"] = "10.0.0.1"
    servers[1]["service_tag"] = "aaa1111"
    issues = _issues(small_raw)
    assert any("server id used 2 times" in i for i in issues)
    assert any("address 10.0.0.1" in i for i in issues)
    assert any("service tag AAA1111" in i for i in issues)


def test_references(small_raw):
    small_raw["racks"][0]["room"] = "nowhere"
    small_raw["racks"][0]["servers"][0]["sensor_profile"] = "acme"
    small_raw["vendor_profiles"] = {"HPE": "hpe-ilo"}
    issues = _issues(small_raw)
    assert any("unknown room 'nowhere'" in i for i in issues)
    assert any("unknown sensor profile 'acme'" in i for i in issues)
    assert any("unknown sensor profile 'hpe-ilo'" in i for i in issues)


def test_strict_load_raises_with_issues(small_raw):
    small_raw["racks"][0]["servers"][1]["u_position"] = 1
    with pytest.raises(InventoryError) as raised:
        loads_inventory(json.dumps(small_raw))
    assert raised.value.issues and raised.value.issues[0].severity is Severity.ERROR


def test_warnings_do_not_block(small_raw):
    small_raw["racks"][0]["servers"][1]["management"] = {"protocol": "ipmi"}
    inventory = loads_inventory(json.dumps(small_raw))
    assert [i.severity for i in validate(inventory)] == [Severity.WARNING]


def test_schema_and_cli(tmp_path, capsys):
    schema = inventory_json_schema()
    assert "racks" in schema["properties"]
    assert cli(["validate", str(SAMPLE)]) == 0
    assert "0 issues" in capsys.readouterr().out
    out = tmp_path / "schema.json"
    assert cli(["schema", str(out)]) == 0
    assert json.loads(out.read_text())["title"] == "Inventory"
