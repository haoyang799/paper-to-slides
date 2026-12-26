# 最小调用示例（合成数据，非正式案例结果）

以下输入仅用于说明接口，不是组织方固定案例、白板或预生成答案。

## 示例输入

将下面内容保存为运行工作目录中的 `synthetic.csv`：

```csv
treatment,response
control,1.0
control,2.0
control,3.0
treated,4.0
treated,5.0
treated,8.0
treated,
```

数据字典示例：`treatment` 是独立处理组；`response` 是连续结局，单位为 mg/L；空值未知而非 0；没有授权删除异常或重复记录。这里仅为演示 Welch/Holm 接口，真实使用仍需由研究设计确认独立性和均值比较是否合适。

## 调用

在提交目录执行：

```bash
python scripts/research_plot.py \
  --input synthetic.csv --output-dir /tmp/research_plot_minimal \
  --goal comparison --x treatment --y response \
  --x-label Treatment --y-label Response --y-unit mg/L \
  --title 'Response by treatment' --error ci95 --test welch
```

如果使用平台 Skill，将脚本路径替换为 `/skills/weekly-skill/scripts/research_plot.py`，实际输入和输出分别放在 `/app/work` 与 `/app/output`。

## 示意输出（不是本例随包附带的结果）

脚本从上述实际输入计算，而非从示例文字读取答案。预期文件包括：

```text
/tmp/research_plot_minimal/
├── figure.png          # 300 dpi 位图
├── figure.svg          # 矢量图
├── figure.pdf          # 矢量图
├── caption.md          # 独立图注
├── analysis.json       # 参数、统计、检验、QC、文件哈希
├── source_map.json     # 图形元素到字段/源行的映射
├── plot_data.csv       # 柱高、CI、n、源行
├── cleaned_data.csv    # 清洗值与缺失
└── raw_snapshot.csv    # 原始解析快照
```

此例的 `plot_data.csv` 应含两个类别：control 的均值为 2.0、n=3；treated 的均值约为 5.666667、n=3，空响应只在该分析中排除并在 QC 中保留记录。柱为均值，误差线为各组均值的 Student-t 95% CI；显著性来自成对 Welch 检验并经 Holm 校正，不能由均值差肉眼指定。运行后仍须打开图件，核对图注、误差定义、显著性和源行。

可用 `--plan-only` 只生成审计与映射，此时状态必须为 partial 且没有图片。运行 `python scripts/research_plot.py --self-test` 可验证正反用例，但自检通过不代表任何正式科研案例结论正确。
