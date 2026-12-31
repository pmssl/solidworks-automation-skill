"""Offline checks for the compact C-group retrieval router."""

import json
from pathlib import Path
import subprocess
import sys

from scripts import api_router


def test_module_cards_are_compact_and_do_not_include_symbols():
    result = api_router.list_modules()
    assert result["kind"] == "module_cards"
    assert result["count"] == len(api_router.MODULES)
    assert all(set(card) == {"id", "label", "summary", "keywords", "entrypoints",
                             "capability_ids", "constraints"} for card in result["modules"])
    assert all("source" not in card and "signature" not in card for card in result["modules"])
    assert len(json.dumps(result, ensure_ascii=False)) < 5000


def test_task_routing_returns_relevant_small_set():
    result = api_router.recommend_modules("在前视草图画圆，标注直径，随后做中面对称拉伸凸台")
    ids = [row["id"] for row in result["modules"]]
    assert {"sketch", "extrude", "session"} <= set(ids)
    assert len(ids) <= 3


def test_module_detail_is_opt_in_and_bounded():
    summary = api_router.get_module("sketch")
    assert "symbols" not in summary
    names = api_router.get_module("sketch", detail="names", max_symbols=4)
    assert len(names["symbols"]) == 4
    assert names["returned"] == 4
    assert names["truncated"] is True


def test_exact_lookup_accepts_short_name_but_reports_ambiguity():
    exact = api_router.get_symbol("sw_part.extrude_boss")
    assert exact["kind"] == "symbol"
    assert exact["symbol"]["name"] == "sw_part.extrude_boss"
    assert "source" not in exact["symbol"]
    ambiguous = api_router.get_symbol("main")
    assert ambiguous["kind"] == "ambiguous"
    assert "api_router.main" in ambiguous["matches"]


def test_source_requires_explicit_opt_in():
    result = api_router.get_symbol("NativeParametric.circle", include_source=True)
    assert result["kind"] == "symbol"
    assert "def circle" in result["symbol"]["source"]
    assert len(result["symbol"]["source"]) <= 12000
    try:
        api_router.search_symbols("extrude", include_source=True, limit=6)
    except ValueError as exc:
        assert "5 symbols" in str(exc)
    else:
        raise AssertionError("source search must remain bounded")


def test_search_is_bounded_and_can_be_module_scoped():
    result = api_router.search_symbols("贯穿切除", modules=["extrude"], limit=3)
    assert result["returned"] <= 3
    assert result["results"]
    assert all("extrude" in row["modules"] for row in result["results"])
    assert all("source" not in row for row in result["results"])


def test_all_script_modules_are_reachable_from_a_card():
    definitions = api_router._public_definitions()
    card_modules = {module for card in api_router.MODULES for module in card["entrypoints"]}
    assert {symbol["module"] for symbol in definitions.values()} <= card_modules
    assert all(not any(part.startswith("_") for part in name.split("."))
               for name in definitions)


def test_router_dispatch_matches_import_api():
    assert api_router.route_query("list_modules")["kind"] == "module_cards"
    assert api_router.route_query("recommend_modules", task="孔和沉孔")["modules"][0]["id"] == "holes_finishing"
    assert api_router.route_query("symbol", name="sw_part.fillet")["kind"] == "symbol"


def test_cli_defaults_to_compact_json_and_supports_pretty_output():
    script = Path(api_router.__file__)
    compact = subprocess.run(
        [sys.executable, str(script), "list-modules"],
        check=True, capture_output=True, text=True,
    ).stdout
    pretty = subprocess.run(
        [sys.executable, str(script), "list-modules", "--pretty"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert len(compact) < len(pretty)
    assert "\n  \"kind\"" not in compact
    assert "\n  \"kind\"" in pretty
    assert json.loads(compact)["kind"] == "module_cards"
