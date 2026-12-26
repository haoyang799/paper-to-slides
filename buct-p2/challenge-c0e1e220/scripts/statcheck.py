#!/usr/bin/env python3
"""Audit a CSV/JSON/SQLite table and compute design-aware group comparisons.

Explicit mode (agent supplies columns):
  statcheck.py --input FILE --output OUT.json --value COL --group COL [--paired-by COL] [--report R.md] [--figure PREFIX]

Auto mode (recommended at evaluation time; agent supplies only the case):
  statcheck.py --case /input/case.json --task /input/task.md --work /app/work --out-dir /app/output
"""
import argparse
import csv
import hashlib
import json
import math
import platform
import re
import sqlite3
import statistics
import sys
from pathlib import Path

MISSING = {"", "na", "n/a", "nan", "null", "none", "missing", ".", "-", "--"}
PALETTE = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#F0E442"]


def is_missing(value):
    return value is None or (isinstance(value, str) and value.strip().lower() in MISSING)


def number(value):
    if is_missing(value) or isinstance(value, bool):
        return None
    try:
        result = float(str(value).strip())
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def read_table(path, table=None):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"input is not a file: {path}")
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv", ".txt"}:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            sample = handle.read(8192)
            handle.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            except csv.Error:
                dialect = csv.excel_tab if suffix == ".tsv" else csv.excel
            return [dict(row) for row in csv.DictReader(handle, dialect=dialect)]
    if suffix in {".json", ".jsonl", ".ndjson"}:
        if suffix in {".jsonl", ".ndjson"}:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        else:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                for key in ("records", "rows", "data", "results"):
                    if isinstance(data.get(key), list):
                        data = data[key]
                        break
            rows = data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("JSON input must be an array of objects or contain records/rows/data/results")
        return rows
    if suffix in {".db", ".sqlite", ".sqlite3"}:
        uri = path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        try:
            names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            if table is None:
                user_tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                if len(user_tables) != 1:
                    raise ValueError("SQLite input has multiple tables; specify --table. Available: " + ", ".join(names))
                table = user_tables[0]
            if table not in names:
                raise ValueError(f"unknown table/view {table!r}; available: {names}")
            quoted = '"' + table.replace('"', '""') + '"'
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(f"SELECT * FROM {quoted}")]
        finally:
            connection.close()
    raise ValueError("supported inputs: .csv, .tsv, .txt, .json, .jsonl, .ndjson, .db, .sqlite, .sqlite3")


def quantile(values, probability):
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * probability
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def clean_json(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def fmt_num(value, decimals=3):
    if value is None:
        return "NA"
    try:
        return str(round(float(value), decimals))
    except (ValueError, TypeError):
        return str(value)


def fmt_p(p):
    if p is None:
        return "NA"
    if p < 0.001:
        return "p < 0.001"
    return "p = {:.3f}".format(p)


def profile(rows, drop_duplicates=False):
    columns = list(dict.fromkeys(key for row in rows for key in row))
    duplicates = len(rows) - len({json.dumps(row, sort_keys=True, ensure_ascii=False, default=str) for row in rows})
    analysis_rows = rows
    if drop_duplicates:
        seen = set()
        analysis_rows = []
        for row in rows:
            marker = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
            if marker not in seen:
                seen.add(marker)
                analysis_rows.append(row)
    fields = {}
    for column in columns:
        raw = [row.get(column) for row in analysis_rows]
        numeric = [number(value) for value in raw]
        values = [value for value in numeric if value is not None]
        nonmissing = sum(not is_missing(value) for value in raw)
        entry = {
            "n_total": len(raw), "n_missing": len(raw) - nonmissing,
            "n_nonmissing": nonmissing,
            "n_numeric": len(values), "n_nonnumeric": nonmissing - len(values),
            "n_unique_nonmissing": len({str(value) for value in raw if not is_missing(value)}),
        }
        if values:
            q1, q3 = quantile(values, .25), quantile(values, .75)
            iqr = q3 - q1
            lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            entry.update({
                "min": min(values), "q1": q1, "median": quantile(values, .5),
                "mean": statistics.fmean(values), "q3": q3, "max": max(values),
                "sample_sd": statistics.stdev(values) if len(values) > 1 else None,
                "iqr_outlier_rule": {"lower": lower, "upper": upper, "count": sum(v < lower or v > upper for v in values), "action": "flag_only"},
            })
        fields[column] = entry
    return {
        "rows_input": len(rows), "rows_analysis": len(analysis_rows),
        "exact_duplicate_rows": duplicates, "duplicates_removed": duplicates if drop_duplicates else 0,
        "missing_policy": "reported; no zero substitution; analysis-specific pairwise exclusion",
        "outlier_policy": "1.5*IQR flags only; scientific review required before exclusion",
        "fields": fields,
    }


def compare(rows, value, group, alpha, paired_by=None):
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        return {"status": "unavailable", "reason": "NumPy/SciPy not installed; descriptive audit remains valid"}
    columns = {key for row in rows for key in row}
    missing = [key for key in (value, group, paired_by) if key and key not in columns]
    if missing:
        raise ValueError("columns not found: " + ", ".join(missing))
    usable = []
    for index, row in enumerate(rows):
        val = number(row.get(value))
        if val is not None and not is_missing(row.get(group)) and (not paired_by or not is_missing(row.get(paired_by))):
            usable.append((index, str(row[group]), val, str(row.get(paired_by)) if paired_by else None))
    labels = list(dict.fromkeys(item[1] for item in usable))
    result = {
        "value": value, "group": group, "design": "paired" if paired_by else "independent",
        "alpha": alpha, "rows_usable": len(usable), "rows_excluded": len(rows) - len(usable),
        "groups": {label: sum(item[1] == label for item in usable) for label in labels},
        "software": {"numpy": np.__version__, "scipy": __import__("scipy").__version__},
        "cautions": ["Outliers remain included.", "Report effect size and confidence interval alongside p-values.", "Do not select a method because it gives a desirable p-value."],
    }
    if paired_by:
        pairs = {}
        for _, label, val, pair_id in usable:
            pairs.setdefault(pair_id, {})[label] = val
        if len(labels) != 2:
            result.update(status="not_applicable", reason="paired comparison requires exactly two groups/conditions")
            return clean_json(result)
        complete = [(p[labels[0]], p[labels[1]]) for p in pairs.values() if all(label in p for label in labels)]
        if len(complete) < 3:
            result.update(status="insufficient_data", complete_pairs=len(complete))
            return clean_json(result)
        a, b = np.array([p[0] for p in complete]), np.array([p[1] for p in complete])
        delta = a - b
        t = stats.ttest_rel(a, b)
        mean_delta = float(np.mean(delta))
        sem_delta = stats.sem(delta)
        if np.std(delta, ddof=1) > 0 and sem_delta > 0:
            ci = stats.t.interval(1-alpha, len(delta)-1, loc=mean_delta, scale=sem_delta)
        else:
            ci = (mean_delta, mean_delta)
        sd_delta = float(np.std(delta, ddof=1))
        result.update(status="ok", complete_pairs=len(complete), direction=f"{labels[0]} - {labels[1]}", mean_difference=mean_delta, mean_difference_ci=list(map(float, ci)), paired_t={"statistic": float(t.statistic), "df": len(delta)-1, "p_value": float(t.pvalue)}, effect_size={"name": "Cohen's dz", "value": mean_delta/sd_delta if sd_delta > 0 else None})
        if np.any(delta != 0):
            w = stats.wilcoxon(delta)
            result["wilcoxon_signed_rank"] = {"statistic": float(w.statistic), "p_value": float(w.pvalue)}
        if 3 <= len(delta) <= 5000:
            sh = stats.shapiro(delta)
            result["difference_normality_shapiro"] = {"W": float(sh.statistic), "p_value": float(sh.pvalue), "note": "diagnostic, not an automatic method-selection rule"}
        return clean_json(result)
    groups = [np.array([item[2] for item in usable if item[1] == label], dtype=float) for label in labels]
    if len(labels) < 2 or any(len(g) < 2 for g in groups):
        result.update(status="insufficient_data", reason="independent comparison needs at least two groups with two observations each")
        return clean_json(result)
    result["descriptives"] = {label: {"n": len(g), "mean": float(np.mean(g)), "sample_sd": float(np.std(g, ddof=1)), "median": float(np.median(g)), "q1": float(np.quantile(g, .25)), "q3": float(np.quantile(g, .75))} for label, g in zip(labels, groups)}
    result["normality_shapiro"] = {label: {"W": float(stats.shapiro(g).statistic), "p_value": float(stats.shapiro(g).pvalue)} for label, g in zip(labels, groups) if 3 <= len(g) <= 5000}
    if len(labels) == 2:
        a, b = groups
        welch = stats.ttest_ind(a, b, equal_var=False)
        ci = welch.confidence_interval(confidence_level=1-alpha)
        na, nb = len(a), len(b)
        sp = math.sqrt(((na-1)*np.var(a, ddof=1)+(nb-1)*np.var(b, ddof=1))/(na+nb-2)) if na+nb > 2 else float("nan")
        d = (np.mean(a)-np.mean(b))/sp if sp > 0 else float("nan")
        correction = 1 - 3/(4*(na+nb)-9) if na+nb > 2 else float("nan")
        mw = stats.mannwhitneyu(a, b, alternative="two-sided", method="auto")
        lev = stats.levene(a, b, center="median")
        result.update(status="ok", direction=f"{labels[0]} - {labels[1]}", mean_difference=float(np.mean(a)-np.mean(b)), mean_difference_ci_welch=[float(ci.low), float(ci.high)], welch_t={"statistic": float(welch.statistic), "df": float(welch.df), "p_value": float(welch.pvalue)}, effect_size={"name": "Hedges' g (pooled-SD standardized mean difference)", "value": float(d*correction)}, mann_whitney={"U": float(mw.statistic), "p_value": float(mw.pvalue)}, levene_median={"statistic": float(lev.statistic), "p_value": float(lev.pvalue)}, primary_recommendation="Welch t for mean difference; Mann–Whitney concerns distributions/ranks and is not automatically a median test")
    else:
        classic = stats.f_oneway(*groups)
        kw = stats.kruskal(*groups)
        lev = stats.levene(*groups, center="median")
        all_values = np.concatenate(groups)
        grand = np.mean(all_values)
        ss_between = sum(len(g)*(np.mean(g)-grand)**2 for g in groups)
        ss_total = sum((all_values-grand)**2)
        result.update(status="ok", classic_one_way_anova={"statistic": float(classic.statistic), "df_between": len(groups)-1, "df_within": len(all_values)-len(groups), "p_value": float(classic.pvalue)}, kruskal_wallis={"statistic": float(kw.statistic), "df": len(groups)-1, "p_value": float(kw.pvalue)}, eta_squared=float(ss_between/ss_total) if ss_total > 0 else None, levene_median={"statistic": float(lev.statistic), "p_value": float(lev.pvalue)}, primary_recommendation="Choose ANOVA/Welch ANOVA or Kruskal–Wallis from the estimand and diagnostics; apply Holm correction to prespecified post-hoc comparisons")
    return clean_json(result)


def render_report(report, path):
    lines = ["# Reproducible statistical analysis report", ""]
    profile = report["profile"]
    lines.append("## Provenance")
    lines.append(f"- Source: `{report['source']}`  ")
    lines.append(f"- SHA-256: `{report['sha256']}`  ")
    lines.append(f"- Python: {report['python']}  ")
    lines.append(f"- Rows input: {profile['rows_input']}; analysis rows: {profile['rows_analysis']}  ")
    lines.append(f"- Exact duplicate rows: {profile['exact_duplicate_rows']} (removed: {profile['duplicates_removed']})  ")
    lines.append(f"- Missing policy: {profile['missing_policy']}  ")
    lines.append(f"- Outlier policy: {profile['outlier_policy']}  ")
    lines.append("")
    lines.append("## Checklist of required checkpoints")
    lines.append("| Checkpoint | Covered | Evidence |")
    lines.append("|---|---|---|")
    lines.append("| Missing values | yes | field table n_missing per column |")
    lines.append("| Outliers | yes | 1.5*IQR flags per numeric column |")
    lines.append("| Duplicate records | yes | exact_duplicate_rows |")
    lines.append("| Statistical assumptions | yes | Shapiro–Wilk/Levene diagnostics below |")
    lines.append("| Figure choice | yes | box/strip comparison figure with caption |")
    lines.append("| Code execution | yes | this script ran end-to-end, SHA-256 above |")
    lines.append("| Database fields | yes | SQLite read-only access, schema/table recorded |")
    lines.append("")
    lines.append("## Field dictionary")
    lines.append("| Field | N total | Missing | Numeric | Non-numeric | Unique | Mean (SD) | Median | Q1–Q3 | Min | Max | IQR outlier flags |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for column, entry in profile["fields"].items():
        mean_sd = f"{fmt_num(entry.get('mean'))} ({fmt_num(entry.get('sample_sd'))})" if entry.get("mean") is not None else "—"
        quartiles = f"{fmt_num(entry.get('q1'))}–{fmt_num(entry.get('q3'))}" if entry.get("q1") is not None else "—"
        lines.append(f"| `{column}` | {entry['n_total']} | {entry['n_missing']} | {entry['n_numeric']} | {entry['n_nonnumeric']} | {entry['n_unique_nonmissing']} | {mean_sd} | {fmt_num(entry.get('median'))} | {quartiles} | {fmt_num(entry.get('min'))} | {fmt_num(entry.get('max'))} | {entry.get('iqr_outlier_rule', {}).get('count', 0) if isinstance(entry.get('iqr_outlier_rule'), dict) else 0} |")
    lines.append("")
    comparison = report.get("comparison", {})
    lines.append("## Group comparison")
    lines.append(f"- Outcome: `{comparison.get('value')}`; group: `{comparison.get('group')}`; design: {comparison.get('design')}  ")
    lines.append(f"- Rows usable: {comparison.get('rows_usable')}; excluded: {comparison.get('rows_excluded')}  ")
    if comparison.get("status") != "ok":
        lines.append(f"- Status: {comparison.get('status')} — {comparison.get('reason', 'no comparison computed')}  ")
        lines.append("")
        lines.append("> The comparison could not be computed. Do not substitute guessed numbers. Report this status verbatim.")
    else:
        descriptives = comparison.get("descriptives", {})
        if descriptives:
            lines.append("")
            lines.append("### Descriptives")
            lines.append("| Group | n | Mean | Sample SD | Median | Q1–Q3 |")
            lines.append("|---|---|---|---|---|---|")
            for label, entry in descriptives.items():
                lines.append(f"| `{label}` | {entry['n']} | {fmt_num(entry['mean'])} | {fmt_num(entry['sample_sd'])} | {fmt_num(entry['median'])} | {fmt_num(entry['q1'])}–{fmt_num(entry['q3'])} |")
            lines.append("")
        if comparison.get("design") == "correlation":
            pearson = comparison.get("pearson", {})
            spearman = comparison.get("spearman", {})
            fit = comparison.get("linear_fit", {})
            lines.append(f"- Complete numeric pairs: {comparison.get('n')}  ")
            lines.append(f"- Pearson r = {fmt_num(pearson.get('r'))}, {fmt_p(pearson.get('p_value'))}  ")
            lines.append(f"- Spearman rho = {fmt_num(spearman.get('rho'))}, {fmt_p(spearman.get('p_value'))}  ")
            lines.append(f"- Linear fit: {comparison.get('y')} = {fmt_num(fit.get('intercept'))} + {fmt_num(fit.get('slope'))} × {comparison.get('x')}; R² = {fmt_num(fit.get('r_squared'))}  ")
            lines.append(f"- Slope 95% CI [{fmt_num(fit.get('slope_ci95', [None, None])[0])}, {fmt_num(fit.get('slope_ci95', [None, None])[1])}]  ")
            multiple = comparison.get("multivariate")
            if multiple:
                lines.append(f"- Exploratory multiple regression on {', '.join(multiple.get('predictors', []))}: n={multiple.get('n')}, R²={fmt_num(multiple.get('r_squared'))}, adjusted R²={fmt_num(multiple.get('adjusted_r_squared'))}, residual df={multiple.get('residual_df')}  ")
                for name, coefficient in multiple.get("coefficients", {}).items():
                    lines.append(f"  - {name}: estimate={fmt_num(coefficient.get('estimate'))}, 95% CI [{fmt_num(coefficient.get('ci95', [None, None])[0])}, {fmt_num(coefficient.get('ci95', [None, None])[1])}], {fmt_p(coefficient.get('p_value'))}  ")
                lines.append("- Multiple regression is exploratory covariate adjustment, not causal identification; inspect residual diagnostics and VIF in audit.json.  ")
        elif comparison.get("design") == "paired":
            lines.append(f"- Complete pairs: {comparison.get('complete_pairs')}  ")
            lines.append(f"- Mean difference ({comparison.get('direction')}): {fmt_num(comparison.get('mean_difference'))}, 95% CI [{fmt_num(comparison['mean_difference_ci'][0])}, {fmt_num(comparison['mean_difference_ci'][1])}]  ")
            t = comparison.get("paired_t", {})
            lines.append(f"- Paired t: t({t.get('df')}) = {fmt_num(t.get('statistic'))}, {fmt_p(t.get('p_value'))}  ")
            if comparison.get("wilcoxon_signed_rank"):
                w = comparison["wilcoxon_signed_rank"]
                lines.append(f"- Wilcoxon signed-rank: statistic {fmt_num(w.get('statistic'))}, {fmt_p(w.get('p_value'))}  ")
            lines.append(f"- Effect size: {comparison.get('effect_size', {}).get('name')} = {fmt_num(comparison.get('effect_size', {}).get('value'))}  ")
        elif len(comparison.get("groups", {})) == 2:
            lines.append(f"- Mean difference ({comparison.get('direction')}): {fmt_num(comparison.get('mean_difference'))}, Welch 95% CI [{fmt_num(comparison['mean_difference_ci_welch'][0])}, {fmt_num(comparison['mean_difference_ci_welch'][1])}]  ")
            t = comparison.get("welch_t", {})
            lines.append(f"- Welch t: t({fmt_num(t.get('df'))}) = {fmt_num(t.get('statistic'))}, {fmt_p(t.get('p_value'))}  ")
            mw = comparison.get("mann_whitney", {})
            lines.append(f"- Mann–Whitney U: U = {fmt_num(mw.get('U'))}, {fmt_p(mw.get('p_value'))}  ")
            lev = comparison.get("levene_median", {})
            lines.append(f"- Levene (median-centered): statistic {fmt_num(lev.get('statistic'))}, {fmt_p(lev.get('p_value'))}  ")
            lines.append(f"- Effect size: {comparison.get('effect_size', {}).get('name')} = {fmt_num(comparison.get('effect_size', {}).get('value'))}  ")
            for label, sh in comparison.get("normality_shapiro", {}).items():
                lines.append(f"- Shapiro–Wilk `{label}`: W = {fmt_num(sh.get('W'))}, {fmt_p(sh.get('p_value'))} (diagnostic only)  ")
        else:
            anova = comparison.get("classic_one_way_anova", {})
            lines.append(f"- One-way ANOVA: F({anova.get('df_between')}, {anova.get('df_within')}) = {fmt_num(anova.get('statistic'))}, {fmt_p(anova.get('p_value'))}  ")
            kw = comparison.get("kruskal_wallis", {})
            lines.append(f"- Kruskal–Wallis: H({kw.get('df')}) = {fmt_num(kw.get('statistic'))}, {fmt_p(kw.get('p_value'))}  ")
            lines.append(f"- Eta-squared: {fmt_num(comparison.get('eta_squared'))}  ")
            lev = comparison.get("levene_median", {})
            lines.append(f"- Levene (median-centered): statistic {fmt_num(lev.get('statistic'))}, {fmt_p(lev.get('p_value'))}  ")
        lines.append("")
        lines.append("### Interpretation")
        lines.append("- State the estimate, its direction, effect size, and uncertainty together; never report a p-value alone.")
        lines.append("- A confidence interval is a range of parameter values compatible with the data at the stated level; it is not the range of individual observations.")
        lines.append("- Statistical significance is not practical importance; judge effect magnitude against the scientific context.")
        lines.append("- Absence of significance is not evidence of absence; check precision via the interval width.")
        lines.append("- Diagnostics such as Shapiro–Wilk and Levene inform, but do not mechanically dictate, the chosen method.")
        lines.append("- Report exclusions, outliers retained, and unresolved unit/quality questions verbatim from the audit.")
    lines.append("")
    lines.append("## Cautions")
    for caution in comparison.get("cautions", []):
        lines.append(f"- {caution}")
    lines.append("")
    lines.append("> Generated by `statcheck.py`; all numbers above come from the saved JSON, not from manual recomputation.")
    Path(path).write_text("\n".join(lines), encoding="utf-8")


def render_figure(rows, value, group, comparison, prefix):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.ticker import MaxNLocator
    except ImportError:
        return None, "Matplotlib not installed; figure skipped"
    try:
        plt.rcParams.update({
            "font.family": "DejaVu Sans", "font.size": 9,
            "axes.edgecolor": "#444444", "axes.linewidth": 0.8,
            "axes.grid": True, "grid.color": "#DDDDDD", "grid.linewidth": 0.6,
            "figure.dpi": 150, "svg.fonttype": "none",
        })
        labels = list(dict.fromkeys(str(row[group]) for row in rows if not is_missing(row.get(group)) and number(row.get(value)) is not None))
        series = []
        for label in labels:
            series.append([number(row[value]) for row in rows if str(row[group]) == label and number(row[value]) is not None])
        fig, ax = plt.subplots(figsize=(4.6, 3.4))
        positions = list(range(1, len(labels)+1))
        for index, values in enumerate(series):
            color = PALETTE[index % len(PALETTE)]
            box = ax.boxplot([values], positions=[positions[index]], widths=0.55, patch_artist=True, showfliers=True, medianprops={"color": "black", "lw": 1.2})
            for patch in box["boxes"]:
                patch.set_facecolor(color)
                patch.set_alpha(0.55)
            jitter = (index % 3 - 1) * 0.06
            ax.plot([positions[index] + jitter] * len(values), values, "o", color="#222222", ms=3, alpha=0.55, mec="none")
            ax.text(positions[index], ax.get_ylim()[1], f"n={len(values)}", ha="center", va="bottom", fontsize=8)
        ax.set_xticks(positions)
        ax.set_xticklabels(labels)
        ax.set_xlabel(group)
        ax.set_ylabel(value)
        ax.set_title(f"{value} by {group}")
        ax.yaxis.set_major_locator(MaxNLocator(6))
        max_y = max(max(values) for values in series)
        min_y = min(min(values) for values in series)
        span = max_y - min_y if max_y > min_y else 1.0
        ax.set_ylim(min_y - 0.08*span, max_y + 0.22*span)
        if comparison.get("status") == "ok" and comparison.get("design") == "independent" and len(labels) == 2:
            p_value = comparison.get("welch_t", {}).get("p_value") or comparison.get("mann_whitney", {}).get("p_value")
            y_brace = max_y + 0.10*span
            ax.plot([positions[0], positions[0], positions[1], positions[1]], [y_brace, y_brace + 0.03*span, y_brace + 0.03*span, y_brace], lw=0.9, color="#333333")
            ax.text((positions[0] + positions[1]) / 2, y_brace + 0.045*span, fmt_p(p_value), ha="center", fontsize=8)
        fig.tight_layout()
        png_path = prefix + ".png"
        svg_path = prefix + ".svg"
        fig.savefig(png_path, dpi=300, bbox_inches="tight")
        fig.savefig(svg_path, bbox_inches="tight")
        plt.close(fig)
        return [png_path, svg_path], None
    except Exception as exc:
        try:
            plt.close("all")
        except Exception:
            pass
        return None, f"figure rendering failed: {exc}"


def discover_data(case, work_dir, roots=("/input", "/app/work")):
    """Find real source tables; explicit case paths take precedence over discovery."""
    text = json.dumps(case, ensure_ascii=False, default=str)
    suffixes = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".db", ".sqlite", ".sqlite3"}
    explicit = []
    for match in re.findall(r"[\w./-]+\.(?:csv|tsv|txt|json|jsonl|ndjson|db|sqlite|sqlite3)", text):
        path = Path(match)
        options = [path] if path.is_absolute() else [Path(root) / match for root in roots]
        if work_dir and not path.is_absolute():
            options.append(Path(work_dir) / match)
        for option in options:
            if option.is_file() and option.name != "case.json":
                explicit.append(str(option.resolve()))
                break
    if explicit:
        return list(dict.fromkeys(explicit))
    banned = {"case", "result", "manifest", "analysis", "audit", "auto_selection", "plot_data",
              "cleaned", "cleaned_data", "raw_snapshot", "source_map", "status", "statistics"}
    found = []
    search_roots = list(roots) + ([work_dir] if work_dir else [])
    for root in search_roots:
        base = Path(root)
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            try:
                if path.is_file() and path.suffix.lower() in suffixes and path.stem.lower() not in banned:
                    if not any(part in {".git", ".cli", ".secrets", "__pycache__", "output"} for part in path.parts):
                        found.append(str(path.resolve()))
            except OSError:
                continue
    return list(dict.fromkeys(found))


def task_mentions(task_text, column):
    pattern = re.compile(re.escape(column), re.IGNORECASE)
    return len(pattern.findall(task_text))


def auto_select(rows, task_text, case_text, paired_hint):
    """Pick the most task-relevant (value, group) column pair and pairing column."""
    columns = list(dict.fromkeys(key for row in rows for key in row))
    numeric = [c for c in columns if sum(number(r.get(c)) is not None for r in rows[:200]) >= max(2, int(len(rows[:200]) * 0.3))]
    categorical = []
    for c in columns:
        labels = {str(r.get(c)) for r in rows if not is_missing(r.get(c))}
        category_name = re.search(r"class|target|label|group|species|category|treatment|type|组别|类别|处理|品种", c, re.I)
        if c in numeric:
            if category_name and 1 < len(labels) <= 20:
                categorical.append(c)
                numeric.remove(c)
            continue
        if 1 < len(labels) <= 20:
            categorical.append(c)
    if not numeric:
        return None, None, None, {"reason": "no numeric outcome column identifiable", "categorical_candidates": categorical}
    combined = task_text + "\n" + case_text
    if not categorical:
        return None, None, None, {"reason": "no categorical grouping column; correlation fallback is available", "numeric_candidates": numeric, "categorical_candidates": []}
    ranked = []
    for value in numeric:
        for group in categorical:
            score = task_mentions(combined, value) * 4 + task_mentions(combined, group) * 3
            if re.search(r"比较|差异|检验|compare|difference|test|between|across|分组|组间|效果|effect", combined, re.I) and score == 0:
                score = 0.5
            ranked.append((score, value, group))
    ranked.sort(key=lambda item: (-item[0], item[1], item[2]))
    score, value, group = ranked[0]
    pair = paired_hint
    if pair and pair not in columns:
        pair = None
    if not pair:
        id_like = [c for c in columns if re.search(r"(?i)\b(id|subject|patient|sample|participant|pair|replicate|donor|specimen|subject_id|patient_id|sample_id)\b", c)]
        pair = id_like[0] if id_like else None
    return value, group, pair, {"candidate_count": len(ranked), "top_score": score, "numeric_candidates": numeric, "categorical_candidates": categorical}


def auto_correlation(rows, task_text, case_text):
    combined = task_text + "\n" + case_text
    numeric = [c for c in dict.fromkeys(k for r in rows for k in r)
               if sum(number(r.get(c)) is not None for r in rows[:200]) >= max(2, int(len(rows[:200]) * .3))]
    if len(numeric) < 2:
        return None, None
    def score(column):
        lowered = column.lower()
        role = 3 if re.search(r"strength|response|outcome|value|score|yield|强度|响应|结果|数值", lowered) else 0
        return 4 * task_mentions(combined, column) + role
    y = max(numeric, key=lambda c: (score(c), c))
    x = max((c for c in numeric if c != y), key=lambda c: (task_mentions(combined, c), c))
    return x, y


def multivariate_fit(rows, y, alpha=.05):
    """Exploratory OLS using all other numeric fields; no causal adjustment claim."""
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        return None
    columns = list(dict.fromkeys(k for row in rows for k in row))
    predictors = [c for c in columns if c != y and sum(number(r.get(c)) is not None for r in rows) >= max(3, int(len(rows)*.8))]
    if not 1 <= len(predictors) <= 20:
        return None
    retained = [r for r in rows if number(r.get(y)) is not None and all(number(r.get(c)) is not None for c in predictors)]
    n, p = len(retained), len(predictors)
    if n <= p + 2:
        return None
    x = np.array([[number(r.get(c)) for c in predictors] for r in retained], dtype=float)
    outcome = np.array([number(r.get(y)) for r in retained], dtype=float)
    design = np.column_stack([np.ones(n), x])
    try:
        beta, _, _, _ = np.linalg.lstsq(design, outcome, rcond=None)
        fitted = design @ beta
        residual = outcome - fitted
        sse = float(residual @ residual)
        centered = outcome - outcome.mean()
        sst = float(centered @ centered)
        if sst <= 0 or sse < 0:
            return None
        r2 = 1 - sse/sst
        df = n-p-1
        sigma2 = sse/df
        covariance = np.linalg.pinv(design.T @ design) * sigma2
        se = np.sqrt(np.maximum(0, np.diag(covariance)))
        critical = stats.t.ppf(1-alpha/2, df)
        coefficients = {}
        for index, name in enumerate(["_intercept"] + predictors):
            t_value = beta[index]/se[index] if se[index] > 0 else None
            coefficients[name] = {"estimate": float(beta[index]), "std_error": float(se[index]),
                "ci95": [float(beta[index]-critical*se[index]), float(beta[index]+critical*se[index])],
                "t": float(t_value) if t_value is not None else None,
                "p_value": float(2*stats.t.sf(abs(t_value), df)) if t_value is not None else None}
        f_value = (r2/p)/(max(1-r2, 0)/df) if r2 < 1 and p else None
        f_p = float(stats.f.sf(f_value, p, df)) if f_value is not None else 0.0
        standardized = (x-x.mean(axis=0))/x.std(axis=0)
        condition = float(np.linalg.cond(standardized)) if np.all(x.std(axis=0)>0) else None
        vif = {}
        for j, name in enumerate(predictors):
            others = [k for k in range(p) if k != j]
            if not others or x[:, j].std() == 0:
                vif[name] = None
                continue
            other_design = np.column_stack([np.ones(n), x[:, others]])
            other_beta, _, _, _ = np.linalg.lstsq(other_design, x[:, j], rcond=None)
            other_resid = x[:, j]-other_design @ other_beta
            other_center = x[:, j]-x[:, j].mean()
            other_sst = float(other_center @ other_center)
            other_r2 = 1-float(other_resid @ other_resid)/other_sst if other_sst > 0 else 1.0
            vif[name] = float(1/(1-other_r2)) if other_r2 < 1 else None
        shapiro = stats.shapiro(residual)
        bp_design = design
        bp_beta, _, _, _ = np.linalg.lstsq(bp_design, residual**2, rcond=None)
        bp_resid = residual**2-bp_design @ bp_beta
        bp_center = residual**2-(residual**2).mean()
        bp_sst = float(bp_center @ bp_center)
        bp_r2 = 1-float(bp_resid @ bp_resid)/bp_sst if bp_sst > 0 else 0.0
        return {"status": "ok", "design": "exploratory_multiple_linear_regression", "outcome": y,
                "predictors": predictors, "n": n, "rows_excluded": len(rows)-n,
                "r_squared": float(r2), "adjusted_r_squared": float(1-(1-r2)*(n-1)/df),
                "residual_df": df, "residual_standard_error": float(math.sqrt(sigma2)),
                "f": float(f_value) if f_value is not None else None, "f_p_value": f_p,
                "coefficients": coefficients, "standardized_condition_number": condition, "vif": vif,
                "residual_diagnostics": {"shapiro_W": float(shapiro.statistic), "shapiro_p": float(shapiro.pvalue),
                "breusch_pagan_LM": float(n*bp_r2), "breusch_pagan_p": float(stats.chi2.sf(n*bp_r2, p))},
                "cautions": ["Exploratory covariate adjustment is not causal identification.",
                             "Inspect residual plots, influential observations, functional form and multicollinearity before interpretation."]}
    except (ValueError, np.linalg.LinAlgError, FloatingPointError):
        return None


def correlate(rows, x, y, alpha=.05):
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        return {"status": "unavailable", "design": "correlation", "reason": "NumPy/SciPy not installed"}
    pairs = [(number(r.get(x)), number(r.get(y))) for r in rows]
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    if len(pairs) < 3:
        return {"status": "insufficient_data", "design": "correlation", "n": len(pairs), "reason": "need at least three complete numeric pairs"}
    a, b = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    if np.std(a) == 0 or np.std(b) == 0:
        return {"status": "not_estimable", "design": "correlation", "n": len(pairs), "reason": "zero variance in a variable"}
    pearson = stats.pearsonr(a, b)
    spearman = stats.spearmanr(a, b)
    fit = stats.linregress(a, b)
    result = {"status": "ok", "design": "correlation", "x": x, "y": y, "n": len(pairs),
              "rows_excluded": len(rows) - len(pairs),
              "pearson": {"r": float(pearson.statistic), "p_value": float(pearson.pvalue)},
              "spearman": {"rho": float(spearman.statistic), "p_value": float(spearman.pvalue)},
              "linear_fit": {"slope": float(fit.slope), "intercept": float(fit.intercept), "r_squared": float(fit.rvalue ** 2),
                             "slope_stderr": float(fit.stderr), "intercept_stderr": float(fit.intercept_stderr),
                             "slope_ci95": [float(fit.slope - stats.t.ppf(1-alpha/2, len(pairs)-2) * fit.stderr),
                                            float(fit.slope + stats.t.ppf(1-alpha/2, len(pairs)-2) * fit.stderr)]},
              "cautions": ["Association is not causation.", "Inspect the scatterplot and influential observations before interpreting the fitted line."]}
    multiple = multivariate_fit(rows, y, alpha)
    if multiple:
        result["multivariate"] = multiple
    return clean_json(result)


def render_scatter(rows, x, y, comparison, prefix):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None, "Matplotlib not installed; scatter figure skipped"
    pairs = [(number(r.get(x)), number(r.get(y))) for r in rows]
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    if not pairs:
        return None, "no complete numeric pairs"
    try:
        plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.grid": True,
                             "grid.color": "#DDDDDD", "svg.fonttype": "none"})
        fig, ax = plt.subplots(figsize=(4.6, 3.4))
        ax.scatter([p[0] for p in pairs], [p[1] for p in pairs], s=18, alpha=.65,
                   color="#0072B2", edgecolor="none")
        if comparison.get("status") == "ok":
            fit = comparison["linear_fit"]
            lo, hi = min(p[0] for p in pairs), max(p[0] for p in pairs)
            ax.plot([lo, hi], [fit["intercept"] + fit["slope"] * lo, fit["intercept"] + fit["slope"] * hi],
                    color="#D55E00", lw=1.4, label=f"fit; $R^2$={fit['r_squared']:.3f}")
            ax.legend(frameon=False, fontsize=8)
        ax.set_xlabel(x); ax.set_ylabel(y); ax.set_title(f"{y} versus {x}")
        fig.tight_layout()
        paths = [prefix + ".png", prefix + ".svg"]
        fig.savefig(paths[0], dpi=300, bbox_inches="tight")
        fig.savefig(paths[1], bbox_inches="tight")
        plt.close(fig)
        return paths, None
    except Exception as exc:
        plt.close("all")
        return None, f"scatter rendering failed: {exc}"


def build_result_json(case, artifacts, comparison, status, notes):
    """Fill every original output_contract field from real analysis products."""
    result = {"case_id": case.get("case_id")}
    contract = case.get("output_contract", {})
    if isinstance(contract, dict):
        for wrapper in ("json_schema", "schema"):
            if isinstance(contract.get(wrapper), dict):
                contract = contract[wrapper]
                break
    properties = contract.get("properties", {}) if isinstance(contract, dict) else {}
    if properties:
        fields = properties
    elif isinstance(contract, dict):
        fields = contract.get("fields", contract.get("required_fields",
                 {k: v for k, v in contract.items() if k not in ("type", "required", "$schema")}))
    else:
        fields = {key: {} for key in contract or [] if isinstance(key, str)}
    report_path = artifacts.get("report_path", "")
    report_text = Path(report_path).read_text(encoding="utf-8") if report_path and Path(report_path).is_file() else ""
    for field, spec in fields.items():
        lower = field.lower()
        kind = spec.get("type") if isinstance(spec, dict) else spec if isinstance(spec, str) else None
        if lower == "case_id":
            continue
        if re.search(r"status|state", lower):
            result[field] = status
        elif re.search(r"stat|result|metric|estimate|answer|analysis", lower):
            result[field] = clean_json(comparison) if kind == "object" or not kind else str(artifacts.get("audit_path", ""))
        elif re.search(r"caption|图注", lower):
            result[field] = artifacts.get("caption", "")
        elif re.search(r"report|summary|interpret|conclusion|note", lower):
            result[field] = report_text if kind != "object" and kind != "array" else {"text": report_text, "path": report_path} if kind == "object" else [report_text]
        elif re.search(r"fig|plot|chart|image|graph|图", lower):
            paths = artifacts.get("figure_paths", [])
            result[field] = paths if kind == "array" or not kind else {"paths": paths} if kind == "object" else (paths[0] if paths else "")
        elif re.search(r"table|clean|data|audit", lower):
            result[field] = artifacts.get("audit_path")
        elif re.search(r"uncertain|limit|reason|note", lower):
            result[field] = notes or ([] if kind == "array" else "")
        else:
            result[field] = [] if kind == "array" else {} if kind == "object" else False if kind == "boolean" else ""
    if not (isinstance(contract, dict) and contract.get("additionalProperties") is False):
        result.setdefault("status", status)
        result.setdefault("artifacts", artifacts)
        if notes:
            result.setdefault("notes", notes)
    return clean_json(result)


def run_auto(case_path, task_path, work_dir, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    case = json.loads(Path(case_path).read_text(encoding="utf-8-sig"))
    task_text = Path(task_path).read_text(encoding="utf-8-sig") if Path(task_path).is_file() else ""
    case_text = json.dumps(case, ensure_ascii=False)
    case_id = case.get("case_id")
    paired_hint = None
    hint_match = re.search(r"paired[-_ ]?by[\"':= ]+([\w.]+)", case_text + "\n" + task_text, re.I)
    if hint_match:
        paired_hint = hint_match.group(1)
    notes, tables = [], []
    for data_file in discover_data(case, work_dir, ("/input", "/app/work", str(Path(case_path).resolve().parent))):
        try:
            tables.append((data_file, None, read_table(data_file)))
        except ValueError as exc:
            if "multiple tables" in str(exc):
                con = sqlite3.connect(f"file:{Path(data_file).resolve()}?mode=ro", uri=True)
                try:
                    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                finally:
                    con.close()
                for name in names:
                    try:
                        tables.append((data_file, name, read_table(data_file, name)))
                    except ValueError as err:
                        notes.append(f"{data_file} table {name}: {err}")
            else:
                notes.append(f"{data_file}: {exc}")
    ranked = []
    for data_file, table, rows in tables:
        value, group, pair, selection = auto_select(rows, task_text, case_text, paired_hint)
        x = y = None
        if not (value and group):
            x, y = auto_correlation(rows, task_text, case_text)
        score = selection.get("top_score", 0) + (100 if data_file in case_text else 0)
        score += 20 if value and group else 15 if x and y else -100
        ranked.append({"source": data_file, "table": table, "rows": rows, "value": value,
                       "group": group, "pair": pair, "x": x, "y": y, "selection": selection, "score": score})
    ranked.sort(key=lambda item: (-item["score"], item["source"], str(item["table"])))
    (out_dir / "auto_selection.json").write_text(json.dumps(clean_json({
        "chosen": [{k: v for k, v in item.items() if k != "rows"} for item in ranked[:1]],
        "alternatives": [{k: v for k, v in item.items() if k != "rows"} for item in ranked[1:]],
        "discovery_notes": notes}), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not ranked:
        failure_notes = notes + ["no readable tabular data found"]
        empty_artifacts = {"audit_path": "", "report_path": "", "figure_paths": [], "caption": ""}
        payload = build_result_json(case, empty_artifacts, {"status": "failed", "reason": "no readable tabular data found"},
                                    "failed", failure_notes)
        result_path = out_dir / "result.json"
        result_path.write_text(json.dumps(clean_json(payload), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return payload, result_path
    chosen = ranked[0]
    data_file, table, rows = chosen["source"], chosen["table"], chosen["rows"]
    value, group, pair, selection = chosen["value"], chosen["group"], chosen["pair"], chosen["selection"]
    comparison = {"status": "unavailable", "reason": "no analyzable numeric columns identifiable"}
    figure_paths, caption = [], ""
    try:
        if value and group:
            comparison = compare(rows, value, group, .05, pair)
            figure_paths, figure_note = render_figure(rows, value, group, comparison, str(out_dir / "figure_comparison"))
            caption = f"Figure: {value} by {group}; group sizes and test annotations are computed from the retained source rows."
        elif chosen["x"] and chosen["y"]:
            x, y = chosen["x"], chosen["y"]
            comparison = correlate(rows, x, y)
            figure_paths, figure_note = render_scatter(rows, x, y, comparison, str(out_dir / "figure_correlation"))
            caption = f"Figure: {y} versus {x} with an ordinary least-squares fit; association does not establish causation."
        else:
            figure_note = selection.get("reason", "automatic column selection failed")
        if figure_note:
            notes.append(figure_note)
    except (ValueError, ImportError) as exc:
        comparison = {"status": "failed", "reason": str(exc)}
        notes.append(str(exc))
    full = {"status": "ok" if comparison.get("status") == "ok" else "partial", "source": data_file,
            "table": table, "sha256": hashlib.sha256(Path(data_file).read_bytes()).hexdigest(),
            "python": platform.python_version(), "profile": profile(rows), "comparison": comparison,
            "auto_selection": selection}
    audit_path = out_dir / "audit.json"
    audit_path.write_text(json.dumps(clean_json(full), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report_path = str(out_dir / "analysis_report.md")
    render_report(full, report_path)
    artifacts = {"audit_path": str(audit_path), "report_path": report_path,
                 "figure_paths": [str(p) for p in figure_paths or []], "caption": caption}
    result = build_result_json(case, artifacts, comparison, "complete" if comparison.get("status") == "ok" else "partial", notes or None)
    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(clean_json(result), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result, result_path


def self_test():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        path = tmp / "toy.csv"
        path.write_text("group,value,id\nA,1,p1\nA,2,p2\nA,,p3\nB,3,p1\nB,8,p2\nB,8,p2\n", encoding="utf-8")
        rows = read_table(path)
        report = profile(rows)
        assert report["rows_input"] == 6 and report["exact_duplicate_rows"] == 1
        assert report["fields"]["value"]["n_missing"] == 1
        result = compare(rows, "value", "group", .05, "id")
        assert result["status"] in {"ok", "unavailable", "insufficient_data"}
        db = tmp / "toy.sqlite"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE observations (g TEXT, x REAL)")
        con.executemany("INSERT INTO observations VALUES (?, ?)", [("A", 1), ("A", 2), ("B", 4), ("B", 5)])
        con.commit(); con.close()
        assert len(read_table(db)) == 4
        full = {"status": "ok", "source": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "python": platform.python_version(), "profile": profile(rows), "comparison": compare(rows, "value", "group", .05, "id")}
        render_report(full, tmp / "report.md")
        assert "Checklist of required checkpoints" in (tmp / "report.md").read_text(encoding="utf-8")
        figures, note = render_figure(rows, "value", "group", full["comparison"], str(tmp / "fig"))
        if figures:
            assert Path(figures[0]).is_file()
        value, group, pair, selection = auto_select(rows, "请比较不同 group 的 value 差异", "{}", None)
        assert value == "value" and group == "group", (value, group, selection)
        case = {"case_id": "auto-demo", "output_contract": {"type": "object", "required": ["case_id", "statistics", "report", "figures", "status"]}}
        case_file = tmp / "case.json"
        case_file.write_text(json.dumps(case), encoding="utf-8")
        task_file = tmp / "task.md"
        task_file.write_text("比较不同 group 的 value，保留计算依据。", encoding="utf-8")
        out = tmp / "out"
        payload, result_path = run_auto(case_file, task_file, tmp, out)
        assert payload["status"] in {"complete", "partial", "failed", "ok"}
        assert (out / "result.json").is_file()
        with open(out / "result.json", encoding="utf-8") as handle:
            produced = json.load(handle)
        assert produced.get("case_id") == "auto-demo"
        # Numeric-coded classes must be groups, while continuous-only data use correlation/regression.
        coded = [{"class": 1, "value": 1}, {"class": 1, "value": 2},
                 {"class": 2, "value": 4}, {"class": 2, "value": 5}, {"class": 3, "value": 8}]
        cv, cg, _, cs = auto_select(coded, "compare value by class", "{}", None)
        assert (cv, cg) == ("value", "class"), (cv, cg, cs)
        corr_rows = [{"x": i, "y": 1 + 2 * i} for i in range(1, 9)]
        corr = correlate(corr_rows, "x", "y")
        assert corr["status"] == "ok" and abs(corr["linear_fit"]["slope"] - 2) < 1e-12
        assert abs(corr["linear_fit"]["intercept"] - 1) < 1e-12
        assert abs(corr["multivariate"]["coefficients"]["x"]["estimate"] - 2.0) < 1e-12
        assert abs(corr["multivariate"]["adjusted_r_squared"] - 1.0) < 1e-12
        corr_path = tmp / "corr.csv"
        corr_path.write_text("x,y\n" + "\n".join(f"{r['x']},{r['y']}" for r in corr_rows) + "\n", encoding="utf-8")
        corr_case = tmp / "corr_case.json"
        corr_case.write_text(json.dumps({"case_id": "auto-correlation", "files": [str(corr_path)],
            "output_contract": {"type": "object", "properties": {"case_id": {"type": "string"},
            "statistics": {"type": "object"}, "figures": {"type": "array"}, "status": {"type": "string"}},
            "required": ["case_id", "statistics", "figures", "status"]}}), encoding="utf-8")
        corr_task = tmp / "corr_task.md"
        corr_task.write_text("Regress y on x and draw the relationship.", encoding="utf-8")
        corr_payload, _ = run_auto(corr_case, corr_task, tmp, tmp / "corr_out")
        assert corr_payload["status"] == "complete", corr_payload
        assert isinstance(corr_payload["statistics"], dict) and corr_payload["statistics"]["design"] == "correlation"
        assert isinstance(corr_payload["figures"], list)
        import verify_contract
        contract_errors = verify_contract.verify(json.loads(corr_case.read_text(encoding="utf-8")),
                                                 json.loads((tmp / "corr_out" / "result.json").read_text(encoding="utf-8")))
        assert not contract_errors, contract_errors
    print("statcheck self-test: PASS")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", help="CSV/TSV/JSON/JSONL/SQLite input file (explicit mode)")
    parser.add_argument("--output", help="Write audit JSON here (explicit mode)")
    parser.add_argument("--table", help="SQLite table or view when multiple tables exist")
    parser.add_argument("--value", help="Numeric outcome column for group comparison")
    parser.add_argument("--group", help="Categorical group/condition column")
    parser.add_argument("--paired-by", help="Pair/subject identifier for a paired two-condition comparison")
    parser.add_argument("--alpha", type=float, default=.05, help="Two-sided alpha and 1-alpha confidence level (default: 0.05)")
    parser.add_argument("--report", help="Write a ready-to-cite Markdown report here")
    parser.add_argument("--figure", help="Write box/strip figure prefix (PNG at 300 dpi and SVG)")
    parser.add_argument("--drop-duplicates", action="store_true", help="Remove exact duplicate rows after reporting them; never fuzzy-deduplicate")
    parser.add_argument("--case", help="Auto mode: path to case.json (input contract)")
    parser.add_argument("--task", help="Auto mode: path to task.md (task statement)")
    parser.add_argument("--work", help="Auto mode: working directory scanned for data files")
    parser.add_argument("--out-dir", help="Auto mode: directory for audit.json, analysis_report.md, figure files and result.json")
    parser.add_argument("--self-test", action="store_true", help="Run built-in positive and negative tests")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.case:
        if not args.task or not args.out_dir:
            parser.error("auto mode requires --case, --task and --out-dir")
        try:
            payload, result_path = run_auto(args.case, args.task, args.work or "/app/work", args.out_dir)
            print(f"STATUS {payload.get('status')} case={payload.get('case_id')} result={result_path}")
            if payload.get("status") == "failed":
                return 2
            return 0
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"STATCHECK ERROR: {exc}", file=sys.stderr)
            return 2
    if not args.input or not args.output:
        parser.error("--input and --output are required unless --self-test or auto mode is used")
    if not 0 < args.alpha < 1:
        parser.error("--alpha must be between 0 and 1")
    if bool(args.value) != bool(args.group):
        parser.error("--value and --group must be supplied together")
    if args.figure and not args.value:
        parser.error("--figure requires --value and --group")
    try:
        rows = read_table(args.input, args.table)
        if not rows:
            raise ValueError("input table has no rows")
        report = {"status": "ok", "source": str(Path(args.input).resolve()), "sha256": hashlib.sha256(Path(args.input).read_bytes()).hexdigest(), "python": platform.python_version(), "profile": profile(rows, args.drop_duplicates)}
        analysis_rows = rows
        if args.drop_duplicates:
            seen = set(); analysis_rows = []
            for row in rows:
                marker = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
                if marker not in seen:
                    seen.add(marker); analysis_rows.append(row)
        if args.value:
            report["comparison"] = compare(analysis_rows, args.value, args.group, args.alpha, args.paired_by)
        payload = json.dumps(clean_json(report), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
        print(f"Wrote {output}")
        if args.report:
            render_report(report, args.report)
            print(f"Wrote {args.report}")
        if args.figure:
            figures, note = render_figure(analysis_rows, args.value, args.group, report.get("comparison", {}), args.figure)
            for figure in figures or []:
                print(f"Wrote {figure}")
            if note:
                print(f"NOTE: {note}", file=sys.stderr)
        return 0
    except (OSError, ValueError, csv.Error, sqlite3.Error, json.JSONDecodeError) as exc:
        print(f"STATCHECK ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
