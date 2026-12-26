# 科研数据清洗 Skill（工单驱动版）

## 用途与边界

本包处理**已发表汇总表的转录数据**及其显式清洗工单，不是原始实验数据分析器。目标是得到可直接复核的清洗表，同时保留每个原值、规则依据和变化。不会根据样本分布推断总体参数，也不会填补缺失/无效值。

仅使用 Python 3 标准库；无需安装、联网、凭证或作者本机文件。支持 UTF-8/UTF-8 BOM、UTF-16/32、GB18030、Big5、cp1252 的保守解码尝试，以及逗号、制表符、分号、竖线分隔表。输入为 CSV/TSV/TXT、JSON/JSONL 中嵌入的记录表，以及 JSON 或 Markdown 表格形式的字典/工单。原文件始终只读。

## 调用

```bash
python /skills/weekly-skill/scripts/clean_data.py \
  --case /input/case.json --task /input/task.md \
  --work /app/work --out-dir /app/output
```

本地开发时可把四个参数替换为实际路径。`--self-test` 不需要其他参数：

```bash
python /skills/weekly-skill/scripts/clean_data.py --self-test
```

成功或科学审查项未决时返回 0（后者 `status=partial`）；无表格、不可恢复错误返回 2，但仍尽量写出合同完整的失败结果。单文件上限 64 MiB、最多发现 256 个文件、每表最多 250000 条记录；固定汇总案例通常远低于此限。独立核验子进程上限 60 秒。不要用本驱动处理超大规模流式数据。

## 输入发现与配置

驱动读取顶层或包装在 `case`、`payload`、`input`、`instance`、`data` 等对象中的 `case_id` 和 `output_contract`。发现 `/input`、案例目录和工作目录内的实际材料，递归剪除输出目录、输出文件、工作快照和运行产物；显式文件引用可指明哪个文件是字典或工单。文件名含 `workorder`、`dictionary`、`schema`、`rules`、`工单`、`字典`、`规则` 的材料按配置解析，不当作测量表。

推荐将规则结构化，避免自然语言歧义：

```json
{
  "business_keys": ["sample_id"],
  "duplicate_action": "keep_first",
  "steps": [
    {"action": "missing", "field": "concentration", "sentinels": ["-999"], "then": "blank"},
    {"action": "convert_unit", "field": "concentration", "from": "ng/mL", "to": "mg/L", "factor": "0.001"}
  ],
  "metrics": [
    {"metric": "pH", "min": 0, "max": 14, "range_action": "flag"},
    {"metric": "concentration", "min": 0, "max": 2, "range_action": "set_missing"}
  ]
}
```

可用规则键及含义：

- 字段匹配：`field`/`column`/`metric`/`parameter`/`analyte`/`indicator`；支持宽表字段名和长表 `Metric + Value + Unit` 结构。
- 单位：`source_unit`/`from_unit`、`target_unit`/`to_unit`、可选字符串化十进制 `factor`/`conversion_factor`。显式系数优先；已知质量浓度换算使用精确恒等式。
- 缺失：`sentinels`/`missing_values` 和 `missing_action`。动作 `blank`/`set_missing` 仅清空已声明哨兵；`flag`/`keep` 保留；`exclude` 仅在工单明确授权时隔离整行。字段级哨兵不会自动扩散到其他字段。
- 范围：`min`/`max` 或 `valid_range`，包含端点；`range_action` 支持 `flag`、`set_missing`、`exclude`。无单位换算的字段也会执行范围QC。
- 重复：`business_keys`、`duplicate_action`（`flag` 或 `deduplicate`/`keep_first` 等）、`keep`（`first`/`last`/`most_complete`）。只有 `conflict_action`/`conflict_resolution` 明确给出保留策略时才隔离冲突重复；否则全部保留。
- 重命名：只有显式 `action=rename` 和 `to`/`output_name` 才执行，字段冲突时拒绝。

无法识别的显式动作会写入问题清单并产生 `partial`，不会被悄悄当成成功。YAML 不是完整解析器输入；只支持其中少量明确的文本标记，建议转成 JSON。PDF、XLSX、合并单元格、公式和复杂自由文本工单不由标准库驱动直接解析；若平台另有工具，应忠实转换/转录到工作目录后再运行，并保留来源。

## 清洗语义

1. 记录输入 SHA-256、字节数、编码、分隔符和结构问题；复制输入快照。表头乱码仅在可逆编解码候选明显改善文本评分时修复，所有修复留痕。
2. 空白和真值 `0` 不等价。只有字典/工单明确声明的 `-999` 等哨兵才按缺失处理，绝不按列均值、中位数、模型或临近值填补。
3. 数值使用 `Decimal`，支持科学计数法和规范千位逗号；歧义逗号、`<LOD` 等非纯数值不猜测。内置 `mg/L`、`μg/mL`/`µg/mL`、`ng/mL`、`g/L`、`mg/dL` 等精确质量浓度关系；不擅自进行 mol/L 到 mg/L 的换算。仅当工单给出 `decimal_places` 时按日志声明的 `ROUND_HALF_EVEN` 舍入。
4. 业务键使用 NFKC、连续空白和大小写归一；不擅自把标识符 `01` 改成 `1`。单位统一后比较整行。不同的非空原值即使都被清成缺失，仍视为冲突而非完全相同重复。
5. 所有被排除记录进入隔离表，不从原始快照或日志消失。报告中的缺失率和范围计数是记录级描述，不是统计推断。

## 输出

| 路径 | 内容 |
|---|---|
| `result.json` | 真实 `case_id`、状态、摘要、来源、不确定性、错误、产物哈希；用 `setdefault` 补齐原 `output_contract` 字段 |
| `cleaned.csv` | 所有活动记录的合并表，含来源行号与 `qc_flags` |
| `tables/*_cleaned.csv` | 每个输入表的同结构清洗结果 |
| `quarantine.csv` | 按明确规则排除/去重的记录及QC原因 |
| `raw_values.csv` | 每个输入单元格的原始解码值和定位键 |
| `changes.csv` | 全量事件日志：原值、动作前值、新值、动作、理由、规则来源、单位和系数 |
| `cleaning_plan.json` | 实际解析到的工单步骤、字段规则、业务键、执行顺序和未支持规则 |
| `quality_report.json` | 行数守恒、字段缺失数/缺失率、范围数、转换数、重复组、问题和输入版本 |
| `input_manifest.json` | 输入路径、角色、大小、SHA-256、编码与快照位置 |

`/app/work/verification.json` 是独立核验报告。核验器可单独运行：

```bash
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --out-dir /app/output
```

退出 0 为 `PASS`，1 为 `FAIL`。它重算报告，不导入清洗器，不信任报告自报数字。

## 限制与失败处理

- 只能执行已识别且明确的规则；复杂自然语言、跨表连接、日期时区、化学摩尔换算、统计建模、数据库查询不在自动驱动承诺范围内。
- 无法判断编码时会保留回退警告；有损替换、列数不齐、溢出单元格、空表、未知单位、缺失业务键、非数值QC和冲突均明确报告。
- 多表合并采用字段并集，不推断表间关系；需要连接时必须有另外的显式规则。
- `PASS` 是合同/算术/留痕一致性，不是科学真值或官方评分。任何失败结果都不应被包装成完整成功。

`--self-test` 另覆盖无显式配置禁止成功、未支持/未匹配步骤、严格缺失哨兵与真值 0、递归 `$ref` 及其同级约束、São Paulo 的 GB18030/cp1252 歧义与原始字节保全、验证失败时 result/report 同步降级，以及紧急结果不引用不存在的计划。

最小合成调用见 [examples/minimal_example.md](examples/minimal_example.md)。
