# 最小合成调用示例（非正式评测答案）

假设 `/app/work/source.csv` 是用户提供的合成表，含 `subject_id`、`condition` 与 `score` 三列；同一受试者在两个条件下各测量一次。

```bash
python /skills/weekly-skill/scripts/statcheck.py \
  --input /app/work/source.csv \
  --output /app/work/paired_audit.json \
  --value score --group condition --paired-by subject_id
```

示意输出片段（仅说明接口，数值不代表任何正式案例）：

```json
{
  "status": "ok",
  "profile": {"rows_input": 20, "exact_duplicate_rows": 0},
  "comparison": {
    "design": "paired",
    "complete_pairs": 10,
    "mean_difference": 1.2,
    "mean_difference_ci": [0.4, 2.0]
  }
}
```

实际运行时须将合成示例替换为 `/input/case.json` 指定的材料，并按该案例的 `output_contract` 生成 `/app/output/result.json`，最后执行 `verify_contract.py`。
