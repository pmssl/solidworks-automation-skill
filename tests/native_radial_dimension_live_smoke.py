"""Real SolidWorks checks for explicit driving diameter and radius dimensions."""

import math

from scripts import sw_part
from scripts.sw_connect import get_com_member as get, mm, new_document
from scripts.sw_document_data import update_dimension_mm
from scripts.sw_native_parametric import NativeParametric, _doc_id
from scripts.sw_review import activate_model_for_preview
from scripts.sw_skill_session import _connect_active, run_action


def assert_geometry(model, radii, volume):
    body, = model.GetBodies2(0, False) or ()
    actual_volume = get(body, "GetMassProperties", 1.0)[3] * 1e9
    assert math.isclose(actual_volume, volume, rel_tol=1e-8), (actual_volume, volume)
    actual_radii = sorted(
        get(surface, "CylinderParams")[6] * 1000
        for face in get(body, "GetFaces")
        if get((surface := get(face, "GetSurface")), "IsCylinder")
    )
    assert len(actual_radii) == len(radii), actual_radii
    assert all(math.isclose(actual, expected, abs_tol=1e-6)
               for actual, expected in zip(actual_radii, radii)), actual_radii
    return actual_volume


def ring_with_driving_diameters(model):
    token = run_action("begin", {"expected_document_title": _doc_id(model)[0],
                                 "plane_name": "Front Plane"})["session_id"]

    def run(action, **params):
        return run_action(action, params, token)

    def circle_at(radius):
        match, = (row for row in run("geometry")["segments"]
                  if math.isclose(row.get("radius_mm", 0), radius, abs_tol=1e-6))
        return match["index"]

    try:
        for radius in (9, 3):
            run("circle", center_x_mm=0, center_y_mm=0, radius_mm=radius)
        outer = run("radial_dimension", segment_index=circle_at(9), kind="diameter", value_mm=20)
        try:
            run("radial_dimension", segment_index=circle_at(10), kind="diameter", value_mm=22)
        except RuntimeError as exc:
            assert "reference/driven" in str(exc), exc
        else:
            raise AssertionError("Overdefining diameter did not get rejected")
        assert circle_at(10) != circle_at(3)
        inner = run("radial_dimension", segment_index=circle_at(3), kind="diameter", value_mm=8)
        assert (outer["value_mm"], outer["radius_mm"]) == (20, 10)
        assert (inner["value_mm"], inner["radius_mm"]) == (8, 4)
        run("auto_define")
        assert run("finish")["fully_defined"]
        assert run("extrude", depth_mm=12)["solid_body_count"] == 1
        original_volume = assert_geometry(model, [4, 10], math.pi * (10**2 - 4**2) * 12)

        result = update_dimension_mm(model, outer["parameter"], 24)
        assert result["success"] and math.isclose(result["after_mm"]["current"], 24), result
        updated_volume = assert_geometry(model, [4, 12], math.pi * (12**2 - 4**2) * 12)
        print(f"Diameter drove ring volume {original_volume:.6f} -> {updated_volume:.6f} mm^3")
    finally:
        run("discard_session")


def sector_with_driving_arc(sw, model):
    engine = NativeParametric(lambda: (sw, model), lambda: sw_part)
    token = engine.begin(_doc_id(model)[0], "Top Plane")["session_id"]
    engine.arc(token, 0, 0, 9, 0, 0, 9)
    arc, = engine.geometry(token)["segments"]
    sized = engine.radial_dimension(token, arc["index"], "radius", 11)
    assert sized["value_mm"] == sized["radius_mm"] == 11
    arc, = engine.geometry(token)["segments"]
    center = arc["center_mm"]
    start = arc["start_mm"]
    end = arc["end_mm"]
    engine.line(token, *center, *start)
    engine.line(token, *end, *center)
    engine.auto_define(token)
    sketch = engine.finish(token)["sketch"]
    boss = sw_part.extrude_boss(model, sketch, mm(7))
    assert boss is not None and model.ForceRebuild3(False) and int(get(boss, "GetErrorCode")) == 0
    volume = assert_geometry(model, [11], math.pi * 11**2 * 7 / 4)
    print(f"Arc radius drove a top-plane sector of {volume:.6f} mm^3")


def main():
    sw, original = _connect_active()
    originals = {_doc_id(doc) for doc in get(sw, "GetDocuments") or ()}
    preferences = {key: sw.GetUserPreferenceToggle(key) for key in (10, 100, 101)}
    try:
        for verify in (ring_with_driving_diameters, lambda model: sector_with_driving_arc(sw, model)):
            model = new_document(sw, "part")
            try:
                verify(model)
                assert all(sw.GetUserPreferenceToggle(k) == v for k, v in preferences.items())
            finally:
                if model.SketchManager.ActiveSketch is not None:
                    sw_part.end_sketch(model)
                sw.QuitDoc(_doc_id(model)[0])
    finally:
        if original is not None:
            assert activate_model_for_preview(original)
        assert {_doc_id(doc) for doc in get(sw, "GetDocuments") or ()} == originals
    print("PASS: native diameter, radial arc, duplicate rollback, edit and geometry")


if __name__ == "__main__":
    main()
