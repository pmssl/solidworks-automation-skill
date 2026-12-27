"""Live SolidWorks smoke test for a native profile-and-path boss sweep."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from pywintypes import com_error

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import sw_part
from scripts.sw_connect import connect_solidworks, get_com_member, new_document
from scripts.sw_native_parametric import NativeParametric


def main() -> None:
    sw, original = connect_solidworks(wait_seconds=1)
    original_title = str(get_com_member(original, "GetTitle")) if original else None
    temp_title = None
    try:
        model = new_document(sw, "part")
        temp_title = str(get_com_member(model, "GetTitle"))
        engine = NativeParametric(
            connect=lambda: connect_solidworks(wait_seconds=1),
            part_ops=lambda: sw_part,
        )

        profile = engine.begin(temp_title, "Right Plane")
        profile_token = profile["session_id"]
        engine.circle(profile_token, 0, 0, 3)
        engine.auto_define(profile_token)
        engine.finish(profile_token)

        path = engine.begin(temp_title, "Front Plane")
        path_token = path["session_id"]
        engine.line(path_token, 0, 0, 40, 0)
        engine.auto_define(path_token)
        engine.finish(path_token)

        swept = engine.sweep(path_token, profile["sketch"])
        state = engine.model_state(path_token)
        if swept["solid_body_count"] != 1 or swept["cut"]:
            raise RuntimeError(f"Boss sweep topology mismatch: {swept}")
        if swept["profile_segment_count"] != 1 or swept["path_segment_count"] != 1:
            raise RuntimeError(f"Sweep sketch readback mismatch: {swept}")
        bounds = [float(value) * 1000.0 for value in (model.GetPartBox(True) or ())]
        spans = sorted(abs(bounds[index + 3] - bounds[index]) for index in range(3))
        if len(spans) != 3 or any(abs(actual - expected) > 0.05
                                  for actual, expected in zip(spans, [6.0, 6.0, 40.0])):
            raise RuntimeError(f"Unexpected sweep body size: spans={spans}, bounds={bounds}")
        bodies = model.GetBodies2(0, False) or ()
        mass = list(bodies[0].GetMassProperties(1.0))
        volume_mm3 = float(mass[3]) * 1e9
        expected_volume = math.pi * 3.0 ** 2 * 40.0
        if abs(volume_mm3 - expected_volume) > 0.2:
            raise RuntimeError(
                f"Sweep volume mismatch: {volume_mm3} != {expected_volume} mm^3"
            )
        names = [row["name"] for row in state["features"]]
        if profile["sketch"] not in names or path["sketch"] not in names or swept["feature"] not in names:
            raise RuntimeError(f"Sweep feature tree verification failed: {names}")

        cut_profile = engine.begin(temp_title, "Right Plane")
        cut_profile_token = cut_profile["session_id"]
        engine.circle(cut_profile_token, 0, 0, 1)
        engine.auto_define(cut_profile_token)
        engine.finish(cut_profile_token)
        cut_path = engine.begin(temp_title, "Front Plane")
        cut_path_token = cut_path["session_id"]
        engine.line(cut_path_token, 0, 0, 40, 0)
        engine.auto_define(cut_path_token)
        engine.finish(cut_path_token)
        cut = engine.sweep(cut_path_token, cut_profile["sketch"], cut=True)
        if not cut["cut"] or cut["solid_body_count"] != 1:
            raise RuntimeError(f"Cut sweep topology mismatch: {cut}")
        cut_state = engine.model_state(cut_path_token)
        cut_names = [row["name"] for row in cut_state["features"]]
        if cut_profile["sketch"] not in cut_names or cut_path["sketch"] not in cut_names or cut["feature"] not in cut_names:
            raise RuntimeError(f"Cut sweep feature tree verification failed: {cut_names}")
        cut_bodies = model.GetBodies2(0, False) or ()
        cut_mass = list(cut_bodies[0].GetMassProperties(1.0))
        cut_volume_mm3 = float(cut_mass[3]) * 1e9
        expected_cut_volume = math.pi * (3.0 ** 2 - 1.0 ** 2) * 40.0
        if abs(cut_volume_mm3 - expected_cut_volume) > 0.2:
            raise RuntimeError(
                f"Cut sweep volume mismatch: {cut_volume_mm3} != {expected_cut_volume} mm^3"
            )
        print(json.dumps({
            "status": "ok", "document": temp_title,
            "profile_sketch": profile["sketch"], "path_sketch": path["sketch"],
            "feature": swept["feature"], "feature_type": swept["feature_type"],
            "profile_type_code": swept["profile_type_code"],
            "path_type_code": swept["path_type_code"],
            "twist_control_type": swept["twist_control_type"],
            "solid_body_count": swept["solid_body_count"],
            "spans_mm": spans, "volume_mm3": volume_mm3,
            "cut_feature": cut["feature"], "cut_feature_type": cut["feature_type"],
            "cut_volume_mm3": cut_volume_mm3,
        }, ensure_ascii=False))
    finally:
        if temp_title:
            sw.QuitDoc(temp_title)
        if original_title:
            try:
                sw.ActivateDoc2(original_title, False, 0)
            except Exception:
                pass


def check_coplanar_contours() -> None:
    sw, original = connect_solidworks(wait_seconds=1)
    original_title = get_com_member(original, "GetTitle") if original else None
    cases = (
        ("nested", 0.0, (math.pi * (3**2 - 1**2) * 40,)),
        ("separate", 0.010, (math.pi * 1**2 * 40, math.pi * 3**2 * 40)),
    )
    try:
        for label, offset, expected_volumes in cases:
            model = new_document(sw, "part")
            title = get_com_member(model, "GetTitle")
            try:
                with sw_part.sketch(model, "Right Plane") as profile:
                    sw_part.sketch_circle(model, 0, 0, 0.003)
                    sw_part.sketch_circle(model, offset, 0, 0.001)
                with sw_part.sketch(model, "Front Plane") as path:
                    sw_part.sketch_line(model, 0, 0, 0.040, 0)
                feature = sw_part.sweep_feature(model, profile, path)
                if (feature is None or get_com_member(feature, "GetTypeName2") != "Sweep"
                        or not model.ForceRebuild3(False)
                        or int(get_com_member(feature, "GetErrorCode")) != 0):
                    raise RuntimeError(f"{label} contours failed to create a native Sweep")
                volumes = sorted(
                    get_com_member(body, "GetMassProperties", 1.0)[3] * 1e9
                    for body in (get_com_member(model, "GetBodies2", 0, False) or ())
                )
                if len(volumes) != len(expected_volumes) or any(
                    abs(actual - expected) > 0.05
                    for actual, expected in zip(volumes, expected_volumes)
                ):
                    raise RuntimeError(f"{label} contours produced unexpected volumes: {volumes}")
                print(json.dumps({"contours": label, "volumes_mm3": volumes}))
            finally:
                sw.QuitDoc(title)
    finally:
        if original_title:
            sw.ActivateDoc2(original_title, False, 0)


def check_independent_profiles(*, mode="boss") -> None:
    surface = mode in ("surface", "legacy-surface")
    cut = mode in ("cut", "legacy-cut")
    legacy = mode.startswith("legacy-")
    # swFeatureNameID_e values in the SW2025 type library.
    definition_id = {"boss": 17, "cut": 18, "surface": 62}[mode.removeprefix("legacy-")]
    expected_type = {17: "Sweep", 18: "SweepCut", 62: "SweepRefSurface"}[definition_id]
    sw, original = connect_solidworks(wait_seconds=1)
    original_title = get_com_member(original, "GetTitle") if original else None
    cases = (
        ("single", (0,), "StartSection", 3, 40),
        ("forward", (0, 1), "MidSection", 1, 20),
        ("reverse", (1, 0), "StartSection", 3, 40),
    )
    if not legacy:
        cases += (("array", (0,), None, None, None),)
    try:
        for case, order, expected_profile, radius_mm, length_mm in cases:
            model = new_document(sw, "part")
            title = get_com_member(model, "GetTitle")
            try:
                stock_volume = 0.0
                if cut:
                    with sw_part.sketch(model, "Front Plane") as stock:
                        sw_part.sketch_rectangle(model, .020, 0, .060, .020)
                    sw_part.extrude_boss_midplane(model, stock, .020)
                    stock_body, = get_com_member(model, "GetBodies2", 0, False)
                    stock_volume = get_com_member(stock_body, "GetMassProperties", 1.0)[3] * 1e9
                    assert math.isclose(stock_volume, 24000, abs_tol=.001), stock_volume
                offset = sw_part.offset_plane(model, "Right Plane", .020)
                sections = []
                for plane, radius, name in (("Right Plane", .003, "StartSection"),
                                            (offset.Name, .001, "MidSection")):
                    with sw_part.sketch(model, plane) as sketch:
                        sw_part.sketch_circle(model, 0, 0, radius)
                    section = model.FeatureByName(sketch)
                    section.Name = name
                    sections.append(section)
                with sw_part.sketch(model, "Front Plane") as path:
                    sw_part.sketch_line(model, 0, 0, .040, 0)
                path_feature = model.FeatureByName(path)
                path_feature.Name = "SweepPath"
                model.ClearSelection2(True)
                for index, section_index in enumerate(order):
                    assert sw_part._select_com_object(sections[section_index], append=bool(index), mark=1)
                assert sw_part._select_com_object(path_feature, append=True, mark=4)
                assert model.SelectionManager.GetSelectedObjectCount2(1) == len(order)
                manager = sw_part._typed_sldworks_feature_manager(model.FeatureManager)
                if legacy and surface:
                    feature = manager.InsertSweepSurface3(
                        True, 0, False, False, 0, 0, 0, False, True,
                        0.0, True, False, 0.0, 0,
                    )
                elif legacy and cut:
                    feature = manager.InsertCutSwept5(
                        False, False, 0, False, False, 0, 0,
                        False, 0.0, 0.0, 0, 0, True, True,
                        0.0, True, False, False, False, False, 0.0, 0,
                    )
                else:
                    definition = manager.CreateDefinition(definition_id)
                    data = sw_part._typed_sldworks_interface(definition, "ISweepFeatureData")
                    if case == "array":
                        try:
                            data.Profile = sw_part._dispatch_array(sections)
                        except com_error as error:
                            if error.hresult != -2147352571:  # DISP_E_TYPEMISMATCH
                                raise
                            print(json.dumps({"case": case, "profile_array_hresult": error.hresult}))
                        else:
                            raise RuntimeError("SweepFeatureData accepted the profile array; verify its geometry")
                        continue
                    feature = manager.CreateFeature(data)
                actual_type = get_com_member(feature, "GetTypeName2")
                assert actual_type == expected_type, (case, expected_type, actual_type)
                assert model.ForceRebuild3(False) and get_com_member(feature, "GetErrorCode") == 0
                parents = {parent.Name for parent in get_com_member(feature, "GetParents")}
                profile_parents = parents & {"StartSection", "MidSection"}
                assert profile_parents == {expected_profile} and "SweepPath" in parents, parents
                body, = get_com_member(model, "GetBodies2", 1 if surface else 0, False)
                if surface:
                    area = sum(get_com_member(face, "GetArea") for face in get_com_member(body, "GetFaces")) * 1e6
                    assert math.isclose(area, 2 * math.pi * radius_mm * length_mm, abs_tol=.001), area
                    geometry = {"area_mm2": area}
                else:
                    volume = get_com_member(body, "GetMassProperties", 1.0)[3] * 1e9
                    swept_volume = stock_volume - volume if cut else volume
                    assert math.isclose(swept_volume, math.pi * radius_mm**2 * length_mm, abs_tol=.001), swept_volume
                    geometry = {"removed_mm3" if cut else "volume_mm3": swept_volume}
                print(json.dumps({"case": case, "profile_parents": sorted(profile_parents), **geometry}))
            finally:
                sw.QuitDoc(title)
    finally:
        if original_title:
            sw.ActivateDoc2(original_title, False, 0)


if __name__ == "__main__":
    if sys.argv[1:] == ["--independent-profiles"]:
        check_independent_profiles()
    elif sys.argv[1:] == ["--surface-independent-profiles"]:
        check_independent_profiles(mode="surface")
    elif sys.argv[1:] == ["--legacy-surface-independent-profiles"]:
        check_independent_profiles(mode="legacy-surface")
    elif sys.argv[1:] == ["--cut-independent-profiles"]:
        check_independent_profiles(mode="cut")
    elif sys.argv[1:] == ["--legacy-cut-independent-profiles"]:
        check_independent_profiles(mode="legacy-cut")
    else:
        main()
        check_coplanar_contours()
