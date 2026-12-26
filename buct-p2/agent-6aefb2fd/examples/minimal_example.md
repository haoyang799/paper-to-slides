# 最小调用示例（合成数据，非正式案例结果）

下面只说明接口。数值来自这组 7 行合成记录，不代表 Concrete、Iris、Wine 或任何平台案例。

## 1. 合成 `demo.csv`

```csv
sample_id,strength_raw,batch
s01,10,A
s02,12,A
s03,11,A
s04,16,B
s05,18,B
s06,17,B
s04,16,B
```

## 2. `spec.json`

```json
{
  "fields": {
    "sample_id": {"source": "sample_id", "type": "text"},
    "strength": {"source": "strength_raw", "type": "number", "unit": "MPa"},
    "batch": {"source": "batch", "type": "category"}
  },
  "cleaning": {
    "missing_tokens": ["", "NA"],
    "on_parse_error": "error",
    "duplicates": {"keys": ["sample_id"], "keep": "first"},
    "outliers": [{"field": "strength", "method": "iqr", "k": 1.5, "action": "flag"}]
  },
  "statistics": {
    "numeric": ["strength"],
    "comparisons": [{"value": "strength", "group": "batch"}]
  },
  "charts": [
    {"type": "boxplot", "value": "strength", "group": "batch", "unit": "MPa",
     "title": "各批次强度对比", "backend": "auto"}
  ]
}
```

SQLite 变体：`"input": {"table": "measurements"}` 或 `"input": {"query": "SELECT ... FROM ..."}`；两者都不写时脚本自动探测（单表自动选用，多表报错并列出表名，据此补 `"table"`）。

## 3. 执行：一条主命令

```bash
python3 scripts/research_pipeline.py run \
  --input demo.csv --spec spec.json --task-type full --out demo-output
python3 scripts/research_pipeline.py audit --out demo-output
```

预期命令状态（由上述输入实际计算，而非平台结果）：

```text
AUDIT PASS: identities, manifest, five checkpoints, figure sources, cleaning summary, recomputed statistics and report backfill
```

## 4. 示意产物树与关键值

```text
demo-output/
  analysis_spec.json
  import_snapshot.json
  db_schema.json              # CSV 时为"非关系库"说明；SQLite 时为表/列/主键/外键/行数
  field_mapping.json
  field_dictionary.json       # 类型、单位、倍率、非空/去重值、语义与推断理由
  cleaned.csv
  cleaned.json
  row_audit.csv               # 每行 retained/excluded 与全部原因
  changes.jsonl               # 原值→修改值→规则
  cleaning_summary.json       # 字段级缺失/解析/异常/改变数；n 前后对照
  statistics.json
  figures.json                # 格式、图注 caption、哈希、绘制行数
  figures/fig01_boxplot.png   # Matplotlib 可用时
  figures/fig01_boxplot.pdf   # 同上；否则仅 figures/fig01_boxplot.svg
  figures/fig01_boxplot_data.csv
  report.md
  checkpoints/01_import.json ... 05_report.json
  ledger.jsonl
  run_state.json
  manifest.json
  result.json
```

此示例应保留 6 行、排除 1 个重复行；`report.md` 的 n、均值、SD、p 值与每张图的图注均从 `statistics.json`/`figures.json` 自动回填，箱线图读取 `fig01_boxplot_data.csv`；`audit` 独立重算全部统计。这些是**合成示例预期**，不是预先生成的正式答案。

## 5. 任务类型对照

| 任务类型 | 产出差异 |
|---|---|
| `full` | 清洗+描述+推断+图形+报告（默认） |
| `compare` | 同上，但 spec 必须含 `statistics.comparisons`，否则在 statistics 阶段显式失败 |
| `describe` | 仅描述统计；比较与图形跳过并记录 |
| `clean` | 仅清洗表、审计账本与字段字典；统计与图形跳过并记录 |

## 6. 失败与恢复演示

若把 `strength_raw` 写成 `not-a-number`，默认规则会在 clean 阶段失败：`result.json.status=partial`、`run_state.json.failed_stage=clean`，错误信息含行号、列名与原值。空表、缺列、编码错误、损坏的 SQLite、多表未指定 table、全行排除分别落在 import/clean/preflight 阶段并各留 partial。组内零方差等除零情形在 statistics 阶段返回 `not_estimable`：五阶段照常完成、`run_state.json.status=complete`，但 `result.json.status=partial` 且 uncertainties 写明原因。修复数据或规则会改变身份哈希，因此必须使用新的空输出目录；只有内容完全不变的瞬时失败才在原目录加 `--resume`（任务类型也算身份参数）。

正式环境中额外传入 `--case /input/case.json`，最终按该 case 的 output_contract 回填 `/app/output/result.json`，然后执行：

```bash
python3 scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```
