"""Real SolidWorks regression for mutual Surface Trim."""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import sw_part
from scripts.sw_connect import connect_solidworks, get_com_member, new_document, open_document


def _area_mm2(body) -> float:
    return sum(
        float(get_com_member(face, "GetArea"))
        for face in tuple(get_com_member(body, "GetFaces") or ())
    ) * 1e6


def _preview(model, *, submit_faces=None):
    for coordinates in ((-.030, 0, .030, 0), (0, -.020, 0, .020)):
        with sw_part.sketch(model, "Front Plane") as sketch:
            sw_part.sketch_line(model, *coordinates)
        sw_part.extrude_surface(model, sketch, .040)

    bodies = get_com_member(model, "GetBodies2", 1, False)
    last_feature = sw_part._feature_key(sw_part._last_model_feature(model))
    manager = model.FeatureManager
    try:
        for index, body in enumerate(bodies):
            if submit_faces is None:
                selected = sw_part._select_com_object(body, append=bool(index), mark=0)
            else:
                face, = get_com_member(body, "GetFaces")
                selected = sw_part._select_com_object_with_data(
                    model, face, append=bool(index), mark=0,
                )
            if not selected:
                raise RuntimeError("Could not select a mutual trim tool")
        if not manager.PreTrimSurface(True, True, False, False):
            raise RuntimeError("Could not prepare mutual trim preview")
        pieces = [get_com_member(manager, "GetPreTrimmedBodies", body) for body in bodies]
        regions = [sorted(_area_mm2(piece) for piece in group) for group in pieces]
        if submit_faces is not None:
            model.ClearSelection2(True)
            for index, group in enumerate(pieces):
                piece = max(group, key=lambda body: sum(get_com_member(body, "GetBodyBox")[:2]))
                if not sw_part._select_com_object(piece, append=bool(index), mark=0):
                    raise RuntimeError("Could not select a pretrimmed region")
            selection = model.SelectionManager
            count = selection.GetSelectedObjectCount2(-1)
            types = [selection.GetSelectedObjectType3(i, -1) for i in range(1, count + 1)]
            if types != [75, 75]:
                raise RuntimeError(f"Expected two selected surface bodies, got {types}")
            feature = manager.PostTrimSurface(submit_faces)
            print(json.dumps({"sew": submit_faces, "selection_types": types,
                              "created_feature": bool(feature)}))
            if feature:
                raise RuntimeError("A trim feature was returned and needs native result verification")
    finally:
        model.ClearSelection2(True)

    if not model.ForceRebuild3(False):
        raise RuntimeError("Mutual trim preview part failed to rebuild")
    areas = sorted(_area_mm2(body) for body in get_com_member(model, "GetBodies2", 1, False))
    rounded_regions = sorted([round(area, 6) for area in group] for group in regions)
    if (rounded_regions != [[800, 800], [1200, 1200]]
            or [round(area, 6) for area in areas] != [1600, 2400]
            or last_feature != sw_part._feature_key(sw_part._last_model_feature(model))
            or get_com_member(model, "GetPathName")):
        raise RuntimeError(f"Unexpected mutual trim preview: regions={regions}, bodies={areas}")
    print(json.dumps({"regions_mm2": regions, "surface_bodies_mm2": areas, "saved": False}))


def _installed_sample(sw):
    # The official API example supplies the initial body and removal-region picks.
    # https://help.solidworks.com/2024/English/api/sldworksapi/Create_Solid_Body_Surface_Trim_Feature_Example_CSharp.htm
    sample = (Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Documents/SOLIDWORKS/SOLIDWORKS 2025"
              / "samples/tutorial/api/surfacetrimfeature.sldprt")
    tool_points = (
        (-.0446486526100784, .0218350174377093, .0123754341749418),
        (-.00815686270678384, .0415839719953865, .0242402652081068),
    )
    remove_points = (
        (.0059504253577245, .0413800871671199, .0248740287174201),
        (-.037205042299604, .0343527327176432, .0123446167727934),
        (-.0104497983190015, -.0472172176775487, .0233436625590571),
    )
    with TemporaryDirectory(prefix="sw-mutual-trim-") as directory:
        for solid in (False, True):
            path = Path(directory) / f"mutual-trim-{solid}.sldprt"
            copyfile(sample, path)
            model = open_document(sw, str(path), silent=True, raise_on_error=True)
            try:
                bodies = get_com_member(model, "GetBodies2", 1, False)
                assert len(bodies) == 2
                feature = sw_part.trim_surface_standard(
                    model, bodies, remove_points, mutual_trim=True, remove_picked=True,
                    mutual_surface_points=tool_points, target_surfaces=bodies,
                    sew=True, solid_for_trim=solid,
                )
                assert model.ForceRebuild3(False)
                assert get_com_member(feature, "GetTypeName2") == "TrimRefSurface"
                assert get_com_member(feature, "GetErrorCode") == 0
                solids = get_com_member(model, "GetBodies2", 0, False) or ()
                sheets = get_com_member(model, "GetBodies2", 1, False) or ()
                if solid:
                    assert len(solids) == 1 and not sheets
                    volume = get_com_member(solids[0], "GetMassProperties", 1.0)[3] * 1e9
                    assert math.isclose(volume, 152175.222457, abs_tol=.01), volume
                    print(json.dumps({"solid": True, "volume_mm3": volume}))
                else:
                    assert len(sheets) == 1 and not solids, (
                        [_area_mm2(sheet) for sheet in sheets],
                        [get_com_member(body, "GetMassProperties", 1.0)[3] * 1e9 for body in solids],
                    )
                    area = _area_mm2(sheets[0])
                    assert math.isclose(area, 16009.895958, abs_tol=.01), area
                    print(json.dumps({"solid": False, "area_mm2": area}))
                definition = get_com_member(feature, "GetDefinition")
                assert definition.AccessSelections(model, sw_part._empty_callout())
                try:
                    native = sw_part._typed_sldworks_interface(definition, "ISurfaceTrimFeatureData")
                    assert (native.GetType(), native.GetTrimToolsCount(), native.GetPiecesToKeepCount()) == (1, 2, 3)
                finally:
                    definition.ReleaseSelectionAccess()
            finally:
                sw.QuitDoc(get_com_member(model, "GetTitle"))


def main():
    args = sys.argv[1:]
    if args == ["--installed-sample"]:
        sw, original = connect_solidworks(wait_seconds=1)
        try:
            _installed_sample(sw)
        finally:
            if original is not None:
                sw.ActivateDoc2(get_com_member(original, "GetTitle"), False, 0)
        return
    if args not in ([], ["--preview"], ["--submit-face-tools"], ["--submit-face-tools", "--sew"]):
        raise SystemExit("Usage: native_mutual_trim_surface_live_smoke.py [--preview | --submit-face-tools [--sew]]")
    sw, original = connect_solidworks(wait_seconds=1)
    original_title = str(get_com_member(original, "GetTitle")) if original else None
    model = new_document(sw, "part")
    title = str(get_com_member(model, "GetTitle"))
    completed = False
    try:
        if args == ["--preview"]:
            _preview(model)
            return
        if "--submit-face-tools" in args:
            _preview(model, submit_faces="--sew" in args)
            return
        with sw_part.sketch(model, "Front Plane") as first_sketch:
            sw_part.sketch_line(model, -.030, 0.0, .030, 0.0)
        first = sw_part.extrude_surface(model, first_sketch, .040)
        with sw_part.sketch(model, "Front Plane") as second_sketch:
            sw_part.sketch_line(model, 0.0, -.020, 0.0, .020)
        second = sw_part.extrude_surface(model, second_sketch, .040)

        created_bodies = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
        if len(created_bodies) != 2:
            raise RuntimeError(f"surface creation body mismatch: {len(created_bodies)}")
        second_body = min(created_bodies, key=_area_mm2)
        sw_part.move_copy_bodies(
            model, second_body, translation=(0.0, 0.0, .005), copy=False,
        )

        before = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
        before_areas = sorted(_area_mm2(body) for body in before)
        before_boxes = [
            tuple(float(value) for value in get_com_member(body, "GetBodyBox"))
            for body in before
        ]
        if len(before) != 2 or any(
            abs(actual - expected) > 1e-4
            for actual, expected in zip(before_areas, (1600.0, 2400.0))
        ):
            raise RuntimeError(
                f"mutual-trim input mismatch: bodies={len(before)}, areas={before_areas}"
            )
        z_mid = sum((box[2] + box[5]) * .5 for box in before_boxes) / len(before_boxes)

        feature = sw_part.trim_surface_standard(
            model,
            before,
            ((-.015, 0.0, z_mid), (.015, 0.0, z_mid), (0.0, -.010, z_mid)),
            target_surfaces=before,
            mutual_trim=True,
            remove_picked=False,
            split_system=True,
            extend_linearly=False,
            sew=False,
        )
        after = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
        after_areas = sorted(_area_mm2(body) for body in after)
        expected_total_area = 3200.0
        error_code = int(get_com_member(feature, "GetErrorCode"))
        rebuilt = bool(get_com_member(model, "EditRebuild3"))
        if (
            len(after) != 3
            or abs(sum(after_areas) - expected_total_area) > 1e-4
            or error_code != 0
            or not rebuilt
        ):
            raise RuntimeError(
                f"mutual-trim result mismatch: bodies={len(after)}, "
                f"areas={after_areas}, error={error_code}, rebuild={rebuilt}"
            )

        print(json.dumps({
            "status": "ok",
            "input_features": [
                str(get_com_member(first, "Name")),
                str(get_com_member(second, "Name")),
            ],
            "feature": str(get_com_member(feature, "Name")),
            "input_surface_body_count": len(before),
            "input_areas_mm2": before_areas,
            "input_boxes_m": before_boxes,
            "result_surface_body_count": len(after),
            "result_areas_mm2": after_areas,
            "result_total_area_mm2": sum(after_areas),
            "error_code": error_code,
            "rebuild": rebuilt,
            "live_document_title": title,
            "saved": False,
        }, ensure_ascii=False))
        completed = True
    finally:
        if not completed:
            try:
                sw.QuitDoc(title)
            except Exception:
                pass
        if not completed and original_title:
            try:
                sw.ActivateDoc2(original_title, False, 0)
            except Exception:
                pass


if __name__ == "__main__":
    main()
