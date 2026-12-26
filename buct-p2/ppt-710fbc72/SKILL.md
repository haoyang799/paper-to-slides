---
name: academic-template-adapter
description: 将真实论文或科研材料套入题给 PowerPoint 模板或指定起始 deck，在固定受众、时长和页数内生成可编辑 PPTX、全册 PDF、逐页 PNG、逐页证据备注与可复跑审计。适用于学术汇报、论文答辩、文献报告、模板迁移、起始 deck 改编及批量格式统一；强制保留 slide→layout→master→theme 继承和占位符关系，不以空白默认演示文稿冒充模板，不编造科学内容或渲染结果。
---

# 学术 PPT 模板与格式适配

## 目标与完成定义

以**题给模板/起始 deck 为唯一版式基底**，把实际论文组织成能讲清楚、能继续编辑、能逐页追溯的汇报。核心不是“看起来像模板”，而是每页都有可解析的 `slide → slideLayout → slideMaster → theme` 链，页级主张和图表能回到原文定位，全册渲染经过实看。

只有同时满足以下条件才标 `complete`：

1. 受众、总时长、页数严格服从 `/input/task.md` 和 `/input/case.json`，页数一页不多、一页不少。
2. 从指定文件的副本开始编辑；每页继承链真实存在，模板/起始 deck 的 layout、master、theme 未被默认主题替换。
3. 论文问题、方法、结果、限制构成主线；数字、单位、符号、图号、表号和不确定性未被改写。
4. 每页有单一页级主张、适量支撑内容、讲稿及证据定位；引用的图表确实出现在所引页。
5. 全册字体、字号阶梯、主题色、页脚、页码、标题位置和图表比例一致；无页面越界、明显溢出或不可读缩小。
6. PPTX 可编辑，全册 PDF 与每页 PNG 均实际生成；逐页视觉检查有记录，失败项没有被文字宣称掩盖。
7. `/app/output/result.json` 保留原始 `case_id` 和 `output_contract` 所有字段，最终合同校验通过。

任何一项做不到时仍交付可用部分，状态标 `partial` 或 `failed`，明确限制，不猜数据、不伪造检查。

## Harbor 路径、预算与优先级

- 技能安装位置：`/skills/weekly-skill/`；审计器为 `/skills/weekly-skill/scripts/audit_pptx.py`，合同校验器为 `/skills/weekly-skill/scripts/verify_contract.py`。
- 只读输入：`/input/case.json`、`/input/task.md`；论文、图片、模板、起始 deck 等按这两个文件中的实际路径寻找。路径若相对，以题目声明的输入根解析，并记录解析后的绝对路径。不得按文件名标签猜论文内容。
- 资源清单：读取运行环境提供的 `environment/resources.yaml`；先用实际命令确认 Python、LibreOffice、PDF/图像工具与字体是否可用，不把清单当作已执行成功的证据。
- 中间文件：`/app/work/`；源文件永远不在原地修改。最终文件：`/app/output/`。
- 预算：最多 64 次模型请求、900 秒；单次回复上限不是延长总预算的理由。保留导出、审计、视觉检查和合同收尾时间。

建议时间盒：输入/事实提取 20%，证据与页纲 20%，模板内制作 25%，导出与逐页修复 25%，审计/合同/记录 10%。若剩余约 180 秒，停止美化，优先导出全册、修复科学错误和完成合同。若剩余约 60 秒，冻结内容，保存已有产物与诚实 partial。

**尽早落盘：**完成输入盘点后就在 `/app/output/result.json` 写类型正确的 partial 骨架；有可用 PPTX 后立即复制到输出，之后增量改进。不得等最后一次请求才首次保存。

## 0. 首选自动草稿：先得到真实 deck

对“模板+论文新建”先运行已自测的一命令入口，不要先停留在页纲或代码建议：

```bash
python /skills/weekly-skill/scripts/audit_pptx.py --case /input/case.json --task /input/task.md --work /app/work --output /app/output
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

该标准库入口从真实模板副本构建准确页数的 PPTX，保留 `slide → layout → master → theme`，写入逐页证据备注，更新 OPC 关系和内容类型，并运行继承审计；有 LibreOffice 时继续导出全册 PDF 和逐页 PNG。它生成 `presentation.pptx/pdf`、本次 `png/slide-*.png`、`evidence_map.json`、`evidence_ledger.json`、`slide_plan.json`、`deck_diff.json`、`change_log.json`、`audit.json`、`run_log.json` 与类型正确的 partial `result.json`，不依赖 pip 或默认主题。

自动正文是从论文提取的句子，**只是可编辑基线，不是最终科学叙事**。立即按后续证据账本和页级主张重组内容，加入任务所需原图/图表并检查全部 PNG；完成后重跑审计与导出，只有把 `visual_checked` 和实际检查记录补齐才可改 complete。对“起始 deck 改编/局部修复”，入口保留原 deck，evidence map 仅为拟定页纲，必须按原页编辑，不能把草稿重建当作保留。

### 结构化局部编辑、版本与当前运行合同

在自动命令追加 `--edits /app/work/edits.json`。文件可为编辑数组，或 `{"slides":[...]}`；常规项用 `slide`（1 起始正整数）及可选 `title`、`bullets`/`body`、`claim`、`evidence_ids`、`uncertainty`、`seconds`、`notes`。插图放在 `figures` 数组，每项必须有实际 `path`、可核对身份的 `label` 和 `source`，可另给 `box_emu`；不得用无来源图片补足科学叙事。`notes` 可给 `transition/evidence_ids/uncertainty/seconds`。删除/新增必须同时在 task 中用肯定、页级命令明确授权，再在 JSON 写 `{"op":"delete","slide":2}`、`{"op":"add_after","after":1,...}` 或经授权的末尾 `add`；含混、否定或未授权结构操作会被跳过并记录，不会借页数描述扩大权限。

入口直接编辑真实起始/当前 deck 的副本，只改获授权页及其必要关系/备注/媒体，非目标 slide、layout、master、theme 保留并做前后哈希差异检查。每次运行写 `versions/vNNN_before.pptx`、`vNNN_after.pptx`、`deck_diff.json` 与累积 `change_log.json`（含编辑规格哈希、目标页、前后 SHA-256 和回滚说明）；同输出目录的后续编辑成为新版本而非模板重建。渲染前先清除已知旧 PDF/PNG，只在本次 `work/render_current` 生成再复制到 output；result 仅采用本次 render 记录且实际存在的路径，不列陈旧或未记录 PNG。`--no-render` 是显式 partial 测试选项。

生成器和 `verify_contract.py` 均支持嵌套及根级本地 JSON-Pointer `$ref`（含 `$ref` sibling/allOf），保留对象/数组类型；声明的 artifact 字符串必须是 output 内实际存在的普通文件。无法满足的 minItems/minimum/minLength 不通过虚构内容补齐，而保留诚实合同失败。原有位置参数审计接口不变。

## 1. 读取任务并建立运行台账

1. 完整读取 case 和 task，抽取并原样记录：`case_id`、原始 `output_contract`、受众、时长、准确页数、语言、模板路径、起始 deck 路径、指定字体/色彩、必须保留或删除的页面、输出命名、引用格式。
2. 枚举实际材料并计算 SHA-256。区分：任务明确要求使用的模板、要求在其上编辑的起始 deck、论文、补充材料、图像/数据。缺失、存在但不可读、论文未报告是三种不同状态。
3. 若有“编辑/适配此起始 deck”要求，`BASELINE` 必须是该起始 deck；否则 `BASELINE` 必须是指定模板。不要凭喜好换模板，也不要把另一个案例的 deck 当基底。
4. 在 `/app/work/run_log.json` 建立台账：输入哈希、工具及版本、字体检查、操作时间、变更、导出、审计、不确定性和失败。最终复制到 `/app/output/run_log.json`。
5. 根据 `output_contract` 的实际 JSON Schema/字段生成 result 骨架：保留所有必需字段及其类型；`case_id` 完全相等；状态为 partial；未知内容用合同允许的空数组、空对象、空字符串或 null。若禁止额外字段，不擅自加扩展字段。立即运行合同校验，避免最后才发现结构不符。

## 1. 从实际来源建立事实与证据账本

不要从主题标签生成“通用论文内容”。用可用的 PDF 文本提取工具读取全文，保留版面；文本层失败时才对必要页面 OCR，并标低置信度。图表必须结合图注、正文、坐标轴、图例和表格核对，不能只凭截图猜数值。

在 `/app/work/evidence_ledger.json` 为每项事实保存：

- `evidence_id`：稳定短 ID，如 `S01`、`F02`、`T01`；不是论文原始编号的替代品。
- `source_file` 与哈希、PDF 页序号、论文印刷页码（若存在）、章节/小节、原文图表号。
- 支持的原句或忠实释义、精确数值/单位/区间/样本量、表格单元格或图注定位。
- `kind`：研究问题、方法、结果、限制、定义、背景或图表。
- `confidence` 与 `uncertainty`：OCR 不清、页码歧义、材料未报告、跨来源冲突等。

额外约束：

- 保留效应方向、比较对象、实验条件、有效数字、统计区间及“相关不等于因果”的边界；不得把作者推测改写成已证实结论。
- 一个数值若在摘要、正文和图表中不一致，记录冲突并回到上下文判断；无法解决就并列说明，不静默选择。
- 图号采用论文原号，页内引用、图下短来源和备注一致。重排幻灯片不改原论文图号。
- 只有源数据存在且可读时才重建可编辑图表；否则使用原始清晰图并注明来源。不得从像素估数后伪装成原始数据。
- 每条进入 deck 的事实性主张至少映射一个证据 ID；纯导航页可映射到论文题名/任务约束。没有证据的内容删除或显式标为未知。

## 2. 先写页级金标准，再打开排版工具

在 `/app/work/slide_plan.json` 先设计准确页数，每页包含：

```text
slide_id | audience_purpose | one_sentence_claim | seconds
layout_role | placeholder_plan | evidence_ids | source_figure_table
on_slide_text | speaker_intent | uncertainty | acceptance_check
```

主线通常是“为什么重要 → 问题/缺口 → 方法如何回答 → 哪些结果支持 → 证据边界 → 结论/下一步”，但须服从实际任务，不机械增加章节。固定页数下优先合并背景和方法细节，不牺牲核心结果与限制；不能靠无限加页解决 overflow。

- 一页只承担一个可反驳/可验证的主张，标题优先写结论而非“结果 1”。
- 每页备注包含 `主张`、`讲解`、`证据`（证据 ID + 原文件名 + 页/节/图表号）、`图表`、`不确定性`、`建议用时`。证据备注随对应页，不另放一份无法对应页码的讲稿。
- 备注扩展口头解释而非重复整屏文字；总建议用时等于任务时长，并预留任务要求的问答时间。
- 每页验收条件应具体，例如“图 2b 的处理组/对照组与原文一致，结论只覆盖所述条件”。
- 形成 `/app/output/evidence_map.json`：逐页列出主张、证据定位、图表引用、备注位置和不确定性；它必须与最终页序同步，而非初次页纲的旧副本。

## 3. 真实继承模板或起始 deck

### 3.1 基底与版式选择

1. 把 `BASELINE` 复制到 `/app/work/presentation.pptx`，用 PowerPoint 库**打开这个副本**并保存到最终 PPTX。禁止调用无路径的默认构造器后仅复制背景、颜色或截图来声称套版。
2. 对起始 deck 优先在原页编辑，保留其节、备注、已有证据和指定内容；只删除任务明确要求的页面。对空模板用其实际 `slide_layouts` 新增页面。
3. 按占位符角色和几何选择 layout：封面/标题、节页、标题+正文、双栏、图+说明、结论。不要固定猜 layout 索引；记录每页 layout 名、part、master、theme、占位符 idx/type。
4. 新增页必须来自所选实际 layout。文本写入对应 title/body/content/picture placeholder；让字体、颜色、位置尽量从 layout/master/theme 继承，不对每个 run 无差别硬编码。
5. 若占位符缺失，优先换用同一 master 中角色最接近的真实 layout。仍不可用时保留该真实 layout 链，在版心内新增普通文本框/图片框，显式继承主题字体与色，记录 `placeholder_fallback`；不得伪造 placeholder XML 或引入默认 master。
6. 若所需 layout 类型完全不存在，使用最近的真实 layout 并记录限制。只有确需 package 级复制时才复制同一 master 下的现有 layout 及其关系；复制后仍须审计。不得从系统默认主题生成替代母版。
7. 模板页眉、装饰、logo 和背景应来自 master/layout，不逐页截图拼贴。占位符位置省略时允许继承，不把它误判为零尺寸。

### 3.1b 直接可用的代码锚点（python-pptx）

若环境已有 python-pptx，可使用以下片段；否则直接使用入口内置的标准库 zipfile+XML 编辑，不为任务安装依赖。片段必须按实际 layout 名与占位符验证后使用，不得盲目套用索引：

```python
from pptx import Presentation
from pptx.util import Emu, Pt
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.enum.text import PP_ALIGN
from PIL import Image

prs = Presentation("/app/work/presentation.pptx")          # 打开基线副本，绝不新建默认 deck
layout = next(l for l in prs.slide_masters[0].slide_layouts if l.name == "标题和内容")
slide = prs.slides.add_slide(layout)                        # 新增页继承真实 layout
title, body = slide.shapes.title, slide.placeholders[1]     # 按实际 idx/type 选择
title.text = "页级结论句"
body.text_frame.text = "支撑要点；数字与单位原样"

def add_picture_contain(slide, path, box):
    pic = slide.shapes.add_picture(path, box.x, box.y, box.width, box.height)
    with Image.open(path) as im:
        w, h = im.size
    scale = min(box.width / w, box.height / h)              # contain 等比缩放
    pic.width, pic.height = int(w * scale), int(h * scale)
    pic.left, pic.top = box.x + (box.width - pic.width) // 2, box.y + (box.height - pic.height) // 2
    return pic

notes = slide.notes_slide.notes_text_frame
notes.text = "主张：…\n讲解：…\n证据：E01 F02\n图表：Figure 2\n不确定性：…\n建议用时：…"
prs.save("/app/output/presentation.pptx")
```

全册导出与逐页渲染（LibreOffice 与 PDF 工具）：

```bash
soffice --headless -env:UserInstallation=file:///app/work/lo_profile --convert-to pdf --outdir /app/work /app/output/presentation.pptx
pdftoppm -png -r 150 /app/work/presentation.pdf /app/output/png/slide
```

导出后核对 PDF 页数、PPTX 页数与任务页数一致；不一致时修复源 PPTX 再整体重导，不手工改 PNG/PDF。

### 3.1c 三种案例形态预设

按 `/input/task.md` 判定形态并遵守对应约束：

- **模板+论文新建**：从模板副本的封面到最后结论按页纲新增；每页选择记录实际 layout 名；页数严格等于任务要求。
- **起始 deck 改编**：逐页编辑，未要求改动的页保持内容、备注与关系不变；只允许任务要求的删除；新增页仍取真实 layout。
- **局部修复（如仅封面/前几页）**：只改指定页，其余页不重排版；完成后全册审计仍须通过，尤其继承链与页边界。

无论哪种形态，`slide_plan.json` 先写、`audit_pptx.py` 后跑，未通过审计与视觉检查的页不标 complete。

### 3.2 统一版式系统

从 theme 的 `fontScheme`、`clrScheme` 和实际 master/layout 读取字体与颜色。任务指定格式优先于模板默认；未指定时沿用主题。

- 建立少而稳定的层级：页标题、正文、图注/来源、页脚；正文与图注字号不得低于任务下限，审计默认只把显式小于 12 pt 的文字判为错误，继承字号仍须通过渲染实看。
- 中英文字体搭配须实际安装；用字体工具检查并记录请求字体、实际匹配字体和替换。不得仅因文件里写了字体名就宣称未替换。
- 颜色使用主题色及少量强调色，保证投影/打印对比度；不引入每页随机色。正负/组别色彩全册含义一致，不能只靠红绿区别。
- 页脚和页码在整册相同安全区，优先使用真实 footer/date/slide-number placeholder 与 slide-number 字段，而非逐页写死数字。封面是否例外只看任务或母版规则，并记录。
- 标题、正文、图注和页脚对齐到 layout 的网格/安全区；保留母版装饰所需留白。

### 3.3 图表与溢出

- 图片默认 `contain`：设容器宽高为 `W,H`，原图可见区域宽高为 `w,h`，缩放 `s=min(W/w,H/h)`，居中放置；保持裁剪后可见区域的比例，不分别拉伸宽高。
- 裁剪仅在坐标轴、图例、误差线、显著性标记、图注均不被误删时允许；关键图宁可缩小完整展示。记录原像素、裁剪参数、容器和最终尺寸。
- 矢量图保持矢量；位图避免低清放大。图像关系必须嵌入或明确标外部依赖，交付优先嵌入。
- overflow 处理顺序：删去与主张无关的复述 → 压缩措辞但保留事实/限定词 → 调整栏与图占比 → 适度间距/字号阶梯调整。固定页数不能变时，不偷偷加页；达到字号下限仍溢出则标 partial，说明无法同时满足的约束。
- 不靠把整页压成 8 pt、把元素放到页面外、隐藏文字或把全部内容栅格化来“通过”。

## 4. 输出、导出与逐页视觉检查

最终命名保持以下稳定接口（若原合同另定文件名则服从合同）：

```text
/app/output/presentation.pptx
/app/output/presentation.pdf
/app/output/png/slide-001.png ... slide-NNN.png
/app/output/evidence_map.json
/app/output/audit.json
/app/output/run_log.json
/app/output/result.json
```

在 `/app/work/lo_profile` 使用独立 LibreOffice 用户配置做无头导出，避免锁冲突；导出到 work 后确认成功，再复制全册 PDF 到 output。用 PDF 渲染工具把**每一页**转成 PNG，页码三位补零。保存实际命令、工具版本、退出状态和异常到 run log。

逐页检查不是“文件存在”：

1. 核对 PDF 页数、PPTX 页数、PNG 数量与任务页数四者一致。
2. 先看全册缩略图/contact sheet 检查一致性，再以可读尺寸逐页看标题、正文、图表、页脚和页码；对密集页、字体替换页和审计警告页放大复核。
3. 检查文本截断/重叠/越界、异常换行、字体回退、乱码、低对比、图片缺失或变形、图例/坐标轴不可读、图号错位、空白页、备注与页序错位。
4. 发现问题回到 PPTX 源修复并重新导出**整册**，不得只修改 PNG/PDF 粉饰。对每次修复记录页码、原因、前后状态。
5. 只有实际看过图像才在 run log 写 `visual_checked: true`。工具不可用时为 false，并列未检查页，状态不得因“看起来应该可以”而 complete。

## 5. 确定性审计与失败处理

运行（`BASELINE` 和 `SLIDE_COUNT` 从实际任务得到）：

```bash
python3 /skills/weekly-skill/scripts/audit_pptx.py /app/output/presentation.pptx --baseline "$BASELINE" --expected-slides "$SLIDE_COUNT" --require-notes --report /app/output/audit.json
```

该标准库脚本检查：所有内部关系目标、逐页继承链、layout/master/theme 与基底的语义规范化 XML 指纹匹配（另记原始 SHA-256）、占位符回指、页边界、显式字号、图片缺失与裁剪后宽高比、逐页备注。向量/未知图片尺寸不能自动判定时会警告，必须视觉补检；通过技术审计不等于科学内容正确。

常见处置：

- `baseline_mismatch` / `broken_inheritance`：停止交付为 complete；回到基底副本重做，不能仅改报告。
- `orphan_placeholder`：换成匹配的真实 layout/placeholder，或删除伪占位符并记录普通文本框 fallback。
- `missing_part` / `missing_image_*`：重新嵌入实际资源并修复关系；外部图片不能只留本机路径。
- `out_of_bounds` / `aspect_ratio` / `font_too_small`：修复源 PPTX，重新导出并检查相关页和全册。
- `notes_missing`：补回该页备注及证据映射；不创建空备注凑数。
- 模板或论文缺失：列出所找路径与缺失项，保留 result 和已有材料，标 partial/failed；不拿默认 deck 或另一篇论文替代。
- LibreOffice/字体失败：保留可编辑 PPTX、审计与错误日志，PDF/PNG 未生成项如实列出。
- 包损坏或工具异常：保留最后可用版本和日志，返回非 complete；不要伪造 hash、页数、检查截图或分数。

最后无论状态如何都运行：

```bash
python3 /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

将命令、退出码和输出追加到 run log。`result.json` 必须包含原 `case_id`、原合同全部字段、实际主结果路径、证据/来源定位、状态、不确定性和修改记录；若合同不允许附加字段，就把这些信息嵌入合同指定字段，而不是破坏 schema。最终再次核对所有声明路径真实存在、页级映射对应最终页码，且 partial 的限制可被使用者直接看到。
