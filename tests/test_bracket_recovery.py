"""Offline fault-injection tests. No ROT, COM startup or CAD files required."""
import json
from contextlib import nullcontext
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from examples import create_bracket_from_drawing as bracket
from scripts import sw_part_progress as progress


@pytest.fixture
def build(tmp_path, monkeypatch):
    target = tmp_path / "bracket.SLDPRT"
    journal = tmp_path / "bracket_checkpoints" / "progress.json"
    sw = SimpleNamespace(ActiveDoc=None, GetDocuments=lambda: [model] if sw.ActiveDoc else [],
                         QuitDoc=Mock(), GetProcessID=100)
    model = SimpleNamespace(GetTitle="Part1", GetPathName="", GetType=1, IsOpenedReadOnly=False,
                            SketchManager=SimpleNamespace(ActiveSketch=None), owner="", rows=[],
                            ForceRebuild3=Mock(return_value=True))
    owner = {"pid": 100, "created": "start"}
    errors = {}
    events = []

    def new(*args):
        events.append("new")
        sw.ActiveDoc = model
        return model

    def mark(m, fields):
        m.owner = fields[progress._OWNER]
        return {"success": True}

    def create(name, kind):
        def add(app, m):
            events.append("create " + name)
            if name in errors:
                raise errors.pop(name)
            feat = SimpleNamespace(Name=name, GetTypeName2=kind, GetErrorCode=0, GetParents=[],
                                   value=name)
            m.rows.append(feat)
            return feat
        return add

    def save(m, title, path=None):
        key = "save" + str(len(m.rows))
        events.append(key)
        if key in errors:
            raise errors.pop(key)
        path = Path(path or m.GetPathName)
        path.write_text("native:" + ",".join(f.Name for f in m.rows))
        m.GetPathName = str(path)
        m.GetTitle = path.name

    def tree(m):
        return [(f.Name, f.GetTypeName2, f) for f in m.rows]

    def resolve(m, ref):
        return {"error_code": 0, "entity": next(f for f in m.rows if f.Name == ref["name"])}

    for name, replacement in {
        "_LaunchGuard": lambda name: nullcontext(),
        "_host": lambda pid: sw, "instance_identity": lambda app: owner.copy(),
        "new_document": new, "set_custom_properties": mark,
        "read_custom_property": lambda m, name: {"raw": m.owner, "exists": bool(m.owner)},
        "_tree": tree, "save_part": save,
        "create_persistent_reference": lambda m, f: SimpleNamespace(to_dict=lambda: {"name": f.Name}),
        "resolve_persistent_reference": resolve,
    }.items():
        monkeypatch.setattr(progress, name, replacement)

    def bodies(*args):
        if len(model.rows) < 2:
            return ()
        return (SimpleNamespace(GetMassProperties=lambda density: [0, 0, 0, len(model.rows)*1e-9],
                                GetBodyBox=[0, 0, 0, 1, 1, 1]),)
    model.GetBodies2 = bodies
    steps = [progress.Step(name, kind, create(name, kind), lambda m, f: {"value": f.value}, volume)
             for name, kind, volume in (("Sketch", "ProfileFeature", 0), ("Base", "Extrusion", 2),
                                        ("R14", "Fillet", 3))]

    def run(explicit=False):
        return progress.run_build(target, steps, recipe="mock-bracket", finish=lambda *a: None, pid=100,
                                  resume=journal if explicit else None)

    return SimpleNamespace(**locals())


@pytest.mark.parametrize("failure", [RuntimeError("first extrusion"), KeyboardInterrupt()])
def test_failure_and_interrupt_leave_the_working_part_open(build, failure):
    b = build
    b.errors["Base"] = failure
    with pytest.raises(type(failure)) as caught:
        b.run()
    assert caught.value is failure
    state = progress._read(b.journal)
    assert state["completed"][0]["solids"] == 0
    assert Path(state["completed"][0]["checkpoint"]).read_text() == "native:Sketch"
    assert state["next"] == "Base" and not b.target.exists()
    assert b.model.GetPathName == state["working_part"]
    assert b.run() == b.target
    assert b.run(True) == b.target
    assert b.events.count("new") == b.events.count("create Sketch") == b.events.count("create R14") == 1
    b.sw.QuitDoc.assert_not_called()


@pytest.mark.parametrize("stage", [0, 1, 2, 3])
def test_save_failure_preserves_pending_geometry(build, stage):
    b = build
    b.errors["save" + str(stage)] = RuntimeError("save failed")
    with pytest.raises(RuntimeError, match="save failed"):
        b.run()
    state = progress._read(b.journal)
    assert len(b.model.rows) == stage
    assert len(state["completed"]) == max(0, stage-1)
    assert not b.target.exists()
    b.run(True)
    assert b.events.count("new") == 1
    assert [e for e in b.events if e.startswith("create")] == ["create Sketch", "create Base", "create R14"]
    b.sw.QuitDoc.assert_not_called()


@pytest.mark.parametrize("when", ["before-journal", "after-native", "after-checkpoint", "after-final"])
def test_crash_windows_do_not_duplicate_native_steps(build, monkeypatch, when):
    b = build
    write = progress.write_state
    copy = progress._snapshot

    def interrupt_write(path, data):
        if ((when == "before-journal" and data["phase"] == "saving" and data["next"] == "Base")
                or (when == "after-checkpoint" and data["phase"] == "ready" and len(data["completed"]) == 2)
                or (when == "after-final" and data["phase"] == "done")):
            raise SystemExit(52)
        return write(path, data)

    def interrupt_copy(source, dest):
        if when == "after-native" and dest.stem == "02":
            raise SystemExit(53)
        return copy(source, dest)

    with monkeypatch.context() as mp:
        mp.setattr(progress, "write_state", interrupt_write)
        mp.setattr(progress, "_snapshot", interrupt_copy)
        with pytest.raises(SystemExit):
            b.run()
    b.run()
    assert b.events.count("new") == 1
    assert b.events.count("create Base") == 1
    assert b.events.count("create R14") == 1
    assert progress._read(b.journal)["phase"] == "done"


@pytest.mark.parametrize("changed", ["title", "path", "owner", "host", "read-only", "editing",
                                     "tree", "geometry", "disk", "missing-progress", "sequence", "output"])
def test_mismatches_do_not_write_or_replace_the_part(build, changed):
    b = build
    b.errors["Base"] = RuntimeError("stop")
    with pytest.raises(RuntimeError, match="stop"):
        b.run()
    state = progress._read(b.journal)
    m = b.model
    if changed == "title":
        b.sw.ActiveDoc = SimpleNamespace(GetTitle="Other", GetPathName=m.GetPathName)
    elif changed == "path":
        m.GetPathName = str(b.target)
    elif changed == "owner":
        m.owner = "other"
    elif changed == "host":
        b.owner["created"] = "changed"
    elif changed == "read-only":
        m.IsOpenedReadOnly = True
    elif changed == "editing":
        m.SketchManager.ActiveSketch = object()
    elif changed == "tree":
        m.rows[0].Name = "Unrelated"
    elif changed == "geometry":
        m.rows[0].value = "changed"
    elif changed == "disk":
        Path(m.GetPathName).write_text("other content")
    elif changed == "missing-progress":
        b.journal.unlink()
    elif changed == "sequence":
        state["next"] = "R14"
        b.journal.write_text(json.dumps(state))
    elif changed == "output":
        b.target.write_text("unrelated part")
    before = b.events.copy()
    with pytest.raises((RuntimeError, FileExistsError)):
        b.run()
    assert b.events == before
    b.sw.QuitDoc.assert_not_called()
    if changed == "output":
        assert b.target.read_text() == "unrelated part"


def test_legacy_pair_requires_valid_prefix_and_expected_rows():
    steps = bracket.build_stages()
    assert len(steps) == 18 and steps[0].volume_mm3 == 0
    old = {"version": 1, "completed": ["base"], "sketches": [{"name": "Base outline"}],
           "features": [{"name": "Base 10 mm"}]}
    assert bracket._import_legacy(old, steps) == 2
    old["completed"] = ["round-corners"]
    with pytest.raises(RuntimeError):
        bracket._import_legacy(old, steps)


def test_dimension_names_are_scoped_to_the_native_owner():
    displays = [SimpleNamespace(GetDimension2=lambda i, n=n, v=v: SimpleNamespace(
        DrivenState=2, Name="D1", FullName=f"D1@{n}@Part.SLDPRT", SystemValue=v))
                for n, v in (("Base", .010), ("Sketch", .041))]
    feature = SimpleNamespace(Name="Base", GetFirstDisplayDimension=displays.pop(0),
                              GetNextDisplayDimension=lambda d: displays.pop(0) if displays else None)
    assert bracket.dimension_evidence(feature) == {"D1": 10}


def test_demo_imports_never_call_cad(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    def forbidden(*args, **kwargs):
        raise AssertionError("CAD access at import")
    for name in ("scripts.sw_skill_session.run_action", "scripts.sw_connect.connect_solidworks",
                 "scripts.sw_part_progress.run_build"):
        monkeypatch.setattr(name, forbidden)
    for path in ("scripts/test_demo_block.py", "scripts/run_native_demo.py"):
        runpy.run_path(str(root / path))
