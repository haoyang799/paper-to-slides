---
name: auditable-scientific-figures
description: Turn real CSV, TSV, JSON, or SQLite research tables into publication-ready, reproducible figures with data-aware chart selection, explicit units and uncertainty, optional Welch/Holm significance, accessible encodings, independent captions, source-row maps, and 300 dpi plus vector exports. Use for scientific data visualization, grouped comparisons, distributions, correlations, trends, or compositions.
---

# Auditable scientific figures

## Non-negotiable runtime contract

1. This Skill is installed at `/skills/weekly-skill`. First read `/input/case.json` and `task.md` (use `/input/task.md` when that is the supplied location), plus any actual data dictionary and `environment/resources.yaml` if present. Recursively inspect the real inputs; filenames and domain labels are not evidence of their contents.
2. Extract the research purpose, requested panels/fields, column semantics, units, design and independence, allowed exclusions, exact `case_id`, and the **original `output_contract`**. Work under `/app/work`; preserve sources read-only. Put all final data, executable code, figures, captions and reports under `/app/output`.
3. Create `/app/output/result.json` early with the exact input `case_id`, every original contract field, honest `status`, real source/artifact locations, uncertainty/limitations and change/provenance records. Use correctly typed empty values for unfinished fields rather than omitting them. Save an honest **partial** before expensive work and improve it incrementally. Never claim a missing plot, check, software state or scientific result.
4. Budget: at most **64 model requests and 900 seconds**. Prefer one deterministic scripted run per requested panel over exploratory redraws. No prepared answers, hidden whiteboards, invented comparisons, or synthetic values substituted for case data.
5. A complete visualization must derive from the actual data and include executable plotting code, an independently understandable figure caption, element-to-source mapping, raw/cleaned/plotted data, quality ledger, **at least 300 dpi raster**, and **SVG and PDF vector** outputs. Runtime artifacts remain valuable even if JSON validation fails.

## Deterministic workflow

### 1. Freeze meaning before marks

Record source path, SHA-256, table/query, row count, fields and storage/inferred types. Confirm units and allowed ranges from the task or data dictionary, never from magnitude alone. Distinguish subject/replicate IDs, independent groups, repeated measures and ordered time. Inspect missing codes, mixed types, nonfinite values, duplicates and outliers. Exact duplicates are reported and retained by default; outliers are flagged, never silently deleted.

Choose the goal from the question, then map columns explicitly:

| Purpose/data | Preferred encoding | Avoid |
|---|---|---|
| unordered categories + numeric outcome | zero-baseline mean bars with declared uncertainty and raw points; boxes for distribution | pie, truncated bars, hidden replicate spread |
| one numeric distribution | common-bin histogram; category boxes when grouped | category lines, bins chosen to conceal shape |
| two numeric variables | observation-level scatter, optionally grouped | connecting arbitrary row order, causal wording |
| ordered time/numeric x | lines with markers and declared aggregation/intervals | treating unordered labels as continuous |
| counts/sums by category | zero-baseline bars; percentages only when requested | angle/area encodings |

Use `/skills/weekly-skill/scripts/research_plot.py --help` for the full interface. A typical independent-group comparison is:

```bash
python /skills/weekly-skill/scripts/research_plot.py \
  --input /app/work/actual.csv --output-dir /app/output/figure \
  --goal comparison --x treatment --y response --y-unit mg/L \
  --error ci95 --test welch
```

For SQLite add `--table NAME` after inspecting schema, or preserve a read-only `--query 'SELECT ...'`. Use `--goal distribution`, `--goal correlation`, `--goal trend`, or `--goal composition` as appropriate. `--chart auto` enforces goal/data compatibility. Force `--x-type categorical` only when a numeric code truly denotes groups; use `--y-type numeric` only after inspecting values that will become missing.

### 2. Make uncertainty and inference truthful

- Use `--error sd`, `--error sem`, or `--error ci95` deliberately; caption definitions differ. For supplied intervals use `--error-column` together with `--error-column-kind`; one source row per category/series is required. Never relabel SD, SEM, CI, or a range as another quantity.
- Activate `--test welch` only for independent category means. It performs all pairwise two-sided Welch tests and Holm correction, saves valid and undefined tests, and marks adjusted significance. It is not a universal test: do not use it for paired/repeated/clustered data, ordinal outcomes, or unexamined scientific designs. With no requested test, no significance claim is made.
- Use `--duplicate-policy drop` only with a defensible exact-duplicate rule. Add known missing codes through repeatable `--missing-token`. Keep source-row exclusions visible.
- More than eight series is refused because redundant styles become unreliable; facet using a justified rule. Box/histogram runs reject `--group` rather than silently ignoring it. Category overload fails safely by default. `--category-policy top-other` is a disclosed display pooling choice, not permission to pool the underlying tests. Composition refuses negative parts and undefined zero-total percentages.

### 3. Render, inspect and reconcile

The script writes `figure.png` (300 dpi by default), `figure.svg`, `figure.pdf`, `caption.md`, `analysis.json`, `source_map.json`, `plot_data.csv`, `cleaned_data.csv`, and `raw_snapshot.csv`. Set publication geometry with `--width-mm`, `--height-mm`, and `--dpi` (values below 300 are refused). Copy the executed script into `/app/output` and save the exact invocation/SQL so the delivered code does not depend on an undeclared personal file.

Before calling a result complete:

1. Open the actual PNG and vector preview at final size. Check nonempty marks, axis titles/ticks/units, legend-to-series agreement, bar zero baseline, time ordering, error direction, sample sizes, significance labels, panel labels if requested, clipping and overlap.
2. Reconcile several plotted values and every headline statistic against `plot_data.csv` and source rows. Ensure color scale/range or scale bar is supplied when the task requires one; this tabular tool does not invent them.
3. Verify Okabe–Ito colors are not the only series channel: hatches/markers/dashes support grayscale and color-vision-deficient readers. Inspect a grayscale rendition if color meaning remains ambiguous.
4. For Chinese labels, confirm a real CJK font and rendered glyphs. A missing-font warning is a limitation, not a successful check. PDF requests TrueType embedding and SVG outlines text for portability.
5. Include missing/mixed/duplicate/outlier decisions and all unresolved limitations in the caption or report. Use `--plan-only` only to save an explicitly partial audit/caption package when rendering is unavailable; it does not satisfy the figure requirement.

## Finish and validate

Update `result.json` from the actual generated objects, not from expectations. Status is complete only when all requested panels and artifacts exist and have been inspected; otherwise state precisely what is partial and why. Finally run:

```bash
python /skills/weekly-skill/scripts/verify_contract.py --case /input/case.json --result /app/output/result.json
```

If it fails, repair the real result while retaining every original contract field; never weaken the schema. Check cited paths, rerun determinism when time permits, and run both bundled scripts with `--self-test` only as implementation diagnostics—not as evidence of scientific correctness or benchmark superiority.

## Boundaries

The renderer accepts CSV/TSV/TXT, record-oriented JSON and read-only SQLite; it does not silently parse Excel/PDF images, impute missing values, infer units, select a universal statistical test, or establish causation. Pearson/Spearman associations and Welch tests cannot repair dependent or biased sampling. Complex factorial, survival, geospatial and image-analysis tasks need design-specific methods; deliver an honest partial rather than forcing them into a generic plot.
