---
name: paper-to-academic-slides
description: >-
  将真实论文 PDF、补充材料和指定 PPTX 模板转换为贡献驱动、页级证据可回溯、可编辑且有真实渲染检查的学术汇报。
  当用户要求论文转 PPT、学术报告、文献汇报、按模板组织研究slides、保留图表/页码证据或生成讲稿备注时使用；
  也适用于固定听众、时长、精确页数和起始 deck 的任务。
---

# 论文 → 可核验的学术 PPT

目标不是“把段落切成 bullets”，而是重建一条**研究问题 → 作者贡献 → 方法如何检验贡献 → 关键证据 → 局限与结论**的讲述链。每页只承担一个主张；主张、数字、图表和备注都必须能回到实际输入。脚本是证据绑定和 OPC/PPTX 执行器，**Agent 的科学判断才是主流程**。

## 1. 标准入口与先保存可交付物

平台入口（不带 `--plan` 时会生成明确标为待科学复核的抽取式 partial 草稿）：

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output
```

推荐先提取、再策划、后生成：

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output --extract-only
```

读取 `/app/work/extracted_sources.json`、`/app/output/source_ledger.json` 以及实际 PDF/补充材料。若时间紧，先运行标准入口保存诚实 partial，再改进；不得等待完美草稿而没有输出。

## 2. 先锁定事实来源与任务约束

1. 读取完整 `case.json` 和 `task.md`。从 case/任务确定 `case_id`、**精确页数、听众、时长、软件/模板要求、输出契约**；不得用默认 8 页覆盖明确要求。
2. 来源优先级：**case 明确指定的实际主论文 PDF → case 明确指定的补充材料/附录 → 其他明确研究材料 → 仅在未指定时自动发现的材料**。任务文字只提供约束，不是论文证据；输出目录、工作目录、旧 `result.json`、证据图和生成 PDF 不得反向成为来源。
3. 主论文用于主结论；补充材料用于稳健性、实验条件和备份证据，不能悄悄替代主论文的核心结果。读取 `excluded` 记录，确认没有选错材料。
4. PDF 加密、扫描件、公式图片或提取失败时，尝试环境已有的真实 PDF/OCR 工具。仍不可读就保留失败状态和空证据，**不得编造页码、图号、公式号、数值或“已读 PDF”**。没有解析器时，PDF 页锚点不可用，不得凭文件名推断。
5. 有 `starting_deck`/起始 deck 时，不带 `--plan` 的入口只做逐字节复制和证据映射，并保持诚实 `partial`；它不代表已完成修改。带 `--plan` 时，脚本在复制后的 OPC 包内只修改计划授权的页面及其备注，逐字节保留未授权页面/备注及其关系和 layout/master/theme，并写出 `adaptation_diff.json` 的文本、备注、哈希前后差异。授权页与非目标页共享 notes part 时必须克隆后再改，原共享备注保持不变。不得用模板重新生成冒充“保留修改”。没有起始 deck 时，必须使用实际 template 的 layout/master/theme，不得新建无关主题。

## 3. Agent 必须完成的科学策划

### 3.1 先写贡献，再排页面

从全文而不是摘要或章节顺序回答：

- 研究缺口是什么，为什么重要？
- 作者自己声称的 1–3 个贡献是什么？对应哪条 evidence_id？
- 每个贡献由哪个方法环节和哪组实验/理论证据支持？哪些只是背景或他人工作？
- 最强证据是什么，成立需要哪些样本、数据集、假设、指标和对照条件？
- 结论边界、失败情形、局限和未解决问题是什么？

页面顺序按上述因果关系安排，而非 `Introduction → Related Work → ...` 逐节压缩。结果/证据页通常占主体；方法细节只保留理解结果所需部分，其余放备份或舍弃。根据听众决定术语解释深度，根据时长分配讲解重点，并严格满足页数。

### 3.2 一页一个可核验主张

标题写结论或问题，不写空泛的“实验结果（二）”。正文使用短而准确的层级要点，每页建议 2–4 条；不要把标题再原样重复为第一条 bullet。一个图表只支持它实际支持的主张，不能把方法示意图当实验结果，也不能把引用工作写成“本文实现”。

每条 bullet 必须绑定真实 `evidence_id`，并标记：

- `own_result`：本文自己的实验、理论或数值结果；
- `own_method`：本文提出的方法/模型/流程；
- `cited_work`：他人或既往工作；
- `schematic`：示意、概念或框架图，不能充当测量证据；
- `limitation`：限制、适用范围或未来工作；
- `context`：研究背景与问题；
- `unclassified`：尚未判明，交付前必须复核，不能标记成功。

### 3.3 锚点、图表和数字的硬规则

- PDF 的 `pdf_page` 是**从 1 开始的物理 PDF 页**；文本材料使用原始 `line_start`/`line_end`。只有原句明确出现时才使用 Fig./Table/Eq. locator；不要由阅读顺序猜图号，不要把印刷页码当 PDF 页码。
- 优先展示实际论文图表。可用已有 PDF 渲染/裁剪工具把对应页或图区域保存到 `/app/work`，再在 `visual.asset` 引用 PNG/JPEG/GIF；保持纵横比和坐标轴，不重绘数据，不使用生成式图片伪造科研结果。
- `visual.evidence_ids` 指向该图的图注或明确引用句；`visual.evidence_class` 如实区分 `own_result`、`schematic`、`cited_work`。图注/裁剪中不得删掉样本条件、误差棒、单位或统计说明。
- 数值、符号、上下标、误差范围和单位逐字核对。不要把 `mV` 写成 `V`，不要擅自四舍五入、换算、补 `±`、把相对提升写成百分点。派生计算若无论文依据不得冒充原文；脚本未匹配的数字会进入 uncertainty ledger。
- 至少一个明确限制主张；论文未报告时写“本文未报告该方面的验证”，不能自行补一个领域常识局限冒充作者结论。

### 3.4 备注不是页面复读

每页 `speaker_notes` 包含四项：

- `emphasis`：如何解释证据与主张之间的逻辑，而非朗读 bullet；
- `transition`：为什么下一页是当前论证所需；
- `caveat`：条件、证据类别、不确定性或不得外推之处；
- `backup`：被追问时可打开的来源/图表及补充证据。

备注不能引入未绑定的新结果，也不要只复制页面文字。标题页和结论页同样需要讲稿与过渡。

## 4. 写入证据绑定策划并生成

从 `/app/work/extracted_sources.json` 复制**实际存在**的 evidence_id，创建 `/app/work/curated_plan.json`。以下只是结构示例，所有 ID 和文字都必须替换为当前论文内容：

```json
{
  "contributions": [
    {"statement": "作者贡献的一句话忠实概括", "evidence_ids": ["S1:p0003:u0007"]}
  ],
  "slides": [
    {
      "role": "title",
      "title": "论文实际标题",
      "purpose": "建立论文身份与汇报范围",
      "evidence_ids": ["S1:p0001:u0001"],
      "bullets": [],
      "speaker_notes": {
        "emphasis": "本页如何界定汇报范围",
        "transition": "为何先讲研究缺口",
        "caveat": "标题页不提前宣称结果",
        "backup": "S1 的真实标题锚点"
      }
    },
    {
      "role": "result",
      "title": "由实际证据支持的一句结论",
      "purpose": "验证第一项贡献",
      "evidence_ids": ["S1:p0007:u0012"],
      "bullets": [
        {
          "text": "保留原条件和单位的短主张",
          "evidence_ids": ["S1:p0007:u0012"],
          "evidence_class": "own_result"
        }
      ],
      "visual": {
        "kind": "source_figure",
        "asset": "/app/work/actual_figure.png",
        "caption": "忠实保留必要图注条件",
        "evidence_ids": ["S1:p0007:u0012"],
        "evidence_class": "own_result"
      },
      "speaker_notes": {
        "emphasis": "解释图中哪一比较支持标题",
        "transition": "下一项证据为何必要",
        "caveat": "只在外推条件内解释",
        "backup": "补充材料中的真实 evidence_id 或锚点"
      }
    },
    {
      "role": "limitation",
      "title": "结论的适用边界",
      "evidence_ids": ["S1:p0009:u0004"],
      "bullets": [
        {"text": "论文实际限制", "evidence_ids": ["S1:p0009:u0004"], "evidence_class": "limitation"}
      ],
      "speaker_notes": {
        "emphasis": "区分已证明与未证明",
        "transition": "收束到 supported takeaway",
        "caveat": "不把局限扩大成否定全部工作",
        "backup": "真实讨论段落"
      }
    }
  ]
}
```

页数必须与任务完全一致；上例仅展示字段，不是要求三页。生成：

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output \
  --plan /app/work/curated_plan.json
```

起始 deck 可使用同样的完整计划，也可用显式 `slide` 页码授权稀疏修改；未列出的页面不改动。例如 `{"contributions": [...], "slides": [{"slide": 2, "title": "有证据的新标题", "evidence_ids": ["实际ID"], "bullets": [...], "speaker_notes": {...}}]}` 只编辑第 2 页。条目设 `authorized: false` 或 `preserve: true` 可明确保留。空计划、全部保留或不带计划均无授权编辑，结果必须保持 `partial`。生成后检查 `adaptation_diff.json` 的 `authorized_slides`、`changed_slides`、前后 diff 和保留断言。

## 5. 技术审计之后还要逐页看渲染

1. 阅读 `audit.json`：精确页数、实际 layout/master/theme 语义继承、占位符、关系、Content Types、越界、显字号、图片纵横比、每页非空且非重复备注必须 PASS。
2. 阅读 `run_log.json` 的真实 LibreOffice、`pdfinfo`、`pdftoppm` 返回记录。PDF 页数与 PNG 数量都必须等于要求页数；没有渲染器就诚实保留缺失，不得伪造成功。
3. **逐张打开最终 `png/slide-*.png`**，检查文字截断/重叠、标题换行、图注和单位、图表裁剪、项目符号、字体替换、页脚、模板配色、视觉主线和证据类别。技术 PASS 不等于视觉 PASS。
4. 有问题就修改 curated plan 或合法资产并重新生成；每次重渲染都要重新查看最终 PNG。只有全部最终页面实际检查通过后，才可在最后一次命令附加 `--visual-checked`。
5. 最后验证原始输出契约：

```bash
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

`result.json` 的 `case_id` 和全部 `output_contract` 字段必须来自当前 case；文件路径只指向真实存在的产物。自动草稿、未绑定主张、数字未核实、无备注策划、无限制页、渲染/视觉未查或技术失败时保持 `partial`，不要强行改成成功。

## 6. 输出与异常交付

正常运行生成：

- `presentation.pptx`：可编辑文本/占位符/图片，真实模板继承；
- `presentation.pdf` 与 `png/slide-001.png ...`：渲染器可用时的真实导出；
- `narrative_plan.json`：听众/时长/页数、证据绑定贡献和页序；
- `evidence_map.json`：逐页逐 bullet 的原句、来源、PDF 页或行号、明确图表/公式 locator、证据类别和数字检查；
- `source_ledger.json`：来源哈希、提取方式、优先级与排除项；
- `uncertainty_ledger.json`、`audit.json`、`run_log.json`、符合契约的 `result.json`；起始 deck 另有 `adaptation_diff.json`。
- `result.json` 只声明本次运行实际存在的路径；初次契约验证有任何错误都会强制 `partial`，重建后再次验证最终 JSON。实际 `partial`/`failed` 不会被不兼容的状态 `const` 覆盖；无法同时满足时会保留契约失败并返回非零。

缺模板、无可读论文、未知 evidence_id、策划页数错误或资产缺失时，脚本返回非零并尽量写诚实 `result.json`；此时说明具体阻断，不能生成空壳 PPTX 冒充完成。对起始 deck 的保留、自动抽取草稿和人工视觉检查是三种不同状态，不得混称。
