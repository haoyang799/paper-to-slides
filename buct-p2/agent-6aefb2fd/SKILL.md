---
name: auditable-research-pipeline
description: 多步骤科研数据分析 Skill：对 CSV/TSV/JSON/只读 SQLite 执行显式字段映射、清洗、描述与推断统计、真实图形（Matplotlib 输出 PNG+PDF，否则标准库输出 SVG，均附图注）与同源 Markdown 报告；保留输入/规格/脚本/参数哈希、逐行审计、阶段 checkpoint、失败定位与安全恢复。适用于从原始表推进到可核验报告的分析任务，不适用于因果推断、复杂实验设计或未经确认规则的自动填补。
---

# 可审计科研数据分析

## 首选自动入口

先运行已测试的案例驱动命令，不要先手写规格或另写分析脚本。它发现 CSV/TSV/TXT/JSON/JSONL/SQLite，比较候选表和字段映射，生成规格并执行下述五阶段，最后在根目录写 `result.json`：

```bash
python /skills/weekly-skill/scripts/research_pipeline.py --case /input/case.json --task /input/task.md --work /app/work --out /app/output
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

检查 `auto_selection.json`、`auto_spec.json`、`analysis/report.md`、`analysis/manifest.json` 和实际图件。自动入口支持数值编码类别、无分组连续变量的散点图、多表 SQLite 和失败时的根 `result.json`；自动推断的单位仍为空。只有映射或清洗约束不符合任务时才进入显式 `run` 模式纠正，不能手工修改统计值。

## 必守顺序

1. 读取 `/input/case.json`、`/input/task.md` 与 `environment/resources.yaml`，枚举 `/input` 全部材料；数据与数据字典是唯一事实来源，不按文件名或领域标签猜字段。提取：研究问题、观测单位、分组与数值字段、单位与量纲、排除规则、要求的图形、`case_id` 与 `output_contract` 全部字段。
2. 工作文件放 `/app/work`，最终可交付物放 `/app/output`。脚本安装路径 `/skills/weekly-skill/scripts/research_pipeline.py`，契约检查器 `/skills/weekly-skill/scripts/verify_contract.py`。
3. 自动入口先读数据字典、生成字段映射并执行。只有自动选择需要纠正时，才把任务口径写成 `/app/work/spec.json` 并用显式 `run` 重跑。不得把示例数字当正式答案，不得用手工数字替换脚本产物。
4. 总预算是 **64 次模型请求、900 秒**（单次响应含推理最多 16384 tokens）。读入后立即保存 partial，再逐步改进；不要花时间装环境或反复重算。

## 任务类型 → 命令模板

一个案例只用一个主命令（加最小参数：输入、字段映射 spec、任务类型、输出目录；可选 `--case`）。四个任务类型产出差异：

| 任务类型 | 何时使用 | 单命令模板 |
|---|---|---|
| `full`（默认） | 清洗+描述+推断+图形+报告全链，是绝大多数案例的默认 | `python3 /skills/weekly-skill/scripts/research_pipeline.py run --input <数据文件> --spec /app/work/spec.json --task-type full --case /input/case.json --out /app/output/analysis` |
| `compare` | 任务核心是组间比较；spec 必须含 `statistics.comparisons`，否则在 statistics 阶段显式失败 | 同上，把 `--task-type full` 换成 `--task-type compare` |
| `describe` | 只需描述统计，不要求推断；比较与图形被显式跳过并记录 | 同上，换成 `--task-type describe` |
| `clean` | 只需清洗表、审计账本与字段字典；统计与图形被显式跳过并记录 | 同上，换成 `--task-type clean` |

SQLite 输入不需要额外参数：在 `spec.input` 写 `"table"` 或只读 `"query"`；两者都不写时脚本自动探测（单表自动选用并记录 `table_auto_probed=true`，多表显式失败并列出全部表名，你据此补 `"table"` 重跑）。之后每案例执行一次：

```bash
python3 /skills/weekly-skill/scripts/research_pipeline.py audit --out /app/output/analysis
```

`--out` 首次运行必须为空目录。同一命令从同一进程贯通导入→映射/清洗→统计→图形→报告，不依赖 Agent 记住中间变量。

## Harbor 运行规程（64 请求 / 900 秒）

1. **读材料**：`/input/case.json`、`/input/task.md`、`environment/resources.yaml` 及实际数据/数据字典；记录 `case_id` 与 `output_contract`（原样保留，不得删字段、不得强加示例 schema）。
2. **建字段字典与 spec**：按数据字典逐列写 `spec.fields`（canonical→source、`number/text/category`、`unit`、`scale`）；把任务的缺失词、去重键、异常规则写成 `cleaning`；把要求的分组比较写成 `statistics`；把要求的图写成 `charts`（含 `title` 与图注要求）。拿不准时先让脚本自动推断：`spec.fields` 留空，脚本会推断类型、写 `field_dictionary.json` 并把"类型为自动推断"列入 uncertainties，随后再精确化。
3. **单命令跑全链**：按上表执行 `run --input … --spec … --task-type … --case /input/case.json --out /app/output/analysis`。一条命令产出清洗表、逐行审计、描述/推断统计 JSON、图形（PNG+PDF 或 SVG）、同源报告与 manifest。
4. **核验脚本产物再引用**：检查 `statistics.json`、`figures.json`（实际扩展名、格式、SHA-256、绘制行数、图注）、`report.md`、`cleaning_summary.json` 与 `field_dictionary.json`。图注与报告文字只能逐字引用这些文件里的内容；报告里每个数字都能从 `statistics.json` 回算，**禁止模型手抄改写任何数值**。图形必须是实际生成的 PNG/PDF/SVG 文件（文件非空且通过魔数校验），不能用 Mermaid、空文件或占位名冒充。
5. **先落盘 partial**：读入 `case_id` 后立刻写 `/app/output/result.json`（诚实状态、已完成步骤、来源、不确定性），每完成一个阶段就更新；未知答案标为待完成，不得编造。任何失败时脚本自身已把 `run_state.json`、`ledger.jsonl` 与 `<out>/result.json` 更新为 partial 并写明失败阶段。
6. **组装最终 result.json**：`case_id` 与输入完全一致；`output_contract` 的**所有原字段**逐一从脚本产物取值（统计字段→`statistics.json`，图形字段→`figures.json` 路径与哈希，文字结论→`report.md` 相应小节），并遵守类型、枚举、必填项；若合同 `additionalProperties=false`，只保留合同字段与 `case_id`。附 `status`、来源路径、不确定性与变化记录。partial 明确列出未做步骤。
7. **合同验证**：实际执行

```bash
python3 /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

失败则按合同修正后重跑；不得删除原合同字段来"通过"。保留验证输出到最终答复。契约通过只证明结构合规，不证明科学结论正确；科学正确性由 `audit` 与人工核对承担。

8. **时间盒**：任何时刻剩余预算不足，就交付已通过 `audit` 的 partial，而不是未经验证的 complete。三案例、三次重复由平台执行；本 Skill 不得预制案例答案。

## spec.json 的最小结构

```json
{
  "input": {"encoding": "utf-8-sig", "table": null, "query": null},
  "fields": {
    "strength": {"source": "原始强度列", "type": "number", "scale": 1, "unit": "MPa"},
    "group": {"source": "原始分组列", "type": "category"}
  },
  "cleaning": {
    "missing_tokens": ["", "NA", "N/A", "null"],
    "on_parse_error": "error",
    "duplicates": {"keys": ["sample_id"], "keep": "first"},
    "outliers": [{"field": "strength", "method": "iqr", "k": 1.5, "action": "flag"}]
  },
  "statistics": {
    "numeric": ["strength"],
    "comparisons": [{"value": "strength", "group": "group"}]
  },
  "charts": [{"type": "boxplot", "value": "strength", "group": "group", "unit": "MPa",
              "title": "各组强度对比", "caption": "图注（可选；只准引用 statistics.json 数值）", "backend": "auto"}]
}
```

只保留任务实际需要的键；若使用 `sample_id`，必须在 `fields` 中映射。`fields` 留空时按列自动推断类型并写入 `field_dictionary.json`（推断依据可查），正式数值分析应显式映射。数值 `scale` 是单位换算乘数，必须在报告说明；`on_parse_error` 默认 `error`，只有任务允许才选 `missing` 或 `exclude`。

清洗顺序固定：缺失/类型/单位转换 → 主键去重 → 在尚未排除的行上计算异常界 → 标记或排除。缺失值不静默填补；每个统计量单独忽略缺失并报告 n/missing；重复键含缺失时不擅自去重。异常支持 IQR 或均值±k 倍样本 SD，默认只标记；`exclude` 必须有任务依据。原始值、修改值、规则、源行与源行 SHA-256 均在变化账本中；`cleaning_summary.json` 给出每个字段的缺失、解析错误、异常标记/排除与改变单元格数，报告给出 n 前后对照。

## 统计与假设

统计默认输出 n、缺失、均值、样本 SD、min/Q1/median/Q3/max。两组用双侧 Welch t，并在 `test.mean_difference_ci95_welch` 给出独立均值差的精确 Welch 95% CI：与检验共用 `estimate/standard_error/df`，临界值由 Student-t 0.975 分位数和 Welch–Satterthwaite df 计算，报告直接从同一对象回填，audit 从 retained 行重算核验。两组以上用 Welch ANOVA；比较间做 Holm 校正，报告效应差与两组 Hedges g。Levene 只是诊断，不据此改选等方差检验；独立性只能由设计确认。若可导入 SciPy，则补 Shapiro-Wilk；否则明确"未运行"，绝不写"正态性通过"。样本不足、组内零方差等除零类情形返回 `not_estimable`（不强行给 p 值或 Welch CI），五阶段照常完成但 `result.json.status=partial` 并在 uncertainties 写明原因。

## 图形与图注

图形支持 `boxplot/histogram/scatter`。默认 auto 后端：Matplotlib 可用则真实渲染 **PNG+PDF** 两种格式；否则标准库生成真实 SVG（零依赖）。含中文文本时自动选用 CJK 字体；找不到字体则回退 SVG（由查看器字体渲染）并在 `figures.json.warnings` 记录，绝不输出豆腐块 PNG。也可显式 `"backend":"svg"`。每图都有 `figNN_*_data.csv`、PNG/PDF/SVG 文件哈希、绘制行数与机器生成的**图注**（`caption`，组 n、t/F、p、Holm p 等全部引用 `statistics.json`）；报告逐字引用图注。图只读取 retained 行。

## 产物与同源数字回填

`analysis/` 中关键产物：

- `analysis_spec.json`：本次实际规则快照；`import_snapshot.json`：原始记录、格式、列、输入文件 SHA-256；SQLite 另含表清单与列声明类型。
- `db_schema.json`：SQLite 多表探测结果，含每表列、声明类型、**主键/外键**、行数与 `PRAGMA quick_check` 结果；CSV/JSON 时给出非关系库说明。
- `field_mapping.json`、`field_dictionary.json`：源字段到标准字段、类型、单位、倍率、非空/去重值、语义（显式映射或自动推断及理由）。
- `cleaned.csv/.json`、`row_audit.csv`、`changes.jsonl`、`cleaning_summary.json`：清洗表、逐行保留/排除原因、原值变化、字段级缺失/异常/重复策略与 n 前后对照。
- `statistics.json`：全部机器可读统计与假设状态（含 cleaning_summary 内嵌副本）。
- `figures/`、`figures.json`：实际 PNG/PDF/SVG、同源绘图 CSV、哈希、格式、图注与绘图配置。
- `report.md`：直接从 `statistics.json`、`figures.json`、`field_dictionary.json` 回填；正文、表格与图不各自重算。
- `checkpoints/01_import.json` 至 `05_report.json`、`ledger.jsonl`、`run_state.json`：逐步状态、输入/输出哈希、失败阶段与恢复入口。
- `manifest.json`：脚本/输入/spec/参数哈希、scope、Python/平台、不可变产物大小与哈希；`result.json` 允许后续合同回填，故明确不纳入不可变清单。

在根结果引用这些相对路径和关键哈希。任务新增叙述只能引用 `statistics.json` 中已有键；若需新数字，先修改 spec/实际计算代码并重跑，不在报告里另写一套算术。

## 失败定位与恢复

| 失败类别 | 失败阶段 | 显式记录 |
|---|---|---|
| 输入文件不可读 / spec 或 case JSON 损坏 | preflight | `run_state.json.failed_stage=preflight`，`result.json.status=partial` |
| 编码解码失败 | import | 同上；错误信息提示显式 `spec.input.encoding` |
| SQLite 连接失败 / 损坏库 / 表不存在 | import | 同上 |
| 多表且未指定 `table` | import | 错误信息列出全部表名与修复方法 |
| 空表 / 只有表头 | clean | "zero records"；不虚构统计或图形 |
| 缺列 / 非法数值（默认 error） | clean | 指明行、列与原始值 |
| 全部行被排除 | clean | 提示查 `row_audit.csv` 与规则 |
| 组内零方差等除零类情形 | statistics | `not_estimable`；五阶段完成、`result.json.status=partial`、uncertainties 说明 |
| 无可画数值 / 图形后端不可用 | figures | 显式失败或回退 SVG 并记录 warning |

恢复规则：

1. 先读 `run_state.json.failed_stage/error` 和 ledger 最后事件；检查最近 checkpoint 的输出哈希，不要从结论反推错误。
2. **瞬时故障且输入、spec、脚本、case、task_type 完全未变**：同目录原命令加 `--resume`。脚本验证身份哈希一致，且逐文件核验已完成阶段产物；哈希不符就停止而不是误复用。
3. **修正字段、清洗规则、源数据、查询、脚本或任务类型**：身份哈希已改变，必须换新的空 `--out`，保留旧目录供审计。不得混合版本，也不得通过删除 checkpoint 假装恢复。
4. 最后用 `audit` 验证五阶段、清单与状态身份、内嵌 spec、清洗摘要与字段字典重算、图/同源 CSV、图注回填、从清洗表重算的描述与比较统计，以及报告是否确为统计/图清单的确定性回填，再运行合同验证。`audit` 对不完整或被篡改目录应失败，这是防误报机制。

## 边界

本工具处理单表等值记录和显式字段映射；SQLite 多表仅用于探测与只读查询，不自动识别跨表实体关系。不做插补、混合模型、重复测量、生存分析、因果结论或多重插补。Welch/ANOVA 不能修复伪重复、选择偏倚或不独立数据。超出边界时在结果中说明并请求人工确认；不得为追求完整而虚构方法或数据。
