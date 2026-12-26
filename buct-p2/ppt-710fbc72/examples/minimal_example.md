# 最小调用示例（示意，非正式案例结果）

以下仅说明“论文 + 指定模板 → 可编辑 PPTX + PDF/PNG + 证据/审计”的接口。文件名、10 页和 12 分钟都是为了演示命令而设，未执行这套示意输入，也不代表平台三个固定案例。

## 示意输入

```text
/input/case.json        # case_id 为 demo-template-001；output_contract 由输入给出
/input/task.md          # 面向课题组，12 分钟，恰好 10 页
/input/paper.pdf        # 实际论文，不假设已有答案层
/input/template.pptx    # 组织方指定模板
```

若 task 明确提供 `starting_deck.pptx` 并要求在其上修改，则它替代 template 成为 `BASELINE`，并在原页编辑；不能另建默认 deck。

## 调用与制作

加载 `/skills/weekly-skill/SKILL.md` 后，Agent：

1. 读取实际 PDF 和任务，记录输入哈希，建立证据账本和恰好 10 页的页级计划。
2. 复制模板到 `/app/work/presentation.pptx`，打开该副本；使用真实 slide layouts 和 placeholders，不调用无路径的默认演示文稿构造器。
3. 逐页写主张、内容、原论文图表、备注证据定位；统一主题字体/颜色/页脚/页码，等比放置图片。
4. 在 `/app/output` 保存 PPTX 和证据映射，导出全册 PDF 与 10 张逐页 PNG，并实际查看。
5. 执行：

```bash
cp /input/template.pptx /app/work/baseline.pptx
python3 /skills/weekly-skill/scripts/audit_pptx.py \
  /app/output/presentation.pptx \
  --baseline /app/work/baseline.pptx \
  --expected-slides 10 \
  --require-notes \
  --report /app/output/audit.json
python3 /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json \
  --result /app/output/result.json
```

## 示意输出结构

```text
/app/output/presentation.pptx       # 10 页、可编辑、真实继承链
/app/output/presentation.pdf        # 全册 10 页
/app/output/png/slide-001.png ... slide-010.png
/app/output/evidence_map.json       # 每页主张→原论文页/节/图表→备注
/app/output/audit.json              # 自动审计原始结果
/app/output/run_log.json            # 工具、字体、修改、导出、视觉检查记录
/app/output/result.json             # case_id + 原 output_contract 全字段
```

若实际只能完成 PPTX，而 LibreOffice 不可用，则 `result.json` 应标 partial，列出未生成的 PDF/PNG、未完成的视觉检查和导出错误；仍保留可编辑文件、证据映射与合同校验。不得把上述示意结构写成已经发生的正式运行结果。
