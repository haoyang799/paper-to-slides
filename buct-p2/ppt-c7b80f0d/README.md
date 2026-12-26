# paper-to-academic-slides

面向“论文转学术 PPT”的可执行 Skill：把实际论文与补充材料重组为贡献驱动的讲述链，同时交付可编辑 PPTX、页级证据、非重复备注、来源/不确定性台账和真实渲染预览。它不替代论文精读，也不生成科研数据。

## 文件

- `SKILL.md`：Agent 的科学决策、策划、生成和逐页复核流程。
- `scripts/paper_slides.py`：标准库 OPC 编辑、真实模板继承、PDF/文本提取、证据绑定、PPTX 构建、审计、渲染与契约结果。
- `scripts/verify_contract.py`：`case_id` 和原始 `output_contract` 验证。
- `examples/minimal_example.md`：明确标注为虚构的最小接口示例。
- `SUBMISSION.md`：任务价值、方法和验证边界。

## 环境与依赖

Python 3.9+；构建和审计仅使用标准库，无需 `pip install`，不依赖 `python-pptx`。以下外部工具按实际存在情况使用：

| 工具 | 用途 | 缺失时行为 |
|---|---|---|
| `pdftotext` | 从实际 PDF 提取带换页符文本 | PDF 证据标记失败，不编造页码 |
| `soffice` 或 `libreoffice` | 将最终 PPTX 真正导出 PDF | 不声称已有 PDF/PNG |
| `pdfinfo` | 核对 PDF 实际页数 | 渲染不能判为完整 PASS |
| `pdftoppm` | 生成逐页 PNG | 保留 PDF，明确 PNG 缺失 |

无需凭证或网络。输入模板、起始 deck 和论文均由运行案例提供；提交包不包含二进制或预制论文答案。

## 标准调用

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json \
  --task /input/task.md \
  --work /app/work \
  --output /app/output
```

该入口可独立运行，但无 `--plan` 时只是**抽取式自动 partial 草稿**。正式科学汇报推荐：

```bash
# 1. 实际来源发现、PDF/文本提取与约束记录
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output --extract-only

# 2. Agent 阅读 extracted_sources.json 和原论文，写 curated_plan.json，然后生成
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output \
  --plan /app/work/curated_plan.json

# 3. 实际查看全部最终 PNG 后，重新生成并记录该事实
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output \
  --plan /app/work/curated_plan.json --visual-checked

# 4. 契约检查
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

`--no-render` 仅用于诊断/测试，正式交付不要使用。`--visual-checked` 是调用者对已逐页检查最终 PNG 的事实声明，不是让脚本假装看图。

## 输入选择规则

- case 中明确的论文、PDF、补充材料优先于目录自动发现；主论文 PDF 优先用于主结论，补充材料用于支撑与备份。
- `task.md` 只用于听众、时长、页数等约束，不进入科学证据。
- 输出/工作目录、已知生成文件名、case manifest 和未选中的自动发现材料均被排除并记录原因。
- 起始 deck 字段（如 `starting_deck`）在无计划时触发逐字节保留且只能交付 `partial`；有计划时只编辑授权页面的 OPC XML/备注，未授权页面、备注、layout/master/theme 保持逐字节不变，并输出前后 `adaptation_diff.json`。实际模板用于新建页面时，其 layout/master/theme XML 保持语义不变。
- 精确页数优先取 case，其次任务文本；无法确定时才使用明确标记的 8 页 fallback。页数合法范围为 1–60。

## 策划接口

`curated_plan.json` 需要 `contributions` 和与要求页数完全一致的 `slides`。贡献使用 `statement + evidence_ids`。每页支持：

- `role`、`title`、`purpose`；
- 页级 `evidence_ids`，以及字符串或对象形式的 `bullets`；
- 对象 bullet 的 `text`、`evidence_ids`、`evidence_class`；
- 可选 `visual.kind/asset/caption/evidence_ids/evidence_class`；
- 非重复 `speaker_notes.emphasis/transition/caveat/backup`。

`evidence_class` 可取 `own_result`、`own_method`、`cited_work`、`schematic`、`limitation`、`context`、`unclassified`。ID 必须原样来自本次 `/app/work/extracted_sources.json`，不能直接手写一个看似合理的页码或图号。视觉资产必须真实存在且为 PNG/JPEG/GIF，嵌入时保持纵横比。

起始 deck 还支持稀疏授权：`slides` 中每个条目用 1 基 `slide` 指定目标页，未列出的页面保持不变；`authorized: false` 或 `preserve: true` 明确排除条目。完整计划仍按原接口校验任务页数。空计划、全部保留或无计划都表示没有授权编辑，状态为 `partial`。

完整科学规则和 JSON 结构见 `SKILL.md`。

## 输出

| 文件 | 内容 |
|---|---|
| `presentation.pptx` | 可编辑页面、文本、图片和备注；实际模板继承 |
| `presentation.pdf` | LibreOffice 成功时的真实导出 |
| `png/slide-*.png` | `pdftoppm` 成功时的逐页预览 |
| `narrative_plan.json` | 固定约束、证据绑定贡献、逐页目的和讲稿 |
| `evidence_map.json` | 逐页逐 bullet 的原句、真实锚点、类别和数字核对 |
| `source_ledger.json` | 文件哈希、提取状态、来源优先级与排除记录 |
| `uncertainty_ledger.json` | 未绑定主张、数字不符、提取/渲染/视觉限制 |
| `audit.json` | 页数、继承、关系、Content Types、几何、字号、图片、备注 |
| `run_log.json` | 版本、输入/输出哈希、渲染命令、状态与变更记录 |
| `adaptation_diff.json` | 起始 deck 授权页、变更页、文本/备注前后 diff、部件哈希与保留断言 |
| `result.json` | 从当前原始 output_contract 填充的诚实结果；仅声明本次实际存在的路径 |

只有 Agent 策划、全部证据与数字通过、贡献和局限齐全、技术审计及真实渲染通过、逐页视觉检查完成且无未解决不确定性时，自动状态才可为 `success`；起始 deck 还必须发生至少一项实际授权修改。无授权编辑的起始 deck 副本和自动草稿始终保持 `partial`。任何初次契约验证错误都会强制 `partial` 并触发最终 JSON 重验；实际 `partial`/`failed` 不会被不兼容的 `const: success` 覆盖，无法兼容时契约失败且进程返回非零。

## 自测

```bash
PYTHONDONTWRITEBYTECODE=1 python scripts/paper_slides.py --self-test
PYTHONDONTWRITEBYTECODE=1 python scripts/verify_contract.py --self-test
```

自测在 `/tmp` 临时目录构造合法/损坏 OPC fixture，覆盖：真实 layout/master/theme 继承、非空非重复备注、精确页数、越界/小字号负例、显式来源优先、任务/生成输出排除、数字与 Fig. locator 保留、无计划起始 deck 字节一致且 `partial`、稀疏授权页编辑及非目标页/备注/主题与关系部件字节保护、共享备注克隆回归、前后 diff、不兼容状态 const、本地 `$ref` 对象 items、失效路径清理与紧急失败、契约 PASS/FAIL 和最终重验。若 LibreOffice 和 Poppler 可用，还实际导出并核对普通 4 页与起始 deck 改编 2 页 PDF/PNG；缺失时不伪造渲染通过。

## 适用范围与限制

- 自动角色/证据类别只是可解释启发式；复杂论文、跨页图注、双栏阅读顺序、扫描 PDF、公式图片和图表语义必须由 Agent 查看原材料。
- 数字检查是“页面 token 是否出现在绑定原句”的保守核对，不是单位换算器或科学真值证明。合理改写也可能需要人工确认。
- 文本溢出和字体替换最终靠渲染图检查；XML 几何检查不能完全预测 PowerPoint/LibreOffice 的排版差异。
- 起始 deck 稀疏适配只重写授权页的标题、正文、证据锚点、可选图片和备注；复杂动画、嵌套组合形状或跨页联动仍需 PowerPoint/LibreOffice 实测。若原 deck 缺备注、超页或有科学错误，审计/不确定性会保留问题。无授权计划不会被自动解释成科学修改。
- 本地 fixture 通过不代表三个官方案例得分；未提供或虚构 benchmark 分数。
