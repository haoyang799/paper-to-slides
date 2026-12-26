# Academic Evidence Slides（学术 PPT 生成与编辑）

一个可被 Agent 加载的单包 Skill：把实际论文/科研材料组织成证据可追溯的演示文稿，支持真实模板新建、真实起始 deck 局部编辑和同目录多轮迭代。核心不是自动生成漂亮文字，而是把**科学事实、页级主张、模板继承、局部 diff、版本回退和真实渲染**连成可复核闭环。

提交目录恰好包含 7 个 UTF-8 文本文件；无论文答案、预制 PPT、二进制资源、凭证或缓存。

## 文件

| 文件 | 用途 |
|---|---|
| `SKILL.md` | Agent 科学内容与软件执行流程、完成定义、异常处理 |
| `scripts/presentation_pipeline.py` | 标准库 OPC 生成/局部编辑/版本 diff/审计/导出统一入口 |
| `scripts/verify_contract.py` | `case_id` 和实际 `output_contract` 的保守 JSON Schema 校验 |
| `examples/minimal_example.md` | 明确标注的示意输入、编辑规格与输出，不是正式案例结果 |
| `SUBMISSION.md` | 任务价值、方法、实际自检与限制 |
| `GITHUB_URL.txt` | 作品公开链接及指定文件 |

## 适用与边界

适用：固定受众/时长/页数的论文汇报、答辩、文献报告、模板迁移；只改指定页、压缩/扩写、换受众/语言；有明确来源映射的原图插入；需要前后版本对比的多轮修订。

不适用：没有真实模板却要求宣称已套指定模板；要求补造未报告实验数值；没有源数据却要求“可编辑数据图”；把 task 正文或上次输出当论文事实；需要开发 PowerPoint 本身或研究数据可视化算法。缺图、OCR 不清、模板槽位不足、字体缺失、页数冲突和渲染失败必须明确保留限制。

## 环境与依赖

- Python 3.8+；制作、编辑、审计和合同处理只使用标准库，无需 pip。
- 可选 Pillow 仅作为特殊图片尺寸的 fallback；PNG/JPEG/GIF/BMP/SVG 已有标准库解析。
- PDF 文本提取：`pdftotext`。DOCX、TXT/Markdown/CSV/TeX/HTML 等由标准库读取。
- 真实导出：LibreOffice/`soffice` + Poppler/`pdftoppm`；PDF 页数优先用 `pdfinfo`。
- 字体核对可用 `fc-match`。环境清单只说明可能可用，实际命令与退出码才写入日志。
- 无渲染器时仍交付 PPTX、证据和日志，但 PDF/PNG 为空且状态为 partial；无默认 deck 替代。

## 一次完整调用

安装本目录为 `/skills/weekly-skill`，然后运行规定的自动入口：

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output
```

Agent 随后必须按 `SKILL.md` 完成科学重组和逐页实看。自动入口只产生抽取式 partial 基线，不冒充最终科学质量：标题自动压缩至 52 字符以内并标记待页级主张策展；引用图/表但尚未插入带 `label`/`source` 的视觉时，页级门禁明确保持 incomplete。

### 输入发现规则

1. 按 case JSON 中的显式文件路径和语义 key 识别 `starting_deck` 与 `template`。
2. 再解析 task 中明确写出的文件路径；task 正文永不进入科研证据。
3. 仅在未发现显式科研文本时扫描 case/input 目录；排除 work、output、versions、png、case/task、result/audit/run_log/evidence/plan 等生成物。
4. 有实际起始 deck 时始终以它为编辑基底；没有起始 deck 时才以实际模板新建。哈希不匹配的旧 output 不会成为下一版基底。

### 局部编辑与迭代

将下述结构写到 `/app/work/edits.json`（字段内容仅为接口说明）：

```json
{"slides": [{
  "slide": 2,
  "title": "source-grounded claim",
  "bullets": ["exact support with units"],
  "evidence_ids": ["E0004"],
  "notes": {"transition": "bridge to the next question", "uncertainty": "stated scope only", "seconds": 60},
  "figures": [{"path": "/input/figure.png", "label": "Fig. 2b", "source": "paper.pdf, PDF p.5, Fig. 2b"}]
}]}
```

运行同一自动入口并加 `--edits /app/work/edits.json`。局部 replace 仅写目标页文本、备注及显式图片；`op:"delete"` 和 `op:"add_after"` 还要求 task 中独立解析到肯定式、明确针对 slide/page 的增删动词与相同目标，普通页码/总页数、无 slide/page 对象的数字删除及否定句不授权结构修改，未授权或有歧义的操作默认跳过并记录。相同 case/baseline 的再次运行从当前 output 继续，产生新版本。非目标页、非目标备注及 layout/master/theme 的原始部件哈希由 `deck_diff.json` 检查。

图片仅在 edits 中显式提供路径与身份时嵌入；按原像素等比 contain。脚本不会从论文截图猜数或自动生成科研图。结构化编辑格式是文本 JSON，因此提交包不需要任何预制 Office 文件。

### 独立审计与合同检查

```bash
python /skills/weekly-skill/scripts/presentation_pipeline.py \
  /app/output/presentation.pptx --baseline /input/真实模板或起始deck.pptx \
  --expected-slides 10 --require-notes --report /app/output/audit.json
python /skills/weekly-skill/scripts/verify_contract.py \
  --case /input/case.json --result /app/output/result.json
```

命令中的 `10` 仅为语法示例，实际必须替换为任务页数。审计退出码：0 通过，1 有错误，2 输入/package/写入异常；警告不表示视觉通过。合同工具同样区分通过、校验失败和读取错误。

## 输出接口

```text
presentation.pptx                 可编辑主结果
presentation.pdf                  实际 LibreOffice 导出；失败时不存在且不伪报
png/slide-001.png ...             实际 PDF 的逐页渲染
slide_plan.json                   受众、时长、故事线、页级主张与验收条件
evidence_ledger.json              来源哈希、原句、页/节/图表定位和不确定性
evidence_map.json                 最终页序到证据 ID/来源的映射
discovery.json                    显式来源优先级、扫描候选和排除规则
audit.json                        OPC/继承/几何/字号/图片/备注/密度审计
deck_diff.json                    当轮逐页文本、slide/notes 哈希与非目标违规
change_log.json                   版本、原因、目标页、编辑规格哈希、回退说明
versions/vNNN_before.pptx         当轮编辑前真实快照
versions/vNNN_after.pptx          当轮编辑后真实快照
run_log.json                      实际命令、退出码、渲染页数、未检查页与限制
contract_check.json               合同工具真实结果
result.json                       原 case_id + 原 output_contract 全字段
```

原合同可覆盖命名/字段。每轮渲染开始移除旧 PDF/PNG，失败或 `--no-render` 不会复用旧文件；合同中的 PDF/PNG 仅来自本轮成功 render 记录。合同生成与校验均解析本地 `$ref` 并递归处理嵌套对象/items；校验要求声明产物是 output 内真实文件，不会为对象类型或 schema 最小值伪造内容。`result.json` 不添加被 `additionalProperties:false` 禁止的扩展。自动结果始终 partial；只有 Agent 完成科学核对、实际逐页视觉检查、准确页数和合同复核后，才可按合同改为 complete。

## 审计能力与限制

审计器按 `presentation.xml` 的真实页序解析 slide，追踪 layout→master→theme，检查内部关系目标、placeholder 回指、页面边界、显式字号、图片 embed/缺失/裁剪后宽高比和非空 notes body；以语义规范化 XML 指纹比较 baseline，避免良性命名空间变化误报。同时保留原始 SHA-256。过密页面只产生警告。

它不能证明论文解释正确、继承字号一定可读、OCR 数字无误、图片真的是所称图号、备注讲解优质或视觉美观。上述项目必须由证据账本、图表身份卡和实际 PNG 逐页复核补足。自动 PDF/PNG 成功也不等于 `visual_checked:true`。

## 自检

```bash
python -B /skills/weekly-skill/scripts/presentation_pipeline.py --self-test
python -B /skills/weekly-skill/scripts/verify_contract.py --self-test
```

自测覆盖真实模板继承、良性 XML 前缀变化、正反审计、备注、准确页数、来源排除、初始生成后编辑、起始 deck 非目标页原始哈希保持、同目录 v002 迭代、回退记录和合同通过/失败；另含否定/歧义结构指令、根级及嵌套 `$ref` 对象生成、真实 artifact 存在性和不为最小约束造数的负例。有 LibreOffice/Poppler 时还会在临时目录执行真实 PDF/双页 PNG 渲染；无工具时明确 SKIP，不伪称通过。`--no-render` 只用于测试或显式 partial 调用，不应作为最终交付的默认捷径。
