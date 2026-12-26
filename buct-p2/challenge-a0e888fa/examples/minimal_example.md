# 最小调用示例（完全合成，不是正式案例答案）

此例只说明接口和证据链。目录可任意放置；正式运行使用 `/input`、`/app/work` 和 `/app/output`。

## 1. 合成输入

`case.json`：

```json
{
  "case_id": "SYNTHETIC_DEMO",
  "output_contract": ["case_id", "status", "summary", "artifacts", "sources", "uncertainty"]
}
```

`workorder.json`：

```json
{
  "business_key": "sample_id",
  "duplicate_action": "keep_first",
  "steps": [
    {"action": "missing", "field": "value", "sentinels": ["-999"], "then": "blank"},
    {"action": "convert_unit", "field": "value", "from": "ng/mL", "to": "mg/L", "factor": "0.001"}
  ]
}
```

`table.csv`：

```csv
sample_id,value,unit
S01,2.5,ng/mL
S02,-999,ng/mL
S03,0,ng/mL
```

`task.md` 只需说明这是按工单清洗的合成汇总表。实际案例中应提供并组织方真实任务文本，不能用本例替代。

## 2. 调用

```bash
python /skills/weekly-skill/scripts/clean_data.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --out-dir /app/output
```

随后独立核验：

```bash
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --out-dir /app/output \
  --write /app/work/verification.json
```

## 3. 示意输出

`cleaned.csv` 的三个科学值列应分别表现为 `0.0025`、空白、`0`；空白不是填补结果，真值零没有被当成缺失。`changes.csv` 会记录前两次值变化（单位换算、哨兵清空），`raw_values.csv` 仍保存 `2.5`、`-999`、`0` 的原值。`result.json` 的 `case_id` 为 `SYNTHETIC_DEMO`，并含合同要求的全部字段；`verification.json` 应显示 `PASS`。

若输入没有可识别表格，示例驱动会返回非零状态并写 `status=failed` 的合同完整结果，而不是生成上述示意值。
