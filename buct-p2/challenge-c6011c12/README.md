# Scientific Series Asset & Style Unifier

面向 BUCT P2 `challenge-c6011c12`（科研绘图 G01）的可复用 Skill。它让执行 Agent **真正调用环境图像生成/编辑工具**，在保留科学内容和图稿结构的前提下统一系列图的素材、对象画法、图标、配色和字体，并把同一套规则用于新增或替换图。

## 包内容

| 文件 | 作用 |
|---|---|
| `SKILL.md` | 执行入口：输入盘点、科学基线、全参考图编辑、SVG/PNG 交付、预算、partial 和合同校验 |
| `scripts/audit_series.py` | 标准库审计：源哈希、资产双向映射、SVG 结构/文本/方向、SVG/PNG 画幅、调色板和字体 |
| `scripts/verify_contract.py` | 平台共享的 `case_id` / `output_contract` 校验器，原样复制 |
| `examples/minimal_example.md` | 一个虚构最小输入到输出的调用示例，不是预生成答案 |
| `SUBMISSION.md` | 任务选择、设计和实际自检记录 |
| `GITHUB_URL.txt` | 本题公开作品位置 |

提交包不包含预生成图稿或 `result.json`；这些由平台测试时针对真实案例生成。

## 运行时约定

- 入口挂载：`/skills/weekly-skill/SKILL.md`
- 输入：`/input/case.json`、`/input/task.md`（若运行时把 `task.md` 放在其他指定位置，以实际输入为准）
- 中间文件：`/app/work`
- 最终产物：`/app/output`
- 元数据：`/app/output/result.json`
- 资源预算：64 次模型请求、900 秒；Skill 在 56 次请求或 780 秒时停止新图/重试并保留交付时间。

`case.json` 的 `case_id` 和 `output_contract` 优先于文档默认结构。合同未指定配置名时，默认输出：

- 每张图：`editable SVG` 与同一版本的 `PNG preview`；
- `asset_to_stage.json`：素材来源/哈希、风格参考、figure-stage-object 对应、逐图实际参考图、预期节点/箭头/文本及输出路径；
- `style_config.json`：HEX 调色板、字体、字号、描边、对象样式、布局不变量和冲突决策；
- `result.json`：案例合同要求的全部字段和真实产物路径。

## 使用方式

1. Agent 完整阅读 `SKILL.md`、case 和 task，识别环境实际提供的 image-edit/image-generation 工具。
2. 建立 preservation manifest 和资产/样式账本，然后逐图调用工具。所有原图、指定素材、风格参考必须作为工具 reference images；遇到单次引用上限时按 Skill 的连续编辑链处理并记录，不能省略。
3. 优先编辑原图。保护所有文字、数值、节点/箭头数量与方向、布局朝向和非目标区域。指定素材按对象及次数落实。
4. 输出原生可编辑 SVG，不用栅格图片包 SVG 壳。PNG 必须对应最终 SVG。
5. 写入实际使用的映射与样式配置，进行人工视觉对照，再运行以下检查。

```bash
python /skills/weekly-skill/scripts/audit_series.py \
  --case /input/case.json \
  --output /app/output \
  --mapping /app/output/asset_to_stage.json \
  --style /app/output/style_config.json \
  --result /app/output/result.json

python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json \
  --result /app/output/result.json
```

开发自检：

```bash
python scripts/audit_series.py --self-test
python scripts/verify_contract.py --self-test
```

两个脚本均支持 `--help`。审计返回 0 表示确定性检查通过，1 表示发现违规，2 表示命令参数错误；输入读取/JSON 错误以审计失败形式报告。合同校验器沿用共享脚本的返回约定。

## SVG 审计语义

为了让科学结构可检查，输出 SVG 使用以下属性：

- 根元素：`data-figure-id`；
- 节点：`data-role="node"` 与 `data-object-id`；
- 箭头：`data-role="arrow"`、`data-arrow-id`、`data-from`、`data-to`；
- 每个可见 `<text>`：`data-label-id`，文本与映射中的 `expected.labels` 逐字一致。

这些属性不改变视觉，只提供稳定的科学对象锚点。映射中的资产 `uses` 与节点 `asset_id` 必须互相可追溯。颜色须来自 `style_config.json` 的六位 HEX 调色板，字体须来自 `typography.families`。

## 适用边界与诚实失败

适用于有明确对象说明、素材和参考风格的流程图、机制图、示意图及含上述元素的科研组合图。不自动推断新科学结论，不修复源数据，不保证把低清照片中的每个像素变成可编辑矢量，也不把脚本静态审计冒充视觉语义验收。

生图工具不可用、模糊科学内容无法确认、参考图限制导致保护无法保证或预算不足时，保留真实完成项并输出合同允许的 `partial`/限制说明。`partial` 仍须满足案例的必填结果合同；不能伪造工具调用、产物、检查或成功状态。
