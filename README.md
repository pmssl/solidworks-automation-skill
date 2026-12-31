# SolidWorks Automation Skill

在 Windows 上通过 Python 和 SolidWorks COM 创建、修改和验证原生 CAD 文件。AI 助手从 [SKILL.md](SKILL.md) 读取工作流，并编写 Python 脚本直接调用原生能力库。

## 安装与连接

需要 Windows、Python 3.10+ 和本机 SolidWorks。把仓库克隆到支持 Skill 的客户端能发现的位置。以下以 Codex 的项目级目录为例，在目标项目根目录运行：

```powershell
git clone https://github.com/pmssl/solidworks-automation-skill.git .agents/skills/solidworks-automation
Set-Location .agents/skills/solidworks-automation
python -m pip install -r requirements.txt
python scripts/sw_preflight.py
```

在同一个 Windows 用户会话中打开 SolidWorks，然后验证连接。返回字典中 `document` 为 `None` 表示已连接 SolidWorks，当前没有打开文档。

```powershell
python -c "from scripts.sw_skill_session import run_action; print(run_action('document'))"
```

## 开始建模

在客户端调用 `$solidworks-automation`，说明需要的几何、关键尺寸和输出位置。例如：

> 用 $solidworks-automation 建一个 50 × 30 × 10 mm 的矩形板，保留可编辑的草图和拉伸特征，保存到当前项目的 output 目录。保存前核对草图状态、实体数量和尺寸。

在 Python 脚本中直接导入需要的建模函数。使用 `NativeParametric` 可串联草图、尺寸、特征和验收步骤。跨进程续接同一草图时，用 `run_action()` 传递 `session_id`。调用示例见[原生参数化指南](references/parametric-workflow.md#在-python-脚本中调用)。

| 任务 | 入口 |
|---|---|
| 原生草图、尺寸、约束、拉伸、旋转、扫描、放样 | [原生建模函数](scripts/sw_part.py)与 [Python 会话类](scripts/sw_native_parametric.py) |
| 孔槽、曲面、配置和零件导出 | [原生脚本索引](references/native-capability-catalog.md) |
| 核对孔径、孔轴和沉孔分段 | [`collect_geometry_measurements(model)`](scripts/sw_review.py) |
| 查看已验证和试点能力 | [能力清单](capabilities.yaml) |

接口较多时，可以先使用 [C 组 API 检索架构](references/api-routing.md) 按模块选择资料，避免默认读取全部参数化入口。

原生零件保存为 `.SLDPRT` 并保留特征树。交付前检查重建状态、实体数量和关键几何。

### 批量建模与断点续建

打开 SolidWorks 2025 后，在仓库根目录运行支架示例：

```powershell
python examples/create_bracket_from_drawing.py --output output/bracket.SLDPRT
```

支架示例使用一份工作件。7 张草图、3 个偏置基准面和 8 个实体特征分别验收、保存。首次运行在 `output/bracket_checkpoints/` 建立 `progress.json`、唯一工作件和编号原生副本。工作件用 `NativeBuildId` 自定义属性标记归属。最终审查通过后才另存成品。

失败后保留工作件，修复原因，重复原命令即可。也可以显式指定进度文件。多实例时用 `--pid` 选择宿主。

```powershell
python examples/create_bracket_from_drawing.py --resume output/bracket_checkpoints/progress.json
```

草图仍在编辑、特征名称与顺序异常、身份不符、输出已占用等情况会阻止写入。请保留进度文件。旧版 v1 支持显式 `--resume 旧检查点.json`，同目录保留同名 SLDPRT。迁移旧版时可同时传 `--output` 指定新路径。详见[工作件恢复](references/parametric-workflow.md#工作件恢复)。

运行 `python -m scripts.run_native_demo --output output/demo-block.SLDPRT` 可建立 40 × 30 × 10 mm 的完全定义矩形板。`scripts/test_demo_block.py` 保留为兼容入口。导入演示模块不会启动建模。

## 验证与许可

在 Skill 根目录安装测试依赖，单独执行离线测试。下列命令不需要启动 SolidWorks。

```powershell
python -m pip install -r requirements-dev.txt
python -B scripts/validate_skill.py
$base = Join-Path $env:TEMP ("sw-test-" + [guid]::NewGuid().ToString("N"))
python -B -m pytest -q -p no:cacheprovider --basetemp "$base" tests
```

[逐 API 验证清单](references/api-verification.md)将离线调用、实机调用与脚本线索分开统计。`validate_skill.py` 检查清单与源码、证据文件的一致性。修改公开接口后先复核证据，再运行 `python scripts/api_inventory.py --write` 生成清单。可用 `python -B -m tests.record_api_usage offline 批次.json` 记录离线调用。实机采集参数见该模块的 `--help`。

以下两项实机回归需使用专属空闲实例和全新输出目录。将 `$swPid` 设为该实例进程号。支架命令去掉 `--keep` 会在验证后关闭测试件。

```powershell
python -B -m tests.native_part_accuracy_live_smoke output/accuracy-check --pid $swPid --close
python -B -m tests.native_bracket_persistence_live_smoke output/recovery-check --pid $swPid --keep
```

支架回归通过独立 Python 子进程注入首次拉伸和保存失败，触发 SIGINT 和两次异常退出，核对错误文档拒绝、工作件复用、关闭重开与最终几何。`recovery.json` 记录各断点实物与已提交步数。小孔板回归逐项改动宽、高、孔径和厚度，核对驱动尺寸、直接父引用、体积和复原结果，写入 `geometry-evidence.json`。

连接 SolidWorks 后，可运行 `python -m tests.skill_session_live_smoke` 验证跨进程会话、建模和保存。项目使用 [MIT 许可证](LICENSE)。

运行 `python -m tests.native_radial_dimension_live_smoke` 可验证显式圆径和圆弧半径、重复标注回滚，以及修改驱动尺寸后实体的重建和几何回读。

带孔板还会分别按当前设置和保留周期面设置导出 STEP。需要保留完整圆柱面和圆边时，对当前活动文档调用 `export_to_step(model, path, preserve_periodic_faces=True)`。导出期间会关闭周期面拆分，随后恢复原来的 SolidWorks 设置。
