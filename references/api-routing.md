# C 组 API 检索架构

本 Skill 的公开入口数量较多。模型每次读取完整清单会增加上下文，也会把相近但不适用的入口同时放进选择范围。C 组采用分层检索，保留本地完整能力库，按任务逐步展开资料。

## 三层查询

1. `list-modules` 返回模块卡片。卡片只包含用途、关键词、入口文件、能力等级引用和关键限制。
2. `recommend` 接收自然语言任务，返回最多三个相关模块。它只使用本地关键词和入口名，不连接 SolidWorks。
3. `module`、`search` 和 `symbol` 按需返回符号名、精确签名、源码位置或明确请求的源码。源码需要显式传入 `--source`。

模块卡片和任务推荐不包含完整签名。模块详情默认也不包含符号，避免把第二层资料自动带入上下文。

默认门限是最多三个任务模块、最多 50 个搜索结果和每次最多 5 个带源码搜索结果。单个符号源码也会截断到 12000 个字符。
CLI 默认输出紧凑 JSON 以减少模型上下文，人工检查时可追加 `--pretty` 使用缩进格式。

## 命令行用法

在 Skill 根目录执行下列命令。

```powershell
python -B scripts/api_router.py list-modules
python -B scripts/api_router.py recommend "在前视草图画圆并做中面对称拉伸"
python -B scripts/api_router.py module sketch --detail names --max-symbols 20
python -B scripts/api_router.py search "贯穿切除" --modules extrude --limit 5
python -B scripts/api_router.py symbol sw_part.extrude_cut_through_all
python -B scripts/api_router.py symbol sw_part.extrude_feature --source
```

## 给模型或连接器的调用顺序

先调用 `list_modules` 或缓存其结果。收到具体任务后调用 `recommend_modules`，只保留相关模块。再用模块详情或关键词搜索找到候选入口，最后用完整限定名调用 `get_symbol` 核对签名。只有签名仍不足以判断参数语义时才读取源码。

返回值是 JSON 兼容字典，核心操作也可以通过 `route_query(operation, **kwargs)` 调用。模块路由读取 Python 源码的 AST，导入期间不会加载 COM、连接宿主或修改文档。

## 边界

该路由层只负责资料选择，不能替代 `SKILL.md`、能力清单、API 验证证据和建模后的几何验收。它不会因为函数名命中就把入口标为已验证。需要执行建模时仍遵循文档绑定、逐步保存、重建和几何回读规则。
