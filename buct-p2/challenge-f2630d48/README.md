# Scientific label correction and bilingual layout

面向科研图片中给定格式的错字、符号/单位修正和中英双语排版。核心原则是：**输入文字是唯一真相，优先编辑 SVG 文本，栅格图必须参考原图局部编辑，非目标图形和关系不动。**

## 文件分工

- `SKILL.md`：Harbor 运行契约、文字真相表、SVG/栅格两条编辑路线、长标签排版和最终交付步骤。
- `scripts/svg_label_audit.py`：仅用 Python 标准库，精确核对 SVG 标签、声明语言、非目标 XML、保护元素、实测文本框重叠和关键区遮挡。
- `scripts/verify_contract.py`：统一 `case_id` / `output_contract` 校验器的原样副本。
- `examples/minimal_example.md`：给定中英表的最小双语 SVG 示例及审计规范。
- `SUBMISSION.md`：任务边界、设计与实际验证记录。

## 输入与输出

输入至少包括原图、目标位置/对象、逐字正确的替换文本或已确认中英表、目标语言和字体要求。输出由每个案例的 `output_contract` 决定，通常包括实际修正图、逐项标签核对记录和 `result.json`。不输出未要求的语言版本，不自行翻译或删改限定语。

## 使用

在 Harbor 中让执行代理读取 `/skills/weekly-skill/SKILL.md`，把源图复制到 `/app/work`，最终产物写入 `/app/output`。SVG 审计命令：

```bash
python /skills/weekly-skill/scripts/svg_label_audit.py --before /app/work/original.svg --after /app/work/edited.svg --spec /app/work/svg_audit_spec.json --report /app/work/svg_audit.json
```

规范中的 `bbox` 必须来自实际渲染测量，格式为 `[x, y, width, height]`。脚本不估算字体宽度。多行定位 `tspan` 与行内上下标 `tspan` 分别处理。所有参数及正反自测可查看：

```bash
python /skills/weekly-skill/scripts/svg_label_audit.py --help
python /skills/weekly-skill/scripts/svg_label_audit.py --self-test
```

最终统一校验：

```bash
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

## 限制

- 审计器验证给定字符串和声明语言，不判断术语翻译是否科学；翻译必须来自输入。
- 非目标 XML 一致性检查只适用于可解析且目标已有稳定 id 的 SVG；栅格图仍需局部像素比较和渲染目检。
- 生成模型可能改变局部区域外像素、错绘特殊符号或中文字形。不能用提示词代替检查，不能保证时须交付诚实的 partial。
- 文本框检查依赖调用者提供的实测框，证明的是这些框的几何关系，不替代视觉层级、字形和可读性检查。
