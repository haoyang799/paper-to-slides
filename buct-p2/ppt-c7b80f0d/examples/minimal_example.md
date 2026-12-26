# 最小调用示例（虚构接口演示，非正式案例答案）

假设平台在运行时提供 `/input/case.json`、`/input/task.md`、一篇实际 `paper.pdf` 和一个实际 `template.pptx`。本例不附带这些二进制，也不代表任何官方论文或测评结果。

## 1. 输入示意

`/input/case.json` 的字段形式示例：

```json
{
  "case_id": "fictional-demo",
  "paper": "paper.pdf",
  "template": "template.pptx",
  "slide_count": 2,
  "audience": "fictional research group",
  "time_minutes": 4,
  "output_contract": {
    "type": "object",
    "required": ["case_id", "presentation", "status"],
    "properties": {
      "case_id": {"type": "string"},
      "presentation": {"type": "string"},
      "status": {"enum": ["success", "partial", "failed"]}
    },
    "additionalProperties": false
  }
}
```

`/input/task.md`：

```text
Create exactly 2 slides for the fictional research group in 4 minutes.
Use the actual template and retain evidence anchors and speaker notes.
```

## 2. 可直接运行的最小入口

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json \
  --task /input/task.md \
  --work /app/work \
  --output /app/output
```

这会生成真实可编辑 PPTX 和 JSON 台账；没有 Agent 策划时状态应为 `partial`，不能将自动抽取稿称为科学审阅完成。环境有 LibreOffice/Poppler 时还会生成真实 PDF 和逐页 PNG。

## 3. 推荐的证据绑定调用

先提取：

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output --extract-only
```

Agent 阅读实际 `/app/work/extracted_sources.json` 后，才可写 `/app/work/curated_plan.json`。下面仅演示字段；`S1:...` ID 是占位符，复制使用会且应该报“unknown evidence_id”：

```json
{
  "contributions": [
    {"statement": "用当前论文原意替换的贡献", "evidence_ids": ["S1:p0001:u0002"]}
  ],
  "slides": [
    {
      "role": "title",
      "title": "用实际论文标题替换",
      "evidence_ids": ["S1:p0001:u0001"],
      "bullets": [],
      "speaker_notes": {
        "emphasis": "汇报范围",
        "transition": "引出研究问题",
        "caveat": "不提前夸大结论",
        "backup": "当前论文标题锚点"
      }
    },
    {
      "role": "limitation",
      "title": "用实际结论边界替换",
      "evidence_ids": ["S1:p0002:u0003"],
      "bullets": [
        {
          "text": "用绑定原句支持的限制替换",
          "evidence_ids": ["S1:p0002:u0003"],
          "evidence_class": "limitation"
        }
      ],
      "speaker_notes": {
        "emphasis": "解释结论不能外推的原因",
        "transition": "结束并进入提问",
        "caveat": "不添加论文未报告的限制",
        "backup": "当前论文讨论段锚点"
      }
    }
  ]
}
```

生成并验证：

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output \
  --plan /app/work/curated_plan.json

python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

实际打开 `/app/output/png/slide-001.png` 和 `slide-002.png` 检查。若修改后重新渲染，必须重新查看；只有所有最终页面均检查后才添加 `--visual-checked`。

## 4. 示意输出

```text
/app/output/presentation.pptx       # 可编辑，真实模板继承
/app/output/presentation.pdf        # 仅真实导出成功时存在
/app/output/png/slide-001.png       # 仅真实渲染成功时存在
/app/output/png/slide-002.png
/app/output/narrative_plan.json
/app/output/evidence_map.json
/app/output/source_ledger.json
/app/output/uncertainty_ledger.json
/app/output/audit.json
/app/output/run_log.json
/app/output/result.json             # case_id=fictional-demo
```

预期 `verify_contract.py` 在字段和类型符合当前契约时输出 `CONTRACT PASS`。这只是接口演示，不是提前准备好的论文内容或正式案例输出。
