"""The ledger distinguishes executed code from scripts and unverified routes."""

import json

import pytest

from scripts import api_inventory as api
from scripts.sw_native_parametric import NativeParametric
from scripts.sw_skill_session import ACTIONS


def test_inventory_matches_native_and_router():
    definitions = api._definitions()
    assert {name.split(":")[1] for name in definitions if name.startswith("run_action:")} == set(ACTIONS)
    assert {name.split(".")[-1] for name in definitions if ".NativeParametric." in name} == {
        name for name in vars(NativeParametric) if not name.startswith("_")
    }
    assert "sw_part_progress.run_build" in definitions
    assert "sw_part.extrude_boss" in definitions
    assert api._render() == api.REPORT.read_text(encoding="utf-8")


def test_candidates_cannot_promote_untested_apis():
    definitions = api._definitions()
    assert api._candidates(api.ROOT, definitions)["sw_part.extrude_boss"]
    observed = api._evidence(api.ROOT, definitions, {"runs": []}, ["2025"])
    assert not observed["sw_part.extrude_boss"]["live"]


def test_unregistered_host_and_unknown_api_are_rejected():
    record = {"scenario": "native_part_accuracy_live_smoke", "result": "unit fixture",
              "host": {"year": 2025, "sp": "SP0", "revision": "33.0.0"},
              "called": {"native_part_accuracy_live_smoke.py": ["sw_part.missing_api"]}}
    with pytest.raises(ValueError, match="Unknown host"):
        api._evidence(api.ROOT, {}, {"runs": [record]}, ["2024", "2026"])
    with pytest.raises(ValueError, match="unknown API"):
        api._evidence(api.ROOT, {}, {"runs": [record]}, ["2025"])
    manifest = json.loads((api.ROOT / "capabilities.yaml").read_text(encoding="utf-8"))
    declared = set(manifest["verified_versions"]["solidworks"])
    assert "2025" in declared
    assert all(set(item["verified_versions"]) <= declared for item in manifest["capabilities"])
