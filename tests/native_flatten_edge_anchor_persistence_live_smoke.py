"""Save and reopen a native Surface Flatten anchored on a circular edge."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import sw_part
from scripts.sw_connect import get_com_member, new_document, open_document, save_document
from scripts.sw_native_parametric import _doc_id
from scripts.sw_review import activate_model_for_preview
from scripts.sw_skill_session import _connect_active


def _check_arc_anchor(model, feature, target, radial):
    assert model.ForceRebuild3(False)
    evidence = sw_part.flatten_surface_evidence(feature, model)
    assert evidence["feature_type"] == "FlattenSurface" and evidence["has_anchor_vertex"], evidence
    assert evidence["feature_error_code"] == 0, evidence
    patch, = get_com_member(feature, "GetFaces")
    plane = sw_part.planar_face_geometry(patch)
    alignment = sum(a * b for a, b in zip(plane["normal"], radial))
    surface = get_com_member(patch, "GetSurface")
    closest = get_com_member(surface, "GetClosestPointOn", *target)
    distance = math.dist(target, closest[:3])
    # The triangulated result can offset the tangent plane slightly.
    assert abs(abs(alignment) - 1.0) < 1e-6 and distance < 1e-6, (plane, distance)
    assert abs(plane["area"] * 1e6 - 100 * math.pi) < .05, plane
    return plane["normal"], distance


def _arc_anchor_round_trip(sw):
    normals = []
    with TemporaryDirectory(prefix="sw-flatten-edge-anchor-") as directory:
        for fraction in (.30, .70):
            model = new_document(sw, "part")
            theta = fraction * math.pi / 2
            radial = (math.cos(theta), math.sin(theta), 0.0)
            target = tuple(component * .010 for component in radial)
            path = Path(directory) / f"arc-anchor-{fraction:.2f}.SLDPRT"
            try:
                with sw_part.sketch(model, "Front Plane") as sketch_name:
                    sw_part.sketch_arc(model, 0, 0, .010, 0, 0, .010, 1)
                sw_part.extrude_surface(model, sketch_name, .020)
                source, = get_com_member(model, "GetBodies2", 1, False)
                face, = get_com_member(source, "GetFaces")
                arcs = [edge for edge in get_com_member(face, "GetEdges")
                        if get_com_member(get_com_member(edge, "GetCurve"), "IsCircle")]
                arc = max(arcs, key=lambda edge: sw_part.edge_geometry(edge)["midpoint"][2])
                feature = sw_part.flatten_surface(model, face, arc, accuracy_factor=3, anchor_point=target)
                feature_name = str(get_com_member(feature, "Name"))
                before, before_distance = _check_arc_anchor(model, feature, target, radial)
                assert save_document(model, str(path)) and path.stat().st_size > 0
            finally:
                sw.QuitDoc(_doc_id(model)[0])
            model = open_document(sw, str(path), silent=True, raise_on_error=True)
            try:
                feature = get_com_member(model, "FeatureByName", feature_name)
                after, after_distance = _check_arc_anchor(model, feature, target, radial)
                assert math.dist(before, after) < 1e-8
                assert abs(before_distance - after_distance) < 1e-8
                normals.append(after)
                print(json.dumps({"case": "arc edge anchor", "arc_fraction": fraction,
                                  "tangent_normal": after, "anchor_offset_mm": after_distance * 1000,
                                  "reopened": True}), flush=True)
            finally:
                sw.QuitDoc(_doc_id(model)[0])
    assert abs(sum(a * b for a, b in zip(*normals)) - math.cos(math.pi / 5)) < 1e-6, normals


def main():
    sw, original = _connect_active()
    originals = {_doc_id(doc) for doc in get_com_member(sw, "GetDocuments") or ()}
    try:
        _arc_anchor_round_trip(sw)
    finally:
        if original is not None:
            assert activate_model_for_preview(original)
        assert {_doc_id(doc) for doc in get_com_member(sw, "GetDocuments") or ()} == originals


if __name__ == "__main__":
    main()
