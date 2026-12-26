---
name: academic-evidence-slides
description: "面向论文汇报、答辩、模板迁移、起始 deck 局部编辑与多轮修订：在固定受众、时长和准确页数下，从实际科研材料建立证据账本，保留真实 slide→layout→master→theme 继承，生成可编辑 PPTX、页级证据映射、带承接的备注、版本快照、PDF/逐页 PNG 和诚实合同结果。"
---

# 学术 PPT：证据先行、局部可改、逐页可验

## 1. 何时使用与完成定义

读取 `/input/case.json`、`/input/task.md` 及它们实际指向的论文、补充材料、图片、模板和起始 deck。文件名或领域标签不是内容证据；不得使用另一案例、记忆或通用知识补造科学事实。工作文件放 `/app/work`，交付放 `/app/output`，绝不原地修改输入。

只有以下项目同时满足才可把状态改为 `complete`：

1. 受众、语言、总时长、问答预留、页序和**准确页数**服从任务；PPTX、PDF、PNG 三者页数一致。
2. 新建稿来自题给真实模板；编辑稿从题给真实起始 deck 的副本继续。每页有可解析的 `slide → slideLayout → slideMaster → theme`，模板部件未被默认主题替换。
3. 研究问题、方法、关键结果、限制/边界和结论形成适合受众的主线；一页一个可核验主张，而不是一个“结果 1”标签。
4. 数字、有效数字、单位、样本量、条件、区间、效应方向、符号、图表号和限定词与原文一致；每项事实可回到页级证据 ID。
5. 图表确实对应所称论文图号/面板；原图、重绘图和示意图的身份明确，无占位图或凭空曲线。
6. 每页备注增加口头解释、上下文和前后承接，不重复整屏 bullets；各页建议用时合计符合任务。
7. 局部修改只触及授权页；前后快照、逐页文本/哈希 diff、修改原因、版本号和回退路径齐全。
8. 实际导出全册 PDF 与每页 PNG，并实际逐页看过；文字、字体、图表、页脚、对比度和裁切检查有页级记录。
9. `result.json` 的 `case_id` 与原输入完全一致，保留原 `output_contract` 所有字段，路径指向真实存在的交付物，合同校验通过。

缺材料、源文未报告、无法判断、工具缺失和运行失败是不同状态。做不到时尽早保存 `partial`/`failed`，列出未完成页和限制；不能把“文件存在”写成“科学正确”或“视觉通过”。自动入口始终先给 `partial`，由 Agent 完成科学与视觉复核后才可更新状态。

## 2. 先运行自动基线，尽早落盘

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

脚本仅依赖 Python 标准库；Pillow 只是可选图片尺寸回退，不需要 pip。它按“case 显式路径 → task 显式路径 → 排除后的输入目录扫描”发现材料，不把 task 正文、`case.json`、work/output、版本目录或 `result/audit/run_log/evidence/slide_plan` 等生成物当科研来源。PDF 用实际 `pdftotext` 全文提取；没有文本层时如实报告，并按第 3 节 OCR，而非猜内容。

自动入口会：

- 记录输入哈希、来源优先级、工具命令与退出码；从真实来源句建立证据账本和准确页数的页纲。
- 新建时复制真实模板 package，按角色选实际 layout 并写入 placeholders/fallback 文本框；保留 master/theme。
- 有起始 deck 时逐字节保留其部件，仅应用 case 中或 `--edits` 指定的局部编辑；没有安全编辑指令时宁可不修改并标 partial，也不把原稿换成新稿。
- 写备注、证据映射、页纲、前后快照、逐页 diff、版本/修改日志和合同骨架；运行继承/关系/几何/图片/备注审计。
- 有 LibreOffice 和 Poppler 时真实导出 PDF 和全部 PNG；没有或失败时保留 PPTX 并明确缺失，不伪造渲染。

**自动正文是抽取式可编辑基线，不是最终科学叙事。**自动标题至多 52 个字符，优先选择较简洁、可核验的主张句；完整原句仍留在证据账本。每页 `claim_curated:false` 表示必须做页级主张编辑，`scientific_final_ready` 不会由脚本自动置真。原句引用图/表时，该页保持 `incomplete_missing_identified_visual`，直到插入带非空 `label` 与 `source` 的已识别视觉；仅改标题或文件渲染成功都不能解除科学与视觉门禁。立即按下面流程重组、压缩和补图。900 秒/64 请求预算建议：来源与约束 20%，证据/页纲 20%，制作 25%，导出和逐页修订 25%，合同/记录 10%。约剩 180 秒停止美化，优先科学错误、准确页数和导出；约剩 60 秒冻结内容并保存诚实 partial。

## 3. 科学内容工作流：账本先于 prose

### 3.1 输入台账与全文定位

1. 原样记录 `case_id`、完整 `output_contract`、指定模板、起始 deck、论文/补充材料、必须保留/删除页、目标页、命名与格式约束。case 显式来源优先于 task 引用；task 只提供约束，不作为论文事实。
2. 对每个输入记录绝对路径、SHA-256、可读性、提取工具和版本。缺失路径、存在但不可读、作者未报告分别写清。
3. PDF 优先保留版面提取全文，以 PDF 页序号为主，另记印刷页码（若能确认）。记录章节/小节、图表号、表行列、面板。文本层失败时才对必要页 OCR，并将 OCR 数值标为待双人/双工具复核。
4. 自动生成结果、上次 `result.json`、运行日志、PNG/PDF 导出件不能反向成为科学来源；复用上一轮 PPTX 只能作为编辑基底，不能证明其中事实。

### 3.2 每条事实一个证据单元

在 `/app/output/evidence_ledger.json` 维护：

```text
evidence_id | source_file + sha256 | PDF页/印刷页 | section | 原图表号/面板
kind | verbatim_excerpt 或忠实释义 | 精确数值/单位/条件 | confidence | uncertainty
```

- `E0001` 等内部 ID 不替代论文原图号。幻灯片重排后仍称“论文图 3”，不得改成“图 1”造成身份漂移。
- 保留比较对象、对照组、实验条件、统计区间、样本量、有效数字和效应方向。不能把相关写成因果、作者推测写成已证实结论、单一样本写成普遍规律。
- 摘要、正文、图表冲突时记录三者定位，回上下文核对；不能静默选择或按印象取整。未解决就并列呈现或标未知。
- 一个页级事实主张至少对应一个证据 ID；导航/封面可映射论文题名和任务约束。没有证据的句子删除或明确标“材料未报告”。
- 对每个进入页面的数字做“页面值 ↔ 原句/表单元格”逐项核对；单位换算必须保留原值、公式和换算值，不能覆盖原值。

### 3.3 图表身份比“有图”更重要

插入前建立 `figure identity card`：来源文件与页、原图号/面板、图注、坐标轴及单位、图例/组别、误差线或显著性标记、正文对应结论、允许的重排/裁剪。

- 能从原论文取得清晰原图时优先引用原图，页下短来源、证据映射和备注使用同一图号/面板。
- 只有真实数据表/源数据可读时才重绘可编辑图表；记录数据单元格到系列/点位的绑定。位图估数不得伪装为原始数据。
- 示意图必须显著标“机制示意/非实验数据”，且只表示源文支持的关系；不得生成看似结果的曲线、显微图或统计标记。
- 图片默认等比 `contain`：`scale=min(W/w,H/h)`，居中，不分别拉伸宽高。裁剪不得丢掉坐标轴、图例、误差线或面板标识；记录裁剪参数。
- 任务提到图 3b 时，实际插入的必须能由图注和面板标签确认是图 3b，而不是“相似图”。图缺失或身份不清时保留明确限制，不用装饰图补位。

## 4. 受众、时长、故事线与页级金标准

先确定听众已经知道什么、需要决定什么、哪些术语必须解释。评审/导师通常更关心证据强度与局限，同行更关心方法和可复现性，跨学科听众需要先定义术语；任务原要求优先于这些经验规则。

总演讲时间减去任务规定的问答时间后分配到页。每张结果页需要读图和解释，不能只按字数均分。页纲 `/app/output/slide_plan.json` 至少包含：

```text
slide_id | narrative_role | audience_purpose | one_sentence_claim | seconds
layout/layout_part/placeholder_plan | evidence_ids | source_figure_table
on_slide_text | speaker_intent/transition | uncertainty | acceptance_check
```

常见主线是“为什么重要 → 问题/缺口 → 方法怎样回答 → 哪些结果支持 → 证据边界 → 结论/下一步”，但不能为套结构牺牲论文实际逻辑。固定页数下优先压缩背景、合并方法细节和复用全局图例，不牺牲核心结果与限制，不偷偷加页。

每页遵守：

- 标题直接写一个忠实结论或问题；整页只证明这个主张。其他内容移入后续授权页或备注，不堆积第二主张。
- 页面通常 1 个主张 + 2–4 条短支撑 + 1 个明确图表/证据视觉；这是密度起点而非硬编码科学规则。超过约 700 字符或 12 段会触发审计警告，仍需实看。
- 优先删复述，再压缩措辞，再调整图/文占比；保留数字、限定词和图注。不得用 8 pt、隐藏文字、越界或整页栅格化“解决”溢出。
- 验收条件写成可检查句子，例如“处理/对照与论文图 2b 一致，1.0→2.0 units 未取整，结论仅限 tested samples”。

## 5. 在真实模板中生成；在真实起始 deck 中局部编辑

### 5.1 新建或模板迁移

1. `BASELINE` 必须是指定模板。从 package 副本建页，禁止无路径默认演示文稿、仅贴模板截图或另换主题。
2. 按实际 placeholder 类型、layout 名和几何选封面/正文/双栏/图页，不盲猜 layout 索引。记录每页 layout part、master、theme 和 placeholder fallback。
3. 优先写 title/body/content/picture placeholder，让字体、颜色、位置从 layout/master/theme 继承。占位符不足时，选同一 master 下最近的真实 layout；仍不足才在版心新增普通文本框，并记录 fallback。不得伪造 placeholder 或默认 master。
4. 保留模板 logo、背景、页脚和装饰的继承关系；主题字体需用 `fc-match` 等实际检查。审计中的继承哈希通过不等于渲染没有字体替换。

### 5.2 局部编辑与多轮迭代

`BASELINE` 必须是实际起始 deck。先读 task 的授权页（如“只改第 2 页”），将结构化修订写为 `/app/work/edits.json`：

```json
{"slides": [{
  "slide": 2,
  "title": "一条与证据一致的页级主张",
  "bullets": ["保留原有效数字、单位与条件的支撑"],
  "evidence_ids": ["E0004"],
  "notes": {"transition": "说明上一页为何导向此页，以及下一页将检验什么", "uncertainty": "仅覆盖原文条件", "seconds": 75},
  "figures": [{"path": "/input/original_figure.png", "label": "论文图2b", "source": "paper.pdf, PDF p.5, Fig. 2b"}]
}]}
```

然后对同一 case 运行：

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output --edits /app/work/edits.json
```

- 第一次从起始 deck 副本修改；后续在同一 output 且 case/baseline/上一版哈希匹配时，从当前交付版继续并生成 `v002`、`v003`，不是重建整册。
- 只改目标 slide XML、其备注和显式插入的图片关系。`deck_diff.json` 必须证明非目标页及其备注不变，layout/master/theme 不变。若违规，回退而非修改报告。
- `op:"delete"`、`op:"add_after"` 只能用于任务中另行出现的、肯定式且明确针对 slide/page 的增删动词及其明确目标，例如“删除第 2 页”“add a slide after slide 1”。普通页码提及、总页数、“只改第 2 页”、不带 slide/page 对象的 `remove 2`，以及 `do not delete`/`不要删除` 等否定句均不构成结构授权；未授权或目标有歧义的结构操作会被跳过并记录，而不是猜测目标。增删后重新同步页纲、证据、备注、页码和准确页数，非目标页仍须原始哈希保持。不能靠增删绕过局部约束。
- 每轮在 `change_log.json` 写页码、原因、编辑规格哈希、前后版本和修改数量。`versions/vNNN_before.pptx` 与 `vNNN_after.pptx` 是真实快照。回退时复制对应 before 到工作副本，再重新审计和整册渲染；不得直接改快照。
- 如果用户只要压缩/换受众/换语言，保持术语、符号、数字、图表身份与证据 ID；语言变化不授权科学含义变化。

## 6. 备注是讲解增量，不是 bullet 副本

每页备注包含：

1. **讲解增量**：定义术语、解释读图顺序、比较对象、因果/相关边界或常见疑问；不要重复屏幕句子。
2. **承接**：上一页为什么导向本页、本页结束后下一页回答什么。封面写开场，末页写收束/问答，不写虚假“下一页”。
3. **证据**：证据 ID + 原文件名 + 页/节/原图表号；与 `evidence_map.json` 同步。
4. **不确定性**和**建议用时**。缺证据不能写空备注凑数。

备注随对应 slide 的 notesSlide 保存；自动审计排除仅日期/页码的伪备注。科学复核时还要检查备注没有引入页面上未呈现的新数字或更强结论。

## 7. 真实渲染、视觉复核与修订闭环

稳定输出（原合同另有命名时服从原合同）：

```text
/app/output/presentation.pptx
/app/output/presentation.pdf
/app/output/png/slide-001.png ... slide-NNN.png
/app/output/evidence_ledger.json
/app/output/evidence_map.json
/app/output/slide_plan.json
/app/output/discovery.json
/app/output/audit.json
/app/output/deck_diff.json
/app/output/change_log.json
/app/output/versions/vNNN_before.pptx, vNNN_after.pptx
/app/output/run_log.json
/app/output/contract_check.json
/app/output/result.json
```

导出后先核对 PPTX/PDF/PNG/任务页数，再看全册一致性并逐页放大检查：标题与正文截断、异常换行、元素重叠/越界、字体回退/乱码、低对比、图片变形/裁切、坐标轴/图例可读性、图号/面板、页脚页码、空白页、密度和备注页序。渲染尺寸建议 150 DPI；PNG 数量不等于视觉通过。

每轮渲染开始先删除 output 中旧的 `presentation.pdf` 与 `png/*.png`；即使显式 `--no-render` 或 LibreOffice/Poppler 失败，也不得让上一轮文件冒充本轮结果。`result.json` 的 PDF/PNG 路径仅取自本轮 `render` 成功记录，而不是目录扫描。发现问题时：回到 PPTX 源修复 → 记录页码/原因/版本 → 整册重导 → 复查修复页及全册回归。不得只修 PNG/PDF 粉饰。只有 Agent 实际查看全部页面后，才能把 `run_log.json` 的 `visual_checked` 改为 true，并写每页检查记录；否则列出 unchecked pages。

确定性审计可单独运行：

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  /app/output/presentation.pptx --baseline /input/实际起始deck或模板.pptx \
  --expected-slides 实际页数 --require-notes --report /app/output/audit.json
```

审计覆盖内部关系目标、继承链、与 baseline 的语义 XML 指纹、placeholder 回指、显式几何/字号、图片缺失与宽高比、逐页备注和密度警告。未知图片格式会警告而非静默通过；继承字号、科学解释、图号一致性和视觉质量仍需人工/Agent 复核。

## 8. 合同、异常与最终交付

`result.json` 必须由实际合同和实际文件生成：保留原 `case_id`、所有声明字段及其类型；构造前递归解析本地 `$ref`，对象/数组按解析后的 schema 构造，不用字符串替代对象，也不为 `minItems`、`minimum`、`minLength` 编造填充值。`additionalProperties:false` 时不加扩展字段，把状态/来源/不确定性/修改记录放入合同指定位置。校验器递归检查嵌套 required/type/enum/const/items，并要求声明的产物路径真实存在且解析后仍位于 result 所在 output 内；路径不存在就写合同允许的空值并诚实失败，不声称 PDF/PNG 已生成。最后再次运行合同工具，保存真实 stdout/stderr/退出码。

- `baseline_mismatch`、`broken_inheritance`：从正确基底副本修复，不改成默认模板。
- `orphan_placeholder`、`missing_part`、图片关系缺失：换真实 layout/placeholder 或修复 OPC 关系，不伪造通过。
- 页数不符、越界、过小字号、密度警告、图片拉伸、缺备注：回到对应源页修复并重渲染；无法同时满足约束则 partial。
- 模板/论文缺失或不可读：列实际搜索路径和缺失项；不拿另一篇论文或默认 deck 替代。
- LibreOffice/Poppler/字体缺失：保留可编辑 PPTX、证据、版本与错误日志，明确 PDF/PNG/视觉检查未完成。
- 自动草稿、科学未复核、视觉未复核、合同失败均不得标 complete；不声称平台分数、基础 Agent 增益或正式案例结果。
