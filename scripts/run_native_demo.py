"""Create or resume a 40 × 30 × 10 mm native block in a running SolidWorks host."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv=None):
    from scripts import sw_part
    from scripts.sw_connect import get_com_member as get, mm
    from scripts.sw_native_parametric import NativeParametric, _doc_id, _sketch_geometry, _sketch_status
    from scripts.sw_part_progress import Step, run_build

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--pid", type=int)
    args = parser.parse_args(argv)
    state = json.loads(args.resume.read_text(encoding="utf-8")) if args.resume else {}
    target = args.output or Path(state.get("target", ROOT / "output" / "demo-block.SLDPRT"))

    def draw(sw, model):
        engine = NativeParametric(lambda: (sw, model), lambda: sw_part)
        token = engine.begin(_doc_id(model)[0], "Top Plane")["session_id"]
        engine.rectangle(token, 40, 30)
        engine.dimension(token, "horizontal", 40)
        engine.dimension(token, "vertical", 30)
        engine.auto_define(token)
        name = engine.finish(token)["sketch"]
        return sw_part._feature_object(model, name)

    def inspect_profile(model, feature):
        sketch = get(feature, "GetSpecificFeature2")
        status = _sketch_status(sketch)
        geometry = _sketch_geometry(sketch)
        corners = {tuple(round(v, 5) for v in r["start_mm"]) for r in geometry if not r["construction"]}
        corners.update(tuple(round(v, 5) for v in r["end_mm"]) for r in geometry if not r["construction"])
        dims = []
        display = get(feature, "GetFirstDisplayDimension")
        while display is not None:
            dim = display.GetDimension2(0)
            if int(dim.DrivenState) == 2:
                dims.append(round(dim.SystemValue*1000, 6))
            display = get(feature, "GetNextDisplayDimension", display)
        if (not status["fully_defined"] or corners != {(x, y) for x in (-20, 20) for y in (-15, 15)}
                or not {40, 30}.issubset(dims)):
            raise RuntimeError(f"Unexpected block profile: {status}, {geometry}, {dims}")
        return {**status, "geometry_mm": geometry, "driving_mm": sorted(dims)}

    def inspect_boss(model, feature):
        dim = model.Parameter("D1@Block")
        if (int(dim.DrivenState) != 2 or abs(dim.SystemValue*1000-10) > .001
                or "Outline" not in [str(p.Name) for p in get(feature, "GetParents") or ()]):
            raise RuntimeError("Invalid block depth or sketch reference")
        return {"driving_mm": {"D1": 10}}

    def finish(sw, model, path, rows):
        bounds = rows[-1]["box_mm"]
        if any(abs(bounds[i+3]-bounds[i]-size) > .001 for i, size in enumerate((40, 10, 30))):
            raise RuntimeError(f"Wrong block envelope: {bounds}")

    steps = [Step("Outline", "ProfileFeature", draw, inspect_profile, 0),
             Step("Block", "Extrusion", lambda sw, m: sw_part.extrude_boss(m, "Outline", mm(10)),
                  inspect_boss, 12000)]
    return run_build(target, steps, recipe="block-v2", finish=finish, resume=args.resume, pid=args.pid, entry=__file__)


if __name__ == "__main__":
    main()
