"""Durable progress for one ordered sequence of named native Part features."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from typing import Callable
from uuid import uuid4

from .sw_connect import _LaunchGuard, get_com_member as get, new_document, open_document
from .sw_document_data import read_custom_property, set_custom_properties
from .sw_entity_reference import create_persistent_reference, resolve_persistent_reference
from .sw_native_parametric import _doc_id
from .sw_skill_session import _connect_active, instance_identity, save_part, write_state

_OWNER = "NativeBuildId"


@dataclass(frozen=True)
class Step:
    """Create one tree item and independently validate its native readback."""
    name: str
    kind: str
    create: Callable
    inspect: Callable
    volume_mm3: float


def _hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _snapshot(source, target):
    if target.exists():
        if _hash(source) != _hash(target):
            raise RuntimeError(f"Checkpoint has different content: {target}")
        return
    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        shutil.copyfile(source, temp)
        if _hash(source) != _hash(temp):
            raise RuntimeError("Checkpoint copy differs from the working Part")
        temp.rename(target)
    finally:
        temp.unlink(missing_ok=True)


def _tree(model):
    """Profiles also occur as subfeatures. Read the top-level history once."""
    rows = []
    f = get(model, "FirstFeature")
    after_origin = False
    while f is not None:
        kind = str(get(f, "GetTypeName2"))
        if after_origin and kind != "ConfigTableFolder":
            rows.append((str(f.Name), kind, f))
        if kind == "OriginProfileFeature":
            after_origin = True
        f = get(f, "GetNextFeature")
    if not after_origin:
        raise RuntimeError("Missing Part origin")
    return rows


def _match(rows, steps):
    actual = [(name, kind) for name, kind, _ in rows]
    expected = [(step.name, step.kind) for step in steps]
    if actual != expected:
        raise RuntimeError(f"Unexpected feature tree. Expected {expected}, found {actual}")


def _evidence(model, step, feature, previous=None):
    if int(get(feature, "GetErrorCode")):
        raise RuntimeError(f"Feature has errors: {step.name}")
    if previous:
        result = resolve_persistent_reference(model, previous["reference"])
        ref = result["entity"]
        if (result["error_code"] or str(ref.Name) != step.name
                or get(ref, "GetTypeName2") != step.kind):
            raise RuntimeError(f"Persistent reference mismatch: {step.name}")
    parents = sorted(str(p.Name) for p in get(feature, "GetParents") or ())
    row = {"name": step.name, "type": step.kind, "parents": parents,
           **step.inspect(model, feature)}
    if previous:
        for key, value in row.items():
            if value != previous[key]:
                raise RuntimeError(f"Changed {step.name} {key}: {previous[key]} -> {value}")
        return previous
    row["reference"] = create_persistent_reference(model, feature).to_dict()
    return row


def _measure(model, steps):
    bodies = tuple(get(model, "GetBodies2", 0, False) or ())
    expected = steps[-1].volume_mm3 if steps else 0
    if len(bodies) != int(expected > 0):
        raise RuntimeError(f"Unexpected body count: {len(bodies)}, expected volume {expected}")
    if not bodies:
        return {"solids": 0, "volume_mm3": 0.0}
    props = get(bodies[0], "GetMassProperties", 1.0)
    volume = float(props[3]) * 1e9
    if not math.isclose(volume, expected, rel_tol=0, abs_tol=.03):
        raise RuntimeError(f"Volume mismatch: {volume} vs {expected} mm³")
    return {"solids": 1, "volume_mm3": volume,
            "center_mm": [round(1000 * x, 6) for x in props[:3]],
            "box_mm": [round(1000 * x, 6) for x in get(bodies[0], "GetBodyBox")]}


def _validate(model, steps, completed):
    rows = _tree(model)
    _match(rows, steps)
    if not model.ForceRebuild3(False):
        raise RuntimeError("Checkpoint rebuild failed")
    inspected = []
    for i, (step, (_, _, feature)) in enumerate(zip(steps, rows)):
        prior = completed[i] if i < len(completed) else None
        inspected.append(_evidence(model, step, feature, prior))
    shape = _measure(model, steps)
    if steps and len(steps) == len(completed):
        saved = completed[-1]
        if (shape["solids"] != saved["solids"]
                or abs(shape["volume_mm3"] - saved["volume_mm3"]) > .03
                or any(math.dist(shape.get(k, []), saved.get(k, [])) > .005
                       for k in ("center_mm", "box_mm"))):
            raise RuntimeError("Checkpoint solid geometry changed")
    return inspected, shape


def _check_active(sw, model, path, owner=None):
    active = get(sw, "ActiveDoc")
    if (active is None or _doc_id(active) != _doc_id(model)
            or int(get(model, "GetType")) != 1 or bool(get(model, "IsOpenedReadOnly"))
            or model.SketchManager.ActiveSketch is not None):
        raise RuntimeError("Expected the active writable working Part outside sketch edit mode")
    _, actual = _doc_id(model)
    if (Path(actual).resolve() if actual else None) != path:
        raise RuntimeError(f"Wrong working Part: {actual!r}, expected {path}")
    if owner and read_custom_property(model, _OWNER)["raw"] != owner:
        raise RuntimeError("Working Part build identity mismatch")


def _host(pid):
    if pid is None:
        return _connect_active()[0]
    import pythoncom
    from win32com.client import Dispatch

    rot = pythoncom.GetRunningObjectTable()
    context = pythoncom.CreateBindCtx(0)
    for moniker in rot:
        try:
            name = moniker.GetDisplayName(context, None)
        except pythoncom.com_error:
            continue
        if name.lower() == f"solidworks_pid_{int(pid)}":
            sw = Dispatch(rot.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch))
            if int(get(sw, "GetProcessID")) == int(pid):
                return sw
    raise RuntimeError(f"SolidWorks PID {pid} is unavailable")


def _working_model(sw, path, owner=None):
    for doc in get(sw, "GetDocuments") or ():
        _, current = _doc_id(doc)
        if current and Path(current).resolve() == path:
            return doc
        if owner and int(get(doc, "GetType")) == 1 and read_custom_property(doc, _OWNER)["raw"] == owner:
            raise RuntimeError("Working Part moved or is open at a different path")
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError(f"Missing working Part: {path}. No automatic rollback.")
    return open_document(sw, str(path), silent=True, raise_on_error=True)


def _next(steps, count):
    return steps[count].name if count < len(steps) else "final"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _load_or_start(target, journal, resume, recipe, steps, import_legacy):
    if journal.exists():
        if resume and resume != journal:
            raise RuntimeError(f"Existing progress takes priority: {journal}")
        state = _read(journal)
        if (state["version"] != 2 or state["recipe"] != recipe
                or Path(state["target"]) != target or len(state["id"]) != 32
                or any(c not in "0123456789abcdef" for c in state["id"])):
            raise RuntimeError("Progress does not belong to this output or recipe")
        rows = state["completed"]
        if (len(rows) > len(steps) or [(r["name"], r["type"]) for r in rows]
                != [(s.name, s.kind) for s in steps[:len(rows)]]
                or state["next"] != _next(steps, len(rows))):
            raise RuntimeError("Invalid checkpoint sequence")
        if state["phase"] not in {"bound", "ready", "creating", "saving", "saved", "publishing", "done"}:
            raise RuntimeError("Incomplete initial binding. Inspect the working Part before retrying")
        phase = state["phase"]
        if (phase in ("publishing", "done") and len(rows) != len(steps)
                or phase in ("saving", "saved", "creating") and len(rows) >= len(steps)
                or (phase in ("saving", "saved")) != ("candidate" in state)):
            raise RuntimeError("Inconsistent progress phase")
        return state, None
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite {target}")
    if resume:
        old = _read(resume)
        if old.get("version") != 1 or import_legacy is None:
            raise RuntimeError("Missing or misplaced progress file")
        count = import_legacy(old, steps)
        if not resume.with_suffix(".SLDPRT").is_file():
            raise FileNotFoundError("Missing legacy checkpoint Part")
    else:
        if journal.parent.exists():
            raise RuntimeError("Missing progress in existing checkpoint directory. Inspect it before retrying")
        count = 0
    journal.parent.mkdir(parents=True, exist_ok=bool(resume))
    return {"version": 2, "recipe": recipe, "target": str(target), "id": uuid4().hex,
            "phase": "starting", "completed": [], "next": steps[0].name,
            "legacy_count": count}, resume


def _bind(sw, state, path, steps, legacy):
    if legacy:
        _snapshot(legacy.with_suffix(".SLDPRT"), path)
        model = _working_model(sw, path)
        _check_active(sw, model, path)
        n = state["legacy_count"]
        rows, shape = _validate(model, steps[:n], [])
        for step, row in zip(steps, rows):
            row.update(solids=int(step.volume_mm3 > 0), volume_mm3=step.volume_mm3)
        rows[-1].update(shape)
        state["completed"] = rows
    else:
        originals = {_doc_id(d) for d in get(sw, "GetDocuments") or ()}
        model = new_document(sw, "part")
        if _doc_id(model) in originals:
            raise RuntimeError("NewDocument returned a pre-existing Part")
        _check_active(sw, model, None)
        _match(_tree(model), [])
        _measure(model, [])
    if read_custom_property(model, _OWNER)["exists"]:
        raise RuntimeError("Template or imported Part already has a build identity")
    if not set_custom_properties(model, {_OWNER: state["id"]})["success"]:
        raise RuntimeError("Could not mark the working Part")
    state.update(title=_doc_id(model)[0], phase="bound", next=_next(steps, len(state["completed"])))
    return model


def run_build(target, steps, *, recipe, finish, resume=None, pid=None, import_legacy=None, entry=None):
    """Resume the same working Part or start a previously unused output path."""
    import sys

    target = Path(target).resolve()
    if target.suffix.lower() != ".sldprt":
        raise ValueError("Expected a .SLDPRT output path")
    journal = target.parent / (target.stem + "_checkpoints") / "progress.json"
    resume = Path(resume).resolve() if resume else None
    with _LaunchGuard("SolidWorksAutomation.Skill.Session"):
        if journal.exists() and pid is None:
            import win32process

            saved_pid = _read(journal)["instance"]["pid"]
            if saved_pid in win32process.EnumProcesses():
                pid = saved_pid
        sw = _host(pid)
        state, legacy = _load_or_start(target, journal, resume, recipe, steps, import_legacy)
        try:
            return _continue(sw, state, journal, target, steps, finish, legacy, resume)
        except (Exception, KeyboardInterrupt):
            print(f"Stopped at {state['next']}. Keep the working Part open for repair.\n"
                  f'Resume: python "{Path(entry or sys.argv[0]).resolve()}" --resume "{journal}"',
                  file=sys.stderr, flush=True)
            raise


def _continue(sw, state, journal, target, steps, finish, legacy, resume):
    identity = instance_identity(sw)
    owner = state["id"]
    work = journal.parent / f"work-{owner}.SLDPRT"
    phase = state["phase"]
    if phase == "starting":
        state.update(instance=identity, working_part=str(work))
        write_state(journal, state)
        model = _bind(sw, state, work, steps, legacy)
        write_state(journal, state)
    else:
        if Path(state["working_part"]) != work:
            raise RuntimeError("Working path mismatch")
        if identity != state["instance"]:
            import win32process

            # An explicit resume can bind a saved checkpoint after host restart.
            if (not resume or phase not in ("ready", "done") or
                    state["instance"]["pid"] in win32process.EnumProcesses()):
                raise RuntimeError("Different SolidWorks instance. Resume on the original host")
        final = phase in ("publishing", "done") and target.exists()
        if target.exists() and not final:
            raise FileExistsError(f"Unexpected output: {target}")
        if phase == "done" and not final:
            raise RuntimeError("Missing completed Part")
        path = target if final else work
        if phase == "bound" and not work.exists():
            model = get(sw, "ActiveDoc")
            if model is None or _doc_id(model) != (state["title"], ""):
                raise RuntimeError("The initial unsaved working Part is unavailable")
            path = None
        else:
            if phase in ("ready", "creating", "saved", "done") and _hash(path) != state["sha256"]:
                raise RuntimeError("Working Part file changed outside this build")
            model = _working_model(sw, path, owner)
        _check_active(sw, model, path, owner)
        if not final and phase != "bound" and _doc_id(model)[0] != state["title"]:
            raise RuntimeError("Working Part title changed")
        state["instance"] = identity
        if final:
            _validate(model, steps, state["completed"])
            if phase != "done":
                _complete(journal, state, target)
            return target

    def check():
        _check_active(sw, model, work, owner)

    if state["phase"] == "bound":
        current = _doc_id(model)[1]
        _check_active(sw, model, work if current else None, owner)
        _validate(model, steps[:len(state["completed"])], state["completed"])
        save_part(model, _doc_id(model)[0], str(work))
        check()
        state.update(phase="ready", sha256=_hash(work), title=_doc_id(model)[0])
        write_state(journal, state)

    completed = state["completed"]
    n = len(completed)
    actual = _tree(model)
    ahead = len(actual) == n + 1 and state["phase"] in ("creating", "saving", "saved")
    _match(actual, steps[:n + int(ahead)])
    if state["phase"] in ("saving", "saved") and not ahead:
        raise RuntimeError("Pending verified feature missing. No automatic rollback")
    prior = completed + ([state["candidate"]] if "candidate" in state else [])
    _validate(model, steps[:len(actual)], prior)
    for index in range(n, len(steps)):
        step = steps[index]
        check()
        backup = journal.parent / f"{index + 1:02d}.SLDPRT"
        if backup.exists() and state["phase"] != "saved":
            raise RuntimeError(f"Unexpected existing checkpoint: {backup}")
        if not ahead:
            if _hash(work) != state["sha256"]:
                raise RuntimeError("Working Part changed before the next step")
            state.update(phase="creating", next=step.name)
            write_state(journal, state)
            feature = step.create(sw, model)
            if feature is None:
                raise RuntimeError(f"Missing feature: {step.name}")
            check()
            feature.Name = step.name
        else:
            print(f"Validating existing {step.name} before saving", flush=True)
            ahead = False
        rows = _tree(model)
        _match(rows, steps[:index + 1])
        if not model.ForceRebuild3(False):
            raise RuntimeError(f"Rebuild failed: {step.name}")
        row = _evidence(model, step, rows[-1][2], state.get("candidate"))
        row.update(_measure(model, steps[:index + 1]))
        if state["phase"] != "saved":
            state.update(phase="saving", candidate=row)
            write_state(journal, state)
            check()
            save_part(model, _doc_id(model)[0])
            check()
            state.update(phase="saved", sha256=_hash(work))
            write_state(journal, state)
        _snapshot(work, backup)
        row["checkpoint"] = str(backup)
        completed.append(row)
        state.pop("candidate")
        state.update(phase="ready", sha256=_hash(work), next=_next(steps, index + 1))
        write_state(journal, state)
        print(f"Checkpoint {index+1}/{len(steps)}: {step.name} -> {backup}", flush=True)

    check()
    _validate(model, steps, completed)
    finish(sw, model, target, completed)
    check()
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite {target}")
    state.update(phase="publishing")
    write_state(journal, state)
    save_part(model, _doc_id(model)[0], str(target))
    _check_active(sw, model, target, owner)
    _complete(journal, state, target)
    return target


def _complete(journal, state, target):
    state.update(phase="done", sha256=_hash(target))
    write_state(journal, state)
    print(f"Verified native Part: {target}", flush=True)
