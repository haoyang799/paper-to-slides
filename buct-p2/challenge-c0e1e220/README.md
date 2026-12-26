# Reproducible Statistical Analysis Skill

## Purpose and architecture

`SKILL.md` defines a design-first statistical workflow. `scripts/statcheck.py` provides deterministic input hashing, field/missing/duplicate/outlier audits, descriptive statistics, and independent or paired group comparisons. `scripts/verify_contract.py` checks the case identifier and output contract. The scripts operate on the supplied case data; no formal answers or benchmark outputs are bundled.

## Dependencies

Python 3 standard library is sufficient for table profiling of CSV, TSV, JSON, JSONL, and read-only SQLite. NumPy and SciPy are optional and required only for inferential comparisons; their absence produces an explicit `unavailable` comparison status rather than stopping the descriptive audit. Matplotlib or other task-specific plotting tools may be used when already present in the execution environment.

## Use

```bash
python scripts/statcheck.py --self-test
python scripts/statcheck.py --input source.csv --output audit.json --value outcome --group treatment
python scripts/statcheck.py --input source.sqlite --table measurements --output paired.json --value score --group condition --paired-by subject_id
python scripts/statcheck.py --input source.csv --output final.json --value outcome --group treatment \
  --report report.md --figure fig_comparison
python scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

Outputs include source SHA-256, row/field audits, missing and exclusion counts, descriptive statistics, diagnostics, effect sizes, confidence intervals, and software versions. `--report` emits a ready-to-cite Markdown report whose numbers come from the saved JSON; `--figure` renders a 300 dpi PNG plus editable SVG with group sizes and significance annotation. Exact duplicates are only reported unless `--drop-duplicates` is explicitly selected; IQR outliers are always flags, never automatic exclusions.

## Boundaries and failure behavior

This skill does not choose scientific units, deduplicate non-identical subjects, infer causal designs, perform sample-size planning, or automatically conduct data-driven method shopping. Multiple SQLite tables require `--table`. Paired analysis requires exactly two conditions and complete pairs. Empty inputs, absent columns, ambiguous fields, zero variance, and unavailable SciPy are reported explicitly. Advanced clustered, survival, and regression designs require task-appropriate models beyond the bundled comparison helper.
