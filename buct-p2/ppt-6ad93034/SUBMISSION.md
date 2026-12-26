# 提交说明：Academic Evidence Slides

## 好任务

学术汇报的真实困难是“证据—叙事—模板—修改—导出”彼此断裂：整段论文挤进页面，关键数字被取整，图 3b 被换成相似图，局部改一页却破坏母版或其他页，最后一轮无法回退；只检查 PPTX 是否存在又掩盖 PDF 字体替换和 PNG 裁切。

本作品聚焦一个明确且高频的问题：**在固定受众、时长和准确页数下，把实际科研材料组织成一页一主张的可编辑演示，同时让每项事实、每次局部修改和每页渲染都能独立复核。**它服务论文答辩、组会、文献报告、模板迁移与指定页修订，不代替论文精读、科研数据可视化算法或 PowerPoint 软件本身。

## 好作品

加载 `SKILL.md` 后，Agent 先读实际 case/task 和全文来源，建立带来源哈希、PDF 页/章节/图表号、原句、精确数值与不确定性的证据账本，再写页级金标准；之后才是排版。流程明确要求定量保真、图表身份卡、受众/时间分配、密度控制、备注中的前后承接、逐页视觉复核和源文件回归修复。

统一命令为：

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output
```

新增或加强的能力如下：

1. **真实基底与继承**：新建只从实际 template package 和其 layout 建页；有 starting deck 时从它的副本局部修改，绝不换成默认 deck。审计逐页追踪 slide→layout→master→theme，并比较 baseline 语义 XML 指纹及原始 SHA-256。
2. **可信来源发现**：case 显式路径先于 task 路径，task 正文不是科学来源；扫描排除 work/output、版本和生成 JSON/文本。PDF/DOCX/文本提取失败与作者未报告分别记录。
3. **非空科学基线**：从原句形成稳定证据 ID、页纲和页级映射，按问题/方法/结果/限制分配页面；短来源会复用明确证据而不是留下空白科学页。自动稿始终标 partial，要求 Agent 继续科学重组。
4. **局部编辑与迭代**：`--edits` 接收页号、标题、bullets、证据 ID、转场备注和显式原图映射。只写目标 slide/notes/图片关系；同 case/baseline/上一版哈希下生成 v002、v003。增删页只有结构化授权接口，最终仍受准确页数审计。
5. **可证明的局部性**：保存真实 before/after PPTX 快照，比较每页 slide、relationships、notes 原始哈希和前后文本；非目标页或模板部件变化会列入违规，而不是只生成一份漂亮日志。版本记录含原因、编辑规格哈希和回退步骤。
6. **图表身份与可编辑性**：只有显式映射的原图才嵌入；等比 contain、保留来源/图号说明、为正文留出文本栏。没有真实数据时不生成科研曲线或伪装可编辑数据图。
7. **真实导出和诚实合同**：有 LibreOffice/Poppler 时导出全册 PDF 和逐页 PNG，核对页数并记录实际命令/退出码；缺工具或失败时保留 PPTX 并标限制。`result.json` 根据实际 output_contract 递归生成字段，只有真实存在的文件才进入路径字段；`case_id` 始终来自输入，不可能用 `const:"complete"` 伪造完成状态。

交付接口还包括 `evidence_ledger.json`、`evidence_map.json`、`slide_plan.json`、`discovery.json`、`audit.json`、`deck_diff.json`、`change_log.json`、`run_log.json`、`contract_check.json` 和实际版本快照。README 与最小示例给出完整参数、编辑 JSON、输出和异常边界。

## 好效果：实际自检证据

本次只进行作者侧临时 fixture 测试；**未提交、未运行组织方三个固定案例、未做基础 Agent 对照，也不声称相对 prior best 或任何评分提升。**

实际执行并通过：

- `python3 -B scripts/presentation_pipeline.py --self-test`：
  - 正例验证真实 layout/master/theme 继承、图片关系与比例、非空 notes body；theme 良性命名空间/重序列化变化仍通过。
  - 反例同时检出准确页数错误、越界、显式小字号、孤立 placeholder、图片拉伸、缺备注、缺失关系目标和 baseline 语义不一致；仅页码不算备注。
  - 自动生成验证准确 2 页、每页有证据和备注、可读来源不产生空科学页；task sentinel 与 `result.md` 生成物 sentinel 均未进入证据。
  - 起始 deck 只改第 2 页，断言第 1 页 slide 和 notes 原始 SHA-256 不变，第 2 页确实变化；真实 PNG 原图嵌入、来源标签、比例审计和 `local_preservation_pass` 均通过。
  - 同 output 第二次编辑生成 v002 且局部性通过；初始模板生成后立即结构化编辑也通过。
  - 实际合同通过和错误 case_id 失败路径均通过；严格 `additionalProperties:false` 的嵌套 artifacts 正例通过，而 `const:"complete"` 与 partial 冲突的反例如期失败；`contract_check.json` 记录真实校验结果。
  - 在可用工具上实际完成 LibreOffice PDF 导出、PDF 2 页核对及 2 张 Poppler PNG，输出 `real LibreOffice/PDF/PNG smoke test: PASS`。
- `python3 -B scripts/verify_contract.py --self-test`：通过，包括字段映射、类型、必需项、数值与正反 `case_id` 路径。
- 两个脚本的 `--help` 均返回成功。
- 另在 `/tmp/ppt-6ad93034-visual-check` 用真实临时 template 生成 4 页/6 分钟稿：LibreOffice PDF、4 张 2001×1125 PNG、审计和合同均通过；实际逐页查看了标题、问题、方法、1.0→2.0 units 结果与限制页，未见截断、重叠或越界。
- 随后在同一 output 对第 3 页插入 2:1 测试 PNG，生成 v002 并重新真实导出；非目标/模板保持检查通过。实际查看第 3 页渲染，正文栏、等比图片和来源说明无重叠。该图明确标为 synthetic self-test，不是科研数据。
- 所有自测输入和 Office/PDF/PNG 均在临时目录，提交包不含这些运行产物；无 pip 安装。

### 限制

自测模板是有意最小的 title+body fixture，不覆盖所有商用母版、复杂组合形状、SmartArt、动画或 PowerPoint GUI 行为。标准库审计不能证明继承字号在所有渲染器可读、OCR 数字正确或图表身份无误；自动 PDF/PNG 成功也不等于视觉通过。自动抽取与叙事只是基线，科学准确性和视觉质量仍需 Agent 按 SKILL 逐页复核。PDF 无文本层时脚本会诚实报告，未在自动入口中执行 OCR；复杂 JSON Schema 关键字由保守校验器部分支持，未知关键字不会被伪称完整认证。
