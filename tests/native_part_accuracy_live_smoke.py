"""Build, reopen, and edit the native parameterized CADTestBench 00000633 part."""

import argparse
import json
import math
from pathlib import Path

from scripts import sw_part
from scripts.sw_connect import get_com_member as get, get_sw_version, mm, new_document, open_document
from scripts.sw_document_data import update_dimension_mm
from scripts.sw_export import export_to_step
from scripts.sw_native_parametric import NativeParametric, _doc_id
from scripts.sw_review import activate_model_for_preview
from scripts.sw_skill_session import _connect_active, save_part


WIDTH_MM = 0.75
HEIGHT_MM = 0.1875
DEPTH_MM = 0.00391
HOLE_MM = 0.12512


def close_to(actual, expected, tolerance=1e-8):
    assert math.isclose(actual, expected, rel_tol=1e-7, abs_tol=tolerance), (actual, expected)


def validate_profile(rows):
    lines = [row for row in rows if row["type"] == "line"]
    circles = [row for row in rows if row["type"] == "arc_or_circle"]
    assert len(rows) == 5 and len(lines) == 4 and len(circles) == 1, rows
    assert not any(row["construction"] for row in rows), rows
    wanted = [(-WIDTH_MM / 2, -HEIGHT_MM / 2), (WIDTH_MM / 2, -HEIGHT_MM / 2),
              (WIDTH_MM / 2, HEIGHT_MM / 2), (-WIDTH_MM / 2, HEIGHT_MM / 2)]
    edges = sorted(tuple(sorted((tuple(row["start_mm"]), tuple(row["end_mm"])))) for row in lines)
    expected = sorted(tuple(sorted(edge)) for edge in zip(wanted, wanted[1:] + wanted[:1]))
    for actual_edge, expected_edge in zip(edges, expected):
        for actual_point, expected_point in zip(actual_edge, expected_edge):
            for actual, target in zip(actual_point, expected_point):
                close_to(actual, target)
    circle, = circles
    assert circle["start_mm"] == circle["end_mm"], circle
    for value in circle["center_mm"]:
        close_to(value, 0)
    close_to(circle["radius_mm"] * 2, HOLE_MM)


def validate_solid(model, depth_mm, *, width=WIDTH_MM, height=HEIGHT_MM, hole=HOLE_MM):
    body, = model.GetBodies2(0, False) or ()
    bounds = [1000 * value for value in get(body, "GetBodyBox")]
    for axis, expected in enumerate((width, height, depth_mm)):
        close_to(bounds[axis + 3] - bounds[axis], expected)
    volume = get(body, "GetMassProperties", 1.0)[3] * 1e9
    close_to(volume, (width * height - math.pi * (hole / 2) ** 2) * depth_mm, 1e-11)
    faces = get(body, "GetFaces")
    cylinders = [
        get(surface, "CylinderParams")
        for face in faces
        if get((surface := get(face, "GetSurface")), "IsCylinder")
    ]
    assert len(faces) == 7 and len(cylinders) == 1
    cylinder, = cylinders
    for coord in cylinder[:2]:
        close_to(coord * 1000, 0)
    close_to(abs(cylinder[5]), 1)
    close_to(cylinder[6] * 2000, hole)
    return {"bounds_mm": bounds, "volume_mm3": volume, "face_count": len(faces),
            "hole_diameter_mm": cylinder[6] * 2000, "hole_axis_xyz": list(cylinder[3:6])}


def validate_history(model, sketch, boss, driving):
    assert model.ForceRebuild3(False)
    engine = NativeParametric(lambda: (None, model), lambda: sw_part)
    rows = {row["name"]: row for row in engine.model_state()["features"]}
    assert rows[sketch]["type"] == "ProfileFeature" and rows[sketch]["constraint"]["fully_defined"]
    assert rows[boss]["type"] == "Extrusion"
    assert rows[sketch]["error_code"] == rows[boss]["error_code"] == 0
    for partial_name, expected in driving.items():
        dimension = model.Parameter(partial_name)
        assert int(dimension.DrivenState) == 2, partial_name
        close_to(float(dimension.SystemValue) * 1000, expected)
    parents = sw_part.feature_dependency_graph(model, boss, recursive=False)["edges"]
    assert any(edge["parent"]["name"] == sketch and edge["child"]["name"] == boss
               for edge in parents), parents
    rows[boss]["direct_parents"] = sorted(e["parent"]["name"] for e in parents if e["child"]["name"] == boss)
    return [rows[sketch], rows[boss]]


def check_drivers(model, sketch, boss, driving, parameters):
    """Perturb one input at a time and always restore it before the next trial."""
    baseline_history = validate_history(model, sketch, boss, driving)
    baseline = validate_solid(model, DEPTH_MM)
    trials = []
    for axis, value in (("width", .85), ("height", .2375), ("hole", .11), ("depth_mm", 2 * DEPTH_MM)):
        name = parameters[axis]
        expected = dict(driving, **{name: value})
        requested = {"depth_mm": DEPTH_MM, axis: value}
        try:
            change = update_dimension_mm(model, name, value)
            assert change["success"] and change["readback_matches"], change
            history = validate_history(model, sketch, boss, expected)
            assert history[1]["direct_parents"] == baseline_history[1]["direct_parents"]
            changed = validate_solid(model, **requested)
            assert changed["volume_mm3"] > baseline["volume_mm3"]
        finally:
            restore = update_dimension_mm(model, name, driving[name])
            assert restore["success"] and restore["readback_matches"], restore
            restored_history = validate_history(model, sketch, boss, driving)
            assert restored_history[1]["direct_parents"] == baseline_history[1]["direct_parents"]
            restored = validate_solid(model, DEPTH_MM)
        trials.append({"axis": axis, "change": change, "history": history,
                       "changed": changed, "restore": restore, "restored": restored})
        print(f"Verified {name}: {driving[name]} -> {value} -> {driving[name]}", flush=True)
    return trials


def reopen(sw, model, path):
    assert Path(_doc_id(model)[1]).resolve() == path
    sw.QuitDoc(_doc_id(model)[0])
    result = open_document(sw, str(path), silent=True, raise_on_error=True)
    assert Path(_doc_id(result)[1]).resolve() == path
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new directory for checkpoints and evidence")
    parser.add_argument("--close", action="store_true", help="Close only the verified test Part")
    parser.add_argument("--pid", type=int, help="Require this active host")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled")
    directory = args.output.resolve()
    directory.mkdir(parents=True)
    sw, original = _connect_active()
    if args.pid and int(get(sw, "GetProcessID")) != args.pid:
        raise RuntimeError("Wrong SolidWorks process")
    originals = {_doc_id(doc) for doc in get(sw, "GetDocuments") or ()}
    created = None
    sketch_path = directory / "01-profile.SLDPRT"
    solid_path = directory / "02-extrusion.SLDPRT"
    final_path = directory / "model.SLDPRT"
    try:
        model = new_document(sw, "part")
        created = _doc_id(model)
        assert _doc_id(_connect_active()[1]) == _doc_id(model)
        engine = NativeParametric(_connect_active, lambda: sw_part)
        token = engine.begin(_doc_id(model)[0], "Front Plane")["session_id"]
        engine.corner_rectangle(token, -WIDTH_MM / 2, -HEIGHT_MM / 2, WIDTH_MM / 2, HEIGHT_MM / 2)
        engine.circle(token, 0, 0, HOLE_MM / 2)
        driving = {}
        parameters = {}
        for axis, value in (("horizontal", WIDTH_MM), ("vertical", HEIGHT_MM)):
            row = engine.dimension(token, axis, value)
            driving[row["parameter"]] = value
            parameters["width" if axis == "horizontal" else "height"] = row["parameter"]
        circle, = (row for row in engine.geometry(token)["segments"] if row["type"] == "arc_or_circle")
        hole_dimension = engine.radial_dimension(token, circle["index"], "diameter", HOLE_MM)
        driving[hole_dimension["parameter"]] = HOLE_MM
        parameters["hole"] = hole_dimension["parameter"]
        engine.auto_define(token)
        relations = [sw_part.sketch_relation_summary(rel) for rel in sw_part.sketch_relations(model)]
        assert relations and not any(r["suppressed"] for r in relations)
        profile = engine.geometry(token)["segments"]
        validate_profile(profile)
        sketch = engine.finish(token)["sketch"]
        save_part(model, _doc_id(model)[0], str(sketch_path))
        model = reopen(sw, model, sketch_path)
        print("Verified and reopened the fully defined profile checkpoint.", flush=True)

        feature = sw_part.extrude_boss(model, sketch, mm(DEPTH_MM))
        assert feature is not None and model.ForceRebuild3(False)
        boss = str(feature.Name)
        driving[f"D1@{boss}"] = DEPTH_MM
        validate_history(model, sketch, boss, driving)
        initial = validate_solid(model, DEPTH_MM)
        save_part(model, _doc_id(model)[0], str(solid_path))
        model = reopen(sw, model, solid_path)
        print("Verified and reopened the native extrusion checkpoint.", flush=True)

        parameters["depth_mm"] = f"D1@{boss}"
        trials = check_drivers(model, sketch, boss, driving, parameters)
        depth = trials[-1]
        close_to(depth["changed"]["volume_mm3"], initial["volume_mm3"] * 2, 1e-11)
        save_part(model, _doc_id(model)[0], str(final_path))
        model = reopen(sw, model, final_path)
        assert model.ForceRebuild3(False)
        final_geometry = validate_solid(model, DEPTH_MM)
        history = validate_history(model, sketch, boss, driving)

        step = directory / "model.step"
        assert export_to_step(model, str(step)) and step.stat().st_size > 0
        preserved_step = directory / "step-preserved" / "model.step"
        assert export_to_step(model, str(preserved_step), preserve_periodic_faces=True)
        assert preserved_step.stat().st_size > 0
        assert _doc_id(_connect_active()[1]) == _doc_id(model)
        assert {_doc_id(doc) for doc in get(sw, "GetDocuments")} == originals | {_doc_id(model)}
        evidence = {"solidworks": get_sw_version(sw), "part": str(final_path),
                    "checkpoints": [str(sketch_path), str(solid_path)], "profile": profile,
                    "history": history, "driving_dimensions_mm": driving,
                    "depth_edit": depth["change"], "edited_geometry": depth["changed"],
                    "restored_depth": depth["restore"], "driver_trials": trials,
                    "baseline": initial, "relations": relations,
                    "reopened_geometry": final_geometry, "step": str(step),
                    "step_preserving_periodic_faces": str(preserved_step)}
        (directory / "geometry-evidence.json").write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:
        for doc in get(sw, "GetDocuments") or ():
            title, path = _doc_id(doc)
            if (title, path) in originals:
                continue
            if (title, path) == created or (path and Path(path).resolve().parent == directory):
                if doc.SketchManager.ActiveSketch is not None:
                    sw_part.end_sketch(doc)
                sw.QuitDoc(title)
        if original is not None:
            activate_model_for_preview(original)
        raise
    if args.close:
        assert Path(_doc_id(model)[1]).resolve() == final_path
        sw.QuitDoc(_doc_id(model)[0])
        assert {_doc_id(doc) for doc in get(sw, "GetDocuments") or ()} == originals
    print(f"PASS: native profile, four driver edits, parent links and reopened geometry: {final_path}")


if __name__ == "__main__":
    main()
