"""Searching the inventory by name, address and tag."""

from dcmodel import load_inventory
from dcmodel.search import search

from .conftest import ROOT

HALL = ROOT / "data" / "hall_layout.json"


def test_empty_query_finds_nothing(small):
    assert search(small, "") == []
    assert search(small, "   ") == []


def test_finds_by_name_ignoring_case(small):
    hits = search(small, "DELL1")
    assert [(h.kind, h.id, h.field, h.score) for h in hits] == [("server", "s1", "name", 0)]
    assert hits[0].detail == "Rack 1 U1"


def test_finds_by_ip_service_tag_and_management(small):
    assert [h.id for h in search(small, "10.0.0.2")] == ["s2"]
    hit = search(small, "aaa1111")[0]
    assert (hit.id, hit.field, hit.value) == ("s1", "service tag", "AAA1111")
    hit = search(small, "10.0.100.1")[0]
    assert (hit.id, hit.field) == ("s1", "management")


def test_one_hit_per_object_with_its_best_match(small):
    # "s1" is the exact id of one server; it is listed once, as an exact match
    hits = search(small, "s1")
    assert [h.id for h in hits].count("s1") == 1
    assert next(h for h in hits if h.id == "s1").score == 0


def test_exact_before_prefix_before_substring(small):
    hits = search(small, "10.0.0.")
    assert {h.id for h in hits} == {"s1", "s2"}
    assert all(h.score == 1 for h in hits)
    hits = search(small, "rack 1")
    assert hits[0].kind == "rack" and hits[0].score == 0


def test_ordering_and_limit_on_the_hall():
    inventory = load_inventory(HALL)
    name = next(inventory.servers()).name  # e.g. "node12"; other names start with it
    hits = search(inventory, name, limit=500)
    scores = [h.score for h in hits]
    assert scores == sorted(scores)
    assert hits[0].label == name and hits[0].score == 0
    assert len(search(inventory, "node", limit=5)) == 5


def test_finds_coolers_racks_and_equipment_on_the_hall():
    inventory = load_inventory(HALL)
    kinds = {h.kind for h in search(inventory, "MCS", limit=100)}
    assert "cooler" in kinds
    rack = search(inventory, "G4")[0]
    assert (rack.kind, rack.id) == ("rack", "G4")
    item = inventory.rooms[0].equipment[0]
    hit = search(inventory, item.name)[0]
    assert (hit.kind, hit.id) == ("equipment", item.id)
