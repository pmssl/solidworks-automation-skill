"""Real SolidWorks regression for tangent/curvature Fill Surface boundaries."""

from __future__ import annotations

import json
import math
import struct
import sys
from pathlib import Path

from win32com.client import gencache

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import sw_part
from scripts.sw_connect import (
    connect_solidworks,
    create_empty_dispatch_variant,
    get_com_member,
    new_document,
)
from scripts.sw_document_data import update_dimension_mm
from scripts.sw_native_parametric import NativeParametric


def _cylinder_boundary(surface_body):
    faces = tuple(get_com_member(surface_body, "GetFaces") or ())
    cylinders = []
    for face in faces:
        try:
            cylinders.append((sw_part.cylindrical_face_geometry(face), face))
        except (TypeError, ValueError, RuntimeError):
            continue
    if len(cylinders) != 1:
        raise RuntimeError(f"expected one cylindrical face, found {len(cylinders)}")
    cylinder_geometry, cylinder_face = cylinders[0]

    edges = tuple(get_com_member(surface_body, "GetEdges") or ())
    circles = []
    for edge in edges:
        try:
            circles.append((sw_part.circular_edge_geometry(edge), edge))
        except (TypeError, ValueError, RuntimeError):
            continue
    if len(circles) != 2:
        raise RuntimeError(f"expected two circular boundaries, found {len(circles)}")
    circles.sort(key=lambda item: item[0]["center"])
    boundary_geometry, boundary_edge = circles[-1]
    return cylinder_geometry, cylinder_face, boundary_geometry, boundary_edge


def _open_box_boundaries(surface_body, top_z=.010):
    result = []
    for edge in tuple(get_com_member(surface_body, "GetEdges") or ()):
        try:
            geometry = sw_part.edge_geometry(edge)
        except (TypeError, ValueError, RuntimeError):
            continue
        if abs(geometry["midpoint"][2] - top_z) > 1e-8:
            continue
        adjacent = tuple(
            face for face in
            tuple(get_com_member(edge, "GetTwoAdjacentFaces2") or ())
            if face is not None
        )
        if len(adjacent) != 1:
            raise RuntimeError(
                f"open-box boundary should have one adjacent face, found {len(adjacent)}"
            )
        sw_part.planar_face_geometry(adjacent[0])
        result.append((geometry, edge, adjacent[0]))
    result.sort(key=lambda item: item[0]["midpoint"])
    if len(result) != 4:
        raise RuntimeError(f"expected four top opening edges, found {len(result)}")
    return tuple(item[1] for item in result), tuple(item[2] for item in result)


def _definition_boundaries(data):
    """Return boundary proxies owned by the feature definition itself."""
    module = gencache.EnsureModule(
        "{83A33D31-27C5-11CE-BFD4-00400513BB57}", 0, 33, 0,
    )
    typed = module.IFillSurfaceFeatureData(data._oleobj_)
    result = typed.GetPatchBoundary()
    entities = result[0] if isinstance(result, tuple) and len(result) == 2 else result
    entities = tuple(entities) if isinstance(entities, (tuple, list)) else (entities,)
    if not entities or any(entity is None for entity in entities):
        raise RuntimeError(f"unexpected Fill Surface boundary result: {result!r}")
    return entities


def _cylinder_window(model, *, profile=None):
    """Open a projected patch in the sidewall of a native cylinder."""
    if profile is None:
        with sw_part.sketch(model, "Front Plane") as profile:
            sw_part.sketch_circle(model, 0.0, 0.0, .020)
    sw_part.extrude_boss_midplane(model, profile, .030)
    cylinder, = sw_part.find_cylindrical_faces(model)
    plane = sw_part.offset_plane(model, "Top Plane", .030)
    with sw_part.sketch(model, plane.Name) as outline:
        sw_part.sketch_circle(model, 0.0, 0.0, .004)
    model.ClearSelection2(True)
    try:
        sketch_feature = get_com_member(model, "FeatureByName", outline)
        if not sw_part._select_com_object(sketch_feature, append=False, mark=4):
            raise RuntimeError("could not select the projected sketch")
        if not sw_part._select_com_object_with_data(model, cylinder, append=True, mark=1):
            raise RuntimeError("could not select the cylinder for split line")
        model.InsertSplitLineProject(True, False)
        if get_com_member(sw_part._last_model_feature(model), "GetTypeName2") != "PLine":
            raise RuntimeError("the projected split line was not created")
    finally:
        model.ClearSelection2(True)

    split_faces = sorted(sw_part.find_cylindrical_faces(model),
                         key=lambda face: get_com_member(face, "GetArea"))
    if len(split_faces) != 3:
        raise RuntimeError("expected two projected patches and the rest of the sidewall")
    patch_area = get_com_member(split_faces[0], "GetArea") * 1e6
    if not 50.0 < patch_area < 52.0:
        raise RuntimeError(f"unexpected original cylinder patch area: {patch_area} mm²")
    sw_part.delete_faces(model, split_faces[0], mode="delete")
    sheet, = get_com_member(model, "GetBodies2", 1, False)
    openings = []
    for edge in get_com_member(sheet, "GetEdges"):
        adjacent = [face for face in get_com_member(edge, "GetTwoAdjacentFaces2")
                    if face is not None]
        if len(adjacent) == 1:
            openings.append((edge, adjacent[0]))
    if len(openings) != 1:
        raise RuntimeError(f"expected one free edge in the cylinder, got {len(openings)}")
    edge, face = openings[0]
    sw_part.cylindrical_face_geometry(face)
    return edge, face, patch_area


def _dot(first, second):
    return sum(a * b for a, b in zip(first, second))


def _surface_sample(surface, point, directions, *, normal_hint=None):
    closest = get_com_member(surface, "GetClosestPointOn", *point)
    if len(closest) != 5:
        raise RuntimeError("unexpected closest point output")
    values = get_com_member(surface, "Evaluate", *closest[3:5], 2, 2)
    if len(values) != 30 or not all(math.isfinite(value) for value in values):
        raise RuntimeError("unexpected surface evaluator output")
    # Evaluate(2, 2) orders vectors by increasing u derivative, then v derivative.
    du, duu, dv, duv, dvv = (values[index:index + 3] for index in (3, 6, 9, 12, 18))
    normal = values[-3:]
    normal_length = math.hypot(*normal)
    if normal_length == 0:
        raise RuntimeError("surface evaluation returned a zero normal")
    normal = tuple(value / normal_length for value in normal)
    if normal_hint is not None and _dot(normal, normal_hint) < 0:
        normal = tuple(-value for value in normal)
    e, f, g = _dot(du, du), _dot(du, dv), _dot(dv, dv)
    determinant = e * g - f * f
    if determinant <= 0:
        raise RuntimeError("surface metric is singular at the edge sample")
    l, m, n = (_dot(vector, normal) for vector in (duu, duv, dvv))
    mean = (e * n - 2 * f * m + g * l) / (2 * determinant)
    gaussian = (l * n - m * m) / determinant
    difference = math.sqrt(max(0.0, mean * mean - gaussian))
    directional_curvatures = []
    for direction in directions:
        # Project a common model-space direction to the local tangent plane
        # and express it in the surface basis before evaluating II / I.
        along_u, along_v = _dot(direction, du), _dot(direction, dv)
        u = (g * along_u - f * along_v) / determinant
        v = (e * along_v - f * along_u) / determinant
        directional_curvatures.append(
            (l * u * u + 2 * m * u * v + n * v * v) / (u * along_u + v * along_v)
        )
    return values[:3], normal, (mean - difference, mean + difference), directional_curvatures


def _cylinder_edge_samples(edge, face, *, diameter_mm=40.0):
    cylinder_curvature = 2000.0 / diameter_mm
    parameters = get_com_member(edge, "GetCurveParams3")
    start = get_com_member(parameters, "UMinValue")
    end = get_com_member(parameters, "UMaxValue")
    surface = get_com_member(face, "GetSurface")
    samples = []
    for index in range(8):
        parameter = start + (end - start) * (index + 0.5) / 8
        result = get_com_member(edge, "Evaluate2", parameter, 0)
        if len(result) != 4 or struct.unpack("<i", struct.pack("<d", result[3])[:4])[0] != 1:
            raise RuntimeError("cylinder edge point evaluation failed")
        x, y, _ = result[:3]
        radius = math.hypot(x, y)
        directions = ((0., 0., 1.), (-y / radius, x / radius, 0.), (-y / radius, x / radius, 1.))
        position, normal, curvatures, directional = _surface_sample(surface, result[:3], directions)
        magnitudes = sorted(abs(value) for value in curvatures)
        if (math.dist(position, result[:3]) > 1e-7
                or abs(radius * 2000.0 - diameter_mm) > 0.001
                or abs(magnitudes[0]) > 0.01 or abs(magnitudes[1] - cylinder_curvature) > 0.01
                or any(abs(abs(actual) - expected) > 0.01
                       for actual, expected in zip(directional, (0., cylinder_curvature, cylinder_curvature / 2)))):
            raise RuntimeError(f"unexpected Ø{diameter_mm:g} mm cylinder baseline: {curvatures}")
        samples.append((position, normal, curvatures, directions, directional))
    return samples


def _compare_window_seam(patch, samples):
    surface = get_com_member(patch, "GetSurface")
    gaps, angles, curvature_deltas, directional_deltas = [], [], [], []
    for point, normal, curvatures, directions, directional in samples:
        patch_point, patch_normal, patch_curvatures, patch_directional = _surface_sample(
            surface, point, directions, normal_hint=normal,
        )
        gaps.append(math.dist(point, patch_point))
        cosine = min(1.0, max(-1.0, _dot(normal, patch_normal)))
        angles.append(math.degrees(math.acos(cosine)))
        curvature_deltas.extend(abs(a - b) for a, b in zip(curvatures, patch_curvatures))
        directional_deltas.append([abs(a - b) for a, b in zip(directional, patch_directional)])
    return {
        "sample_count": len(samples), "max_gap_mm": max(gaps) * 1000,
        "max_normal_angle_deg": max(angles), "max_principal_curvature_delta_per_m": max(curvature_deltas),
        "max_directional_curvature_deltas_per_m": dict(zip(
            ("axial", "circumferential", "diagonal"), map(max, zip(*directional_deltas)),
        )),
    }


def check_cylinder_window(model, contact_type, *, optimize):
    edge, face, original_area = _cylinder_window(model)
    samples = _cylinder_edge_samples(edge, face)
    try:
        feature = sw_part.fill_surface(
            model, edge, resolution=3, optimize=optimize,
            contact_types=(contact_type,), direction_faces=(face,),
        )
    except RuntimeError as error:
        feature = sw_part._last_model_feature(model)
        if get_com_member(feature, "GetTypeName2") != "FillRefSurface":
            raise
        creation_error = str(error)
    else:
        creation_error = None
    rebuilt = bool(model.ForceRebuild3(False))
    error_code = int(get_com_member(feature, "GetErrorCode"))
    patch, = get_com_member(feature, "GetFaces")
    patch_area = get_com_member(patch, "GetArea") * 1e6
    seam = _compare_window_seam(patch, samples)
    definition = get_com_member(feature, "GetDefinition")
    if not get_com_member(definition, "AccessSelections", model, create_empty_dispatch_variant()):
        raise RuntimeError("could not read the window fill definition")
    try:
        controls = [int(get_com_member(definition, "GetCurvatureControl", boundary))
                    for boundary in _definition_boundaries(definition)]
    finally:
        definition.ReleaseSelectionAccess()
    result = {
        "requested_control": contact_type, "controls": controls, "optimize": optimize,
        "original_area_mm2": original_area, "patch_area_mm2": patch_area,
        "feature_type": get_com_member(feature, "GetTypeName2"),
        "rebuild": rebuilt, "error_code": error_code, "creation_error": creation_error,
        "seam": seam,
    }
    print(json.dumps(result, ensure_ascii=False))
    # The tangent case is the existing feature-data control. Use the tighter
    # geometric limits when evaluating the curvature request.
    curvature_mismatch = contact_type == 2 and (
        seam["max_normal_angle_deg"] > 0.1 or seam["max_principal_curvature_delta_per_m"] > 0.5
        or max(seam["max_directional_curvature_deltas_per_m"].values()) > 0.5
    )
    if (creation_error or not rebuilt or error_code != 0 or controls != [contact_type]
            or result["feature_type"] != "FillRefSurface" or abs(patch_area - original_area) > 0.1
            or seam["max_gap_mm"] > 0.001 or curvature_mismatch):
        raise RuntimeError(f"cylinder-window fill did not meet acceptance: {result}")


def check_cylinder_window_rebuild(sw, model, title, contact_type):
    engine = NativeParametric(connect=lambda: (sw, model), part_ops=lambda: sw_part)
    profile = engine.begin(title, "Front Plane")
    token = profile["session_id"]
    engine.circle(token, 0, 0, 20)
    parameter = engine.radial_dimension(token, 0, "diameter", 40)["parameter"]
    engine.auto_define(token)
    engine.finish(token)
    edge, face, _ = _cylinder_window(model, profile=profile["sketch"])
    try:
        feature = sw_part.fill_surface(
            model, edge, resolution=3, contact_types=(contact_type,), direction_faces=(face,),
        )
    except RuntimeError as error:
        if contact_type != 2 or "could not verify" not in str(error):
            raise
        feature = sw_part._last_model_feature(model)
    assert get_com_member(feature, "GetTypeName2") == "FillRefSurface"
    name = get_com_member(feature, "Name")
    parents = {parent.Name for parent in get_com_member(feature, "GetParents")}
    rows = []
    for index, diameter in enumerate((40.0, 50.0, 36.0, 40.0)):
        if index:
            update_dimension_mm(model, parameter, diameter, rebuild=False)
        assert math.isclose(model.Parameter(parameter).SystemValue * 1000, diameter, abs_tol=1e-6)
        assert model.ForceRebuild3(False)
        feature = model.FeatureByName(name)
        assert get_com_member(feature, "GetErrorCode") == 0
        assert {parent.Name for parent in get_com_member(feature, "GetParents")} == parents
        definition = get_com_member(feature, "GetDefinition")
        assert definition.AccessSelections(model, create_empty_dispatch_variant())
        try:
            edge, = _definition_boundaries(definition)
            face, = (item for item in get_com_member(edge, "GetTwoAdjacentFaces2") if item is not None)
            samples = _cylinder_edge_samples(edge, face, diameter_mm=diameter)
            readback = get_com_member(definition, "GetCurvatureControl", edge)
        finally:
            definition.ReleaseSelectionAccess()
        patch, = get_com_member(feature, "GetFaces")
        seam = _compare_window_seam(patch, samples)
        row = {"diameter_mm": diameter, "requested_control": contact_type,
               "control": readback, **seam}
        print(json.dumps(row, ensure_ascii=False), flush=True)
        rows.append(row)
    assert all(row["max_gap_mm"] < 0.001 for row in rows), rows
    assert math.isclose(rows[0]["max_principal_curvature_delta_per_m"],
                        rows[-1]["max_principal_curvature_delta_per_m"], abs_tol=1e-5), rows
    if any(row["control"] != contact_type for row in rows):
        raise RuntimeError("Fill Surface did not retain the requested native control after rebuild")


def check_untrim_cylinder_hole(model):
    edge, face, _ = _cylinder_window(model)
    samples = _cylinder_edge_samples(edge, face)
    feature = sw_part.untrim_surface_holes(model, face)
    assert model.ForceRebuild3(False) and get_com_member(feature, "GetErrorCode") == 0
    sheet, = get_com_member(model, "GetBodies2", 1, False)
    faces = get_com_member(sheet, "GetFaces")
    area = sum(get_com_member(item, "GetArea") for item in faces) * 1e6
    expected_area = 2 * math.pi * 20 * (30 + 20)
    free_edges = [edge for edge in get_com_member(sheet, "GetEdges") if sum(
        adjacent is not None for adjacent in get_com_member(edge, "GetTwoAdjacentFaces2")
    ) == 1]
    assert not free_edges and math.isclose(area, expected_area, abs_tol=.005), area
    cylinders = [item for item in faces if get_com_member(get_com_member(item, "GetSurface"), "IsCylinder")]
    assert cylinders
    for cylinder in cylinders:
        seam = _compare_window_seam(cylinder, samples)
        assert seam["max_gap_mm"] < 1e-6 and seam["max_normal_angle_deg"] < 1e-4, seam
        assert seam["max_principal_curvature_delta_per_m"] < 1e-5, seam
    print(json.dumps({"feature": "UnTrimRefSurf", "closed_shell_area_mm2": area,
                      "free_edges": len(free_edges), "seam": seam}, ensure_ascii=False))


def main():
    contact_type = 2 if "--curvature" in sys.argv else 1
    use_open_box = contact_type == 2 and "--cylinder" not in sys.argv
    sw, original = connect_solidworks(wait_seconds=1)
    original_title = str(get_com_member(original, "GetTitle")) if original else None
    model = new_document(sw, "part")
    title = str(get_com_member(model, "GetTitle"))
    try:
        if "--untrim-holes" in sys.argv:
            check_untrim_cylinder_hole(model)
            return
        if "--cylinder-window-rebuild" in sys.argv:
            check_cylinder_window_rebuild(sw, model, title, contact_type)
            return
        if "--cylinder-window" in sys.argv:
            check_cylinder_window(model, contact_type, optimize="--no-optimize" not in sys.argv)
            return
        with sw_part.sketch(model, "Front Plane") as sketch_name:
            if use_open_box:
                sw_part.sketch_rectangle(model, 0.0, 0.0, .040, .030)
            else:
                sw_part.sketch_circle(model, 0.0, 0.0, .020)
        if use_open_box:
            sw_part.extrude_boss_midplane(model, sketch_name, .020)
            top_faces = sw_part.find_planar_faces(
                model, center=(0.0, 0.0, .010), tolerance=1e-8,
            )
            if len(top_faces) != 1:
                raise RuntimeError(f"top face resolution mismatch: {len(top_faces)}")
            support = sw_part.delete_faces(model, top_faces[0], mode="delete")
        else:
            support = sw_part.extrude_surface(
                model, sketch_name, .025, cap_end=False, knit_result=False,
            )
        before_bodies = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
        if len(before_bodies) != 1:
            raise RuntimeError(f"support surface body count mismatch: {len(before_bodies)}")
        if use_open_box:
            boundary_edges, direction_faces = _open_box_boundaries(before_bodies[0])
            boundaries = tuple(sw_part.edge_geometry(edge) for edge in boundary_edges)
            support_kind = "open_box"
            expected_support_area = 4000.0
        else:
            _support_geometry, direction_face, boundary, boundary_edge = (
                _cylinder_boundary(before_bodies[0])
            )
            boundary_edges = (boundary_edge,)
            direction_faces = (direction_face,)
            boundaries = (boundary,)
            support_kind = "cylinder"
            expected_support_area = 2.0 * math.pi * 20.0 * 25.0
        feature = sw_part.fill_surface(
            model,
            boundary_edges,
            resolution=3,
            contact_types=(contact_type,) * len(boundary_edges),
            direction_faces=direction_faces,
        )

        data = get_com_member(feature, "GetDefinition")
        resolution = int(get_com_member(data, "ResolutionControl"))
        accessed = bool(get_com_member(
            data, "AccessSelections", model, create_empty_dispatch_variant(),
        ))
        if not accessed:
            raise RuntimeError("could not access Fill Surface selections")
        try:
            boundary_count = int(get_com_member(data, "GetPatchBoundaryCount"))
            constraint_count = int(get_com_member(data, "GetConstraintCurvesCount"))
            # The API explicitly requires an entity returned by GetPatchBoundary;
            # a pre-feature Edge proxy can return -1 even for a valid feature.
            definition_boundaries = _definition_boundaries(data)
            actual_contacts = tuple(int(get_com_member(
                data, "GetCurvatureControl", definition_boundary,
            )) for definition_boundary in definition_boundaries)
        finally:
            get_com_member(data, "ReleaseSelectionAccess")

        surface_bodies = tuple(get_com_member(model, "GetBodies2", 1, False) or ())
        areas_mm2 = [
            sum(float(get_com_member(face, "GetArea"))
                for face in tuple(get_com_member(body, "GetFaces") or ())) * 1e6
            for body in surface_bodies
        ]
        error_code = int(get_com_member(feature, "GetErrorCode"))
        rebuilt = bool(model.ForceRebuild3(False))
        if (
            resolution != 3
            or boundary_count != len(boundary_edges)
            or constraint_count != 0
            or actual_contacts != (contact_type,) * len(boundary_edges)
            or error_code != 0
            or not rebuilt
            or len(surface_bodies) < 1
            or sum(areas_mm2) <= expected_support_area + 1.0
        ):
            raise RuntimeError(
                "Fill Surface continuity verification failed: "
                f"resolution={resolution}, boundaries={boundary_count}, "
                f"constraints={constraint_count}, contacts={actual_contacts}, "
                f"bodies={len(surface_bodies)}, areas={areas_mm2}, "
                f"error={error_code}, rebuild={rebuilt}"
            )

        print(json.dumps({
            "status": "ok",
            "support_feature": str(get_com_member(support, "Name")),
            "feature": str(get_com_member(feature, "Name")),
            "contact_type": contact_type,
            "contact_types": actual_contacts,
            "resolution": resolution,
            "boundary_count": boundary_count,
            "constraint_count": constraint_count,
            "surface_body_count": len(surface_bodies),
            "surface_area_mm2": areas_mm2,
            "support_kind": support_kind,
            "support_area_mm2": expected_support_area,
            "boundary_count_expected": len(boundary_edges),
            "boundary_geometry": boundaries,
            "error_code": error_code,
            "rebuild": rebuilt,
            "live_document_title": title,
            "saved": False,
        }, ensure_ascii=False))
    finally:
        sw.QuitDoc(title)
        if original_title:
            sw.ActivateDoc2(original_title, False, 0)


if __name__ == "__main__":
    main()
