# 最小调用示例（虚构输入，不是预生成答案）

本例只演示 Agent 应如何执行，不声称已经生成这些图片。实际运行时以案例的 `output_contract` 为准。

## 1. 输入

假设 `/input/case.json` 为：

```json
{
  "case_id": "demo-g01",
  "output_contract": {
    "type": "object",
    "required": ["case_id", "status", "figures", "asset_mapping", "style_config"],
    "properties": {
      "case_id": {"type": "string"},
      "status": {"enum": ["complete", "partial"]},
      "figures": {"type": "array", "minItems": 2},
      "asset_mapping": {"type": "string"},
      "style_config": {"type": "string"}
    }
  }
}
```

`/input/task.md` 指定：

- 原图 `figures/F01.png`、`figures/F02.png` 均为横向，各有两个节点和一条从左到右的箭头；所有标签逐字保留。
- 素材 `assets/cell.png` 只能用于细胞节点；F01 一个细胞，F02 两个细胞。
- `style/reference.png` 只提供配色、线宽和字体风格，不提供科学内容。
- 两张图都交付 editable SVG 与 PNG preview。

## 2. 先冻结科学与样式基线

在 `/app/work/preservation_manifest.json` 记录两张图的原始哈希、240×120 画幅（仅示例）、节点 ID、箭头 ID/端点、所有标签原文和非目标区域。资产账本把 `A_cell` 绑定到 `assets/cell.png`，分别登记 F01 的一次使用和 F02 的两次使用。

若从主风格参考确认了 `#2563EB`、`#172033`、`#FFFFFF` 和 Arial，就把它们写入样式令牌；不能因为另一张原图使用红色而保留偶然色差，也不能改变案例规定的语义色。

## 3. 实际逐图调用图像工具

下面是调用意图的最小示例，不是可省略执行的文字答案。Agent 必须使用环境中真实可用的同名或等价工具：

```python
references = [
    "/input/figures/F01.png",       # 当前底图 + 系列原图
    "/input/figures/F02.png",       # 系列原图
    "/input/assets/cell.png",       # 指定素材
    "/input/style/reference.png",   # 仅风格参考
]

generate_image(
    prompt=(
        "EDIT F01 in place, using the first reference as the base. "
        "Use A_cell/cell.png for exactly one cell node; keep the other node identity. "
        "Apply #2563EB, #172033, #FFFFFF and Arial consistently with the style reference. "
        "Preserve every original label verbatim, two nodes, exactly one left-to-right arrow, "
        "its endpoints, landscape canvas, panel positions and every non-target region. "
        "Do not copy scientific objects from the style reference; do not redesign or add text."
    ),
    reference_images=references,
    file_path="/app/work/F01.edit.png",
)
```

接受 F01 后，再对 F02 单独执行同类**编辑**调用，底图改为 F02，指定恰好两个细胞实例；仍传完整 `references`。不能把两张图拼成一张后一次生成，也不能仅凭上述 prompt 文本重画。若参考数超过工具硬上限，按 `SKILL.md` 的连续编辑链让每张参考实际进入调用，并记录分批；无法保证保持时标为 `partial`。

## 4. 可编辑交付与配置

以被接受的工具结果为视觉依据，保留/重建原生 SVG 节点、箭头和文本，并加稳定审计属性：

```xml
<g data-role="node" data-object-id="cell_1">…</g>
<path data-role="arrow" data-arrow-id="e1" data-from="cell_1" data-to="target_1" …/>
<text data-label-id="label_1" font-family="Arial" fill="#172033">原始标签逐字放在这里</text>
```

省略号只是本文排版，真实 SVG 必须包含完整几何与原始标签。只有栅格 `<image>` 的 SVG 不合格。由最终 SVG 渲染 `/app/output/F01.png` 和 `/app/output/F02.png`。

按 `SKILL.md` 的结构写 `asset_to_stage.json`：两张 stage 的 `reference_images` 都记录上述完整参考集；`expected` 分别记录实际节点、箭头和标签；`A_cell.uses` 逐个列出三处使用，不能给 F02 只写一个条目代表两次出现。`style_config.json` 记录实际采用的 palette、typography、strokes、object_styles、layout_invariants。

## 5. result 与检查

符合上述虚构合同的 `result.json` 可以是：

```json
{
  "case_id": "demo-g01",
  "status": "complete",
  "figures": [
    {"figure_id": "F01", "svg": "F01.svg", "png": "F01.png"},
    {"figure_id": "F02", "svg": "F02.svg", "png": "F02.png"}
  ],
  "asset_mapping": "asset_to_stage.json",
  "style_config": "style_config.json"
}
```

只有真实文件存在且视觉对照通过时才能写 `complete`。随后运行：

```bash
python /skills/weekly-skill/scripts/audit_series.py --case /input/case.json --output /app/output --mapping /app/output/asset_to_stage.json --style /app/output/style_config.json --result /app/output/result.json
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

任何一项失败都先定位修复；预算或工具限制无法修复时，保留真实完成项，使用合同允许的 `partial` 并重新校验完整合同。
