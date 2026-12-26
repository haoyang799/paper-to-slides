---
name: scientific-series-asset-style-unifier
description: Reuse supplied scientific figure assets and actually edit or generate each figure with the environment image tool, preserving scientific content and geometry while unifying rendering, icons, palette and typography across existing, replacement and new figures; delivers editable SVG, matching PNG previews, reusable mappings/style rules and a contract-valid result.json.
---

# G01 系列图素材与风格统一

## 目标与不可协商规则

把 `/input/case.json`、`/input/task.md`（若实际名为 `/task.md`，以运行时提供位置为准）及全部输入图像作为任务事实来源。案例的 `output_contract` 决定最终文件名、字段、格式和是否要求 SVG/PNG；本文的默认名仅在合同未命名时使用。

1. **必须实际出图**：先运行自动 SVG 基线生成真实可编辑图与预览。涉及对象替换、新增科学内容或栅格编辑时，仍须发现并使用环境提供的图像生成/编辑工具（常见为 `generate_image` 或等价 image-edit 工具）逐图调用并保存真实图稿。只写提示词、建议、配置或 SVG 壳不算完成；未执行的语义编辑保持 partial。
2. **优先编辑，不用文字重画**：有原图时，以原图为编辑底图；只有明确新增且无原图的图才从文字生成。禁止为“更美观”而重新布局、换朝向、增删科学对象。
3. **参考图必须真正传入工具**：把**所有原图、案例指定素材、风格参考图**放入图像工具的 `reference_images`（或该工具的等价参考图参数），同时在 prompt 中说明各自角色。仅把路径写在提示词里不算引用。风格参考只约束视觉，不得把其中的科学对象复制进目标图。
4. **科学内容冻结**：数值、单位、文字、上下标、符号、节点及其数量、箭头及其方向/端点/数量、连线拓扑、面板数量与顺序、布局朝向、比例含义、图例映射和非目标区域均保持。不得猜测模糊文字或编造数据。
5. **指定素材准确复用**：按案例规定的对象身份、素材和出现次数映射；不能拿“相似”图标替代，不能复制出额外实例。同一科学对象跨图沿用同一画法、图标、线型、填充与字体规则。
6. **可编辑交付不是栅格包装**：要求 editable SVG 时，交付原生矢量形状、路径、分组与文本；仅把 PNG 嵌入 SVG 不合格。PNG preview 必须与最终 SVG 是同一版本。

## 运行环境与预算

- Skill 挂载：`/skills/weekly-skill`；工作区：`/app/work`；最终结果：`/app/output`。不修改 `/input`。
- 读取 `case_id` 和完整 `output_contract`，不要假设所有案例字段相同。输入相对路径以 `/input` 为基准，配置内输出相对路径以 `/app/output` 为基准。
- 总预算为 **64 次模型请求、900 秒**，单次响应含推理不超过 16384 tokens。把模型和生图调用都计入请求账本，记录每次调用目的、参考图、输出和是否接受。
- 先盘点再生成。每张已有图最多一次主编辑和一次针对性修复；新增图最多一次主生成和一次修复。只有发现具体可定位错误才重试，禁止整套盲目重抽。
- 达到 **56 次请求或 780 秒**后停止新生成/重试，保留最后 8 次请求和 120 秒用于配置、审计与结果校验。时间用单调时钟记录；若平台另给更紧预算，以更紧者为准。

## 首选自动基线：先落盘再精修

不要先写长提示词或等待不可访问的数据。直接运行已自测的入口：

```bash
python /skills/weekly-skill/scripts/audit_series.py --case /input/case.json --task /input/task.md --work /app/work --output /app/output
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

该命令识别公开案例的 `series_a.svg`、`series_b.svg`、可选 `series_c.svg`、`style.json`、`assets_map.json`、资产 SVG 与 `terms.csv`，保留原 `viewBox`、路径、文字和拓扑，添加可审计标签 ID，应用明确的字体/颜色映射，并用真实渲染器生成同版 PNG。它写出 `series_*.svg/png`、`asset_to_stage.json`、`style_config.json`、`auto_audit.json` 和合同化 `result.json`，同时执行确定性审计。

立即查看 `auto_audit.json` 和每张 PNG。`semantic_edit_pending=true` 或状态为 partial 时，按后续流程完成有明确映射的资产替换/术语编辑；不得把基线复制或字体统一冒充这些编辑。纯 SVG 样式任务也要逐图目检后才能最终保持 complete。若渲染失败，保留 SVG 和 partial，修复渲染器或明确记录限制。

## 执行流程

### 1. 建立输入清单与科学基线

读取 case/task，解析每个 figure、asset、style reference 的路径和角色；检查文件存在、格式、像素尺寸和方向，计算 SHA-256。将生成中间稿放在 `/app/work`，最终稿放在 `/app/output`。

在调用生图工具前，为每张图写 `/app/work/preservation_manifest.json`，至少记录：

- `figure_id`、源路径、源哈希、画布宽高、横/竖/方形、各面板边界；
- 全部节点：稳定 `object_id`、科学身份、指定 `asset_id`、预期数量、近似位置；
- 全部箭头/连线：稳定 `arrow_id`、起点、终点、方向、线型语义和总数；
- 全部可见文本：稳定 `label_id` 及逐字原文，保留大小写、空格、希腊字母、上下标与单位；
- 明确目标区域和必须原样保留的非目标区域，含坐标轴、刻度、比例尺、颜色条、面板字母、图例；
- 案例指定的替换/新增要求，以及不允许变化的科学关系。

以实际看到的图为准，不以文件名推断科学含义。若文字或拓扑无法可靠辨认，标记不确定，保留原区域并在最终限制中说明；不要“补全”。

### 2. 冻结资产映射和样式令牌

建立资产账本：每个 `asset_id` 对应唯一来源、哈希、科学身份、允许使用的 figure/stage/object、预期实例数。由参考图提取一套最简样式令牌：

- `palette`：背景、正文/轮廓、各语义类别的精确 HEX 色值；颜色按科学语义复用，不能任意换语义。
- `typography`：字体族、字重、各级字号；使用环境可用字体，并保留原始科学字符串。
- `strokes`：轮廓/箭头线宽、端点、连接、虚线规则。
- `object_styles`：同类对象的形状语言、圆角、阴影（通常关闭）、图标来源与填充/轮廓令牌。
- `layout_invariants`：朝向、面板顺序、节点/箭头数量及非目标保护规则；它们不是可随风格修改的令牌。

若参考之间冲突，案例显式规则优先，其次是指定主风格参考，再其次是系列多数规则；科学含义映射优先于纯视觉统一。把冲突和决策写入配置，不能悄悄混用。

### 3. 逐图实际调用图像编辑/生成工具

每张图单独处理，按下列顺序调用工具：

1. **当前原图必须作为编辑底图和 reference image**。一次调用中附完整参考集：全部原图、全部指定素材、全部风格参考；prompt 明确“哪个是底图、哪些是资产、哪些只供风格”。
2. 若工具对单次参考图数量有硬限制，不得静默丢弃。采用同一张图的连续编辑链：首call放当前原图和最高优先级素材/风格，后续call把上一张**已接受中间稿**连同尚未使用的参考图继续传入，直到每个原始参考都至少实际传入一次；后续call必须声明“仅统一尚未处理的目标对象，其他像素和科学内容不变”。记录分批原因与每批引用。无法保证保持时停止该图并记 `partial`，不要谎称全参考已用。
3. 主编辑 prompt 至少包含：目标 figure、需要替换/统一的对象与 `asset_id`、每类预期数量、冻结文本/拓扑/朝向、非目标保护、适用样式令牌、输出尺寸。要求编辑现有图而非重新设计。
4. 保存原始工具输出，不覆盖输入。逐图接受或做一次局部错误修复；修复只针对已列明错误，并再次传入原图、当前中间稿及全部相关素材/风格参考。
5. 新增/替换图仍须使用同一完整资产账本和样式配置，并把已确认系列图作为风格参考；不得发明新色、新图标或新科学对象。

可直接采用的工具调用意图如下（参数名以实际工具为准）：

```text
image_edit_or_generate(
  prompt="EDIT figure F02 in place. Use asset A_cell for every cell object (exactly 3). Apply style tokens primary=#2563EB, ink=#172033, font=Arial. Preserve every label, value, panel, node, arrow direction/count, canvas orientation and all non-target pixels. Do not add objects or copy content from style references.",
  reference_images=[ALL_ORIGINALS, ALL_DESIGNATED_ASSETS, ALL_STYLE_REFERENCES],
  output="/app/work/F02.edit.png"
)
```

禁止把上述示意当作已调用；必须执行真实工具并记录真实返回路径。

### 4. 制作真正可编辑的 SVG 与匹配 PNG

- 输入已有 SVG：复制到工作区后直接编辑原有矢量组、样式和文本，尽量保留几何；仍须执行第 3 步真实图像编辑，并用其结果核对目标视觉。
- 输入为栅格：以编辑后的图像为视觉依据，把需要编辑的图元、节点、箭头、标签重建为 SVG 原生 `path/shape/text`。不得自动描摹出改变拓扑的额外箭头，不得重写科学标签。无法可靠矢量化的非目标照片/纹理可嵌入，但图中必须有可独立编辑的矢量主体和文本，不能只有一张栅格图。
- 每个 SVG 根节点设置 `data-figure-id`。逻辑节点用 `data-role="node"`、`data-object-id`；箭头用 `data-role="arrow"`、`data-arrow-id`、`data-from`、`data-to`；可见文本用 `data-label-id`。这些 ID 与 preservation manifest 和资产映射一致。
- 颜色使用 `style_config.json` 中的 HEX，字体使用其字体族；优先内联 presentation attributes 或简单 CSS，避免外部字体、脚本、远程资源和依赖本机相对路径。
- 保留源 `viewBox`、宽高比、布局朝向和面板顺序。PNG 从**最终 SVG**渲染，尺寸满足案例要求；若环境没有 SVG 渲染器，可使用同一最终图稿的工具输出作 preview，但必须在结果限制中如实说明渲染方法，且不得把不一致的旧中间稿当 preview。

### 5. 双重质检：科学内容与系列风格

逐图并排检查源图、最终 SVG 和 PNG：

- 文本逐字一致；数值/单位/上下标未变；节点、面板、箭头数量一致，箭头端点与方向一致；朝向和非目标区域未变。
- 指定素材用在正确科学对象上，实例数准确；没有参考图科学内容串入目标图。
- 同类对象的画法/图标一致，语义色一致，字体/字号层级一致，线宽/箭头头部一致。
- SVG 与 PNG 是同版；新增/替换图与已确认系列一致。任何失败先局部修复，不用全套重生掩盖问题。

### 6. 写出可复用配置

合同未指定名称时写 `/app/output/asset_to_stage.json` 和 `/app/output/style_config.json`。若合同指定其他名称/结构，以合同为准，但保留同等信息。

`asset_to_stage.json` 的推荐最小结构：

```json
{
  "schema_version": "1.0",
  "case_id": "EXACT_CASE_ID",
  "assets": [{
    "asset_id": "A_cell",
    "source": "/input/assets/cell.png",
    "sha256": "SOURCE_SHA256",
    "scientific_identity": "cell",
    "uses": [{"figure_id": "F02", "object_id": "n1", "role": "node"}]
  }],
  "style_references": [{"source": "/input/style/ref.png", "sha256": "SOURCE_SHA256"}],
  "stages": [{
    "figure_id": "F02",
    "source": "/input/figures/F02.png",
    "source_sha256": "SOURCE_SHA256",
    "svg": "F02.svg",
    "png": "F02.png",
    "orientation": "landscape",
    "reference_images": ["/input/figures/F02.png", "/input/assets/cell.png", "/input/style/ref.png"],
    "expected": {
      "nodes": [{"object_id": "n1", "asset_id": "A_cell"}],
      "arrows": [{"arrow_id": "e1", "from": "n1", "to": "n2"}],
      "labels": [{"label_id": "l1", "text": "Exact scientific label"}]
    },
    "status": "complete",
    "preservation": {"non_target": "unchanged", "notes": "target-only edit"}
  }]
}
```

`uses` 与 `expected.nodes` 必须能互相追踪；多实例逐个列出，不能用一个条目暗示任意数量。`reference_images` 记录该图实际传入工具的完整集合；分批时另在 `preservation.notes` 说明。`style_config.json` 至少含 `schema_version`、`palette`（名称到 HEX）、`typography.families`、`typography.sizes_pt`、`strokes`、`object_styles`、`layout_invariants` 和冲突决策。配置中只写实际使用的规则和真实哈希，不写计划中的虚假产物。

### 7. 审计并满足最终合同

先按合同写入 `/app/output/result.json` 草稿（只引用已经真实存在的文件），再运行结构与配置审计和合同校验；任何修复或路径更新后都要重跑两者：

```bash
python /skills/weekly-skill/scripts/audit_series.py --case /input/case.json --output /app/output --mapping /app/output/asset_to_stage.json --style /app/output/style_config.json --result /app/output/result.json
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

`audit_series.py` 会检查源哈希、资产引用、SVG 原生可编辑结构、节点/箭头/文本、方向、SVG/PNG 存在与画幅、颜色/字体和输出路径；它不能替代人工视觉检查。若 result 尚未写，可先创建满足合同的草稿再审计，但最终必须重跑两个命令。

`result.json` 必须含与输入完全一致的 `case_id`，并满足 `output_contract` 的全部必填字段、类型、枚举、路径与附加字段限制。指向实际存在、已审计的最终文件；不要只返回建议或提示词。合同禁止额外字段时不要添加。完成状态值必须使用合同允许的枚举。

## partial 与失败诚实性

工具不可用、参考图硬限制导致保护无法保证、预算耗尽、单图失败或校验未过时，不伪造成功：

- 保存已经真实完成且通过单项检查的图稿和配置，未完成图保留原输入引用而不冒充新图。
- 在合同允许的 `status` 中写 `partial`（或合同指定的等价状态），列出已完成、失败项、具体原因和未满足检查；若合同不允许这些字段，则只在允许的限制/消息字段说明，不破坏 schema。
- 仍需写 `result.json` 并运行最终合同校验。**partial 不等于可以缺必填字段**；无法满足合同时明确报告校验失败，不把返回码写成通过。
- 不捏造图像工具返回、科学数据、视觉检查、渲染器或审计结果。审计脚本退出码非零时必须修复或如实保留失败状态。
