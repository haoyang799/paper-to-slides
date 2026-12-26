# 最小调用示例（接口示意，非正式案例结果）

以下文件名、受众、4 页和 6 分钟只用于演示接口；未附论文、模板、起始 deck 或预制答案，也不表示已运行组织方固定案例。

## 1. 示意输入

```text
/input/case.json
/input/task.md
/input/paper.pdf
/input/template.pptx
/input/figure_2b.png
```

`case.json` 的示意结构：

```json
{
  "case_id": "demo-only-001",
  "template": "/input/template.pptx",
  "sources": ["/input/paper.pdf"],
  "output_contract": {
    "type": "object",
    "required": ["case_id", "presentation", "status"],
    "properties": {
      "case_id": {"type": "string"},
      "presentation": {"type": "string"},
      "status": {"type": "string"}
    }
  }
}
```

`task.md` 示意写“面向实验研究同行，6 分钟，恰好 4 页，使用指定模板”。真实运行必须读取原文件，不能照抄这些示意约束。

## 2. 自动生成可编辑基线

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output
```

预期行为而非预造结果：从 `paper.pdf` 提取原句和页码，先建立证据账本，再从 `template.pptx` 的真实 layout 建 4 页；生成带承接和证据 ID 的备注、页纲、证据映射、v001 快照与 diff；有 LibreOffice/Poppler 时导出 PDF 和 4 张 PNG。自动结果保持 `partial`，等待 Agent 科学与视觉复核。

## 3. 只修改第 2 页并插入已确认身份的原图

Agent 先核对论文图 2b 的图注、面板、坐标轴、图例与单位，再把 `/app/work/edits.json` 写为：

```json
{
  "slides": [{
    "slide": 2,
    "title": "由实际证据E0004支持的单一结论句",
    "bullets": ["原样保留数字、单位、比较对象与限定词"],
    "evidence_ids": ["E0004"],
    "notes": {
      "transition": "先承接第1页的问题，再说明第3页如何检验该结论",
      "uncertainty": "结论仅覆盖原文所述实验条件",
      "seconds": 90
    },
    "figures": [{
      "path": "/input/figure_2b.png",
      "label": "论文图2b",
      "source": "paper.pdf, PDF p.5, Fig. 2b"
    }]
  }]
}
```

此 JSON 中的文字是字段示例，不是科学答案。实际标题和 bullets 必须来自所建证据账本；E0004 必须确实存在并支持该页。

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output --edits /app/work/edits.json
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

相同 case/baseline/上一版哈希下，这次生成 v002。`deck_diff.json` 应证明第 1、3、4 页及其备注不变，layout/master/theme 不变；若有变化则回退并排查。若 task 是“编辑此起始 deck”，case 应把 `template` 换成实际 `starting_deck`，第一次也从该 deck 副本局部修改，绝不重建整稿。

## 4. 示意输出结构

```text
/app/output/presentation.pptx
/app/output/presentation.pdf
/app/output/png/slide-001.png ... slide-004.png
/app/output/evidence_ledger.json
/app/output/evidence_map.json
/app/output/slide_plan.json
/app/output/discovery.json
/app/output/audit.json
/app/output/deck_diff.json
/app/output/change_log.json
/app/output/versions/v002_before.pptx
/app/output/versions/v002_after.pptx
/app/output/run_log.json
/app/output/contract_check.json
/app/output/result.json
```

Agent 实际查看全部 PNG、修复源 PPTX、整册重导、复核页数/证据/版本后，才可按合同将状态改为 complete。若渲染器不存在，PDF/PNG 不会凭空出现，`result.json` 保持 partial，并在不确定性与日志中列出缺失；不得把上述示意结构当成已完成运行。
