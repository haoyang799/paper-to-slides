# Auditable Research Pipeline

一个零强依赖、可恢复的多步骤科研数据分析 Skill。核心不是提示 Agent "认真检查"，而是用同一套可执行代码把原始表推进到清洗表、统计、真实图形和同源报告，并让每次状态迁移都有哈希证据。一个主命令（输入、字段映射 spec、任务类型、输出目录）贯通全链。

## 文件

- `SKILL.md`：Agent 执行协议、任务类型→命令模板、Harbor 路径、合同、预算、失败定位与恢复规则。
- `scripts/research_pipeline.py`：实际流水线，Python 3.9+；核心仅需标准库。
- `scripts/verify_contract.py`：题目共享合同检查器的原样副本。
- `examples/minimal_example.md`：合成输入、规格、调用与示意输出，不是正式案例答案。

可选增强：环境中已有 SciPy 时增加 Shapiro-Wilk；已有 Matplotlib 时输出 PNG+PDF（含 CJK 字体选择），否则输出真实 SVG。二者缺失不妨碍导入、清洗、Welch 检验、SVG 和报告。不会自动安装包。

## 快速使用

```bash
python3 scripts/research_pipeline.py --help
python3 scripts/research_pipeline.py --self-test
# 全链：清洗+描述+推断+图形+报告（默认任务类型）
python3 scripts/research_pipeline.py run \
  --input data.csv --spec spec.json --task-type full --case case.json --out run-output
# 只有组间推断才必选 compare；只清洗选 clean；只描述选 describe
python3 scripts/research_pipeline.py run \
  --input data.sqlite --spec spec.json --task-type compare --case case.json --out run-output
python3 scripts/research_pipeline.py audit --out run-output
# 仅在输入/spec/脚本/case/task_type 完全未变时恢复：
python3 scripts/research_pipeline.py run \
  --input data.csv --spec spec.json --task-type full --case case.json --out run-output --resume
python3 scripts/verify_contract.py --case case.json --result result.json
```

也可直接把 `research_pipeline.py` 当独立 CLI 使用；无 `case.json` 时 `case_id=standalone`。`--case` 只复制真实 case_id，不猜合同专属答案；Agent 必须按实际 output_contract 生成最终根 result。

## 输入与规则

| 项目 | 支持 |
|---|---|
| CSV/TSV | 自动 sniff 常见分隔符；重复表头、行长错误、编码错误显式失败 |
| JSON | 对象数组，或顶层 `records/rows/data` 对象数组；嵌套记录需先明确展开 |
| SQLite | 只读 URI；显式 table 或 SELECT/WITH query；两者都不写时自动探测：单表自动选用，多表显式失败并列出表名 |
| 数据库字段 | `db_schema.json` 记录每表列、声明类型、主键、外键、行数与 `PRAGMA quick_check` |
| 字段映射 | canonical→source、number/text/category、scale、unit、字段级 missing tokens；spec.fields 留空时按列自动推断类型并写入 `field_dictionary.json`（含推断理由，结果标记 uncertainty） |
| 清洗 | 可配置缺失词、解析错误 error/missing/exclude、主键 first/last 去重、IQR/zscore 标记或排除；`cleaning_summary.json` 给字段级缺失/解析/异常/改变数，报告给 n 前后对照 |
| 统计 | 描述统计、组描述、Welch t/Welch ANOVA、Holm、Hedges g、Levene、可选 Shapiro；组内零方差等除零情形返回 not_estimable 且结果状态为 partial |
| 图形 | boxplot、histogram、scatter；Matplotlib 下 PNG+PDF，否则 SVG；每图附数据 CSV、哈希、绘制行数与机器生成图注（组 n、t/F、p、Holm p 全部引用 statistics.json） |

完整规格见 SKILL.md 和最小示例。规则不会被任务说明中未授权的"自动清洗"覆盖：异常默认不删除，缺失不自动插补，主键缺失不擅自判重。

## 可复核性设计

1. **身份**：原始文件、规范化 spec、脚本、case、任务类型参数均取 SHA-256；原始行也取哈希。
2. **逐行证据**：清洗表和行审计以 `_source_row/_source_sha256` 回指原始快照；变化账本保存原值、修改值与原因。
3. **状态机**：import、clean、statistics、figures、report 五阶段各自原子写 checkpoint；ledger 记录成功/失败，run_state 是恢复入口，scope 记录任务类型。
4. **安全恢复**：只有身份（含参数）完全一致才可 `--resume`，且逐文件核验已完成阶段；修改规则或任务类型就启用新目录，避免新旧数字混用。
5. **同源图形/报告**：图和报告都读取同一 retained 数据与 statistics/figures JSON；每图附数据 CSV、图哈希、数据哈希、图注；报告数字全部机器回填。
6. **独立审计**：`audit` 不只看 status，还验证清单、五阶段、状态身份、内嵌 spec、清洗摘要与字段字典重算、图/源数据、图注回填、格式与文件魔数，并从 cleaned.json 重算描述与比较统计、确定性重建报告。即使同步改了统计、图注或文件与清单哈希，陈旧内容仍会失败。

## 输出状态

完成时 run_state 为 complete 并生成 manifest；任何阶段失败都保存 partial、失败阶段、异常类型与消息。组间检验不可估计（除零类）时五阶段照常完成，但 `result.json.status=partial` 并在 uncertainties 写明原因。result.json 是有意可变的外层合同适配文件，不列入不可变 manifest；其他分析产物列入。合同检查器仅验证 JSON 结构和 case_id，科学正确性仍需审计与人工核对。

## 限制与维护

单表等值记录工具；SQLite 多表仅探测与只读查询，不替代跨表主键治理、复杂模型、因果推断或领域审查。极大数据目前全量载入内存，不适合超出运行内存的数据。统计 p 值不证明实际重要性，Shapiro 不证明独立性。修改脚本后应重跑两个 `--self-test`，并用新输出目录重跑正式数据；旧脚本哈希会阻止不安全恢复。
