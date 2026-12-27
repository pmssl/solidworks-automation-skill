"""Build an API verification index with AST, without importing CAD or running tests."""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "references/api-verification.md"


def _routes(tree):
    """Expand literal action tuples without evaluating Python."""
    groups = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if name not in ("ACTIONS", "SKETCH_ACTIONS"):
            continue
        items = []
        for item in node.value.elts:
            if isinstance(item, ast.Starred):
                items.extend(groups[item.value.id])
            else:
                items.append(ast.literal_eval(item))
        if not items or len(items) != len(set(items)):
            raise ValueError(f"Missing or duplicate {name}")
        groups[name] = items
    return groups


def _definitions(root=ROOT):
    result = {}
    for path in sorted((root / "scripts").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            entries = [(node, "")]
            if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                entries = [(method, node.name + ".") for method in node.body]
            for func, prefix in entries:
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) or func.name.startswith("_"):
                    continue
                name = path.stem + "." + prefix + func.name
                if name in result:
                    raise ValueError(f"Duplicate public definition: {name}")
                doc = (ast.get_docstring(func) or "").split("\n")[0].removeprefix("@brief ")
                result[name] = (path.name, func.lineno, doc)
        if path.stem == "sw_skill_session":
            routes = _routes(tree)
            dispatcher = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_action")
            for action in routes["ACTIONS"]:
                result["run_action:" + action] = (path.name, dispatcher.lineno, "")
    for action in routes["SKETCH_ACTIONS"]:
        if "sw_native_parametric.NativeParametric." + action not in result:
            raise ValueError(f"No NativeParametric method for {action}")
    return result


def _candidates(root, definitions):
    """Potential live exercises only. These are never counted as executed."""
    out = defaultdict(set)
    by_name = defaultdict(set)
    for name in definitions:
        by_name[name.split(".")[-1]].add(name)
    for path in sorted((root / "tests").glob("*.py")):
        if not path.stem.endswith(("_live_smoke", "_diagnostic")):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        aliases = {a.asname or a.name: a.name for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom) for a in node.names}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            key = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if isinstance(func, ast.Name):
                key = aliases.get(key, key)
            if key in ("run_action", "run") and node.args and isinstance(node.args[0], ast.Constant):
                route = "run_action:" + str(node.args[0].value)
                if route in definitions:
                    out[route].add(path.name)
            if key != "main" and len(by_name[key]) == 1:
                out[next(iter(by_name[key]))].add(path.name)
    return out


def _evidence(root, definitions, evidence, versions):
    observed = defaultdict(lambda: defaultdict(set))
    for record in evidence["runs"]:
        scenario = record["scenario"]
        live = scenario != "offline"
        if live:
            host = record["host"]
            if str(host["year"]) not in versions or not host["revision"] or not host["sp"]:
                raise ValueError(f"Unknown host or SP: {host}")
        elif record.get("failed") != 0 or not record.get("collected"):
            raise ValueError("Incomplete offline suite")
        if not record.get("result") or not record.get("called"):
            raise ValueError(f"Missing results for {scenario}")
        for filename, names in record["called"].items():
            if (Path(filename).name != filename or not (root / "tests" / filename).is_file()
                    or (live and filename != scenario + ".py")
                    or (not live and not filename.startswith("test_"))):
                raise ValueError(f"Invalid test reference: {filename}")
            for name in names:
                if name not in definitions:
                    raise ValueError(f"Evidence references unknown API {name}")
                observed[name]["live" if live else "offline"].add(filename)
                if live:
                    observed[name]["hosts"].add(f"{host['year']} {host['sp']}")
    return observed


def _limits(name):
    if name.startswith("run_action:"):
        key = name.split(":")[1]
        if key in ("new_part", "document", "begin", "measure_geometry", "save_part", "offset_plane"):
            return "活动实例", "写入前核对标题和路径，首次另存会改变身份"
        if key == "model_state":
            return "只读", "可传令牌限定目标文档"
        if key == "discard_session":
            return "本地", "仅删除指定会话记录"
        return "草图会话", "同进程、文档、持久引用及有效 session_id"
    module = name.split(".")[0]
    if module == "sw_native_parametric":
        return "原生会话", "核对活动 Part 与草图状态，尺寸用 mm，复核定义和重建"
    if module in ("sw_preflight", "capabilities", "cad_installation", "validate_skill", "api_inventory"):
        return "本地", "环境或清单检查不证明 COM 能力"
    if module == "sw_part_progress":
        return "持久化", "单写入者，按模板顺序校验，不自动回退"
    if module == "sw_document_data":
        return "文档数据", "明确配置作用域，更新后回读，设计表依赖 Excel"
    if module == "sw_entity_reference":
        return "引用", "在原文档中解析，另验拓扑与几何"
    if module == "sw_export":
        return "导出", "核对格式、选项及目标文件，专有格式需重开"
    if module == "sw_review":
        return "复核", "文件或预览检查不能证明尺寸正确"
    if module == "sw_equations":
        return "方程式", "明确变量和单位，重建后回读"
    if "boundary_surface_command" in name:
        return "受限", "界面命令，禁止用于无人值守工作流"
    if "split_bodies" in name:
        return "受限", "原件内分割，子件导出另有门禁"
    if "sweep" in name:
        return "扫描", "独立多截面未验收，核对截面父引用"
    if "fill_surface" in name:
        return "曲面", "曲率连续性未验收"
    if "loft" in name:
        return "放样", "核对截面顺序与特征专属体积容差"
    if module in ("sw_part", "sw_hole_features"):
        return "原生建模", "按签名核对单位、选择角色及几何，需复核"
    return "文档或脚本", "核对实例、文档归属与写入范围"


def _links(names):
    return "、".join(f"[{n.removesuffix('.py')}](../tests/{n})" for n in sorted(names)) or "—"


def _render(root=ROOT):
    definitions = _definitions(root)
    manifest = json.loads((root / "capabilities.yaml").read_text(encoding="utf-8"))
    evidence = json.loads((root / "references/api-evidence.json").read_text(encoding="utf-8"))
    observed = _evidence(root, definitions, evidence, manifest["verified_versions"]["solidworks"])
    candidates = _candidates(root, definitions)
    rows = []
    stats = Counter()
    for name, (file, line, doc) in sorted(definitions.items()):
        entry = observed[name]
        mode, limit = _limits(name)
        status = "实机调用" if entry["live"] else "仅离线调用" if entry["offline"] else "无调用记录"
        stats[status] += 1
        hosts = "、".join(sorted(entry["hosts"])) or "未记录"
        hint = sorted(candidates[name])[:1] if not entry["live"] else []
        desc = doc.replace("|", "／").replace(chr(96), "")
        if len(desc) > 70:
            desc = desc[:69] + "…"
        label = f"[{name}](../scripts/{file}#L{line})"
        rows.append(f"| {label} | {mode} | {status} | {hosts} | {_links(entry['offline'])} | "
                    f"{_links(entry['live'])} | {_links(hint)} | {limit}{'。' + desc if desc else ''} |")
    counts = Counter("路由" if k.startswith("run_action:") else "方法" if k.count(".") == 2 else "函数"
                     for k in definitions)
    header = [
        "# 逐 API 验证清单", "",
        f"共 {len(rows)} 项，含 {counts['函数']} 个顶层函数、{counts['方法']} 个公开方法及属性"
        f"（其中 NativeParametric {sum('.NativeParametric.' in k for k in definitions)} 个）、"
        f"{counts['路由']} 个 run_action 路由。", "",
        f"本批运行记录中，实机调用 {stats['实机调用']} 项，仅离线调用 {stats['仅离线调用']} 项，"
        f"无调用记录 {stats['无调用记录']} 项。", "",
        "统计 scripts 直接定义的公开函数和公开类的非下划线方法，含命令入口，不重复计算导入名或自动生成方法。"
        "状态仅表示在通过的场景里进入过该函数，包括辅助函数与预期拒绝分支。路由只记返回字典的调用。"
        "未采集的历史测试和其他宿主均不推定通过。线索列为静态同名候选，最多展示一项，可能同名误匹配。", "",
        "各行的限制为使用提示，精确签名见源码，适用模式还受[能力目录](native-capability-catalog.md)和"
        "[分组清单](../capabilities.yaml)约束。[批次记录](api-evidence.json)列出宿主、版本、场景及调用明细。", "",
        "## 实测范围", "",
    ]
    for record in evidence["runs"]:
        header.append(f"- {record['date_utc']} UTC · {record['scenario']} · {record['result']}")
    return "\n".join(header + ["", "## 入口索引", "",
        "| 入口 | 模式 | 证据状态 | 宿主与 SP | 离线调用 | 实机调用 | 待核脚本线索 | 约束与范围 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |", *rows, ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    result = _render()
    if args.write:
        REPORT.write_text(result, encoding="utf-8", newline="\n")
    elif REPORT.read_text(encoding="utf-8") != result:
        raise SystemExit("Stale API verification index. Review evidence then run scripts/api_inventory.py --write")
    print("\n".join(result.splitlines()[2:5]))


if __name__ == "__main__":
    main()
