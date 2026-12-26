# 学术 PPT 模板与格式适配 Skill

本目录只有一个可加载 Skill 及两个文本脚本，不含论文答案、预制 PPT、PDF、测试案例或隐藏资源。`SKILL.md` 是执行入口；它要求 Agent 读取平台实际提供的论文和模板/起始 deck，生成可编辑演示文稿、页级证据映射、全册 PDF、逐页 PNG 和运行记录。

## 适用与非适用场景

适用：论文汇报、学术答辩、文献研读、模板迁移，以及“在指定起始 deck 上编辑”的任务。尤其适合固定受众、时长、页数，并要求母版/版式真实继承、图表引用可追溯、整册格式统一的场景。

不适用：没有真实模板却要求声称已套用指定模板；要求补造论文未报告的实验数值；只需一张海报而非演示文稿；或禁止生成任何 Office 文件的任务。材料或工具缺失时输出带限制的 partial，而不是替换成默认模板。

## 文件与依赖

| 文件 | 用途 |
|---|---|
| `SKILL.md` | 完整工作流程、Harbor 路径、预算、异常处理与输出规则 |
| `scripts/audit_pptx.py` | 仅用 Python 标准库即可运行的 PPTX ZIP/XML 确定性审计 |
| `scripts/verify_contract.py` | 平台共享的 `case_id`/`output_contract` 校验器，原样复制 |
| `examples/minimal_example.md` | 明确标注的示意调用，不是正式案例结果 |
| `SUBMISSION.md` | 任务、作品和实际自检说明 |

审计器要求 Python 3.8+，无需安装包。Pillow 是可选的图片尺寸回退，不安装也能检查 PNG/JPEG/GIF/BMP/SVG；无法识别的矢量或专有图像格式会报告 `dimensions_unsupported`/`image_dimension_skipped`，交由渲染实看，而不是静默通过。

实际制作为保留主题和占位符，可在环境已提供时使用 `python-pptx` 打开基底副本；必须保留 package 中未被修改的 layout/master/theme。LibreOffice 用于全册 PDF 导出，Poppler 等工具用于逐页 PNG 和 PDF 检查。运行前根据 `environment/resources.yaml` 和实际版本命令确认可用性；审计器本身不依赖这些外部程序。

## 一次完整调用

1. 将本目录安装为 `/skills/weekly-skill`。
2. 提供 `/input/case.json`、`/input/task.md` 以及其中引用的论文、模板/起始 deck 和材料。
3. Agent 按 `SKILL.md` 在 `/app/work` 制作，最终写入 `/app/output`。基底选择规则：编辑任务用指定起始 deck，否则用指定模板。
4. 从基底副本打开和编辑，按角色选择真实 layout，填充继承的 placeholders；每页保留主张、证据、图表来源和讲稿备注。
5. 导出整册 PDF 与所有页面的 PNG，实际逐页查看；修复后重新导出整册。
6. 运行下面的审计和合同检查。

```bash
python3 /skills/weekly-skill/scripts/audit_pptx.py \
  /app/output/presentation.pptx \
  --baseline /app/work/baseline.pptx \
  --expected-slides 10 \
  --require-notes \
  --min-font-pt 12 \
  --aspect-tolerance 0.02 \
  --report /app/output/audit.json

python3 /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json \
  --result /app/output/result.json
```

这里的 `10` 只是命令语法示例；真实运行必须替换为任务指定页数，`--baseline` 必须替换为实际起始 deck/模板。审计器返回 0 表示自动检查通过，1 表示存在错误，2 表示输入、包或报告写入异常。警告不会被算作通过视觉检查。

最终标准输出：

```text
/app/output/presentation.pptx
/app/output/presentation.pdf
/app/output/png/slide-001.png ... slide-NNN.png
/app/output/evidence_map.json
/app/output/audit.json
/app/output/run_log.json
/app/output/result.json
```

若原 `output_contract` 指定其他文件名或字段，以原合同为准。`result.json` 必须保留实际 `case_id`、全部原字段、状态、来源、不确定性和修改记录。只有内容、继承、导出、逐页视觉检查和合同均完成时才可标 complete。

## 审计方法与边界

审计器直接读取 OOXML package：

- 按 `presentation.xml` 的页序和关系定位 slides，检查所有内部 relationship target 是否存在。
- 对每页解析 `slide → slideLayout → slideMaster → theme`；缺少任一链即为错误。
- 对链上的 layout/master/theme 同时记录原始 SHA-256 与语义规范化 XML 指纹；继承比较使用后者，避免命名空间前缀或良性重序列化造成误报，同时要求与基底同类 part 语义一致，防止默认 deck 冒充套版。
- 将 slide placeholder 的 idx/type 回指其 layout；没有继承 placeholder 的页面会按情况警告，孤立 placeholder 为错误。
- 检查顶层显式形状几何是否越过 `p:sldSz`；省略几何的继承占位符不会被误判。
- 检查显式 DrawingML 字号；未显式设字号可能合法继承，因此仍须看渲染。
- 从图片实际像素/SVG viewBox 和 `srcRect` 裁剪计算期望宽高比，与放置框比较；缺失资源、未知 embed 关系和超容差拉伸为错误。
- 可要求每页有非空 notesSlide。它只确认备注存在，不会虚构其科学正确性。

自动检查**不能证明**论文解释正确、讲稿质量高、所有继承字号可读、所有图像格式比例无误或视觉效果优秀。科学内容由证据账本和逐页映射复核；视觉效果必须由 Agent 实际查看导出的全册图像。

## 参数

`python3 scripts/audit_pptx.py --help` 给出完整接口：

- 位置参数 `pptx`：待检查文件。
- `--baseline`：原始模板或要求编辑的起始 deck；用于继承 part 哈希和页面尺寸比较。
- `--expected-slides`：准确页数。
- `--require-notes`：每页必须有可解析且非空的备注。
- `--min-font-pt`：显式字号下限，默认 12。
- `--aspect-tolerance`：图片相对宽高比偏差上限，默认 0.02。
- `--report`：写出完整 UTF-8 JSON；省略时打印到 stdout。
- `--self-test`：在临时目录生成正例和反例 package，验证通过/失败路径，自动清理。

合同工具支持 `--case`、`--result`、`--self-test`。它校验合同结构和 `case_id`，不评价论文质量。

## 维护与失败处理

修改模板适配逻辑后，至少重跑两个脚本的自测，并用真实模板验证继承链、导出和视觉检查。新增规则必须有可判定证据，不能把“未识别”静默改为“通过”。图片解析或 XML 解析失败应保留错误与日志。不要提交凭证、正式测试输出、缓存或二进制演示文稿。
