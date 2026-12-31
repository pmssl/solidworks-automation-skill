"""Small, source-driven retrieval router for the SolidWorks API surface.

The skill contains a large number of public helpers. This module keeps the
full library local and exposes only a compact module card, a task-based module
recommendation, or an exact symbol lookup at a time. It only parses Python
source with :mod:`ast`. Importing it never connects to SolidWorks.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
from typing import Any, Iterable, Mapping
import json


ROOT = Path(__file__).resolve().parents[1]


# Stable, compact routing vocabulary. Full signatures stay in the source tree.
MODULES: tuple[dict[str, Any], ...] = (
    {"id": "session", "label": "会话与断点",
     "keywords": ("会话", "session", "token", "断点", "续建", "恢复", "同一草图", "草图", "建模"),
     "entrypoints": ("sw_native_parametric", "sw_skill_session", "sw_session", "sw_part_progress"),
     "capability_ids": ("part_and_features",),
     "summary": "绑定活动 Part，管理草图会话，保存检查点和恢复工作件。",
     "constraints": "先核对宿主和文档身份。写入操作串行执行。",
     "key_symbols": ("sw_native_parametric.NativeParametric.begin", "sw_native_parametric.NativeParametric.finish",
                     "sw_skill_session.run_action", "sw_part_progress.run_build")},
    {"id": "sketch", "label": "草图与尺寸",
     "keywords": ("草图", "sketch", "圆", "矩形", "直线", "圆弧", "尺寸", "约束", "fully defined", "定义"),
     "entrypoints": ("sw_native_parametric", "sw_part"),
     "capability_ids": ("part_and_features", "parameter_updates"),
     "summary": "创建草图图元，添加驱动尺寸，建立关系并回读定义状态。",
     "constraints": "长度按入口契约使用 mm。圆的半径和直径语义必须明确。",
     "key_symbols": ("sw_native_parametric.NativeParametric.rectangle", "sw_native_parametric.NativeParametric.circle",
                     "sw_native_parametric.NativeParametric.dimension", "sw_native_parametric.NativeParametric.auto_define")},
    {"id": "extrude", "label": "拉伸与切除",
     "keywords": ("拉伸", "extrude", "凸台", "切除", "贯穿", "中面", "blind", "through all", "偏移面"),
     "entrypoints": ("sw_part",), "capability_ids": ("part_and_features",),
     "summary": "创建凸台或切除拉伸，处理盲、贯穿、中面对称和双方向终止。",
     "constraints": "切除方向要结合草图法向与实体位置验证。中面参数表示总深度。",
     "key_symbols": ("sw_part.extrude_boss", "sw_part.extrude_cut", "sw_part.extrude_cut_through_all", "sw_part.extrude_feature")},
    {"id": "revolve", "label": "旋转",
     "keywords": ("旋转", "revolve", "轴", "构造线", "基准轴", "薄壁", "角度"),
     "entrypoints": ("sw_part", "sw_native_parametric"), "capability_ids": ("part_and_features",),
     "summary": "按草图段、边或基准轴创建旋转凸台和切除。",
     "constraints": "先区分轴的对象类型，再核对角度单位、方向和是否去料。",
     "key_symbols": ("sw_part.revolve_feature", "sw_part.revolve_feature_about_axis", "sw_part.revolve_feature_to_reference", "sw_part.revolve_thin_feature")},
    {"id": "sweep_loft", "label": "扫描与放样",
     "keywords": ("扫描", "sweep", "放样", "loft", "截面", "路径", "导引", "中心线", "薄壁"),
     "entrypoints": ("sw_part", "sw_native_parametric"), "capability_ids": ("part_and_features", "surface_modeling"),
     "summary": "按截面、路径、导引线或中心线创建实体和曲面扫描、放样。",
     "constraints": "独立多截面扫描仍受已知公开接口限制。必须核对父引用与几何。",
     "key_symbols": ("sw_part.sweep_feature", "sw_part.sweep_feature_advanced", "sw_part.loft_feature", "sw_part.loft_feature_advanced")},
    {"id": "holes_finishing", "label": "孔槽与边处理",
     "keywords": ("孔", "hole", "沉孔", "沉头", "槽", "圆角", "倒角", "fillet", "chamfer", "筋", "壳"),
     "entrypoints": ("sw_hole_features", "sw_part"), "capability_ids": ("holes_and_finishing", "part_and_features"),
     "summary": "创建孔、槽、圆角、倒角、抽壳和筋，并保留原生特征。",
     "constraints": "孔径、位置、方向和通止状态需要几何证据交叉验证。",
     "key_symbols": ("sw_hole_features.create_through_hole", "sw_hole_features.create_counterbore_hole", "sw_hole_features.create_countersink_hole", "sw_part.fillet")},
    {"id": "reference_geometry", "label": "参考几何",
     "keywords": ("基准面", "基准轴", "参考点", "reference plane", "reference axis", "曲线法向", "偏置面"),
     "entrypoints": ("sw_part", "sw_entity_reference"), "capability_ids": ("part_and_features",),
     "summary": "创建和读取基准面、基准轴、参考点及持久实体引用。",
     "constraints": "参考平面几何从 Transform 回读。拓扑引用要在原文档中解析。",
     "key_symbols": ("sw_part.offset_plane", "sw_part.reference_plane_normal_at_curve_location", "sw_part.reference_axis", "sw_entity_reference.resolve_persistent_reference")},
    {"id": "patterns_features", "label": "阵列与组合特征",
     "keywords": ("阵列", "pattern", "镜像", "mirror", "组合", "combine", "移动", "复制", "缩放", "flex"),
     "entrypoints": ("sw_part",), "capability_ids": ("part_and_features",),
     "summary": "创建线性或圆周阵列、镜像、组合、移动复制、缩放和变形特征。",
     "constraints": "区分草图实体、特征名称和特征对象。方向引用需按对象类型核对。",
     "key_symbols": ("sw_part.linear_pattern_feature", "sw_part.circular_pattern_feature", "sw_part.mirror_feature", "sw_part.combine_bodies")},
    {"id": "surfaces", "label": "曲面",
     "keywords": ("曲面", "surface", "缝合", "等距", "填充", "裁剪", "加厚", "展开", "直纹"),
     "entrypoints": ("sw_part",), "capability_ids": ("surface_modeling", "part_and_features"),
     "summary": "创建、编辑、缝合、裁剪、展开和加厚原生曲面。",
     "constraints": "曲率连续性等高级能力仍按能力目录标为试点。",
     "key_symbols": ("sw_part.offset_surface", "sw_part.knit_surfaces", "sw_part.fill_surface", "sw_part.thicken_surface")},
    {"id": "topology_validation", "label": "拓扑与几何验收",
     "keywords": ("拓扑", "几何", "验收", "测量", "包络", "父引用", "依赖", "审查", "review", "B-Rep"),
     "entrypoints": ("sw_part", "sw_entity_reference", "sw_review"),
     "capability_ids": ("geometry_and_delivery_review", "part_and_features"),
     "summary": "读取实体、面、边、顶点、依赖图和几何测量，形成验收证据。",
     "constraints": "文件存在或特征非空不能替代尺寸、方向、实体数量和重建状态验收。",
     "key_symbols": ("sw_part.feature_dependency_graph", "sw_review.collect_geometry_measurements", "sw_review.collect_model_summary", "sw_entity_reference.geometry_signature")},
    {"id": "configuration_parameters", "label": "配置与参数修改",
     "keywords": ("配置", "configuration", "设计表", "尺寸修改", "参数", "属性", "方程", "抑制", "自定义属性"),
     "entrypoints": ("sw_document_data", "sw_equations"), "capability_ids": ("parameter_updates", "configurations_and_design_tables"),
     "summary": "读取配置，修改命名尺寸，管理属性、抑制状态和方程式。",
     "constraints": "明确文件级、当前配置或指定配置作用域。写入后重建并回读。",
     "key_symbols": ("sw_document_data.update_dimension_mm", "sw_document_data.activate_configuration", "sw_document_data.set_feature_suppression", "sw_equations.add_dimension_equation")},
    {"id": "document_delivery", "label": "文档与导出",
     "keywords": ("打开", "保存", "文档", "导出", "STEP", "STL", "PDF", "DXF", "预览", "交付"),
     "entrypoints": ("sw_connect", "sw_export", "sw_review", "sw_session", "sw_preflight"),
     "capability_ids": ("export_delivery", "geometry_and_delivery_review"),
     "summary": "连接宿主，打开和保存文档，导出交付格式并生成复核预览。",
     "constraints": "操作前核对活动文档、绝对路径和宿主身份。失败时保留工作件。",
     "key_symbols": ("sw_connect.open_document", "sw_connect.save_document", "sw_export.export_to_step", "sw_review.run_review")},
    {"id": "skill_registry", "label": "能力清单与环境",
     "keywords": ("能力清单", "验证", "安装", "清单", "registry", "环境", "router"),
     "entrypoints": ("api_router", "api_inventory", "capabilities", "cad_installation", "run_native_demo", "validate_skill"),
     "capability_ids": ("geometry_and_delivery_review",),
     "summary": "读取能力清单、API 索引和环境验证结果。",
     "constraints": "清单或静态索引不等于 SolidWorks 实机能力验证。",
     "key_symbols": ("api_router.list_modules", "api_router.recommend_modules", "capabilities.load_capabilities", "validate_skill.main")},
)
_MODULE_INDEX = {item["id"]: item for item in MODULES}


def _public_definitions(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    """Return source metadata for public functions and class methods."""
    definitions: dict[str, dict[str, Any]] = {}
    for path in sorted((root / "scripts").glob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
                entries = ((node, ""),)
            elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                entries = tuple((member, node.name + ".") for member in node.body
                                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                                and not member.name.startswith("_"))
            else:
                continue
            for function, prefix in entries:
                name = path.stem + "." + prefix + function.name
                if name in definitions:
                    raise ValueError(f"duplicate public symbol {name}")
                definitions[name] = {
                    "name": name, "module": path.stem,
                    "file": path.relative_to(root).as_posix(), "line": function.lineno,
                    "signature": ast.unparse(function.args),
                    "summary": next(iter((ast.get_docstring(function) or "").splitlines()), "")[:240],
                    "source": ast.get_source_segment(source, function) or "",
                }
    return definitions


def _module_for_symbol(symbol: Mapping[str, Any]) -> list[str]:
    exact = [item["id"] for item in MODULES if symbol["name"] in item["key_symbols"]]
    if exact:
        return exact
    name = symbol["name"].split(".")[-1].lower()
    module = symbol["module"]
    if module in {"api_router", "api_inventory", "capabilities", "cad_installation", "run_native_demo", "validate_skill"}:
        return ["skill_registry"]
    if module in {"sw_review", "sw_entity_reference"}:
        return ["topology_validation"]
    if module == "sw_hole_features":
        return ["holes_finishing"]
    if module in {"sw_document_data", "sw_equations"}:
        return ["configuration_parameters"]
    if module in {"sw_connect", "sw_export", "sw_preflight", "sw_session"}:
        return ["document_delivery"]
    if module == "sw_part_progress":
        return ["session"]
    if module == "sw_skill_session":
        return ["session"]
    if module == "sw_native_parametric":
        if any(term in name for term in ("extrude", "revolve", "sweep", "loft")):
            return ["extrude" if "extrude" in name else "revolve" if "revolve" in name
                    else "sweep_loft"]
        return ["sketch"] if name in {"rectangle", "rectangle_pair", "line", "corner_rectangle", "circle", "arc",
                                       "polygon", "straight_slot", "spline", "geometry", "dimension", "radial_dimension",
                                       "relation", "auto_define", "status", "finish"} else ["session"]
    if module == "sw_part":
        if "surface" in name or name.startswith(("flatten", "thicken", "knit", "trim", "untrim", "fill", "radiate")):
            return ["surfaces"]
        if name.startswith("extrude"):
            return ["extrude"]
        if name.startswith("revolve"):
            return ["revolve"]
        if name.startswith(("sweep", "loft", "boundary")):
            return ["sweep_loft"]
        if name.startswith(("sketch", "add_dimension", "auto_dimension", "rebind_sketch", "display_dimension")):
            return ["sketch"]
        if any(term in name for term in ("hole", "fillet", "chamfer", "shell", "rib", "dome", "indent", "flex")):
            return ["holes_finishing"]
        if any(term in name for term in ("pattern", "mirror", "combine", "move_copy", "scale")):
            return ["patterns_features"]
        if any(term in name for term in ("reference", "plane", "axis", "point", "coordinate")):
            return ["reference_geometry"]
        if any(term in name for term in ("dependency", "geometry", "edges", "faces", "vertices", "feature")):
            return ["topology_validation"]
        return ["topology_validation"]
    return [item["id"] for item in MODULES if module in item["entrypoints"]][:1]


def _cards() -> list[dict[str, Any]]:
    return [{key: list(item[key]) if key in {"keywords", "entrypoints", "capability_ids"} else item[key]
             for key in ("id", "label", "summary", "keywords", "entrypoints", "capability_ids", "constraints")}
            for item in MODULES]


def list_modules() -> dict[str, Any]:
    """Return compact module cards without symbols or source code."""
    return {"kind": "module_cards", "modules": _cards(), "count": len(MODULES)}


def _normalise(value: str) -> str:
    value = value.strip().replace("\\", "/")
    value = value.removeprefix("./").removeprefix("scripts/").removeprefix("solidworks-automation/")
    return value.removesuffix(".py")


def _tokenise(text: str) -> list[str]:
    lower = text.lower()
    return re.findall(r"[a-z][a-z0-9_]*|[\u3400-\u9fff]", lower) + [lower]


def recommend_modules(task: str, *, limit: int = 3) -> dict[str, Any]:
    """Recommend a small set of modules using only the task description."""
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be a non-empty string")
    if type(limit) is not int or not 1 <= limit <= len(MODULES):
        raise ValueError("limit must be between 1 and the module count")
    lower = task.lower()
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for order, item in enumerate(MODULES):
        score = 0
        matches = []
        for keyword in item["keywords"]:
            if keyword.lower() in lower:
                score += 4 if len(keyword) > 1 else 1
                matches.append(keyword)
        for entrypoint in item["entrypoints"]:
            if entrypoint.lower() in lower:
                score += 3
                matches.append(entrypoint)
        scored.append((score, order, {"id": item["id"], "label": item["label"], "score": score,
                                      "matches": matches, "summary": item["summary"],
                                      "constraints": item["constraints"]}))
    scored.sort(key=lambda row: (-row[0], row[1]))
    selected = [row[2] for row in scored if row[0] > 0][:limit]
    if not selected:
        item = _MODULE_INDEX["session"]
        selected = [{"id": "session", "label": item["label"], "score": 0, "matches": [],
                     "summary": item["summary"], "constraints": item["constraints"]}]
    return {"kind": "module_recommendations", "task": task, "modules": selected,
            "count": len(selected), "limit": limit}


def get_module(module_id: str, *, detail: str = "summary", max_symbols: int = 80) -> dict[str, Any]:
    """Return one module card and, on request, a bounded symbol list."""
    item = _MODULE_INDEX.get(str(module_id).strip())
    if item is None:
        raise KeyError(f"unknown module {module_id!r}")
    if detail not in {"summary", "names", "signatures"}:
        raise ValueError("detail must be summary, names, or signatures")
    if type(max_symbols) is not int or not 1 <= max_symbols <= 200:
        raise ValueError("max_symbols must be between 1 and 200")
    result = {"kind": "module", "module": next(card for card in _cards() if card["id"] == item["id"]),
              "detail": detail}
    if detail == "summary":
        return result
    definitions = _public_definitions()
    symbols = sorted((value for value in definitions.values() if item["id"] in _module_for_symbol(value)),
                     key=lambda value: value["name"])
    returned = symbols[:max_symbols]
    result["symbols"] = [value["name"] if detail == "names" else {
        "name": value["name"], "signature": value["signature"], "file": value["file"], "line": value["line"]
    } for value in returned]
    result["returned"] = len(returned)
    result["truncated"] = len(symbols) > len(returned)
    return result


def _resolve(name: str, definitions: Mapping[str, dict[str, Any]]) -> tuple[dict[str, Any] | None, list[str]]:
    normal = _normalise(name)
    if normal in definitions:
        return definitions[normal], []
    matches = sorted(key for key in definitions if key == normal or key.endswith("." + normal))
    return (definitions[matches[0]], []) if len(matches) == 1 else (None, matches)


def get_symbol(name: str, *, include_source: bool = False) -> dict[str, Any]:
    """Return one exact symbol, with source included only when explicitly asked."""
    symbol, matches = _resolve(name, _public_definitions())
    if symbol is None:
        return {"kind": "ambiguous" if matches else "not_found", "query": name, "matches": matches}
    result = {key: symbol[key] for key in ("name", "module", "file", "line", "signature", "summary")}
    result["modules"] = _module_for_symbol(symbol)
    if include_source:
        result["source"] = symbol["source"][:12000]
        result["source_truncated"] = len(symbol["source"]) > 12000
    return {"kind": "symbol", "symbol": result}


def search_symbols(query: str, *, modules: Iterable[str] | None = None, limit: int = 8,
                   include_source: bool = False) -> dict[str, Any]:
    """Search symbol names and short docstrings, returning bounded summaries."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    if include_source and limit > 5:
        raise ValueError("source search is limited to 5 symbols per request")
    requested = list(modules or ())
    unknown = [module for module in requested if module not in _MODULE_INDEX]
    if unknown:
        raise KeyError(f"unknown modules {unknown!r}")
    definitions = _public_definitions()
    terms = _tokenise(query)
    aliases = {
        "贯穿": "through_all", "切除": "cut", "凸台": "boss", "中面": "midplane",
        "旋转": "revolve", "扫描": "sweep", "放样": "loft", "圆": "circle",
        "矩形": "rectangle", "孔": "hole", "倒角": "chamfer", "圆角": "fillet",
        "配置": "configuration", "尺寸": "dimension", "阵列": "pattern",
    }
    terms.extend(value for key, value in aliases.items() if key in query)
    candidates = []
    for symbol in definitions.values():
        symbol_modules = _module_for_symbol(symbol)
        if requested and not set(requested).intersection(symbol_modules):
            continue
        haystack = (symbol["name"] + " " + symbol["summary"]).lower()
        score = 0
        if _normalise(query) == symbol["name"]:
            score += 1000
        if symbol["name"].lower().endswith("." + query.lower()):
            score += 300
        if query.lower() in haystack:
            score += 100
        score += sum(10 for term in terms if len(term) > 1 and term in haystack)
        if score:
            candidates.append((score, symbol))
    candidates.sort(key=lambda pair: (-pair[0], pair[1]["name"]))
    rows = []
    for score, symbol in candidates[:limit]:
        row = {key: symbol[key] for key in ("name", "signature", "file", "line", "summary")}
        row["score"] = score
        row["modules"] = _module_for_symbol(symbol)
        if include_source:
            row["source"] = symbol["source"][:12000]
            row["source_truncated"] = len(symbol["source"]) > 12000
        rows.append(row)
    return {"kind": "symbol_search", "query": query, "modules": requested,
            "results": rows, "returned": len(rows), "limit": limit}


def route_query(operation: str, **kwargs: Any) -> dict[str, Any]:
    """Dispatch the retrieval API used by a CLI or connector wrapper."""
    if operation == "list_modules":
        return list_modules()
    if operation == "recommend_modules":
        return recommend_modules(kwargs["task"], limit=kwargs.get("limit", 3))
    if operation == "module":
        return get_module(kwargs["module_id"], detail=kwargs.get("detail", "summary"),
                          max_symbols=kwargs.get("max_symbols", 80))
    if operation == "symbol":
        return get_symbol(kwargs["name"], include_source=kwargs.get("include_source", False))
    if operation == "search":
        return search_symbols(kwargs["query"], modules=kwargs.get("modules"),
                              limit=kwargs.get("limit", 8), include_source=kwargs.get("include_source", False))
    raise ValueError(f"unknown operation {operation!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("list-modules", "recommend", "module", "symbol", "search"))
    parser.add_argument("value", nargs="?")
    parser.add_argument("--detail", choices=("summary", "names", "signatures"), default="summary")
    parser.add_argument("--modules", nargs="*", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--max-symbols", type=int, default=80)
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--pretty", action="store_true",
                        help="format JSON for human reading instead of compact model output")
    args = parser.parse_args()
    if args.operation == "list-modules":
        result = list_modules()
    elif args.operation == "recommend":
        result = recommend_modules(args.value or "", limit=args.limit or 3)
    elif args.operation == "module":
        result = get_module(args.value or "", detail=args.detail, max_symbols=args.max_symbols)
    elif args.operation == "symbol":
        result = get_symbol(args.value or "", include_source=args.source)
    else:
        result = search_symbols(args.value or "", modules=args.modules, limit=args.limit or 8,
                                include_source=args.source)
    if args.pretty:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
