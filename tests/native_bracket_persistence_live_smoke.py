"""Fault injection on a dedicated, initially empty SolidWorks instance."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from unittest.mock import patch

from examples import create_bracket_from_drawing as bracket
from scripts import sw_part_progress as progress
from scripts.sw_connect import get_com_member as get, get_sw_version, new_document, open_document
from scripts.sw_native_parametric import _doc_id


def _child(target, pid, fault):
    """The parent verifies each failure against the actual Part in the host."""
    save = progress.save_part
    write = progress.write_state
    journal = target.parent / (target.stem + "_checkpoints") / "progress.json"

    def save_with_fault(model, title, path=None):
        if fault == "save" and len(progress._tree(model)) == 3:
            raise RuntimeError("injected save failure")
        result = save(model, title, path)
        if fault == "after-save" and len(progress._tree(model)) == 5:
            os._exit(73)
        return result

    def write_with_fault(path, state):
        if fault == "after-create" and state.get("phase") == "saving" and len(state["completed"]) == 1:
            os._exit(72)
        write(path, state)
        if fault == "interrupt" and state.get("phase") == "ready" and len(state["completed"]) == 4:
            signal.raise_signal(signal.SIGINT)

    opts = ["--pid", str(pid)]
    if fault in ("save", "complete"):
        opts.extend(["--resume", str(journal)])
    else:
        opts.extend(["--output", str(target)])
    try:
        with patch.object(progress, "save_part", save_with_fault), \
                patch.object(progress, "write_state", write_with_fault):
            if fault == "extrusion":
                with patch.object(bracket.part, "extrude_boss", side_effect=RuntimeError("injected boss failure")):
                    bracket.main(opts)
            else:
                bracket.main(opts)
    except RuntimeError as exc:
        expected = {"extrusion": "injected boss failure", "save": "injected save failure",
                    "other": "Expected the active writable working Part"}
        if fault not in expected or expected[fault] not in str(exc):
            raise
        print(f"Expected {fault}: {exc}")
    except KeyboardInterrupt:
        if fault != "interrupt":
            raise
        print("Expected SIGINT")
    else:
        if fault != "complete":
            raise RuntimeError(f"Missing expected failure: {fault}")


def _main(directory, pid, keep):
    sw = progress._host(pid)
    if get(sw, "GetDocuments") or get(sw, "ActiveDoc") is not None:
        raise RuntimeError("Use a dedicated empty instance")
    directory.mkdir(parents=True)
    target = directory / "bracket.SLDPRT"
    journal = directory / "bracket_checkpoints" / "progress.json"
    steps = bracket.build_stages()
    events = []
    evidence = {"instance": progress.instance_identity(sw), "host": get_sw_version(sw),
                "target": str(target), "events": events}
    prefs = {i: sw.GetUserPreferenceToggle(i) for i in (10, 100, 101)}

    def run(fault, code=0):
        child = subprocess.run([sys.executable, "-B", "-u", "-m", "tests.native_bracket_persistence_live_smoke",
                                str(directory), "--pid", str(pid), "--child", fault], timeout=600)
        if child.returncode != code:
            raise RuntimeError(f"{fault} returned {child.returncode}, expected {code}")
        return progress._read(journal)

    work = None
    for fault, code, committed, actual in (
        ("extrusion", 0, 1, 1), ("after-create", 72, 1, 2), ("save", 0, 2, 3),
        ("interrupt", 0, 4, 4), ("after-save", 73, 4, 5), ("complete", 0, 18, 18),
    ):
        state = run(fault, code)
        work = work or Path(state["working_part"])
        assert work == Path(state["working_part"])
        assert state["instance"] == evidence["instance"]
        model, = get(sw, "GetDocuments")
        path = target if fault == "complete" else work
        progress._check_active(sw, model, path, state["id"])
        assert len(state["completed"]) == committed
        progress._match(progress._tree(model), steps[:actual])
        assert all(Path(r["checkpoint"]).stat().st_size > 0 for r in state["completed"])
        assert all(sw.GetUserPreferenceToggle(i) == value for i, value in prefs.items())
        events.append({"fault": fault, "exit": code, "committed": committed,
                       "native_count": actual, "path": str(path), "phase": state["phase"]})
        if fault == "extrusion":
            assert not get(model, "GetBodies2", 0, False)
            before = journal.read_bytes()
            other = new_document(sw, "part")
            title = _doc_id(other)
            try:
                run("other")
                assert _doc_id(get(sw, "ActiveDoc")) == title and not progress._tree(other)
                assert journal.read_bytes() == before
                events.append({"fault": "wrong active Part", "unchanged": True})
            finally:
                if _doc_id(get(sw, "ActiveDoc")) == title and not progress._tree(other):
                    sw.QuitDoc(title[0])
        if fault == "interrupt":
            assert progress._hash(work) == state["sha256"]
            sw.QuitDoc(_doc_id(model)[0])
            assert not get(sw, "GetDocuments")
            events.append({"reopen_from_disk": str(work)})
        progress.write_state(directory / "recovery.json", evidence)
    assert state["phase"] == "done" and progress._hash(target) == state["sha256"]
    sw.QuitDoc(_doc_id(model)[0])
    assert not get(sw, "GetDocuments")
    model = open_document(sw, str(target), silent=True, raise_on_error=True)
    progress._check_active(sw, model, target, state["id"])
    rows, geometry = progress._validate(model, steps, state["completed"])
    assert sum(bool(r.get("fully_defined")) for r in rows) == 7
    assert rows[1]["driving_mm"]["D1"] == 10
    evidence.update(reopened=geometry, count=len(rows), sketch_count=7,
                    final_sha256=progress._hash(target))
    if not keep:
        sw.QuitDoc(_doc_id(model)[0])
        assert not get(sw, "GetDocuments")
    evidence["open_after"] = [_doc_id(doc) for doc in get(sw, "GetDocuments") or ()]
    progress.write_state(directory / "recovery.json", evidence)
    print(f"PASS: same Part, SIGINT, failed save, abrupt exits, reopened geometry {geometry}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled")
    if args.child:
        from tests.record_api_usage import trace_calls
        calls = set()
        with trace_calls(calls):
            _child(args.directory.resolve() / "bracket.SLDPRT", args.pid, args.child)
        if args.child == "complete":
            (args.directory / "calls-complete.json").write_text(json.dumps(sorted(calls)), encoding="utf-8")
    else:
        _main(args.directory.resolve(), args.pid, args.keep)


if __name__ == "__main__":
    main()
