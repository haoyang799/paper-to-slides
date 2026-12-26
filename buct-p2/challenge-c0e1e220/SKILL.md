---
name: reproducible-statistical-analysis
description: Audit scientific tables or SQLite data and produce reproducible descriptive statistics, design-matched inference, effect sizes, confidence intervals, and bounded interpretations. Use for statistical analysis and result interpretation with missing values, duplicates, outliers, grouping, pairing, or database inputs.
---

# Reproducible statistical analysis

## Runtime and completion contract

1. Read `/input/case.json`, `/input/task.md` (or the working-directory `task.md`), and `environment/resources.yaml` before choosing methods. Extract the research question, estimand, study design, column semantics, units, allowed exclusions, requested outputs, `case_id`, and every `output_contract` field. Inspect actual files recursively; never infer contents from filenames or domain labels.
2. Work only in `/app/work`; write final data, code, tables, figures, and reports to `/app/output`. Preserve source files read-only. Save an honest partial `result.json` early, then improve it. Keep within 64 model requests and 900 seconds.
3. `result.json` must contain the exact input `case_id`, all contract fields, an honest `status`, source locations, uncertainty/limitations, and a change/provenance record. Paths must point to real generated artifacts. Do not invent benchmark comparisons, software checks, or scientific values.
4. Per case deliver at minimum: audited/cleaned data file, `audit.json` with SHA-256 and versions, `analysis_report.md`, comparison figure with caption (when the task involves comparisons), analysis code actually executed, and the interpretation. All these artifacts come from the bundled auto driver (or its explicit fallback), not from ad-hoc calculations. After the auto run, review `result.json` against the contract and only patch missing fields with values from `audit.json`/`analysis_report.md`.

## Auditable workflow

### 1. Freeze inputs and meanings

- Record source path, SHA-256, table/query, row count, column names, storage types, and tool versions. For SQLite, open read-only, inspect schema and all tables, save the exact SQL, and confirm units from the data dictionary rather than values alone.
- Build a field dictionary: semantic role, unit, allowed range, missing code, numeric/categorical/date type, subject/pair ID, group, outcome, and covariates. Flag ambiguous units or keys for human confirmation instead of guessing.

### 1a. Preferred auto mode (one command per case)

First read `/input/case.json` and `task.md`, then run the auto driver exactly once:

```bash
python /skills/weekly-skill/scripts/statcheck.py --case /input/case.json --task /input/task.md --work /app/work --out-dir /app/output
```

The driver locates case data (CSV/TSV/JSON/JSONL/SQLite), profiles every field (missing counts, IQR outlier flags, exact duplicates), and ranks candidate tables and column mappings. Text and numeric-coded class/target/group columns are supported. It computes design-matched statistics (Welch t / ANOVA / Kruskal–Wallis / paired tests with diagnostics, effect sizes and 95% CIs). For continuous-only tables it computes Pearson/Spearman association and a linear fit with slope CI, and draws a scatter/fit figure rather than inventing groups. When other numeric fields are available, it also fits an exploratory multiple regression with coefficient CIs, adjusted R², VIF and residual diagnostics; this is not causal adjustment. It writes `auto_selection.json` with selected and alternative mappings, `audit.json`, `analysis_report.md`, 300 dpi PNG+SVG, and a contract-filled `result.json`. Inspect those actual products; if the mapping is scientifically wrong, correct it in explicit mode below. Association is not causation, and units are never inferred.

### 1b. Explicit fallback (only if auto selection is wrong)

```bash
python /skills/weekly-skill/scripts/statcheck.py --input /app/work/source.csv --output /app/output/final.json \
  --value outcome --group treatment [--paired-by SUBJECT_ID] [--table NAME] \
  --report /app/output/analysis_report.md --figure /app/output/figure_comparison
```

For SQLite with several tables add `--table NAME`. Use `--drop-duplicates` only when exact duplicate records are demonstrably erroneous. Run `--self-test` if script behavior is in doubt.

### 1c. Machine-generated report, figure, and verbatim numbers

`analysis_report.md` contains provenance, the seven-checkpoint coverage table (missing values, outliers, duplicates, statistical assumptions, figure choice, code execution, database fields), the field dictionary, test statistics, effect sizes, CIs, and bounded interpretation sentences. Copy numbers from `audit.json`/`final.json` and `analysis_report.md` verbatim into any prose deliverable. Never recompute statistics by hand, never re-round them, and never change the method to get a more favorable p-value.

### 2. Clean explicitly, without manufacturing certainty

- Report missing counts per field and analysis-specific exclusions. Never convert missing values to zero. Impute only if the task supplies a defensible rule; retain both the rule and affected rows.
- Exact duplicates are not automatically biological/technical replicates. Report them and the deduplication decision. Fuzzy duplicates require key and timestamp evidence.
- Use range checks and the 1.5×IQR rule to flag, not automatically delete, outliers. Verify against source and scientific plausibility; show sensitivity with and without influential observations when exclusion changes conclusions.
- Preserve raw data, cleaned data, row-level exclusion reasons, rules, code, and before/after counts. Ensure report tables and prose are generated from the same result objects.

### 3. Match statistics to design and estimand

- First distinguish independent, paired/repeated, clustered, and time-to-event designs. Do not use two-sample tests for three or more groups or treat repeated measurements as independent.
- Report n, mean, sample SD, median, quartiles, range, distribution shape, and units as appropriate. Use Shapiro–Wilk and Q–Q/residual inspection as diagnostics, not mechanical switches; assess variance with median-centered Levene and inspect structural dependence.
- For two independent groups and a mean-difference estimand, report Welch's t, df, two-sided p, mean difference with 95% CI, and Hedges' g. Mann–Whitney is suitable for a rank/distributional estimand or marked ordinal/skewed data; do not call it a median test without added assumptions.
- For paired continuous outcomes, analyze within-pair differences: paired t, mean difference and CI, Cohen's dz, difference normality; use Wilcoxon signed-rank when its estimand and assumptions fit. Never unpair the observations.
- For ≥3 groups, use ANOVA or Welch ANOVA for means and Kruskal–Wallis for rank/distributional questions; give the applicable explained-variance effect. Conduct only justified post-hoc comparisons and apply Holm multiplicity correction, retaining raw and adjusted p-values.
- For categorical outcomes, use an appropriate contingency-table method and association effect size; check expected counts and use exact/simulated alternatives when necessary. Zero-variance groups, insufficient n, degenerate intervals, and failed convergence must yield explicit limitations rather than fabricated numbers.
- Report p-values with useful precision (`p < 0.001` only below that threshold), effect direction, units, and uncertainty. Statistical significance does not establish practical importance, causation, or proof of no effect. A CI estimates a population parameter, not an individual-value range.

### 4. Deliver and verify

Provide the requested cleaned table, analysis code, numerical results, self-contained figure/caption when requested, and a concise interpretation tied to each estimand. Include input hash, software versions, random seed for any stochastic procedure, queries, cleaning ledger, and unresolved issues. A partial result must state which requested step is incomplete and why.

Finally run:

```bash
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

If validation fails, repair the actual result rather than weakening the contract. Check that all cited files exist and every headline number can be recomputed from the saved code and data.
