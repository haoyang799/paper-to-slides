---
name: workorder-research-data-cleaning
description: 按实际数据字典、QC规则和清洗工单，确定性地清洗已发表汇总表的转录数据；处理编码、分隔符、缺失标记、业务键重复、Decimal单位换算、范围QC、原始值留痕和结果一致性核验。适用于含case.json/task.md的科研数据清洗案例；不用于原始实验推断、统计建模或缺失值填补。
---

# 工单驱动的科研汇总表清洗

## 1. 先运行驱动

不要先写通用清洗脚本，也不要先猜字段规则。直接执行：

```bash
python /skills/weekly-skill/scripts/clean_data.py --case /input/case.json --task /input/task.md --work /app/work --out-dir /app/output
```

驱动只读取实际输入，排除输出目录；优先解析 `case.json` 的包装结构、显式工单、数据字典和规则。原文件不覆盖，原始快照在 `/app/work/input_snapshot`。无可处理表格时也会生成合同完整的 `result.json`，但状态必须为 `failed`，不得编造结果。

## 2. 对照工单做科学审查

依次读取 `/app/output/cleaning_plan.json`、`quality_report.json`、`changes.csv` 和实际任务材料：

1. **权威顺序**：案例显式工单 > 数据字典/QC规则 > 保守留痕行为。工单未授权时不做分布异常判定、均值/中位数/模型填补、盖帽或自动冲突裁决。若驱动漏读明确规则，可在 `/app/work/workorder.json` 忠实转录为 README 所示 JSON 后重跑；不得自行增加阈值或规则。
2. **缺失与QC**：区分空白、声明的哨兵值、低于检出限等非数值文本和真值 `0`。范围是工单给出的记录级QC，不是总体统计推断；异常动作必须与工单一致。
3. **单位**：核对源单位、目标单位和量纲。`μg/mL = mg/L`，`ng/mL = 0.001 mg/L`；非已知量纲必须有显式换算系数。未知单位或非数值不得静默转换。
4. **重复**：只用工单声明的业务键；空键不去重。键比较做Unicode/空白/大小写归一，值比较在单位统一后进行。冲突记录在未获明确冲突裁决时全部保留并标记。
5. **逐格复核**：用 `source_file + source_row + column` 对照 `raw_values.csv`、清洗表和变更日志。每个改动应有原值、动作、理由、规则来源；`quarantine.csv` 中记录仍保留。

## 3. 独立复算

```bash
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --out-dir /app/output --write /app/work/verification.json
```

核验器独立于清洗实现，复算行数守恒、字段缺失/范围/转换计数、Decimal换算、日志原值、产物哈希、合同字段和 `case_id`。合同填充与核验都会递归处理嵌套 object/items 和本地 `$ref`，包括引用旁的 `required`/`properties`/`const` 约束；不支持的 schema 形式明确失败而不是静默忽略。`PASS` 只表示内部一致，不证明科学规则完整；仍需完成上一步审查。若 `FAIL`，查明原因后重跑，不得只手改报告数字。不能修复时保留失败和不确定性说明。

## 4. 交付前

- `/app/output/result.json` 使用真实 `case_id`，含原 `output_contract` 的全部字段，状态只能是 `success`、`partial` 或 `failed`。
- 确认 `cleaned.csv`、逐表 `tables/*_cleaned.csv`、`raw_values.csv`、`quarantine.csv`、`changes.csv`、计划、报告和输入清单存在且可打开。
- 最终说明实际完成项、未决冲突、未知单位、损坏行及任何未执行工单步骤。不要假设存在 `quality-gold.md`，不要生成或引用预制的正式案例答案。
