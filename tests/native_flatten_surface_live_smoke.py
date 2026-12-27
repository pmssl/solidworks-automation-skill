"""Real SolidWorks regression for base, mapped and relief-cut surface flattening."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import sw_part
from scripts.sw_connect import get_com_member, new_document
from scripts.sw_native_parametric import _doc_id
from scripts.sw_review import activate_model_for_preview
from scripts.sw_skill_session import _connect_active


def _areas(model):
    bodies = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
    return bodies, [
        sum(float(get_com_member(face, "GetArea"))
            for face in tuple(get_com_member(body, "GetFaces") or ())) * 1e6
        for body in bodies
    ]


def _baseline(model):
    with sw_part.sketch(model, "Front Plane") as sketch_name:
        axis = sw_part.sketch_line(model, 0.0, -0.015, 0.0, 0.015)
        sw_part.set_sketch_construction(axis, True)
        sw_part.sketch_line(model, 0.010, -0.010, 0.010, 0.010)
    sw_part.revolve_surface(model, sketch_name, 1.5 * math.pi)
    source_bodies, source_areas = _areas(model)
    source, = source_bodies
    face, = get_com_member(source, "GetFaces")
    vertex = get_com_member(source, "GetVertices")[0]
    feature = sw_part.flatten_surface(model, face, vertex, accuracy_factor=3)
    assert model.ForceRebuild3(False)
    evidence = sw_part.flatten_surface_evidence(feature, model)
    bodies, areas = _areas(model)
    expected = 1.5 * math.pi * 10.0 * 20.0
    assert len(bodies) == 2 and all(abs(area - expected) < 0.05 for area in areas), areas
    assert evidence["feature_error_code"] == 0 and evidence["accuracy_factor"] == 3, evidence
    assert evidence["face_count"] == 1 and evidence["has_anchor_vertex"], evidence
    assert not evidence["should_make_tears"], evidence
    assert evidence["map_edge_count"] == evidence["tear_edge_count"] == 0, evidence
    edited_areas = []
    for accuracy in (8, 3):
        edited = sw_part.set_flatten_surface_accuracy(model, feature, accuracy)
        assert edited == {**evidence, "accuracy_factor": accuracy}, edited
        edit_bodies, edit_areas = _areas(model)
        assert len(edit_bodies) == 2 and all(abs(area - expected) < .15 for area in edit_areas), edit_areas
        edited_areas.append(min(edit_areas))
    assert abs(edited_areas[0] - edited_areas[1]) > .01, edited_areas
    assert math.isclose(edited_areas[1], min(areas), abs_tol=1e-6), edited_areas
    return {"case": "270-degree baseline", "source_area_mm2": source_areas[0],
            "expected_area_mm2": expected, "areas_mm2": areas, "feature": evidence,
            "edited_areas_mm2_at_8_and_3": edited_areas}


def _advanced(model, *, mapped, relief):
    with sw_part.sketch(model, "Front Plane") as sketch_name:
        sw_part.sketch_arc(model, 0, 0, .010, 0, 0, .010, 1)
    sw_part.extrude_surface(model, sketch_name, .020)
    source, = get_com_member(model, "GetBodies2", 1, False)
    face, = get_com_member(source, "GetFaces")
    vertices = get_com_member(source, "GetVertices")
    vertex = max(vertices, key=lambda point: get_com_member(point, "GetPoint")[1:])
    z_min, z_max = sorted({round(get_com_member(point, "GetPoint")[2], 9)
                           for point in vertices})
    assert math.isclose(z_max - z_min, .020, abs_tol=1e-9)

    # A 10 mm mapping generator is fully internal. The 12 mm relief generator
    # meets the starting boundary and stops inside the sheet.
    with sw_part.sketch_3d(model):
        map_x, map_y = .010 * math.cos(math.pi / 6), .010 * math.sin(math.pi / 6)
        tear_xy = .010 / math.sqrt(2)
        map_edge = sw_part.sketch_line_3d(
            model, (map_x, map_y, z_min + .003), (map_x, map_y, z_min + .013),
        )
        tear_edge = sw_part.sketch_line_3d(
            model, (tear_xy, tear_xy, z_min), (tear_xy, tear_xy, z_min + .012),
        )
    feature = sw_part.flatten_surface(
        model, face, vertex, accuracy_factor=3,
        map_edges=(map_edge,) if mapped else (), tear_edges=(tear_edge,) if relief else (),
    )
    assert model.ForceRebuild3(False)
    evidence = sw_part.flatten_surface_evidence(feature, model)
    assert evidence["feature_error_code"] == 0 and evidence["face_count"] == 1, evidence
    assert evidence["map_edge_count"] == int(mapped), evidence
    assert evidence["tear_edge_count"] == int(relief) and evidence["should_make_tears"] == relief, evidence

    bodies, _ = _areas(model)
    assert len(bodies) == 2
    planar = [body for body in bodies if all(
        get_com_member(get_com_member(face, "GetSurface"), "IsPlane")
        for face in get_com_member(body, "GetFaces")
    )]
    flat, = planar
    lengths = [sw_part.edge_geometry(edge)["length"] * 1000
               for edge in get_com_member(flat, "GetEdges")]
    area = sum(get_com_member(face, "GetArea") * 1e6 for face in get_com_member(flat, "GetFaces"))
    cut_lengths = [length for length in lengths if abs(length - 12) < .01]
    expected = math.pi * 10 * 20 / 2
    if relief:
        assert len(cut_lengths) == 2 and len(lengths) > 4, lengths
        assert .1 < expected - area < 2, area
    else:
        assert len(lengths) == 4 and not cut_lengths, lengths
        assert abs(area - expected) < .05, area
    return {"case": "90-degree cylinder", "flat_area_mm2": area,
            "cut_lengths_mm": cut_lengths, "feature": evidence}


def _sphere_guide(model, *, equator):
    with sw_part.sketch(model, "Front Plane") as sketch_name:
        axis = sw_part.sketch_line(model, 0, -.020, 0, .020)
        sw_part.set_sketch_construction(axis, True)
        sw_part.sketch_arc(model, 0, 0, .010, 0, 0, .010, 1)
    sw_part.revolve_surface(model, sketch_name, math.pi / 2)
    source, = get_com_member(model, "GetBodies2", 1, False)
    face, = get_com_member(source, "GetFaces")
    vertex = max(get_com_member(source, "GetVertices"),
                 key=lambda item: get_com_member(item, "GetPoint"))
    guide = max(get_com_member(face, "GetEdges"), key=lambda edge:
                abs(sw_part.edge_geometry(edge)["midpoint"][1]) * (-1 if equator else 1))
    guide_geometry = sw_part.edge_geometry(guide)
    feature = sw_part.flatten_surface(model, face, vertex, accuracy_factor=3, guide_edges=guide)
    assert model.ForceRebuild3(False)
    evidence = sw_part.flatten_surface_evidence(feature, model)
    assert evidence["guide_edge_count"] == 1 and evidence["feature_error_code"] == 0, evidence
    definition = get_com_member(feature, "GetDefinition")
    assert definition.AccessSelections(model, sw_part._empty_callout())
    try:
        retained, = get_com_member(definition, "GuideEdges")
        retained_geometry = sw_part.edge_geometry(retained)
        assert math.dist(guide_geometry["midpoint"], retained_geometry["midpoint"]) < 1e-8
    finally:
        definition.ReleaseSelectionAccess()
    patch, = get_com_member(feature, "GetFaces")
    assert get_com_member(get_com_member(patch, "GetSurface"), "IsPlane")
    chords = sorted(math.dist(geometry["start"], geometry["end"]) * 1000
                    for geometry in map(sw_part.edge_geometry, get_com_member(patch, "GetEdges")))
    guide_arc_length_mm = 10 * math.pi / 2
    assert len(chords) == 3 and abs(chords[-1] - guide_arc_length_mm) < .01, chords
    return {"case": "sphere equator guide" if equator else "sphere meridian guide",
            "flat_area_mm2": get_com_member(patch, "GetArea") * 1e6,
            "edge_chords_mm": chords, "feature": evidence}


def main():
    sw, original = _connect_active()
    originals = {_doc_id(doc) for doc in get_com_member(sw, "GetDocuments") or ()}
    try:
        for settings in (None, (True, False), (False, True), (True, True)):
            model = new_document(sw, "part")
            try:
                evidence = (_baseline(model) if settings is None else
                            _advanced(model, mapped=settings[0], relief=settings[1]))
                print(json.dumps(evidence, ensure_ascii=False), flush=True)
            finally:
                if model.SketchManager.ActiveSketch is not None:
                    sw_part.end_sketch(model)
                sw.QuitDoc(_doc_id(model)[0])
        guide_cases = []
        for equator in (True, False):
            model = new_document(sw, "part")
            try:
                case = _sphere_guide(model, equator=equator)
                guide_cases.append(case)
                print(json.dumps(case, ensure_ascii=False), flush=True)
            finally:
                sw.QuitDoc(_doc_id(model)[0])
        equator, meridian = guide_cases
        assert abs(equator["flat_area_mm2"] - meridian["flat_area_mm2"]) > .03, guide_cases
        assert abs(equator["edge_chords_mm"][0] - meridian["edge_chords_mm"][0]) > .2, guide_cases
    finally:
        if original is not None:
            assert activate_model_for_preview(original)
        assert {_doc_id(doc) for doc in get_com_member(sw, "GetDocuments") or ()} == originals


if __name__ == "__main__":
    main()
