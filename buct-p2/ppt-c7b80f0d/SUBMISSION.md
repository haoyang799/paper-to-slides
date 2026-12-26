# 提交说明：证据绑定的论文转学术 PPT Skill

## 好任务

科研汇报真正困难的不是生成若干文本框，而是把连续论文重写为可讲、可核验的离散论证：贡献不能被章节顺序淹没，图表编号不能张冠李戴，示意图和他人结果不能冒充本文实验，数字单位不能在压缩时失真，备注不能只是复读，最终还必须在指定模板和真实渲染中成立。

本作品聚焦这条转换链，把 Agent 的科学策划与实际 OPC/PPTX 执行连接起来。它适用于固定听众、时长、精确页数、指定模板或起始 deck 的论文汇报，不以预制答案代替当前论文阅读。

## 好作品

### 科学转换方法

1. **来源分层与排除**：case 明确的实际主 PDF 和补充材料优先；任务文本只提供约束，工作/输出和未选材料不进入证据。记录每个来源的 SHA-256、提取方法、状态和排除原因。
2. **贡献驱动而非逐节搬运**：Agent 先写证据绑定的贡献，再安排问题、方法、关键结果、限制和结论。无策划时可保存抽取式 partial，但明确不把它当科学批准。
3. **逐主张证据绑定**：页面和 bullet 使用本次提取的真实 evidence_id；PDF 仅记录实际物理页，文本记录原始行号，Fig./Table/Eq. 只在文本明确出现时记录。缺锚点保持为空并进入不确定性。
4. **科研语义保护**：区分 `own_result`、`own_method`、`cited_work`、`schematic`、`limitation` 和 `context`；检查数字/单位 token 是否存在于绑定原句；强制关注限制页和视觉证据类别。
5. **可编辑真实模板**：标准库直接编辑 OPC，保留实际 layout/master/theme，标题进入 TITLE/CENTER_TITLE，正文进入 BODY/OBJECT，写入关系、Content Types 和非重复 speaker notes；图片嵌入并保持纵横比。起始 deck 无授权计划时逐字节保留且保持 `partial`；有计划时只修改授权页/备注，保护非目标页/备注和主题，并输出前后 diff。
6. **真实交付闭环**：审计精确页数、继承、关系、占位符、边界、字号、图片和备注；有 LibreOffice/Poppler 时导出真实 PDF 和逐页 PNG；只有 Agent 实际查看最终 PNG 后才允许声明视觉检查。`result.json` 先解析本地 `$ref` 再递归生成对象/items，只声明本次实际存在的路径；任何初次验证错误强制 `partial` 并重验最终 JSON，实际状态不被不兼容 const 覆盖。

### 使用

标准入口：

```bash
python /skills/weekly-skill/scripts/paper_slides.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --output /app/output
```

推荐先 `--extract-only`，由 Agent 阅读 `/app/work/extracted_sources.json` 和原论文并写 `curated_plan.json`，再用 `--plan` 生成。完整命令、计划字段、科研规则和异常处理见 `SKILL.md`、`README.md`。

运行只需 Python 标准库；PDF 提取与渲染分别使用环境中已有的 Poppler/LibreOffice，缺失时诚实降级。提交仅含 UTF-8 文本，无凭证、缓存、二进制模板或正式案例答案。

## 好效果

本次改进针对旧主线的实质科学短板，而非只改外观：

- 从“按文本顺序切块”升级为**贡献—方法—结果—限制的证据绑定策划**，自动 fallback 也按研究角色全局选证据，不再平均切分全文。
- 从单一证据 excerpt 升级为**来源层级、真实锚点、原句、图表 locator、证据类别、数字核对、排除记录和不确定性台账**。
- 从“有备注”升级为备注的强调、过渡、条件和备份四部分，并审计页面复读。
- 从“生成 PPTX”升级为真实模板语义继承、起始 deck 授权 OPC 编辑与非目标字节保护、前后 diff、契约 `$ref` 递归填充、当前运行路径门控和真实 PDF/PNG 闭环。

本地最终验证（不冒充官方案例成绩）：

- `paper_slides.py --self-test`：PASS；覆盖正负 OPC fixture、继承、精确页数、非空备注、来源排除、数字/Fig. locator、无授权起始 deck 字节一致且 `PARTIAL`、稀疏授权编辑、非目标页/备注/主题字节保护、前后 diff、不兼容 const 的非零契约失败、本地 `$ref` 对象 items、路径清理和最终重验；证据绑定完整计划在真实渲染和视觉声明后得到 `SUCCESS`，自动稿保持 `PARTIAL`。
- `verify_contract.py --self-test`：PASS；覆盖正确/错误 case_id、缺字段、错误类型、嵌套 `$ref`、ref-to-object 数组拒绝字符串和 fields 形式。
- 在 `/tmp` 使用真实 LibreOffice + Poppler 导出：普通 fixture 技术 audit PASS、PDF/PNG 各 4 页；稀疏改编起始 deck audit PASS、PDF/PNG 各 2 页。已逐张打开检查普通 fixture 页面，未见越界、裁切或文字重叠。fixture 仅验证执行链，不证明论文科学质量。
- 未在官方三个固定案例上运行，也未进行可比较的 Base/Skill 对照，因此不宣称官方分数或统计质量增益。扫描 PDF、复杂跨页图表和不同 PowerPoint 版本仍需实际案例复核。
