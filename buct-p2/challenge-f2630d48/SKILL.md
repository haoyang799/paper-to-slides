---
name: scientific-label-correction-bilingual-layout
description: Correct scientific figure labels from supplied exact text or an approved Chinese-English table, typeset requested Chinese, English, or bilingual versions, and preserve all non-target artwork, colors, and pointer relationships. Use for SVG text-level editing or reference-conditioned local raster edits with label and layout verification.
---

# 科研图文字修正与中英双语排版

## 1. 先锁定 Harbor 契约与交付路径

1. 开始前完整读取 `/input/case.json`、`/input/task.md`（若任务说明位于工作目录，也读取该 `task.md`）和 `environment/resources.yaml`。递归查看实际输入文件；不要凭文件名猜测图意。
2. 从 `/input/case.json` 原样记录 `case_id` 与完整 `output_contract`。后者决定输出图像数量、语言版本、字段名、文件类型和是否允许附加字段；不要用本说明中的示例字段覆盖案例契约。
3. 提交入口是 `/app/submission/SKILL.md`，实际挂载的只读 Skill 是 `/skills/weekly-skill`。源图只读；中间稿、渲染图、审计规范和日志放在 `/app/work`，最终图、标签核对记录及 `/app/output/result.json` 放在 `/app/output`。
4. 总预算为 **64 次模型请求、900 秒，单次响应含推理不超过 16384 tokens**。先完成一张忠实局部修改和契约文件，再做必要检查；不要批量生成候选海报式版本。
5. 解析契约后尽早在 `/app/output/result.json` 写入诚实的 `partial` 状态（若契约规定其他枚举则遵从契约）：填精确 `case_id`、已有真实产物和尚未完成项；不得为通过校验而编造文件。若契约要求数组或嵌套字段，partial 也尽量满足其结构。最终仍须再次校验。

## 2. 建立唯一的文字真相表

在 `/app/work/label_ledger.json` 为每个目标记录：

- 稳定标识、所在区域/关联对象、原文字、**输入逐字给定的正确文字**、目标语言、是否允许换行、原字体/字号/颜色/对齐及箭头或引线关系。
- 中英双语时逐字复制给定对照表的两项；记录输入指定或原图沿用的语言顺序。没有给定顺序时才沿用原图语言并新增另一行，且不得改变原行内容。
- 数字、正负号、希腊字母、上下标、化学式、数学符号、空格、连字符、大小写和单位的精确写法。特别注意 `−` 与 `-`、`×` 与 `x`、`μ` 与 `µ`、上标 `⁻¹`、下标 `₂`、度数和复合单位。
- 原图中**不在目标列表内的文字均原样保留**。任务提示用中文不构成翻译英文图的理由；只输出案例要求的语言版本，不额外交付未要求版本。

禁止自行翻译、补译、润色、纠错给定术语，禁止为了塞进空间删除限定语、反应条件、样本范围、单位或符号。OCR 只能帮助定位，不能覆盖输入给定的正确文字。若对照表、位置或语言要求互相矛盾，保留证据并在 partial 中说明，不猜测科学含义。

## 3. 按源格式选择最小改动路线

### A. 有 SVG：优先文本级编辑

1. 复制原 SVG 到 `/app/work`，保持原始尺寸、`viewBox`、图层顺序、样式、路径、颜色、标记和箭头端点。确认目标 `<text>` 有唯一稳定 `id`；没有时只给目标节点加 `id`。
2. 仅修改目标文字及必要的标签自有排版属性。多行使用同一 `<text>` 内有定位的 `<tspan>`；上下标等行内 `<tspan>` 不得被误当作换行。不要把整图自动描摹或重新生成。
3. 可调整目标文本的 `x/y`、行内定位、合理字号/行距及明确属于该标签的底板。非目标图形、其他语言文本和关系元素不得进入可改集合。需要移动箭头、改变数据曲线或重画结构才能容纳文字时，不擅自操作，记录限制。

### B. 栅格图：必须参考原图做局部编辑

1. 记录像素尺寸和模式，复制原图到工作目录。依据目标位置建立**尽可能小的局部区域/蒙版**，保护其他文字、曲线、标记、箭头、颜色和背景。
2. 必须实际调用图像编辑/生成工具，并将原图路径放入 `reference_images`；例如工具可用时使用 `generate_image(..., reference_images=[原图绝对路径], ...)`。请求中逐项粘贴正确文字/双语表，明确“只编辑目标标签、非目标像素级内容尽量不动、不得新增文字或图形”。不要仅返回提示词或操作建议。
3. 优先局部 inpainting/局部编辑而非整图重述。生图模型难以保证科学字符时，可在清除原标签后用可靠字体逐字排版局部文字，但仍须先完成上述参考原图的实际编辑调用，并保留其输出供溯源。
4. 将结果渲染为可查看图像，以 100% 比例逐标签检查；另看整图以发现遮挡和视觉层级失衡。若编辑工具改了区域外图形，缩小区域重做一次必要修复；仍无法保证则标 partial，不能声称“完全不变”。

## 4. 长标签排版顺序

按以下顺序做最小调整，每一步都回看关联对象：

1. **先定可用框**：以原标签所属空白区/底板为界，避开数据、坐标轴、箭头和相邻文字。文字框坐标来自实际渲染测量，不凭感觉填写。
2. **再换行**：优先在短语、修饰语与主体之间换行；中英文分行且顺序一致。不得在数值与单位、化学式、上下标、缩写或一个科学限定短语内部断行。不得用省略号替代内容。
3. **再微调字号与间距**：保留原字体和层级；先利用已有宽度，再适度缩小长标签、增加行距。保持基线、对齐和中文/英文视觉大小协调，不使用负字距、极端压缩或小到无法阅读的字。
4. **最后小幅移动整个标签**：保持它与原对象的空间对应和引线方向。不得为了排版交换组间标签、改变编码颜色或让标签指向另一个对象。
5. 渲染后检查所有目标文字框两两不重叠、不遮挡指定关键区，并与邻近文字保留一致间隙。线条接触文字、裁切、出界、字重失衡或双语某一行遗漏都要返修。

## 5. SVG 可执行核对

为 `/app/work/svg_audit_spec.json` 填入下列真实信息，而不是照抄示例数值：

```json
{
  "language": "bilingual",
  "minimum_gap": 2,
  "labels": [
    {
      "id": "target-label",
      "lines": ["Oxygen evolution", "析氧反应"],
      "lang": "bilingual",
      "bbox": [20, 12, 150, 42]
    }
  ],
  "mutable_ids": ["target-label-background"],
  "protected_ids": ["data-path", "pointer-arrow"],
  "keep_clear": [
    {"id": "fixed-label-region", "bbox": [260, 10, 100, 24]},
    {"id": "key-data-region", "bbox": [30, 90, 250, 160]}
  ]
}
```

- `language` 只能是案例要求的 `en`、`zh` 或 `bilingual`。`labels` 包含目标文本；每项用 `text` 表示单行或用 `lines` 精确表示多行，`lang` 声明其给定内容语言。双语案例的整体声明内容必须同时含中文和英文。
- `bbox` 是渲染测得的 `[x, y, width, height]`，使用 SVG 用户单位；`minimum_gap` 是要求的框间最小间隙。脚本做矩形几何检查，不猜测字体宽度。
- 只有目标文字节点自动可改；标签自有底板等确需改变时显式加入 `mutable_ids`，且只能是叶子元素，不能把 `g`、`svg` 或含子节点的容器设为可改而遮蔽内部变化。重要原图元素加入 `protected_ids`，不可同时可改。固定文字或关键图形的实测框可列入 `keep_clear`。
- 工具逐字比较标签；定位 `<tspan>` 作为多行，行内 `<tspan>` 合并，避免把合法上下标误报为多行。除显式可改节点外，对前后 XML 做规范化比较，从而检查非目标结构与文字。

运行：

```bash
python /skills/weekly-skill/scripts/svg_label_audit.py \
  --before /app/work/original.svg \
  --after /app/work/edited.svg \
  --spec /app/work/svg_audit_spec.json \
  --report /app/work/svg_audit.json
```

`SVG AUDIT PASS` 才表示这些声明项通过；失败就修图或修正误测框，不得删掉失败标签来变绿。工具行为有疑问时运行 `python /skills/weekly-skill/scripts/svg_label_audit.py --self-test`。它不证明科学翻译正确，也不替代栅格渲染目检。

## 6. 最终产物、标签记录与诚实状态

1. 按 `output_contract` 指定的文件名和格式保存**实际生成**的各要求语言版本图；未要求的版本不生成。默认标签记录可写 `/app/output/label_check.json`，但案例指定名称/格式时以案例为准。
2. 标签记录至少逐项列出：目标 id/位置、期望文字或逐行文字、实际核对文字、语言、换行、特殊符号/上下标/单位、文字框重叠检查、渲染目检、通过/失败与证据路径。区分“脚本精确检查”“像素比较”“人工/视觉检查”，不要把目检写成数学证明。
3. 栅格图若采用程序化局部贴片，比较蒙版外像素并记录图像尺寸与差异；若生成工具整幅重绘导致无法做严格像素等同，只能报告视觉核对及观察到的变化。记录实际使用的编辑工具、原图路径、输出行数和未解决限制。
4. 更新 `/app/output/result.json`：精确复制 `case_id`，填齐 `output_contract` 的全部必填字段和真实相对/绝对路径。`status` 只在文字、语言、渲染和交付均完成时为完成态；缺图、标签不确定、结构意外变化或未完成检查均为 `partial`，并在契约允许的字段中说明。若 `additionalProperties: false`，不要自行增加 `status`、来源或限制字段，而把限制写入标签核对记录。
5. 最终确认所有声明路径存在且指向本次产物，然后运行统一契约校验：

```bash
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json \
  --result /app/output/result.json
```

只有出现 `CONTRACT PASS` 才通过契约检查；该结果不代替图像质量检查。失败时修实际结果，不放宽契约、不伪造检查，不提交平台。
