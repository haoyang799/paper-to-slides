# Auditable Scientific Figures

一个面向科研表格的确定性出图 Skill：不是只推荐“柱状图”，而是从实际 CSV/TSV/JSON/SQLite 数据生成图件、图注、源行映射和可复跑证据。核心目标是让图上的每个点、柱、误差线和显著性标记都能回到原始数据行。

## 文件

- `SKILL.md`：Agent 触发条件、运行契约、方法选择和完成检查。
- `scripts/research_plot.py`：读取、清洗台账、统计、图型约束、绘图和导出的一体化脚本。
- `scripts/verify_contract.py`：共享的运行结果契约校验器原样副本。
- `examples/minimal_example.md`：明确标注为合成数据的最小示例，不是正式案例答案。
- `SUBMISSION.md`：实际自检范围和边界。

## 依赖与安装

推荐 Python 3.9+。数据读取、描述统计、Pearson/Spearman 相关、Student-t 分布、Welch 检验和 Holm 校正均使用 Python 标准库，不要求 SciPy 或 pandas。只有渲染阶段按需导入 Matplotlib（其运行需要 NumPy）；未安装时仍可用 `--plan-only` 交付明确标记为 partial 的清洗、统计、映射和图注草稿，不会伪造图片。

```bash
python -m pip install matplotlib
python scripts/research_plot.py --help
python scripts/research_plot.py --self-test
python scripts/verify_contract.py --self-test
```

无需联网、账号、API Key、个人字体路径或外部模板。中文标注优先选择系统已安装的 Noto Sans CJK/Source Han Sans/文泉驿等字体；没有中文字体时明确警告。PDF 使用 TrueType 字体嵌入设置，SVG 将文字转为路径以避免换机缺字。

## 输入与数据字典

支持：

| 输入 | 要求 |
|---|---|
| CSV/TSV/TXT | UTF-8/UTF-8-SIG；首行为唯一非空字段名；TXT 可识别逗号、制表符、分号 |
| JSON | 对象列表，或包含 `records`、`data`、`rows` 列表的对象；拒绝 NaN/Infinity |
| SQLite | 只读打开；单表可自动选择，多表须指定 `--table`，或提供单条只读 `--query` |

每行是一个观测或已汇总的记录。长表可直接用分类列、数值列和系列列映射；宽表通过明确选择字段使用，不会擅自熔合或把字段名当数值。`source_row` 是从 1 开始的数据行号（不含表头）；SQL 无 `ORDER BY` 时顺序由游标返回，正式复跑应在查询中显式排序。

默认识别空串、NA、N/A、NaN、null、none、missing 和句点为缺失；可用重复 `--missing-token` 增加领域缺失码。数值/日期混合列的解析失败会列入台账并置为缺失，同时保留原始快照。默认保留并报告完全重复行；只有获得明确规则时才使用 `--duplicate-policy drop`。数值列以 1.5×IQR 标记异常，不自动排除。缺失绝不转为零。

单位、误差定义和科学排除规则不能由脚本猜出：用 `--x-unit`、`--y-unit` 传入已由数据字典确认的单位；用 `--error-column-kind` 声明外部误差列是 SD、SEM 还是 95% CI。

## 图型与统计

| 目的 | 数据 | 默认图型与依据 |
|---|---|---|
| comparison | 分类 x、数值 y | 零基线均值柱、Student-t 95% CI（可改 SD/SEM/无）及原始点 |
| distribution | 数值 y，或分类 x + 数值 y | 直方图，或中位数/IQR 箱线图及原始点 |
| correlation | 两个数值列 | 散点；总体 Pearson r、Spearman ρ 与 Pearson 双侧 p |
| trend | 日期/数值 x、数值 y | 有序折线；重复 x 聚合均值并保留 n 与源行 |
| composition | 分类 x，可选数值 y | 计数/求和柱；显式 `--normalize` 后为类内百分比 |

显式 `--chart` 仍受目的和字段类型约束，不兼容就失败而非强画。饼图、截断柱、任意连接散点和无双关依据的双轴不作为自动方案。超过 8 个系列会失败；超过默认 20 类会安全失败，只有显式 `--category-policy top-other` 才进行可审计的显示合并。

`--test welch` 仅用于独立分类均值比较，执行所有成对双侧 Welch 检验和 Holm 家族误差校正；无效/零标准误检验保留为 undefined。它不适用于配对、重复测量、聚类或自动证明因果。未请求检验时不产生显著性声明。`--group` 与自动 Welch 检验不混用，避免不清楚的比较层级。箱线图/直方图不会静默忽略 `--group`；分组分布应有依据地分面或分次运行。构成数据不允许负部分，零总计不产生伪造百分比。

## 快速调用

```bash
python scripts/research_plot.py \
  --input actual.csv --output-dir /app/output/figure \
  --goal comparison --x treatment --y response \
  --y-unit mg/L --error ci95 --test welch
```

SQLite 趋势示例：

```bash
python scripts/research_plot.py \
  --input actual.sqlite --query 'SELECT time, subject, response FROM measurements ORDER BY subject, time' \
  --output-dir /app/output/trend --goal trend \
  --x time --y response --group subject --error sem
```

科研案例的完整运行时流程（`/input/case.json`、`task.md`、`/app/work`、`/app/output/result.json` 与最终契约校验）见 `SKILL.md`。

## 输出

每次真实渲染生成：

- `figure.png`：默认 90×70 mm、300 dpi；可用 `--width-mm`、`--height-mm`、`--dpi` 调整，低于 300 dpi 拒绝。
- `figure.svg`、`figure.pdf`：矢量版本。
- `caption.md`：独立图注，说明图形、单位、样本排除、误差、检验、显著性、可访问性和复跑方式。
- `analysis.json`：状态、源哈希、参数、统计、检验、异常、可访问性、字体、坐标轴类型/范围/刻度、导出信息与文件哈希。
- `source_map.json`：视觉角色、源字段、图型理由、不推荐方案、类别合并、检验与源行定位。
- `plot_data.csv`：实际绘制的值、误差、n 或 bin 边界，以及对应源行。
- `cleaned_data.csv`、`raw_snapshot.csv`：清洗结果与原始解析快照。

Okabe–Ito 配色与线型、点形或填充纹理冗余编码，避免颜色成为唯一系列通道。原始点抖动由行内序号决定，不使用随机数。柱状图以零为柱体基线，但负观测、负均值或负误差下限不会被裁掉。固定 SVG hash salt 与导出元数据，端到端自检比较重复运行的 PNG、SVG、PDF 和绘图数据。

失败时返回非零状态并尽可能写 `status.json`，状态保持 partial。`--plan-only` 返回成功以便保存计划，但 `analysis.json` 明确为 partial 且不产生图片；不能用它冒充完成。

## 复跑与人工验收

1. 保存实际输入哈希、命令和 SQL；交付脚本副本及所有输出。
2. 打开最终尺寸 PNG/SVG/PDF，检查乱码、裁切、空图、刻度、单位、图例、误差方向、显著性和面板要求。
3. 从 `plot_data.csv` 的 `source_rows` 回查原始值，独立复算代表性均值、误差或相关系数。
4. 检查灰度/色觉障碍可辨性及中文字体警告；必要时在真实环境安装字体后重跑。
5. 平台案例最终执行 `verify_contract.py --case /input/case.json --result /app/output/result.json`，并保留原始契约全部字段。

## 维护与限制

版本记录在脚本 `VERSION` 和输出 `analysis.json`。变更规则时必须同步更新图注、源映射和自检验证。该工具不负责 Excel/PDF 图片自动抽取、插补、通用实验设计、复杂多因素/生存/空间模型或图像后处理。对不支持的科学问题应交付明确限制的 partial，而不是套用不相干的图型或检验。
