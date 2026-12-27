"""Diagnostic: promote a verified tangent Fill Surface to curvature continuity."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from native_fill_surface_continuity_live_smoke import (
    _compare_window_seam,
    _cylinder_boundary,
    _cylinder_edge_samples,
    _definition_boundaries,
)
from scripts import sw_part
from scripts.sw_connect import (
    connect_solidworks,
    create_empty_dispatch_variant,
    get_com_member,
    new_document,
    open_document,
)
from tests.native_split_persistence_live_smoke import connect_by_pid


def _read_controls(feature, model):
    data = get_com_member(feature, "GetDefinition")
    if not bool(get_com_member(
        data, "AccessSelections", model, create_empty_dispatch_variant(),
    )):
        raise RuntimeError("could not access Fill Surface selections")
    try:
        boundaries = _definition_boundaries(data)
        controls = tuple(
            int(get_com_member(data, "GetCurvatureControl", boundary))
            for boundary in boundaries
        )
    finally:
        get_com_member(data, "ReleaseSelectionAccess")
    return controls


def inspect_cylinder_fixture(path, process_id):
    """Read a saved cylindrical-window Fill Surface twice without writing the part."""
    sw = connect_by_pid(process_id)
    if get_com_member(sw, "GetDocumentCount"):
        raise RuntimeError("Fixture inspection requires an empty diagnostic session")
    runs = []
    for _ in range(2):
        model = open_document(sw, str(path), read_only=True, silent=True, raise_on_error=True)
        title = get_com_member(model, "GetTitle")
        try:
            fills = []
            feature = get_com_member(model, "FirstFeature")
            while feature is not None:
                if get_com_member(feature, "GetTypeName2") == "FillRefSurface":
                    fills.append(feature)
                feature = get_com_member(feature, "GetNextFeature")
            if len(fills) != 1:
                raise RuntimeError(f"Expected one native Fill Surface feature, found {len(fills)}")
            (feature,) = fills
            if not model.ForceRebuild3(False) or get_com_member(feature, "GetErrorCode") != 0:
                raise RuntimeError("Native Fill Surface failed to rebuild")
            data = get_com_member(feature, "GetDefinition")
            if not data.AccessSelections(model, create_empty_dispatch_variant()):
                raise RuntimeError("Could not access the fixture's Fill Surface boundary")
            try:
                (edge,) = _definition_boundaries(data)
                (support,) = [face for face in get_com_member(edge, "GetTwoAdjacentFaces2") if face is not None]
                samples = _cylinder_edge_samples(edge, support)
                control = int(get_com_member(data, "GetCurvatureControl", edge))
                resolution = int(get_com_member(data, "ResolutionControl"))
            finally:
                data.ReleaseSelectionAccess()
            (patch,) = get_com_member(feature, "GetFaces")
            runs.append({
                "feature": get_com_member(feature, "Name"),
                "control": control,
                "resolution": resolution,
                "patch_area_mm2": get_com_member(patch, "GetArea") * 1e6,
                "seam": _compare_window_seam(patch, samples),
            })
        finally:
            sw.QuitDoc(title)
    print(json.dumps({"fixture": str(path), "runs": runs}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect-fixture", type=Path)
    parser.add_argument("--process-id", type=int)
    args = parser.parse_args()
    if args.inspect_fixture is not None:
        if args.process_id is None:
            parser.error("--inspect-fixture requires --process-id")
        inspect_cylinder_fixture(args.inspect_fixture.resolve(strict=True), args.process_id)
        return
    if args.process_id is not None:
        parser.error("--process-id requires --inspect-fixture")
    sw, original = connect_solidworks(wait_seconds=1)
    original_title = str(get_com_member(original, "GetTitle")) if original else None
    model = new_document(sw, "part")
    title = str(get_com_member(model, "GetTitle"))
    try:
        with sw_part.sketch(model, "Front Plane") as sketch_name:
            sw_part.sketch_circle(model, 0.0, 0.0, .020)
        support = sw_part.extrude_surface(
            model, sketch_name, .025, cap_end=False, knit_result=False,
        )
        surface_bodies = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
        if len(surface_bodies) != 1:
            raise RuntimeError(f"support surface body count mismatch: {len(surface_bodies)}")
        _geometry, direction_face, _boundary_geometry, boundary_edge = (
            _cylinder_boundary(surface_bodies[0])
        )
        feature = sw_part.fill_surface(
            model, boundary_edge, resolution=3,
            contact_types=(1,), direction_faces=(direction_face,),
        )
        before = _read_controls(feature, model)

        data = get_com_member(feature, "GetDefinition")
        if not bool(get_com_member(
            data, "AccessSelections", model, create_empty_dispatch_variant(),
        )):
            raise RuntimeError("could not access Fill Surface selections for edit")
        edit_results = []
        try:
            boundaries = _definition_boundaries(data)
            for boundary in boundaries:
                edit_results.append(bool(get_com_member(
                    data, "SetCurvatureControl", boundary, 2, False,
                )))
            modified = bool(get_com_member(
                # The makepy IFeature wrapper requires a true null Dispatch
                # value here; a VARIANT(VT_DISPATCH, None) cannot be converted
                # by InvokeTypes even though the underlying signature is Object.
                feature, "ModifyDefinition", data, model, None,
            ))
        except Exception:
            try:
                get_com_member(data, "ReleaseSelectionAccess")
            except Exception:
                pass
            raise

        rebuilt = bool(get_com_member(model, "ForceRebuild3", False))
        after = _read_controls(feature, model)
        error_code = int(get_com_member(feature, "GetErrorCode"))
        result = {
            "status": "ok" if (
                all(edit_results) and modified and rebuilt
                and after == (2,) and error_code == 0
            ) else "unsupported",
            "document": title,
            "support_feature": str(get_com_member(support, "Name")),
            "fill_feature": str(get_com_member(feature, "Name")),
            "before": before,
            "set_results": edit_results,
            "modify_definition": modified,
            "after": after,
            "rebuild": rebuilt,
            "error_code": error_code,
            "saved": False,
        }
        print(json.dumps(result, ensure_ascii=False))
        if result["status"] != "ok":
            raise RuntimeError(f"curvature edit did not round-trip: {result}")
    finally:
        sw.QuitDoc(title)
        if original_title:
            sw.ActivateDoc2(original_title, False, 0)


if __name__ == "__main__":
    main()
