"""Build and verify the drawing as a native SolidWorks part."""

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import sw_part as part
from scripts.sw_connect import get_com_member as read, mm, create_empty_dispatch_variant
from scripts.sw_native_parametric import _exact_sketch_creation, _no_dimension_popup, _sketch_geometry, _sketch_status
from scripts.sw_review import collect_geometry_measurements, run_review, set_standard_view
from scripts.sw_part_progress import Step, run_build
from scripts.sw_skill_session import write_state

OUTPUT = ROOT / "output"
TARGET = OUTPUT / "bracket_from_drawing.SLDPRT"


def origin(model, mark):
    for name in ("Point1@Origin", "点1@原点", ""):
        if model.Extension.SelectByID2(
            name, "EXTSKETCHPOINT", 0, 0, 0, False, mark,
            create_empty_dispatch_variant(), 0,
        ):
            return
    raise RuntimeError("Could not select the sketch origin")


def dimension(model, entities, position, name, value, method="AddDimension2"):
    model.ClearSelection2(True)
    for index, entity in enumerate(entities):
        if not part._select_com_object(entity, append=index > 0):
            raise RuntimeError(f"Cannot select geometry for {name}")
    point = tuple(map(mm, position))
    display = getattr(model, method)(*point)
    model.ClearSelection2(True)
    if display is None:
        raise RuntimeError(f"Missing dimension {name}")
    dim = display.GetDimension2(0)
    if int(dim.DrivenState) != 2 or abs(float(dim.SystemValue) * 1000 - value) > .001:
        raise RuntimeError(f"Invalid driving dimension {name}: {dim.SystemValue}")
    dim.Name = name
    return dim


def line(model, start, end):
    return part.sketch_line(model, *map(mm, (*start, *end)))


def circle(model, x, y, radius):
    return part.sketch_circle(model, mm(x), mm(y), mm(radius))


def point(entity, suffix):
    return read(entity, "Get" + suffix + "Point2")


def relate(model, kind, *entities):
    part.add_sketch_relation_direct(model, entities, kind)


def polygon_relations(model, segments):
    for index, segment in enumerate(segments):
        next_segment = segments[(index + 1) % len(segments)]
        end, start = point(segment, "End"), point(next_segment, "Start")
        if read(end, "GetID") != read(start, "GetID"):
            relate(model, 9, end, start)


def base_profile(model):
    # Top sketch XY maps to model X,-Z.
    segments = part.sketch_corner_rectangle(model, mm(-41), 0, mm(41), mm(38))
    for segment in segments:
        a, b = point(segment, "Start"), point(segment, "End")
        dx, dy = abs(a.X - b.X), abs(a.Y - b.Y)
        if dx > dy and min(a.Y, b.Y) < .001:
            dimension(model, [segment], (0, -8, 0), "BaseWidth", 82)
        if dy > dx and max(a.X, b.X) > 0:
            dimension(model, [segment], (50, 19, 0), "BaseDepth", 38)


def upright_profile(model):
    d = (41, -48)
    distance_sq = sum(v*v for v in d)
    a = 19**2 / distance_sq
    b = 19 * math.sqrt(distance_sq - 19**2) / distance_sq
    right = (a*d[0] - b*d[1], 58 + a*d[1] + b*d[0])
    left = (-right[0], right[1])
    with _exact_sketch_creation(model.SketchManager):
        ls = line(model, (-41, 10), left)
        arc = part.sketch_arc(model, 0, mm(58), *map(mm, (*left, *right)), -1)
        rs = line(model, right, (41, 10))
        bottom = line(model, (41, 10), (-41, 10))
    polygon_relations(model, (ls, arc, rs, bottom))
    relate(model, 4, bottom)
    relate(model, 6, ls, arc)
    relate(model, 6, rs, arc)
    dimension(model, [bottom], (0, 2, -28), "UprightWidth", 82)
    dimension(model, [arc], (28, 76, -28), "CrownRadius", 19)


def rib_profile(model):
    # Right sketch XY maps to model -Z,Y.
    with _exact_sketch_creation(model.SketchManager):
        bottom = line(model, (0, 10), (28, 10))
        back = line(model, (28, 10), (28, 40))
        slope = line(model, (28, 40), (0, 10))
    polygon_relations(model, (bottom, back, slope))
    relate(model, 4, bottom)
    relate(model, 5, back)
    dimension(model, [bottom], (0, 1, -14), "RibRun", 28)
    dimension(model, [back], (0, 25, -35), "RibHeight", 30)


def circular_profile(centers, diameter, position):
    def draw(model):
        with _exact_sketch_creation(model.SketchManager):
            circles = [circle(model, x, y, diameter / 2) for x, y in centers]
        dimension(model, circles[:1], position, "Diameter", diameter)
        if len(circles) == 2:
            relate(model, 14, *circles)
            left, right = [point(item, "Center") for item in circles]
            relate(model, 25, left, right)
            dimension(model, [left, right], (0, 10, -2),
                      "HolePitch", 54, "AddHorizontalDimension2")
    return draw


def same_geometry(first, second):
    def equivalent(left, right):
        if left.keys() != right.keys():
            return False
        for key, a in left.items():
            b = right[key]
            if isinstance(a, (list, tuple)):
                if math.dist(a, b) > .005:
                    return False
            elif isinstance(a, float):
                if abs(a-b) > .005:
                    return False
            elif a != b:
                return False
        return True
    return len(first) == len(second) and all(map(equivalent, first, second))


def dimension_evidence(feature):
    result = {}
    display = read(feature, "GetFirstDisplayDimension")
    while display is not None:
        dim = display.GetDimension2(0)
        if int(dim.DrivenState) == 2 and str(dim.FullName).split('@')[1] == str(feature.Name):
            result[str(dim.Name)] = round(float(dim.SystemValue) * 1000, 6)
        display = read(feature, "GetNextDisplayDimension", display)
    return result


def build_sketch(sw, model, plane, name, draw):
    part.start_sketch(model, plane)
    active = model.SketchManager.ActiveSketch
    before = _sketch_geometry(active)
    if before:
        raise RuntimeError("Expected a new blank sketch")
    with _no_dimension_popup(sw):
        draw(model)
        initial = _sketch_geometry(active)
        if not _sketch_status(active)["fully_defined"]:
            model.ClearSelection2(True)
            origin(model, 2 | 4)
            null = create_empty_dispatch_variant()
            model.SketchManager.FullyDefineSketch(
                True, True, 2 | 4 | 512, True, 1, null, 1, null, 1, 1
            )
            model.ClearSelection2(True)
    status = _sketch_status(active)
    final = _sketch_geometry(active)
    if not status["fully_defined"] or not same_geometry(initial, final):
        raise RuntimeError(f"{name}: {status} geometry {initial} -> {final}")
    ref = part.end_sketch(model)
    return ref.feature if ref.feature is not None else part._feature_object(model, ref.name)


def reverse_in_direction(normal, vector):
    alignment = sum(a*b for a, b in zip(normal, vector))
    if abs(alignment) < .999:
        raise RuntimeError(f"Extrusion axis mismatch: {normal}, {vector}")
    return alignment > 0


def _check_dimensions(feature, expected):
    dims = dimension_evidence(feature)
    for name, value in expected.items():
        if name not in dims or not math.isclose(dims[name], value, abs_tol=.001):
            raise RuntimeError(f"{feature.Name}: expected {name}={value} mm, got {dims}")
    return dims


def _sketch_plane(feature):
    sketch = read(feature, "GetSpecificFeature2")
    transform = read(read(sketch, "ModelToSketchTransform"), "ArrayData")
    return [round(transform[i], 8) for i in (2, 5, 8)], round(-1000 * transform[11], 6)


def _profile_check(dims, lines, circles, normal, offset, plane):
    """Compare native segments with the drawing, including location and plane."""
    def inspect(model, feature):
        sketch = read(feature, "GetSpecificFeature2")
        status = _sketch_status(sketch)
        rows = _sketch_geometry(sketch)
        actual, distance = _sketch_plane(feature)
        parents = [str(f.Name) for f in read(feature, "GetParents") or ()]
        if (not status["fully_defined"] or math.dist(actual, normal) > .00001
                or abs(distance-offset) > .001 or plane not in parents
                or len(rows) != len(lines) + len(circles)
                or any(r["construction"] for r in rows)):
            raise RuntimeError(f"{feature.Name}: unexpected sketch {status}, {actual}, {distance}, {parents}")
        unused = list(rows)
        for start, end in lines:
            match = next((r for r in unused if r["type"] == "line" and any(
                math.dist(a, r["start_mm"]) < .005 and math.dist(b, r["end_mm"]) < .005
                for a, b in ((start, end), (end, start)))), None)
            if not match:
                raise RuntimeError(f"{feature.Name}: missing line {start} -> {end}")
            unused.remove(match)
        for center, radius in circles:
            match = next((r for r in unused if r["type"] == "arc_or_circle"
                          and math.dist(r["center_mm"], center) < .005
                          and abs(r["radius_mm"] - radius) < .001), None)
            if not match or (not lines and match["start_mm"] != match["end_mm"]):
                raise RuntimeError(f"{feature.Name}: missing circular profile {center} R{radius}")
            if lines and (math.dist(match["start_mm"], lines[0][1]) > .005 or
                          math.dist(match["end_mm"], lines[1][0]) > .005):
                raise RuntimeError("Crown endpoints do not match the tangent sides")
            unused.remove(match)
        return {**status, "geometry_mm": rows, "normal_xyz": actual, "offset_mm": distance,
                "driving_mm": _check_dimensions(feature, dims)}
    return inspect


def _plane_step(name, ref, offset, axis, volume):
    def create(sw, model):
        plane = part.offset_plane(model, ref, mm(abs(offset)), offset < 0)
        if plane is not None and plane.Select2(False, 0):
            model.BlankRefGeom()
        model.ClearSelection2(True)
        return plane

    def inspect(model, feature):
        info = part.reference_plane_geometry(read(feature, "GetSpecificFeature2"))
        if abs(info["origin"][axis]*1000-offset) > .001 or abs(info["normal"][axis]) < .99999:
            raise RuntimeError(f"Wrong reference plane: {info}")
        return {"offset_mm": offset, "driving_mm": _check_dimensions(feature, {"D1": abs(offset)})}
    return Step(name, "RefPlane", create, inspect, volume)


def _corners(sw, model):
    edges = [edge for x in (-41, 41) for edge in part.find_solid_edges(
        model, length=mm(10), direction=(0, 1, 0), midpoint=(mm(x), mm(5), 0))]
    if len(edges) != 2:
        raise RuntimeError("Expected two front base corner edges")
    return part.fillet(model, mm(14), edges)


def build_stages():
    steps = []
    volume = 0.0
    top, front, rear = "Base top Y10", "Upright front Z-28", "Upright rear Z-38"
    up, forward, right = (0, 1, 0), (0, 0, 1), (1, 0, 0)

    def profile(plane, name, draw, dims, lines, circles, normal, offset):
        def inspect(model, feature):
            parent = str(part._feature_object(model, plane).Name)
            return _profile_check(dims, lines, circles, normal, offset, parent)(model, feature)

        steps.append(Step(name, "ProfileFeature",
                          lambda sw, model: build_sketch(sw, model, plane, name, draw),
                          inspect, volume))

    def solid(name, amount, depth, direction, *, cut=False, midplane=False, kind="ICE"):
        nonlocal volume
        parent = steps[-1].name
        volume += amount

        def create(sw, model):
            if kind == "Fillet":
                return _corners(sw, model)
            normal, _ = _sketch_plane(part._feature_object(model, parent))
            reverse = reverse_in_direction(normal, direction)
            if midplane:
                return part.extrude_boss_midplane(model, parent, mm(depth))
            if cut:
                return part.extrude_cut(model, parent, mm(depth), reverse_direction=reverse)
            return part.extrude_boss(model, parent, mm(depth), direction=not reverse)

        def inspect(model, feature):
            if parent not in [str(p.Name) for p in read(feature, "GetParents") or ()]:
                raise RuntimeError(f"{name} does not reference {parent}")
            return {"driving_mm": _check_dimensions(feature, {"D1": depth} if depth else {}),
                    "error": 0, "rebuild": True}

        steps.append(Step(name, kind, create, inspect, volume))

    corners = [(-41, 0), (41, 0), (41, 38), (-41, 38)]
    profile("Top Plane", "Base outline", base_profile, {"BaseWidth": 82, "BaseDepth": 38},
            list(zip(corners, corners[1:]+corners[:1])), [], up, 0)
    solid("Base 10 mm", 82*38*10, 10, up, kind="Extrusion")
    solid("Front corners R14", -2*10*14**2*(1-math.pi/4), 14, None, kind="Fillet")
    steps.extend([_plane_step(top, "Top Plane", 10, 1, volume),
                  _plane_step(front, "Front Plane", -28, 2, volume),
                  _plane_step(rear, "Front Plane", -38, 2, volume)])
    for label, diameter, depth in (("Mounting holes 2 x D10", 10, 0),
                                   ("Counterbores 2 x D20 x 2", 20, 2)):
        centers = [(-27, 14), (27, 14)]
        profile(top, label+" layout", circular_profile(centers, diameter, (-38, 10, -18)),
                {"Diameter": diameter, "HolePitch": 54}, [],
                [(c, diameter/2) for c in centers], up, 10)
        area = math.pi * ((diameter/2)**2 - (25 if depth else 0))
        solid(label, -2*area*(depth or 10), depth, (0, -1, 0), cut=True)

    # The tangent points satisfy 41*x - 48*(y-58) = 19² and lie on R19.
    length2 = 41**2 + 48**2
    x = (41*19**2 + 48*19*math.sqrt(length2-19**2))/length2
    h = (41*x - 19**2)/48
    sides = [((-41, 10), (-x, 58+h)), ((x, 58+h), (41, 10)), ((41, 10), (-41, 10))]
    profile(front, "Tangent upright outline", upright_profile, {"UprightWidth": 82, "CrownRadius": 19},
            sides, [((0, 58), 19)], forward, -28)
    area = (41+x)*(48+h) + 19**2*math.acos(h/19) - h*x
    solid("Upright 10 mm", area*10, 10, (0, 0, -1))

    profile(rear, "Rear boss profile", circular_profile([(0, 58)], 38, (28, 70, -38)),
            {"Diameter": 38}, [], [((0, 58), 19)], forward, -38)
    solid("Rear circular boss 2 mm", 2*math.pi*19**2, 2, (0, 0, -1))
    profile(front, "Upright bore layout", circular_profile([(0, 58)], 22, (22, 67, -28)),
            {"Diameter": 22}, [], [((0, 58), 11)], forward, -28)
    solid("Upright through hole D22", -12*math.pi*11**2, 0, (0, 0, -1), cut=True)
    triangle = [(0, 10), (28, 10), (28, 40)]
    profile("Right Plane", "Triangle rib outline", rib_profile, {"RibRun": 28, "RibHeight": 30},
            list(zip(triangle, triangle[1:]+triangle[:1])), [], right, 0)
    solid("Center rib 10 mm", .5*28*30*10, 10, right, midplane=True)
    return steps


def _import_legacy(old, steps):
    names = ["base", "round-corners", "reference-planes", "mounting-holes", "counterbores",
             "upright", "rear-boss", "upright-bore", "center-rib"]
    n = len(old["completed"])
    if not n or old["completed"] != names[:n]:
        raise RuntimeError("Invalid legacy stage sequence")
    count = (2, 3, 6, 8, 10, 12, 14, 16, 18)[n-1]
    for key, kinds in (("features", {"Extrusion", "ICE", "Fillet"}), ("sketches", {"ProfileFeature"})):
        if [row["name"] for row in old[key]] != [s.name for s in steps[:count] if s.kind in kinds]:
            raise RuntimeError(f"Invalid legacy {key}")
    return count


def finish_model(sw, model, target, completed):
    measures = collect_geometry_measurements(model)
    if measures["errors"]:
        raise RuntimeError(measures["errors"])
    expected = [(10, (x, 0, -14), 1, 8) for x in (-27, 27)]
    expected += [(20, (x, 0, -14), 1, 2) for x in (-27, 27)]
    expected += [(22, (0, 58, 0), 2, 12)]
    for diameter, center, axis, length in expected:
        if not any(abs(h["diameter_mm"]-diameter) < .001
                   and abs(h["axial_length_mm"]-length) < .001
                   and abs(h["axis"][axis]) > .999
                   and all(abs(h["position_mm"][i]-center[i]) < .001
                           for i in range(3) if i != axis)
                   for h in measures["holes"]):
            raise RuntimeError(f"Missing hole D{diameter} {center} x {length}")
    box = completed[-1]["box_mm"]
    if math.dist(box, [-41, 0, -40, 41, 77, 0]) > .01:
        raise RuntimeError(f"Wrong bounding box: {box}")
    report, path = run_review(
        model, str(target.parent / f"{target.stem}_review"), basename=target.stem,
        views=("isometric", "front", "top", "right"),
        expected_outputs=[read(model, "GetPathName")], active_host=sw)
    if not all(report["checks"].values()):
        raise RuntimeError(f"Review failed: {report['checks']}")
    set_standard_view(model, "isometric")
    model.ViewZoomtofit2()
    evidence = {"part": str(target), "box_xyz_mm": box,
                "sketches": [r for r in completed if r["type"] == "ProfileFeature"],
                "planes": [r for r in completed if r["type"] == "RefPlane"],
                "features": [r for r in completed if r["type"] in ("Extrusion", "ICE", "Fillet")],
                "measurements": measures, "review": str(path),
                "assumption": "Rear 2 mm boss is a full diameter 38 circle concentric with D22."}
    write_state(target.with_name(target.stem + "_evidence.json"), evidence)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--resume", type=Path, help="progress.json or a legacy v1 checkpoint JSON")
    parser.add_argument("--pid", type=int, help="Attach only to this running SolidWorks process")
    args = parser.parse_args(argv)
    old = json.loads(args.resume.read_text(encoding="utf-8")) if args.resume else {}
    target = args.output or Path(old.get("target", TARGET))
    return run_build(target, build_stages(), recipe="bracket-v2", finish=finish_model,
                     resume=args.resume, pid=args.pid, import_legacy=_import_legacy, entry=__file__)


if __name__ == "__main__":
    main()
