#!/usr/bin/env python3
"""Deterministic, auditable scientific plots from CSV/TSV/JSON/SQLite tables.

The standard library performs ingestion, cleaning ledgers, descriptive statistics,
Welch tests and Holm correction. Matplotlib is imported only for rendering.
Every figure is accompanied by cleaned/raw data, plotted values, source-row maps,
an independent caption, a 300+ dpi PNG, SVG, PDF, and machine-readable QC.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import platform
import re
import sqlite3
import statistics
import sys
import tempfile
from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path

VERSION = "1.0.0"
MISSING = {"", "na", "n/a", "nan", "null", "none", "missing", "."}
PALETTE = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#F0E442", "#000000"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "h"]
DASHES = ["-", "--", "-.", ":"]
HATCHES = ["", "//", "\\\\", "xx", "..", "++", "--", "oo"]
CATEGORY_HINTS = {"class", "target", "label", "group", "species", "category", "treatment", "type", "组别", "类别", "处理"}


class UserError(Exception):
    """An actionable input or analysis error."""


@dataclass
class Row:
    source_row: int
    raw: dict
    values: dict


@dataclass
class Table:
    columns: list
    rows: list
    source: dict


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def clean_number(value):
    return None if value is None else float(value)


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_number(text):
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        number = float(text)
        return number if math.isfinite(number) else None
    value = str(text).strip()
    if value.lower() in MISSING:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_datetime(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None
    text = str(value).strip()
    if not text or text.lower() in MISSING:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
        for pattern in ("%Y/%m/%d", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = dt.datetime.strptime(text, pattern)
                break
            except ValueError:
                pass
        if parsed is None:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return parsed


def display_value(value):
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, float):
        return format(value, ".17g")
    return str(value)


def write_csv(path, columns, rows):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: display_value(row.get(key)) for key in columns})


def read_table(args):
    path = Path(args.input).expanduser().resolve()
    if not path.is_file():
        raise UserError(f"Input is not a file: {path}")
    source = {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size}
    suffix = path.suffix.lower()
    raw_rows = []
    if suffix in {".csv", ".tsv", ".txt"}:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            sample = handle.read(8192)
            handle.seek(0)
            delimiter = "\t" if suffix == ".tsv" else ","
            if suffix == ".txt":
                try:
                    delimiter = csv.Sniffer().sniff(sample, delimiters=",\t;").delimiter
                except csv.Error:
                    pass
            reader = csv.DictReader(handle, delimiter=delimiter)
            if not reader.fieldnames:
                raise UserError("Delimited input has no header row")
            columns = [str(x).strip() if x is not None else "" for x in reader.fieldnames]
            if any(not x for x in columns) or len(set(columns)) != len(columns):
                raise UserError("Column names must be nonempty and unique")
            for index, raw in enumerate(reader, 1):
                if None in raw:
                    raise UserError(f"Row {index} has more fields than the header")
                raw_rows.append({key: (raw.get(original) if original is not None else None)
                                 for key, original in zip(columns, reader.fieldnames)})
        source["format"] = "delimited"
        source["delimiter"] = delimiter
    elif suffix == ".json":
        def reject(value):
            raise UserError(f"Non-finite JSON number is not allowed: {value}")
        try:
            with open(path, encoding="utf-8-sig") as handle:
                payload = json.load(handle, parse_constant=reject)
        except json.JSONDecodeError as exc:
            raise UserError(f"Invalid JSON: {exc}") from exc
        if isinstance(payload, dict):
            for key in ("records", "data", "rows"):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
        if not isinstance(payload, list) or any(not isinstance(x, dict) for x in payload):
            raise UserError("JSON must be a list of objects, or an object containing records/data/rows")
        columns = list(OrderedDict((str(key), None) for row in payload for key in row.keys()).keys())
        if not columns and payload:
            raise UserError("JSON records have no fields")
        raw_rows = [{key: row.get(key) for key in columns} for row in payload]
        source["format"] = "json"
    elif suffix in {".db", ".sqlite", ".sqlite3"}:
        uri = path.as_uri() + "?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True)
            connection.execute("PRAGMA query_only=ON")
            if args.query:
                query = args.query.strip().rstrip(";")
                if not re.match(r"(?is)^\s*(select|with)\b", query) or ";" in query:
                    raise UserError("--query must be one read-only SELECT/WITH statement")
            else:
                tables = [r[0] for r in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                if args.table:
                    if args.table not in tables:
                        raise UserError(f"Table {args.table!r} not found; available: {', '.join(tables)}")
                    table = args.table
                elif len(tables) == 1:
                    table = tables[0]
                else:
                    raise UserError("SQLite has multiple tables; specify --table or --query. Available: " + ", ".join(tables))
                query = 'SELECT * FROM "' + table.replace('"', '""') + '"'
            cursor = connection.execute(query)
            columns = [item[0] for item in cursor.description or []]
            if not columns or len(set(columns)) != len(columns):
                raise UserError("SQL query must return uniquely named columns")
            raw_rows = [dict(zip(columns, values)) for values in cursor.fetchall()]
            source.update({"format": "sqlite", "query": query, "table": args.table})
        except sqlite3.Error as exc:
            raise UserError(f"SQLite read/query failed: {exc}") from exc
        finally:
            if "connection" in locals():
                connection.close()
    else:
        raise UserError("Supported inputs: .csv, .tsv, .txt, .json, .db, .sqlite, .sqlite3")
    if not raw_rows:
        raise UserError("Input/query returned zero data rows")
    rows = [Row(i, dict(raw), {}) for i, raw in enumerate(raw_rows, 1)]
    source["rows_read"] = len(rows)
    return Table(columns, rows, source)


def quantile(values, probability):
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * probability
    low, high = math.floor(position), math.ceil(position)
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[high] * fraction


def infer_and_clean(table, args):
    extra_missing = {x.strip().lower() for x in (args.missing_token or [])}
    missing_tokens = MISSING | extra_missing
    specs = OrderedDict()
    forced = {"x": args.x_type, "y": args.y_type}
    forced_columns = {getattr(args, role): kind for role, kind in forced.items()
                      if getattr(args, role) and kind != "auto"}
    for column in table.columns:
        nonmissing = [row.raw.get(column) for row in table.rows
                      if row.raw.get(column) is not None and str(row.raw.get(column)).strip().lower() not in missing_tokens]
        numeric_count = sum(parse_number(x) is not None for x in nonmissing)
        date_count = sum(parse_datetime(x) is not None for x in nonmissing)
        count = len(nonmissing)
        kind = "categorical"
        if forced_columns.get(column) == "numeric":
            kind = "numeric"
        elif forced_columns.get(column) == "datetime":
            kind = "datetime"
        elif forced_columns.get(column) == "categorical":
            kind = "categorical"
        elif count and numeric_count == count:
            kind = "numeric"
        elif count and numeric_count / count >= 0.8:
            kind = "numeric"
        elif count and date_count == count and any(re.search(r"[-/:]", str(x)) for x in nonmissing):
            kind = "datetime"
        elif count and date_count / count >= 0.9 and any(re.search(r"[-/:]", str(x)) for x in nonmissing):
            kind = "datetime"
        if (kind == "numeric" and column.strip().lower() in CATEGORY_HINTS
                and len({display_value(x).strip() for x in nonmissing}) <= 20
                and column not in forced_columns):
            kind = "categorical"
        specs[column] = {"inferred_type": kind, "nonmissing": count, "missing": len(table.rows) - count,
                         "parse_failures": [], "forced": column in forced_columns}
    for row in table.rows:
        for column in table.columns:
            raw = row.raw.get(column)
            if raw is None or str(raw).strip().lower() in missing_tokens:
                row.values[column] = None
                continue
            kind = specs[column]["inferred_type"]
            if kind == "numeric":
                value = parse_number(raw)
                if value is None:
                    specs[column]["parse_failures"].append(row.source_row)
                row.values[column] = value
            elif kind == "datetime":
                value = parse_datetime(raw)
                if value is None:
                    specs[column]["parse_failures"].append(row.source_row)
                row.values[column] = value
            else:
                row.values[column] = str(raw).strip()
    seen = {}
    duplicate_rows = []
    kept = []
    for row in table.rows:
        signature = json.dumps([display_value(row.raw.get(c)).strip() for c in table.columns], ensure_ascii=False)
        if signature in seen:
            duplicate_rows.append({"source_row": row.source_row, "kept_source_row": seen[signature]})
            if args.duplicate_policy == "keep":
                kept.append(row)
        else:
            seen[signature] = row.source_row
            kept.append(row)
    table.rows = kept
    issues = []
    for column, spec in specs.items():
        values = [row.values[column] for row in table.rows if row.values[column] is not None]
        spec["distinct"] = len({display_value(x) for x in values})
        if spec["parse_failures"]:
            issues.append({"severity": "warning", "code": "mixed_type_parse_failures", "column": column,
                           "source_rows": spec["parse_failures"], "action": "set to missing; originals retained"})
        if spec["inferred_type"] == "numeric" and values:
            q1, q3 = quantile(values, 0.25), quantile(values, 0.75)
            iqr = q3 - q1
            lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            outliers = [row.source_row for row in table.rows if finite(row.values[column])
                        and (row.values[column] < lower or row.values[column] > upper)]
            spec["outlier_rule"] = "outside [Q1-1.5*IQR, Q3+1.5*IQR]"
            spec["outlier_source_rows"] = outliers
            if outliers:
                issues.append({"severity": "info", "code": "outliers_flagged_not_removed", "column": column,
                               "source_rows": outliers})
    if duplicate_rows:
        issues.append({"severity": "warning", "code": "exact_duplicates", "rows": duplicate_rows,
                       "action": args.duplicate_policy})
    return {"columns": specs, "exact_duplicates": duplicate_rows, "duplicate_policy": args.duplicate_policy,
            "rows_after_duplicate_policy": len(table.rows), "missing_tokens_added": sorted(extra_missing),
            "issues": issues, "outlier_policy": "flag only; never automatically remove"}


def choose_mapping(table, quality, args):
    types = {key: value["inferred_type"] for key, value in quality["columns"].items()}
    for role in ("x", "y", "group", "error_column"):
        column = getattr(args, role)
        if column and column not in table.columns:
            raise UserError(f"--{role.replace('_', '-')} column {column!r} not found. Columns: {', '.join(table.columns)}")
    numeric = [c for c in table.columns if types[c] == "numeric"]
    categorical = [c for c in table.columns if types[c] == "categorical"]
    temporal = [c for c in table.columns if types[c] == "datetime"]
    x, y, goal = args.x, args.y, args.goal
    if goal == "distribution" and not y:
        y = numeric[0] if numeric else None
    elif goal == "correlation" and not (x and y):
        if len(numeric) < 2:
            raise UserError("Correlation requires two numeric columns; specify --x and --y")
        x, y = x or numeric[0], y or next(c for c in numeric[1:] if c != x)
    elif goal == "trend" and not (x and y):
        x = x or (temporal[0] if temporal else (numeric[0] if numeric else None))
        y = y or next((c for c in numeric if c != x), None)
    elif goal in {"comparison", "composition"} and not x:
        x = categorical[0] if categorical else None
        y = y or (next((c for c in numeric if c != x), None) if goal == "comparison" else None)
    elif goal == "auto" and not (x or y):
        if temporal and numeric:
            x, y, goal = temporal[0], numeric[0], "trend"
        elif categorical and numeric:
            x, y, goal = categorical[0], numeric[0], "comparison"
        elif len(numeric) >= 2:
            x, y, goal = numeric[0], numeric[1], "correlation"
        elif numeric:
            y, goal = numeric[0], "distribution"
        elif categorical:
            x, goal = categorical[0], "composition"
    if not goal or goal == "auto":
        if x and y and types.get(x) == "categorical":
            goal = "comparison"
        elif x and y and types.get(x) == "datetime":
            goal = "trend"
        elif y and not x:
            goal = "distribution"
        else:
            goal = "correlation"
    if goal in {"comparison", "composition", "trend", "correlation"} and not x:
        raise UserError(f"Goal {goal} requires --x; available columns: {', '.join(table.columns)}")
    if goal in {"comparison", "trend", "correlation", "distribution"} and not y:
        raise UserError(f"Goal {goal} requires a numeric --y; available numeric columns: {', '.join(numeric)}")
    if y and types.get(y) != "numeric":
        raise UserError(f"y column {y!r} is {types.get(y)}; choose a numeric column or use --y-type numeric after checking invalid values")
    if goal in {"comparison", "composition"} and types.get(x) != "categorical":
        raise UserError(f"{goal} requires categorical x; use --x-type categorical only if {x!r} truly encodes discrete groups")
    if goal == "correlation" and types.get(x) != "numeric":
        raise UserError("Correlation/scatter requires numeric x and y")
    if goal == "trend" and types.get(x) not in {"numeric", "datetime"}:
        raise UserError("Trend requires numeric or ISO datetime x")
    if goal == "distribution" and x and types.get(x) != "categorical":
        raise UserError("Grouped distribution requires categorical x; omit x for a histogram")
    chart = args.chart
    if chart == "auto":
        chart = {"comparison": "bar", "composition": "bar", "trend": "line",
                 "correlation": "scatter", "distribution": "box" if x else "hist"}[goal]
    expected = {"bar": {"comparison", "composition"}, "box": {"distribution"}, "hist": {"distribution"},
                "scatter": {"correlation"}, "line": {"trend"}}
    if goal not in expected[chart]:
        raise UserError(f"Chart {chart!r} is incompatible with resolved goal {goal!r}; choose --chart auto or change the goal")
    if args.group and chart in {"box", "hist"}:
        raise UserError("--group is not silently ignored: grouped boxes/histograms require a justified facet or a separate run per series")
    if args.error_column and goal not in {"comparison", "correlation", "trend"}:
        raise UserError("--error-column is supported only for comparison, correlation, or trend mappings")
    reasons = {
        "bar": "Position on a common zero baseline compares category means/sums without angle or area distortion.",
        "box": "Boxes expose median, quartiles, spread and outliers; raw points preserve sample size.",
        "hist": "A common-binned histogram shows the shape of a continuous distribution.",
        "scatter": "Two quantitative axes preserve observation-level association without implying order.",
        "line": "Connected ordered values emphasize temporal/quantitative trend; unordered categories are not connected.",
    }
    rejected = {
        "bar": ["pie: angle/area impairs precise unordered-category comparison", "truncated bar axis: length would no longer be proportional"],
        "box": ["bar-only summary: hides distribution and replicate structure"],
        "hist": ["pie: not a continuous-distribution encoding", "category line: implies false ordering"],
        "scatter": ["line by default: observation order is not necessarily meaningful", "dual y-axis: arbitrary scaling changes apparent agreement"],
        "line": ["unordered-category line: implies false continuity", "dual y-axis: avoided unless explicitly justified"],
    }
    return {"goal": goal, "chart": chart, "x": x, "y": y, "group": args.group,
            "error_column": args.error_column, "reason": reasons[chart], "rejected_alternatives": rejected[chart],
            "types": {role: types.get(column) for role, column in (("x", x), ("y", y), ("group", args.group)) if column}}


def category_name(value):
    return "(missing)" if value is None else str(value)


def numeric_values(table, column):
    return [row.values[column] for row in table.rows if finite(row.values[column])]


def ordered_categories(values, max_categories, policy, metric=None):
    categories = list(OrderedDict((category_name(v), None) for v in values).keys())
    if len(categories) <= max_categories:
        return categories, {}
    if policy == "error":
        raise UserError(f"{len(categories)} categories exceed --max-categories={max_categories}; use a defensible filter/facet or explicitly choose --category-policy top-other")
    metrics = metric or Counter(values)
    ranked = sorted(categories, key=lambda c: (-metrics.get(c, 0), categories.index(c)))
    keep = ranked[:max_categories - 1]
    keep_set = set(keep)
    mapping = {c: (c if c in keep_set else "Other") for c in categories}
    return keep + ["Other"], mapping


def describe(values):
    values = [v for v in values if finite(v)]
    n = len(values)
    result = {"n": n, "missing_excluded": None, "mean": None, "sd": None, "sem": None,
              "ci95_half_width": None, "median": quantile(values, 0.5), "q1": quantile(values, 0.25),
              "q3": quantile(values, 0.75), "min": min(values) if values else None,
              "max": max(values) if values else None}
    if n:
        result["mean"] = statistics.fmean(values)
    if n >= 2:
        result["sd"] = statistics.stdev(values)
        result["sem"] = result["sd"] / math.sqrt(n)
        result["ci95_half_width"] = student_t_ppf(0.975, n - 1) * result["sem"]
    return result


def regularized_beta(x, a, b):
    if not 0 <= x <= 1:
        raise ValueError("beta x outside [0,1]")
    if x == 0:
        return 0.0
    if x == 1:
        return 1.0
    def fraction(a, b, x):
        qab, qap, qam = a + b, a + 1.0, a - 1.0
        c, d = 1.0, 1.0 - qab * x / qap
        if abs(d) < 1e-300:
            d = 1e-300
        d = 1.0 / d
        result = d
        for m in range(1, 201):
            m2 = 2 * m
            aa = m * (b - m) * x / ((qam + m2) * (a + m2))
            d = 1.0 + aa * d
            if abs(d) < 1e-300:
                d = 1e-300
            c = 1.0 + aa / c
            if abs(c) < 1e-300:
                c = 1e-300
            d = 1.0 / d
            result *= d * c
            aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
            d = 1.0 + aa * d
            if abs(d) < 1e-300:
                d = 1e-300
            c = 1.0 + aa / c
            if abs(c) < 1e-300:
                c = 1e-300
            d = 1.0 / d
            delta = d * c
            result *= delta
            if abs(delta - 1.0) < 3e-14:
                return result
        raise UserError("Student-t incomplete-beta iteration did not converge")
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log1p(-x)) / a
    if x < (a + 1) / (a + b + 2):
        return front * fraction(a, b, x)
    return 1.0 - math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                          + b * math.log1p(-x) + a * math.log(x)) / b * fraction(b, a, 1 - x)


def student_t_cdf(value, df):
    if df <= 0:
        return None
    x = df / (df + value * value)
    tail = 0.5 * regularized_beta(x, df / 2.0, 0.5)
    return 1.0 - tail if value >= 0 else tail


def student_t_ppf(probability, df):
    if not 0 < probability < 1 or df <= 0:
        raise ValueError("invalid t quantile")
    if probability == 0.5:
        return 0.0
    low, high = -100.0, 100.0
    for _ in range(160):
        middle = (low + high) / 2
        if student_t_cdf(middle, df) < probability:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    result = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and values[order[end]] == values[order[start]]:
            end += 1
        rank = (start + 1 + end) / 2
        for index in order[start:end]:
            result[index] = rank
        start = end
    return result


def pearson(x, y):
    if len(x) != len(y) or len(x) < 2:
        return None
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sx = sum((v - mx) ** 2 for v in x)
    sy = sum((v - my) ** 2 for v in y)
    if sx == 0 or sy == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sx * sy)


def correlations(pairs):
    x, y = [p[0] for p in pairs], [p[1] for p in pairs]
    r = pearson(x, y)
    rho = pearson(ranks(x), ranks(y))
    result = {"n_complete_pairs": len(pairs), "pearson_r": r, "spearman_rho": rho,
              "pearson_two_sided_p": None, "note": "Association is not causation; p assumes independent pairs."}
    if r is not None and len(pairs) > 2:
        if abs(r) == 1:
            result["pearson_two_sided_p"] = 0.0
        else:
            t = abs(r) * math.sqrt((len(pairs) - 2) / (1 - r * r))
            result["pearson_two_sided_p"] = 2 * (1 - student_t_cdf(t, len(pairs) - 2))
    return result


def welch_tests(groups, alpha):
    tests = []
    names = list(groups)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            va = [v for v in groups[a] if finite(v)]
            vb = [v for v in groups[b] if finite(v)]
            item = {"a": a, "b": b, "n_a": len(va), "n_b": len(vb), "method": "Welch two-sample t-test; two-sided",
                    "mean_difference_a_minus_b": None, "t": None, "df": None, "p_raw": None,
                    "p_holm": None, "significant": False, "status": "ok"}
            if len(va) < 2 or len(vb) < 2:
                item["status"] = "undefined: each group needs n>=2"
            else:
                ma, mb = statistics.fmean(va), statistics.fmean(vb)
                sa, sb = statistics.variance(va), statistics.variance(vb)
                se2 = sa / len(va) + sb / len(vb)
                item["mean_difference_a_minus_b"] = ma - mb
                if se2 == 0:
                    item["status"] = "undefined: zero standard error"
                else:
                    item["t"] = (ma - mb) / math.sqrt(se2)
                    item["df"] = se2 ** 2 / ((sa / len(va)) ** 2 / (len(va) - 1) + (sb / len(vb)) ** 2 / (len(vb) - 1))
                    item["p_raw"] = min(1.0, 2 * (1 - student_t_cdf(abs(item["t"]), item["df"])))
            tests.append(item)
    valid = sorted((x for x in tests if finite(x["p_raw"])), key=lambda x: (x["p_raw"], x["a"], x["b"]))
    running = 0.0
    m = len(valid)
    for rank, item in enumerate(valid):
        running = max(running, min(1.0, (m - rank) * item["p_raw"]))
        item["p_holm"] = running
        item["significant"] = running < alpha
    return tests


def group_rows(table, mapping, args):
    """Return plot records and statistical details from retained source rows."""
    x, y, group_col, chart = mapping["x"], mapping["y"], mapping["group"], mapping["chart"]
    eligible = []
    exclusion = Counter()
    for row in table.rows:
        if x and row.values[x] is None:
            exclusion["missing_x"] += 1
            continue
        if y and row.values[y] is None:
            exclusion["missing_y"] += 1
            continue
        if group_col and row.values[group_col] is None:
            exclusion["missing_group"] += 1
            continue
        eligible.append(row)
    if not eligible:
        raise UserError("No complete rows remain for the selected mapping; inspect analysis.json quality ledger and source columns")
    categories, category_map = [], {}
    if x and mapping["types"].get("x") == "categorical":
        raw_values = [category_name(row.values[x]) for row in eligible]
        metric = Counter(raw_values)
        if y and mapping["goal"] == "comparison":
            for name in raw_values:
                vals = [r.values[y] for r in eligible if category_name(r.values[x]) == name]
                metric[name] = statistics.fmean(vals)
        categories, category_map = ordered_categories(raw_values, args.max_categories, args.category_policy, metric)
    groups = list(OrderedDict((category_name(r.values[group_col]), None) for r in eligible).keys()) if group_col else ["All"]
    if len(groups) > 8:
        raise UserError("More than 8 series cannot retain redundant color/marker/hatch encoding; facet or aggregate by a justified rule")
    if mapping["goal"] == "composition" and y:
        negative_rows = [row.source_row for row in eligible if row.values[y] < 0]
        if negative_rows:
            raise UserError(f"Composition parts must be nonnegative; negative values at source rows {negative_rows}")
    plot_rows, summaries = [], []
    if chart in {"bar", "line"}:
        if chart == "line":
            x_values = list(OrderedDict((display_value(row.values[x]), None) for row in eligible).keys())
            categories = sorted(x_values, key=lambda v: parse_datetime(v) or parse_number(v))
        elif mapping["goal"] == "composition":
            categories = categories
        for series_index, series in enumerate(groups):
            for x_index, category in enumerate(categories):
                members = []
                for row in eligible:
                    row_category = display_value(row.values[x])
                    if mapping["types"].get("x") == "categorical":
                        row_category = category_map.get(category_name(row.values[x]), category_name(row.values[x]))
                    row_group = category_name(row.values[group_col]) if group_col else "All"
                    if row_category == category and row_group == series:
                        members.append(row)
                if not members:
                    continue
                values = [r.values[y] for r in members if finite(r.values[y])] if y else []
                stats = describe(values) if y else {"n": len(members), "mean": len(members)}
                if mapping["goal"] == "composition":
                    center = sum(values) if y else len(members)
                    error = None
                else:
                    center = stats["mean"]
                    if args.error_column:
                        if len(members) != 1:
                            raise UserError("--error-column requires one source row per x/series; aggregate externally only with a documented rule")
                        if not args.error_column_kind:
                            raise UserError("With --error-column, declare its meaning using --error-column-kind sd, sem, or ci95")
                        error = members[0].values[args.error_column]
                        if not finite(error) or error < 0:
                            raise UserError(f"Invalid nonnegative error magnitude at source row {members[0].source_row}")
                    elif args.error == "none":
                        error = None
                    else:
                        error = stats[{"sd": "sd", "sem": "sem", "ci95": "ci95_half_width"}[args.error]]
                source_rows = [r.source_row for r in members]
                record = {"x": category, "series": series, "value": center, "error": error,
                          "n": len(members), "source_rows": ";".join(map(str, source_rows)),
                          "x_position": x_index, "series_index": series_index}
                if args.normalize and mapping["goal"] == "composition":
                    totals = {}
                    for row in eligible:
                        rc = category_map.get(category_name(row.values[x]), category_name(row.values[x]))
                        totals[rc] = totals.get(rc, 0) + ((row.values[y] or 0) if y else 1)
                    if totals[category] == 0:
                        raise UserError(f"Percentage is undefined for zero-total category {category!r}")
                    record["value"] = 100 * center / totals[category]
                    record["error"] = None
                plot_rows.append(record)
                summaries.append({**record, "descriptive": stats if y else None,
                                  "error_definition": ("supplied " + args.error_column_kind) if args.error_column else args.error})
    elif chart == "scatter":
        for row in eligible:
            error = row.values[args.error_column] if args.error_column else None
            if args.error_column:
                if not args.error_column_kind:
                    raise UserError("With --error-column, declare --error-column-kind")
                if not finite(error) or error < 0:
                    raise UserError(f"Invalid error magnitude at source row {row.source_row}")
            plot_rows.append({"x": row.values[x], "y": row.values[y],
                              "series": category_name(row.values[group_col]) if group_col else "All",
                              "error": error, "source_rows": str(row.source_row)})
        pairs = [(r.values[x], r.values[y]) for r in eligible]
        summaries = correlations(pairs)
        if group_col:
            summaries["by_series_pooled_separately"] = {
                series: correlations([(r.values[x], r.values[y]) for r in eligible
                                      if category_name(r.values[group_col]) == series])
                for series in groups}
            summaries["note"] += " Headline coefficients pool all series; inspect per-series coefficients for confounding."
    elif chart == "box":
        for category in categories:
            members = [r for r in eligible if category_map.get(category_name(r.values[x]), category_name(r.values[x])) == category]
            values = [r.values[y] for r in members]
            stats = describe(values)
            summaries.append({"x": category, **stats,
                              "whis": 1.5, "source_rows": ";".join(str(r.source_row) for r in members)})
            for row in members:
                plot_rows.append({"x": category, "y": row.values[y], "series": "All", "source_rows": str(row.source_row)})
    elif chart == "hist":
        values = [row.values[y] for row in eligible]
        if len(set(values)) < 1:
            raise UserError("Histogram has no finite values")
        low, high = min(values), max(values)
        bins = min(30, max(1, math.ceil(math.sqrt(len(values)))))
        if low == high:
            low, high = low - 0.5, high + 0.5
        width = (high - low) / bins
        for index in range(bins):
            left = low + index * width
            right = high if index == bins - 1 else low + (index + 1) * width
            members = [r for r in eligible if (left <= r.values[y] < right) or (index == bins - 1 and r.values[y] == right)]
            plot_rows.append({"bin_left": left, "bin_right": right, "count": len(members),
                              "source_rows": ";".join(str(r.source_row) for r in members), "series": "All"})
        summaries = describe(values)
    return {"eligible_rows": eligible, "exclusions": dict(exclusion), "categories": categories,
            "category_map": category_map, "groups": groups, "plot_rows": plot_rows, "summaries": summaries}


def rgb(hex_color):
    values = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]


def accessibility(groups):
    def luminance(color):
        r, g, b = rgb(color)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    colors = [PALETTE[i % len(PALETTE)] for i in range(len(groups))]
    gray_min = min((abs(luminance(a) - luminance(b)) for i, a in enumerate(colors) for b in colors[i + 1:]), default=None)
    return {"palette": "Okabe-Ito", "colors": dict(zip(groups, colors)),
            "markers": dict(zip(groups, [MARKERS[i % len(MARKERS)] for i in range(len(groups))])),
            "dashes": dict(zip(groups, [DASHES[i % len(DASHES)] for i in range(len(groups))])),
            "hatches": dict(zip(groups, [HATCHES[i % len(HATCHES)] for i in range(len(groups))])),
            "minimum_pairwise_relative_luminance_difference": gray_min,
            "color_is_never_sole_channel": True,
            "note": "Markers/line styles/hatches preserve series identity in grayscale and color-vision deficiency; inspect final-size output."}


def p_label(value):
    if value is None:
        return "undefined"
    return "p<0.001" if value < 0.001 else f"p={value:.3f}"


def stars(value):
    return "***" if value < 0.001 else "**" if value < 0.01 else "*" if value < 0.05 else "ns"


def font_setup(pyplot, font_manager, texts):
    rc = {"font.size": 8, "axes.titlesize": 9, "axes.labelsize": 8, "xtick.labelsize": 7,
          "ytick.labelsize": 7, "legend.fontsize": 7, "axes.linewidth": 0.7,
          "lines.linewidth": 1.2, "savefig.dpi": 300, "pdf.fonttype": 42, "ps.fonttype": 42,
          "svg.fonttype": "path", "svg.hashsalt": "research-plot-v1", "axes.unicode_minus": False}
    pyplot.rcParams.update(rc)
    joined = " ".join(str(x) for x in texts)
    cjk = bool(re.search(r"[\u3400-\u9fff]", joined))
    available = {font.name for font in font_manager.fontManager.ttflist}
    candidates = ["Noto Sans CJK SC", "Noto Sans CJK JP", "Source Han Sans SC", "WenQuanYi Zen Hei",
                  "Microsoft YaHei", "SimHei", "Arial Unicode MS"]
    selected = next((x for x in candidates if x in available), None)
    if selected:
        pyplot.rcParams["font.family"] = [selected, "DejaVu Sans"]
    else:
        pyplot.rcParams["font.family"] = ["DejaVu Sans"]
    warning = None
    if cjk and not selected:
        warning = "Chinese text detected but no known CJK font is installed; install Noto Sans CJK SC and rerun. Glyph loss is possible."
    return {"cjk_text": cjk, "selected_cjk_font": selected, "warning": warning,
            "pdf_font_embedding": "TrueType (fonttype 42)", "svg_text": "outlined paths for portability"}


def render_figure(analysis, table, plot, args):
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager
        from matplotlib import pyplot as plt
        from matplotlib import dates as mdates
    except ImportError as exc:
        raise UserError("Matplotlib (with NumPy) is required for rendering. Install matplotlib, or use --plan-only for an explicitly partial data/caption package") from exc
    mapping = analysis["mapping"]
    chart = mapping["chart"]
    x, y, group_col = mapping["x"], mapping["y"], mapping["group"]
    texts = [args.title or "", x or "", y or "", args.x_unit, args.y_unit] + list(plot["categories"]) + list(plot["groups"])
    fonts = font_setup(plt, font_manager, texts)
    if fonts["warning"]:
        analysis["quality"]["issues"].append({"severity": "warning", "code": "cjk_font_missing", "message": fonts["warning"]})
    fig, ax = plt.subplots(figsize=(args.width_mm / 25.4, args.height_mm / 25.4), constrained_layout=True)
    groups, colors = plot["groups"], PALETTE
    categories = plot["categories"]
    raw_shown = False
    if chart == "bar":
        width = 0.8 / len(groups)
        for gi, series in enumerate(groups):
            records = [r for r in plot["plot_rows"] if r["series"] == series]
            positions = [r["x_position"] - 0.4 + width * (gi + 0.5) for r in records]
            values = [r["value"] for r in records]
            errors = [r["error"] for r in records]
            ax.bar(positions, values, width=width * 0.92, label=series if group_col else None,
                   color=colors[gi], hatch=HATCHES[gi], edgecolor="black", linewidth=0.55,
                   yerr=errors if any(e is not None for e in errors) else None,
                   error_kw={"elinewidth": 0.65, "capsize": 2.5, "capthick": 0.65})
            if not args.hide_raw and mapping["goal"] == "comparison":
                eligible = plot["eligible_rows"]
                for record, position in zip(records, positions):
                    source_ids = {int(v) for v in record["source_rows"].split(";") if v}
                    members = [r for r in eligible if r.source_row in source_ids]
                    for local_index, row in enumerate(members):
                        offset = ((local_index % 7) - 3) * width * 0.055
                        ax.scatter(position + offset, row.values[y], s=7, facecolors="none",
                                   edgecolors="black", linewidths=0.35, zorder=4)
                raw_shown = True
        ax.set_xticks(range(len(categories)), categories)
        # Bars start at zero, but negative observations/means/interval limits must remain visible.
        lower_candidates = [r["value"] - (r["error"] or 0) for r in plot["plot_rows"]]
        if mapping["goal"] == "comparison":
            lower_candidates += [r.values[y] for r in plot["eligible_rows"]]
        if lower_candidates and min(lower_candidates) < 0:
            ax.axhline(0, color="black", linewidth=0.6, zorder=1)
        else:
            ax.set_ylim(bottom=0)
        if mapping["goal"] == "comparison":
            ax.set_ylabel(axis_label(args.y_label or y, args.y_unit))
        else:
            ax.set_ylabel("Percentage (%)" if args.normalize else (axis_label(args.y_label or y, args.y_unit) if y else "Count (n)"))
        ax.set_xlabel(axis_label(args.x_label or x, args.x_unit))
    elif chart == "box":
        values = [[r["y"] for r in plot["plot_rows"] if r["x"] == category] for category in categories]
        ax.boxplot(values, positions=list(range(len(categories))), widths=0.58, whis=1.5,
                   showfliers=True, patch_artist=True,
                   boxprops={"facecolor": "#DCEAF2", "edgecolor": "black", "linewidth": 0.65},
                   medianprops={"color": "black", "linewidth": 1.0},
                   whiskerprops={"linewidth": 0.65}, capprops={"linewidth": 0.65},
                   flierprops={"marker": "o", "markersize": 2.5, "alpha": 0.6})
        if not args.hide_raw:
            for index, vals in enumerate(values):
                for j, value in enumerate(vals):
                    offset = ((j % 9) - 4) * 0.017
                    ax.scatter(index + offset, value, s=6, color="#0072B2", alpha=0.55, linewidths=0, zorder=3)
            raw_shown = True
        ax.set_xticks(range(len(categories)), categories)
        ax.set_xlabel(axis_label(args.x_label or x, args.x_unit))
        ax.set_ylabel(axis_label(args.y_label or y, args.y_unit))
    elif chart == "hist":
        left = [r["bin_left"] for r in plot["plot_rows"]]
        right = [r["bin_right"] for r in plot["plot_rows"]]
        counts = [r["count"] for r in plot["plot_rows"]]
        ax.bar(left, counts, width=[b - a for a, b in zip(left, right)], align="edge",
               color=PALETTE[0], edgecolor="black", linewidth=0.45)
        ax.set_xlim(min(left), max(right))
        ax.set_ylim(bottom=0)
        ax.set_xlabel(axis_label(args.x_label or args.y_label or y, args.y_unit))
        ax.set_ylabel("Count (n)")
    elif chart == "scatter":
        for gi, series in enumerate(groups):
            records = [r for r in plot["plot_rows"] if r["series"] == series]
            xv, yv = [r["x"] for r in records], [r["y"] for r in records]
            errors = [r["error"] for r in records]
            ax.errorbar(xv, yv, yerr=errors if any(e is not None for e in errors) else None,
                        fmt=MARKERS[gi], linestyle="none", markersize=4.2, color=colors[gi],
                        markeredgecolor="black", markeredgewidth=0.35, elinewidth=0.55,
                        capsize=2, label=series if group_col else None, alpha=0.85)
        ax.set_xlabel(axis_label(args.x_label or x, args.x_unit))
        ax.set_ylabel(axis_label(args.y_label or y, args.y_unit))
    elif chart == "line":
        for gi, series in enumerate(groups):
            records = [r for r in plot["plot_rows"] if r["series"] == series]
            xv = [parse_datetime(r["x"]) or parse_number(r["x"]) for r in records]
            yv, errors = [r["value"] for r in records], [r["error"] for r in records]
            ax.errorbar(xv, yv, yerr=errors if any(e is not None for e in errors) else None,
                        color=colors[gi], linestyle=DASHES[gi], marker=MARKERS[gi], markersize=3.8,
                        markeredgecolor="black", markeredgewidth=0.25, elinewidth=0.6, capsize=2,
                        label=series if group_col else None)
            if not args.hide_raw and group_col:
                members = [r for r in plot["eligible_rows"] if category_name(r.values[group_col]) == series]
                ax.scatter([r.values[x] for r in members], [r.values[y] for r in members], s=5,
                           color=colors[gi], alpha=0.3, linewidths=0)
                raw_shown = True
        ax.set_xlabel(axis_label(args.x_label or x, args.x_unit))
        ax.set_ylabel(axis_label(args.y_label or y, args.y_unit))
        if mapping["types"].get("x") == "datetime":
            fig.autofmt_xdate(rotation=30, ha="right")
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d"))
    if group_col:
        ax.legend(frameon=False, title=group_col, loc="best")
    ax.grid(axis="y", color="#D9D9D9", linewidth=0.45, zorder=0)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if len(categories) > 7 and chart in {"bar", "box"}:
        ax.tick_params(axis="x", rotation=35)
        for label in ax.get_xticklabels():
            label.set_horizontalalignment("right")
    title = args.title or default_title(mapping, args)
    ax.set_title(title, pad=7)
    significant = [t for t in analysis.get("tests", []) if t.get("significant")]
    bracket_map = []
    if significant and chart == "bar" and mapping["goal"] == "comparison" and not group_col:
        ymin, ymax = ax.get_ylim()
        span = ymax - ymin
        for index, test in enumerate(significant[:args.max_brackets]):
            if test["a"] not in categories or test["b"] not in categories:
                continue
            x1, x2 = categories.index(test["a"]), categories.index(test["b"])
            height = ymax + span * (0.035 + index * 0.065)
            ax.plot([x1, x1, x2, x2], [height - span * 0.012, height, height, height - span * 0.012],
                    color="black", linewidth=0.6, clip_on=False)
            ax.text((x1 + x2) / 2, height, stars(test["p_holm"]) + " " + p_label(test["p_holm"]),
                    ha="center", va="bottom", fontsize=6.5)
            bracket_map.append({"a": test["a"], "b": test["b"], "p_holm": test["p_holm"]})
        if bracket_map:
            ax.set_ylim(top=ymax + span * (0.10 + (len(bracket_map) - 1) * 0.065))
        if len(significant) > len(bracket_map):
            analysis["quality"]["issues"].append({"severity": "warning", "code": "brackets_omitted",
                                                  "message": "Some significant comparisons are reported in analysis.json but omitted to avoid overplotting"})
    axes_record = {"x_scale": ax.get_xscale(), "y_scale": ax.get_yscale(),
                   "x_limits": list(ax.get_xlim()), "y_limits": list(ax.get_ylim()),
                   "x_label": ax.get_xlabel(), "y_label": ax.get_ylabel(),
                   "x_tick_labels": [label.get_text() for label in ax.get_xticklabels()],
                   "y_tick_labels": [label.get_text() for label in ax.get_yticklabels()]}
    output = Path(args.output_dir)
    figure_paths = {"png": output / "figure.png", "svg": output / "figure.svg", "pdf": output / "figure.pdf"}
    fig.savefig(figure_paths["png"], dpi=args.dpi, facecolor="white", metadata={"Software": f"research_plot.py {VERSION}"})
    fig.savefig(figure_paths["svg"], facecolor="white", metadata={"Date": None})
    fig.savefig(figure_paths["pdf"], facecolor="white", metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)
    return figure_paths, fonts, {"raw_points_shown": raw_shown, "significance_brackets": bracket_map,
                                 "width_mm": args.width_mm, "height_mm": args.height_mm, "dpi": args.dpi,
                                 "formats": ["PNG", "SVG", "PDF"], "axes": axes_record,
                                 "minimum_font_size_pt": 6.5 if bracket_map else 7}


def axis_label(label, unit):
    return f"{label} ({unit})" if unit else str(label)


def default_title(mapping, args):
    if mapping["chart"] == "hist":
        return f"Distribution of {mapping['y']}"
    if mapping["chart"] == "scatter":
        return f"{mapping['y']} versus {mapping['x']}"
    if mapping["goal"] == "composition":
        return f"Composition by {mapping['x']}"
    return f"{mapping['y']} by {mapping['x']}"


def make_caption(analysis, args):
    m, q = analysis["mapping"], analysis["quality"]
    chart = m["chart"]
    title = args.title or default_title(m, args)
    lines = [f"# Figure 1. {title}", ""]
    if chart == "bar" and m["goal"] == "comparison":
        text = f"Bars show arithmetic mean {m['y']} for each {m['x']} category"
        if m["group"]:
            text += f" and {m['group']} series"
        error = "supplied " + args.error_column_kind if args.error_column else args.error
        definitions = {"none": "no error bars", "sd": "error bars show ±1 sample SD",
                       "sem": "error bars show ±1 standard error of the mean",
                       "ci95": "error bars show two-sided 95% Student-t confidence intervals for the mean"}
        text += "; " + (("error bars show ± the " + error + " values") if args.error_column else definitions[error]) + "."
        if not args.hide_raw:
            text += " Open points are retained individual observations; n varies by category and is recorded in plot_data.csv."
        if not args.error_column and args.error != "none" and any(r["n"] < 2 for r in analysis["plot"]["plot_rows"]):
            text += " Categories with n<2 have no sample-based error bar."
    elif chart == "bar":
        text = f"Bars show {'within-category percentages' if args.normalize else ('sums of ' + m['y'] if m['y'] else 'row counts')} by {m['x']} on a zero baseline."
    elif chart == "box":
        text = f"Boxes show median and interquartile range of {m['y']} by {m['x']}; whiskers extend to 1.5×IQR and fliers are not deleted. Blue points are retained observations."
    elif chart == "hist":
        text = f"Histogram shows the distribution of {m['y']} using common contiguous bins; exact edges, counts and source rows are in plot_data.csv."
    elif chart == "scatter":
        s = analysis["statistics"]
        text = f"Each point is one retained source row (n={s['n_complete_pairs']} complete pairs). "
        text += f"Pearson r={format_stat(s['pearson_r'])}; Spearman ρ={format_stat(s['spearman_rho'])}; Pearson two-sided {p_label(s['pearson_two_sided_p'])}. Association does not establish causation."
        if m["group"]:
            text += " Headline coefficients pool series; separate coefficients are saved in analysis.json to expose possible confounding."
        if args.error_column:
            text += f" Vertical error bars are supplied {args.error_column_kind} values from {args.error_column}."
    else:
        text = f"Lines connect ordered {m['x']} values; markers show aggregated means of {m['y']}"
        definitions = {"none": "no error bars", "sd": "error bars show ±1 sample SD",
                       "sem": "error bars show ±1 SEM", "ci95": "error bars show two-sided 95% Student-t confidence intervals"}
        text += "; " + (("error bars use supplied " + args.error_column_kind + " values.") if args.error_column else definitions[args.error] + ".")
    lines.append(text)
    lines.append("")
    units = []
    if m["x"]:
        units.append(f"x={m['x']}" + (f" [{args.x_unit}]" if args.x_unit else " [unit not supplied]"))
    if m["y"]:
        units.append(f"y={m['y']}" + (f" [{args.y_unit}]" if args.y_unit else " [unit not supplied]"))
    lines.append("**Data and encoding.** " + "; ".join(units) + ". "
                 + f"Input rows: {analysis['source']['rows_read']}; retained after duplicate policy: {q['rows_after_duplicate_policy']}; "
                 + f"excluded for this mapping: {sum(analysis['plot']['exclusions'].values())}. "
                 + "Missing values are not zero. Exact duplicates were " + ("removed (first retained)" if args.duplicate_policy == "drop" else "retained and reported") + ". Outliers are flagged, not removed. "
                 + m["reason"])
    if m["group"] or chart == "bar":
        lines.append("**Accessibility.** Okabe–Ito colors are redundant with hatches, markers, or line styles; position and direct axis labels remain primary. The package includes final-size PNG and vector files.")
    if analysis.get("tests"):
        lines.append("**Inference.** Pairwise Welch two-sided t-tests compare independent category means; Holm-adjusted p-values control family-wise error across all valid pairs. "
                     + "Brackets: * adjusted p<0.05, ** p<0.01, *** p<0.001. Complete n, effect differences, diagnostics and undefined tests are in analysis.json. Independence and scientific relevance must be confirmed from the study design.")
    else:
        lines.append("**Significance.** No significance test was requested; no significance claim or bracket is implied.")
    lines.append("**Reproduce.** Run the command recorded in analysis.json with the same input SHA-256. "
                 + "source_map.json maps each plotted element to source columns and one-based data-row numbers; cleaned_data.csv and raw_snapshot.csv preserve cleaning provenance. "
                 + ("Unit metadata were not inferred." if not args.x_unit and not args.y_unit else "Only user/data-dictionary-supplied units are shown."))
    limitations = [issue.get("message", issue.get("code", "issue")) for issue in q["issues"] if issue.get("severity") == "warning"]
    if limitations:
        lines.append("**Limitations/QC.** " + "; ".join(OrderedDict((x, None) for x in limitations).keys()) + ".")
    return "\n\n".join(lines) + "\n"


def format_stat(value):
    return "undefined" if not finite(value) else f"{value:.3f}"


def plot_data_columns(chart):
    return {"bar": ["x", "series", "value", "error", "n", "source_rows", "x_position", "series_index"],
            "line": ["x", "series", "value", "error", "n", "source_rows", "x_position", "series_index"],
            "scatter": ["x", "y", "series", "error", "source_rows"],
            "box": ["x", "y", "series", "source_rows"],
            "hist": ["bin_left", "bin_right", "count", "series", "source_rows"]}[chart]


def analyze(args):
    output = Path(args.output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    args.output_dir = str(output)
    table = read_table(args)
    raw_snapshot = [{"source_row": row.source_row, **row.raw} for row in table.rows]
    write_csv(output / "raw_snapshot.csv", ["source_row"] + table.columns, raw_snapshot)
    quality = infer_and_clean(table, args)
    mapping = choose_mapping(table, quality, args)
    plot = group_rows(table, mapping, args)
    if args.error_column and quality["columns"][args.error_column]["inferred_type"] != "numeric":
        raise UserError("--error-column must be numeric")
    tests = []
    if args.test == "welch":
        if mapping["goal"] != "comparison":
            raise UserError("--test welch is available only for categorical comparisons")
        if mapping["group"]:
            raise UserError("Automatic Welch tests with a second series variable are ambiguous; analyze one explicitly justified stratum at a time")
        if plot["category_map"]:
            raise UserError("Automatic tests are disabled with top-other pooling; test original, scientifically defined groups separately")
        groups = OrderedDict()
        for row in plot["eligible_rows"]:
            groups.setdefault(category_name(row.values[mapping["x"]]), []).append(row.values[mapping["y"]])
        tests = welch_tests(groups, args.alpha)
    statistics_result = plot["summaries"] if mapping["chart"] in {"scatter", "hist"} else None
    analysis = {"schema_version": "research-plot-analysis-1", "status": "partial", "tool_version": VERSION,
                "command": [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]],
                "source": table.source, "mapping": mapping, "quality": quality,
                "plot": {key: value for key, value in plot.items() if key != "eligible_rows"},
                "statistics": statistics_result, "tests": tests,
                "accessibility": accessibility(plot["groups"]),
                "parameters": {"error": args.error, "error_column_kind": args.error_column_kind,
                               "normalize": args.normalize, "alpha": args.alpha, "dpi": args.dpi},
                "artifacts": {}, "uncertainty": ["Units are not inferred from numbers.", "Outliers remain unless externally justified.",
                                                 "Automatic inference cannot establish causality or independent replication."]}
    write_json(output / "analysis.json", analysis)
    write_csv(output / "cleaned_data.csv", ["source_row"] + table.columns,
              [{"source_row": row.source_row, **row.values} for row in table.rows])
    write_csv(output / "plot_data.csv", plot_data_columns(mapping["chart"]), plot["plot_rows"])
    source_map = {"source_sha256": table.source["sha256"], "source": table.source,
                  "row_convention": "source_row is one-based and excludes the header/SQL is cursor order without ORDER BY",
                  "roles": mapping, "plot_data_file": "plot_data.csv",
                  "elements": [{"element": "mark", "chart": mapping["chart"], "x": mapping["x"], "y": mapping["y"],
                                "series": mapping["group"], "error": args.error_column or args.error,
                                "source_rows_column": "plot_data.csv:source_rows"}],
                  "category_pooling": plot["category_map"], "tests": tests,
                  "accessibility": analysis["accessibility"]}
    write_json(output / "source_map.json", source_map)
    caption = make_caption(analysis, args)
    (output / "caption.md").write_text(caption, encoding="utf-8")
    if args.plan_only:
        analysis["uncertainty"].append("Plan-only run: no figure was rendered; this is not a completed visualization.")
        write_json(output / "analysis.json", analysis)
        return analysis
    paths, fonts, rendering = render_figure(analysis, table, plot, args)
    # Caption is regenerated after rendering so font and omission warnings are not lost.
    caption = make_caption(analysis, args)
    (output / "caption.md").write_text(caption, encoding="utf-8")
    analysis["rendering"] = {**rendering, "fonts": fonts}
    for key, path in paths.items():
        analysis["artifacts"][key] = {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}
    for name in ("raw_snapshot.csv", "cleaned_data.csv", "plot_data.csv", "source_map.json", "caption.md"):
        path = output / name
        analysis["artifacts"][name] = {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}
    analysis["status"] = "complete"
    analysis["runtime"] = {"python": platform.python_version(), "platform": platform.platform()}
    write_json(output / "analysis.json", analysis)
    return analysis


def build_parser():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  %(prog)s --input data.csv --output-dir /app/output/figure --goal comparison --x treatment --y response --y-unit mg/L --test welch
  %(prog)s --input data.sqlite --table measurements --output-dir /app/output/trend --goal trend --x time --y response --group subject
  %(prog)s --input data.csv --output-dir /app/output/check --goal correlation --x cement --y strength --plan-only

Source rows are one-based data rows (header excluded). No unit, error definition,
significance result, or scientific exclusion is inferred. See README.md for limits.
""")
    parser.add_argument("--input", help="CSV/TSV/TXT/JSON or SQLite database path")
    parser.add_argument("--output-dir", help="Directory for data, caption, maps and figure artifacts")
    parser.add_argument("--table", help="SQLite table; required when a database has several tables unless --query is used")
    parser.add_argument("--query", help="One read-only SELECT/WITH SQL query for SQLite")
    parser.add_argument("--goal", choices=["auto", "comparison", "distribution", "correlation", "trend", "composition"], default="auto", help="Analysis purpose controlling chart choice (default: auto)")
    parser.add_argument("--chart", choices=["auto", "bar", "box", "scatter", "line", "hist"], default="auto", help="Explicit chart override; incompatible data/goal combinations fail (default: auto)")
    parser.add_argument("--x", help="Source column for horizontal/category/time role")
    parser.add_argument("--y", help="Numeric outcome/value column")
    parser.add_argument("--group", help="Optional categorical series column (maximum 8 series)")
    parser.add_argument("--x-type", choices=["auto", "numeric", "categorical", "datetime"], default="auto", help="Checked semantic override for x inference")
    parser.add_argument("--y-type", choices=["auto", "numeric", "categorical", "datetime"], default="auto", help="Checked semantic override for y inference")
    parser.add_argument("--x-label", help="Axis label override; source column name by default")
    parser.add_argument("--y-label", help="Axis label override; source column name by default")
    parser.add_argument("--x-unit", help="Unit confirmed by the data dictionary; never inferred")
    parser.add_argument("--y-unit", help="Unit confirmed by the data dictionary; never inferred")
    parser.add_argument("--title", help="Figure title; deterministic mapping-based title by default")
    parser.add_argument("--error", choices=["none", "sd", "sem", "ci95"], default="ci95", help="Computed uncertainty for bars/lines (default: ci95)")
    parser.add_argument("--error-column", help="Numeric column of precomputed nonnegative error magnitudes")
    parser.add_argument("--error-column-kind", choices=["sd", "sem", "ci95"], help="Required meaning of --error-column; never guessed")
    parser.add_argument("--test", choices=["none", "welch"], default="none", help="Optional all-pairs Welch tests with Holm correction for independent groups (default: none)")
    parser.add_argument("--alpha", type=float, default=0.05, help="Family-wise significance threshold in (0,1), default 0.05")
    parser.add_argument("--max-brackets", type=int, default=6, help="Maximum significant brackets drawn; all tests remain in analysis.json")
    parser.add_argument("--duplicate-policy", choices=["keep", "drop"], default="keep", help="Keep/report exact duplicates by default, or drop all but first with a ledger")
    parser.add_argument("--missing-token", action="append", help="Additional missing-value token; repeatable")
    parser.add_argument("--max-categories", type=int, default=20, help="Maximum displayed categories (2–100), default 20")
    parser.add_argument("--category-policy", choices=["error", "top-other"], default="error", help="Overload handling: fail safely or explicitly pool display categories into Other")
    parser.add_argument("--normalize", action="store_true", help="Convert composition values/counts to within-x percentages")
    parser.add_argument("--hide-raw", action="store_true", help="Hide observation-level points where shown by default")
    parser.add_argument("--plan-only", action="store_true", help="Write audit/map/caption but deliberately no figure; status remains partial")
    parser.add_argument("--width-mm", type=float, default=90.0, help="Figure width in mm, default single-column 90")
    parser.add_argument("--height-mm", type=float, default=70.0, help="Figure height in mm, default 70")
    parser.add_argument("--dpi", type=int, default=300, help="Raster resolution; must be at least 300")
    parser.add_argument("--self-test", action="store_true", help="Run isolated positive/negative tests without reading case data")
    return parser


def validate_args(args):
    if not args.input or not args.output_dir:
        raise UserError("--input and --output-dir are required unless --self-test is used")
    if not 0 < args.alpha < 1:
        raise UserError("--alpha must be between 0 and 1")
    if args.dpi < 300:
        raise UserError("--dpi must be at least 300 for publication raster output")
    if not 2 <= args.max_categories <= 100:
        raise UserError("--max-categories must be between 2 and 100")
    if args.max_brackets < 0:
        raise UserError("--max-brackets must be nonnegative")
    if args.width_mm < 50 or args.height_mm < 40:
        raise UserError("Figure dimensions below 50×40 mm are refused because labels become unreadable")
    if args.normalize and args.goal != "composition":
        raise UserError("--normalize requires --goal composition")
    if args.query and args.table:
        raise UserError("Use only one of --query and --table")


def run_cli(args):
    validate_args(args)
    return analyze(args)


def png_dpi(path):
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("not PNG")
    offset = 8
    while offset + 12 <= len(data):
        length = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:offset + 8 + length]
        if kind == b"pHYs" and length == 9:
            x, y, unit = int.from_bytes(payload[:4], "big"), int.from_bytes(payload[4:8], "big"), payload[8]
            return (x * 0.0254, y * 0.0254) if unit == 1 else (None, None)
        offset += length + 12
    return (None, None)


def self_test():
    # Fixed references are independent values, not tautological comparisons with NumPy/SciPy.
    assert abs(student_t_ppf(0.975, 10) - 2.228138851986273) < 1e-9
    assert abs(student_t_cdf(2.228138851986273, 10) - 0.975) < 1e-10
    x_ref, y_ref = [1, 2, 2, 4], [1, 3, 2, 4]
    assert abs(pearson(x_ref, y_ref) - 0.9233805168766388) < 1e-12
    assert abs(pearson(ranks(x_ref), ranks(y_ref)) - 0.9486832980505139) < 1e-12
    assert ranks([2, 1, 2]) == [2.5, 1.0, 2.5]
    groups = OrderedDict((name, values) for name, values in (("A", [1, 2, 3]), ("B", [5, 6, 8])))
    tests = welch_tests(groups, 0.05)
    assert abs(tests[0]["t"] + 4.110960958218893) < 1e-12
    assert abs(tests[0]["df"] - 3.4482758620689653) < 1e-12
    assert abs(tests[0]["p_raw"] - 0.019855117523634853) < 1e-12
    assert tests[0]["p_holm"] == tests[0]["p_raw"]
    try:
        import matplotlib  # noqa: F401
        rendering_available = True
    except ImportError:
        rendering_available = False
    with tempfile.TemporaryDirectory(prefix="research_plot_test_") as tmp:
        root = Path(tmp)
        source = root / "synthetic.csv"
        source.write_text("group,value,time,observed_error\nA,1,2024-01-01,0.1\nA,2,2024-01-02,0.2\nA,3,2024-01-03,0.3\nB,5,2024-01-01,0.2\nB,6,2024-01-02,0.3\nB,8,2024-01-03,0.4\nB,,2024-01-04,0.1\n", encoding="utf-8")
        out1, out2 = root / "one", root / "two"
        common = ["--input", str(source), "--goal", "comparison", "--x", "group", "--y", "value",
                  "--y-unit", "mg/L", "--test", "welch"]
        suffix = [] if rendering_available else ["--plan-only"]
        assert main(common + ["--output-dir", str(out1)] + suffix) == 0
        assert main(common + ["--output-dir", str(out2)] + suffix) == 0
        required = ["caption.md", "source_map.json", "plot_data.csv", "cleaned_data.csv",
                    "raw_snapshot.csv", "analysis.json"]
        if rendering_available:
            required += ["figure.png", "figure.svg", "figure.pdf"]
        assert all((out1 / name).is_file() and (out1 / name).stat().st_size > 0 for name in required)
        analysis = json.loads((out1 / "analysis.json").read_text(encoding="utf-8"))
        assert analysis["status"] == ("complete" if rendering_available else "partial")
        assert analysis["mapping"]["chart"] == "bar"
        assert analysis["plot"]["exclusions"] == {"missing_y": 1}
        assert analysis["tests"][0]["p_holm"] is not None
        assert analysis["accessibility"]["color_is_never_sole_channel"]
        assert (out1 / "plot_data.csv").read_bytes() == (out2 / "plot_data.csv").read_bytes()
        if rendering_available:
            dpi = png_dpi(out1 / "figure.png")
            assert dpi[0] and abs(dpi[0] - 300) < 0.02, dpi
            assert (out1 / "figure.png").read_bytes() == (out2 / "figure.png").read_bytes(), "nondeterministic raster"
            assert (out1 / "figure.svg").read_bytes() == (out2 / "figure.svg").read_bytes(), "nondeterministic SVG"
            assert (out1 / "figure.pdf").read_bytes() == (out2 / "figure.pdf").read_bytes(), "nondeterministic PDF"
        mapped = json.loads((out1 / "source_map.json").read_text(encoding="utf-8"))
        assert mapped["source_sha256"] == sha256(source)
        bad = root / "bad"
        rc = main(["--input", str(source), "--output-dir", str(bad), "--goal", "comparison", "--x", "group", "--y", "group"])
        assert rc == 2 and not (bad / "figure.png").exists()
        status = json.loads((bad / "status.json").read_text(encoding="utf-8"))
        assert status["status"] == "partial" and status["error"]
        rc = main(["--input", str(source), "--output-dir", str(root / "ambiguous"), "--goal", "correlation",
                   "--x", "time", "--y", "value"])
        assert rc == 2, "datetime x must not be silently treated as numeric"
        pre = root / "pre.csv"
        pre.write_text("group,value,se\nA,1,0.2\nB,2,0.3\n", encoding="utf-8")
        rc = main(["--input", str(pre), "--output-dir", str(root / "err"), "--goal", "comparison",
                   "--x", "group", "--y", "value", "--error-column", "se"])
        assert rc == 2, "error meaning must be explicit"
        supplied = root / "supplied"
        assert main(["--input", str(pre), "--output-dir", str(supplied), "--goal", "comparison",
                     "--x", "group", "--y", "value", "--error-column", "se",
                     "--error-column-kind", "sem", "--plan-only"]) == 0
        supplied_analysis = json.loads((supplied / "analysis.json").read_text(encoding="utf-8"))
        assert [r["error"] for r in supplied_analysis["plot"]["plot_rows"]] == [0.2, 0.3]
        plan = root / "plan"
        assert main(["--input", str(source), "--output-dir", str(plan), "--x", "time", "--y", "value",
                     "--plan-only"]) == 0
        plan_analysis = json.loads((plan / "analysis.json").read_text(encoding="utf-8"))
        assert plan_analysis["status"] == "partial" and plan_analysis["mapping"]["goal"] == "trend"
        assert not (plan / "figure.png").exists()
        # JSON with Chinese field names and a read-only, multi-table SQLite variant.
        json_source = root / "chinese.json"
        json_source.write_text(json.dumps({"records": [{"组别": "甲", "数值": 1}, {"组别": "甲", "数值": 2},
                                                         {"组别": "乙", "数值": 4}]}, ensure_ascii=False), encoding="utf-8")
        json_out = root / "json_out"
        assert main(["--input", str(json_source), "--output-dir", str(json_out), "--goal", "comparison",
                     "--x", "组别", "--y", "数值", "--plan-only"]) == 0
        assert json.loads((json_out / "analysis.json").read_text(encoding="utf-8"))["mapping"]["chart"] == "bar"
        database = root / "two_tables.sqlite"
        connection = sqlite3.connect(database)
        connection.execute("CREATE TABLE measurements (time TEXT, value REAL)")
        connection.executemany("INSERT INTO measurements VALUES (?, ?)", [("2024-01-01", 1), ("2024-01-02", 2)])
        connection.execute("CREATE TABLE metadata (name TEXT)")
        connection.commit()
        connection.close()
        rc = main(["--input", str(database), "--output-dir", str(root / "db_ambiguous"), "--goal", "trend",
                   "--x", "time", "--y", "value", "--plan-only"])
        assert rc == 2, "multi-table database must require an explicit table/query"
        db_out = root / "db_out"
        assert main(["--input", str(database), "--query", "SELECT time, value FROM measurements ORDER BY time",
                     "--output-dir", str(db_out), "--goal", "trend", "--x", "time", "--y", "value",
                     "--plan-only"]) == 0
        # False-positive guards: ignored groups, negative compositions and clipped negative bars.
        rc = main(["--input", str(source), "--output-dir", str(root / "ignored_group"), "--goal", "distribution",
                   "--x", "group", "--y", "value", "--group", "group", "--plan-only"])
        assert rc == 2, "a series argument must never be silently ignored"
        negative = root / "negative.csv"
        negative.write_text("group,value\nA,-2\nA,-4\nB,1\nB,3\n", encoding="utf-8")
        rc = main(["--input", str(negative), "--output-dir", str(root / "bad_composition"), "--goal", "composition",
                   "--x", "group", "--y", "value", "--plan-only"])
        assert rc == 2, "negative parts are not a composition"
        if rendering_available:
            negative_out = root / "negative_out"
            assert main(["--input", str(negative), "--output-dir", str(negative_out), "--goal", "comparison",
                         "--x", "group", "--y", "value"]) == 0
            negative_analysis = json.loads((negative_out / "analysis.json").read_text(encoding="utf-8"))
            assert negative_analysis["rendering"]["axes"]["y_limits"][0] < -4, "negative data were clipped by zero baseline"
    detail = "end-to-end PNG/SVG/PDF export and byte determinism" if rendering_available else "honest plan-only fallback (Matplotlib absent)"
    print(f"research_plot self-test: PASS (fixed statistical references, ties, Welch/Holm, {detail}, CSV/JSON/SQLite variants, negative guards)")
    return 0


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    try:
        analysis = run_cli(args)
    except (UserError, OSError, ValueError, csv.Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if args.output_dir:
            try:
                output = Path(args.output_dir).expanduser().resolve()
                output.mkdir(parents=True, exist_ok=True)
                write_json(output / "status.json", {"status": "partial", "error": str(exc),
                           "message": "No completion is claimed. Inspect existing audit artifacts and correct the input/options."})
            except OSError as write_error:
                print(f"ERROR: could not save partial status: {write_error}", file=sys.stderr)
        return 2
    if analysis["status"] == "complete":
        print(f"COMPLETE: {args.output_dir} (PNG {args.dpi} dpi + SVG + PDF + caption + source maps)")
    else:
        print(f"PARTIAL: {args.output_dir} (plan only; no figure rendered)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
