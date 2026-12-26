# 提交说明

## 好任务

科研分析最容易在步骤交界处失去口径：字段换名后误读、去重后行数说不清、统计与图各用一份数据、失败后只能从头跑。本作品聚焦"从原始单表到可复核报告"的真实高频链路，把导入、字段映射、清洗、统计、图形和报告变成可恢复状态机，并把数据库字段语义、单位与主外键一并留证。它解决的是可追溯执行问题，不声称替代研究设计或领域判断。

## 好作品

提交一个 Skill 和一个独立 Python CLI。CLI 仅强依赖 Python 标准库，支持 CSV/TSV、JSON 和只读 SQLite（多表探测、主键/外键/声明类型记录）；显式字段映射与单位倍率（spec 留空时自动推断并留推断依据）；配置化缺失/解析/去重/异常规则；描述统计、Welch t/Welch ANOVA、独立两组均值差的 Welch–Satterthwaite 95% CI（Student-t 临界值，与检验共享 SE/df）、Holm 校正、效应量与假设诊断；箱线图/直方图/散点图（Matplotlib 下 PNG+PDF，含 CJK 字体选择与回退；否则标准库 SVG）、机器生成图注与同源 Markdown 报告。四种任务类型（full/compare/describe/clean）由 `--task-type` 一个参数控制，每个案例一条主命令跑通全链。

实际新增价值体现在证据结构：输入/spec/脚本/case/参数五重 SHA-256；每行保留或排除原因；变化前后原值；五阶段 checkpoint 和 ledger；身份不符拒绝恢复、产物篡改拒绝复用；清洗摘要与字段字典独立重算；图形附同源 CSV、格式、魔数与哈希；报告数字全部由机器结果回填，图注逐字引用 statistics.json；audit 独立重算描述/比较统计与图注，即使同步篡改文件与清单哈希也失败。SciPy/Matplotlib 只作可选增强，无 Matplotlib 时仍生成真实 SVG，无 SciPy 时明确正态性检查未运行。

Agent 按 SKILL.md 在 `/app/output` 提前保存 partial，最终按实际 case_id/output_contract 回填根结果，并执行共享 verify_contract.py。任务类型→命令模板、64 请求/900 秒预算、失败阶段表、恢复与不可恢复变更均写入文档。

## 好效果：仅报告本地真实自检

在本地直接运行：

```bash
python3 scripts/research_pipeline.py --self-test
# research_pipeline self-test: PASS（CSV/JSON/SQLite 探测+表+查询、主外键、四任务类型、CJK 图注、
#   PNG/PDF/SVG、字段推断、恢复身份，及篡改/空表/缺列/编码/SQLite 故障/除零等反向用例）
python3 scripts/verify_contract.py --self-test
# verify_contract self-test: PASS
```

领域自检实际覆盖 CSV、JSON、SQLite 自动探测/显式表/查询的相同统计结果、去重后行数与均值、Welch p 值回归、真实 SVG 与 Matplotlib PNG+PDF、CJK 标题与图注、四任务类型 scope、审计通过、同身份恢复、不同任务类型恢复被拒且不污染旧状态；反向覆盖缺列、非法数值、空输入、仅有表头、编码错误、损坏 SQLite、多表歧义、全行排除、组内零方差（not_estimable→partial）、preflight 失败，以及 cleaned.csv 篡改后拒绝恢复、同步篡改统计/图注/报告与清单哈希后仍由独立重算拒绝。本次新增 A=[1,2,3]、B=[4,5,8] 的独立固定 Welch CI 参考（df=2.8764044943820224，CI=[-8.014963234750391, 0.6816299014170575]），并验证零标准误时不生成 CI；报告含同源 Welch CI，audit 重算通过。另实际运行 Iris/Wine/Concrete 三个既有夹具的 auto、audit 和契约校验，均成功；这些夹具未都形成两组比较，因此固定参考承担区间数值验收。失败时确认保存 partial 并定位阶段。另检查两个 CLI 的 `--help` 可运行。

**没有在本环境运行平台固定三案例，没有基础 Agent/Skill Agent 对照，也没有平台得分或效率提升数据。** 因而这里不声称相对白板的质量增益或 900 秒内正式案例成绩；这些只能由平台实际运行产生。示例中的合成数据及结果不是正式测试答案。
