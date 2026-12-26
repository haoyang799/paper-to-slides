# 最小示例：只把一个错字标签改成给定双语

这是说明调用方式的最小案例，不是平台隐藏测试答案。

## 给定输入

- `case_id`：`demo-bilingual-label`
- 原图：`original.svg`，其中 `target` 的文字为 `Oxygn evolution`，`fixed` 的文字为 `Cathode`。
- 目标：只修改 `target`。
- 已确认中英对照表（逐字使用，不另行翻译）：英文 `Oxygen evolution`；中文 `析氧反应`。
- 输出语言：`bilingual`，英文在上、中文在下；`Cathode` 保持英文。
- 字体：沿用原图无衬线字体。

本例的 `output_contract` 假设为：

```json
{
  "type": "object",
  "required": ["case_id", "status", "image", "label_check"],
  "properties": {
    "case_id": {"type": "string"},
    "status": {"enum": ["complete", "partial"]},
    "image": {"type": "string"},
    "label_check": {"type": "string"}
  },
  "additionalProperties": false
}
```

## 文本级修改

将原节点：

```xml
<text id="target" x="20" y="30" font-size="16">Oxygn evolution</text>
```

改成同一个节点内的定位多行文本；箭头、电极、颜色和 `fixed` 节点均不改：

```xml
<text id="target" x="20" y="20" font-size="16"><tspan x="20" y="20">Oxygen evolution</tspan><tspan x="20" dy="18">析氧反应</tspan></text>
```

不能把合法行内上下标误拆成多行。例如 `<text>CO<tspan baseline-shift="sub">2</tspan></text>` 的核对文字为 `CO2`；若案例给定 Unicode `CO₂`，则实际文字也必须逐字采用 `CO₂`，不能自行替换。

## 实测框与审计规范

以下数值仅为可运行示例。真实任务必须渲染后重新测量：

```json
{
  "language": "bilingual",
  "minimum_gap": 2,
  "labels": [
    {
      "id": "target",
      "lines": ["Oxygen evolution", "析氧反应"],
      "lang": "bilingual",
      "bbox": [15, 5, 145, 40]
    }
  ],
  "protected_ids": ["cell", "arrow", "fixed"],
  "keep_clear": [
    {"id": "fixed-label-region", "bbox": [280, 10, 75, 20]},
    {"id": "cell-region", "bbox": [20, 70, 360, 70]}
  ]
}
```

运行：

```bash
python /skills/weekly-skill/scripts/svg_label_audit.py --before /app/work/original.svg --after /app/work/edited.svg --spec /app/work/svg_audit_spec.json --report /app/work/svg_audit.json
```

预期为 `SVG AUDIT PASS`。若把 `析氧反应` 改成其他文字、改变 `arrow` 的 `d`、或让实测框重叠，审计必须失败；不能通过删除规范项来消除错误。

## 交付记录

`/app/output/label_check.json` 应记录两行期望/实际文字、双语要求、未改的 `Cathode`、上下标规则、实测框、保护元素和渲染目检结果。`/app/output/result.json` 在上述假设契约下可以是：

```json
{
  "case_id": "demo-bilingual-label",
  "status": "complete",
  "image": "/app/output/edited.svg",
  "label_check": "/app/output/label_check.json"
}
```

只有实际文件存在、图稿和标签均检查完成后才能写 `complete`，最后执行：

```bash
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```
