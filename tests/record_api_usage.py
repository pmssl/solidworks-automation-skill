"""Record entry points exercised during passing tests. Never infer coverage from filenames."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
LIVE = ("native_part_accuracy_live_smoke", "native_radial_dimension_live_smoke",
        "native_bracket_persistence_live_smoke", "skill_session_live_smoke")


@contextmanager
def trace_calls(calls):
    """Only record project code. Offline hits include rejection and exception tests."""
    prior = sys.getprofile()
    scripts = str(ROOT / "scripts").lower()

    def profile(frame, event, result):
        if event not in ("call", "return"):
            return
        code = frame.f_code
        if code.co_name.startswith("_") or not code.co_filename.lower().startswith(scripts):
            return
        module = frame.f_globals.get("__name__", "").split(".")[-1]
        name = getattr(code, "co_qualname", code.co_name)
        if "." not in name and "self" in frame.f_locals:
            name = type(frame.f_locals["self"]).__name__ + "." + name
        if "<" in name:
            return
        if event == "call":
            calls.add(f"{module}.{name}")
        elif module == "sw_skill_session" and name == "run_action" and isinstance(result, dict):
            calls.add("run_action:" + frame.f_locals["action"])

    sys.setprofile(profile)
    try:
        yield
    finally:
        sys.setprofile(prior)


def _record_action(action, params, session_id):
    from scripts.sw_skill_session import run_action

    calls = set()
    with trace_calls(calls):
        result = run_action(action, params, session_id)
    return result, sorted(calls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=("offline", *LIVE))
    parser.add_argument("output", type=Path, help="New JSON file outside the source tree")
    parser.add_argument("--pid", type=int)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    if not __debug__ or args.output.exists():
        parser.error("Use normal Python and a new output file")
    calls = defaultdict(set)
    evidence = {"scenario": args.scenario, "date_utc": datetime.now(timezone.utc).date().isoformat()}
    if args.scenario == "offline":
        import pytest
        from tempfile import mkdtemp

        class Plugin:
            @pytest.hookimpl(hookwrapper=True)
            def pytest_runtest_call(self, item):
                with trace_calls(calls[item.path.name]):
                    yield

            def pytest_sessionfinish(self, session):
                evidence["collected"] = session.testscollected
                evidence["failed"] = session.testsfailed

        status = pytest.main(["-q", "-p", "no:cacheprovider", "--basetemp", mkdtemp(),
                              "--tb=short", str(ROOT / "tests")], plugins=[Plugin()])
        if status != 0:
            raise SystemExit(status)
    else:
        from scripts.sw_part_progress import _host, get
        from scripts.sw_connect import get_sw_version
        from scripts.sw_skill_session import _connect_active

        if not args.pid:
            parser.error("Provide a dedicated running --pid")
        sw = _host(args.pid)
        if get(sw, "GetDocuments") or get(_connect_active()[0], "GetProcessID") != args.pid:
            raise RuntimeError("Expected the selected empty active host")
        evidence["host"] = get_sw_version(sw)
        argv = [args.scenario]
        if args.scenario in ("native_bracket_persistence_live_smoke", "native_part_accuracy_live_smoke"):
            if not args.directory:
                parser.error("--directory required for persistence tests")
            argv.extend([str(args.directory), "--pid", str(args.pid)])
            if args.scenario == "native_part_accuracy_live_smoke" and not args.keep:
                argv.append("--close")
            if args.scenario == "native_bracket_persistence_live_smoke" and args.keep:
                argv.append("--keep")
        original = sys.argv
        try:
            sys.argv = argv
            with trace_calls(calls[args.scenario + ".py"]):
                if args.scenario == "skill_session_live_smoke":
                    from tests.skill_session_live_smoke import main as session_test
                    session_test(observed=calls[args.scenario + ".py"])
                else:
                    runpy.run_module("tests." + args.scenario, run_name="__main__")
        finally:
            sys.argv = original
        if not args.keep and get(sw, "GetDocuments"):
            raise RuntimeError("Unexpected test document remained open")
        if args.scenario == "native_bracket_persistence_live_smoke":
            for child in args.directory.glob("calls-complete.json"):
                calls[args.scenario + ".py"].update(json.loads(child.read_text(encoding="utf-8")))
    evidence["called"] = {k: sorted(v) for k, v in sorted(calls.items()) if v}
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
