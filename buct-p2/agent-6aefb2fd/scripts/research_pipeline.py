#!/usr/bin/env python3
"""Auditable multi-step research data analysis (CSV/TSV/JSON/JSONL/SQLite).

Two entry points:

* Auto mode (one command, for the platform evaluating Agent):
    python research_pipeline.py --case /input/case.json --task /input/task.md \
        --work /app/work --out /app/output
  It discovers the input table, auto-builds the field dictionary and spec
  (number/category/date/id inference, units from the task text or data
  dictionary), chooses the task type (full/compare/describe/clean) and the
  statistical design (independent two-group / multi-group ANOVA / paired) with
  preferred+fallback recorded, runs import->clean->statistics->figures->report
  in one process, and fills /app/output/result.json directly from the
  output_contract (paths or contents of real artifacts; unmappable fields are
  filled empty by type and explained). Every failure path still writes
  result.json and manifest.json with status and reason.

* Explicit mode (fallback): `run`/`audit` subcommands with an explicit spec:
  import -> field mapping/cleaning -> descriptive and inferential statistics ->
  real figures (PNG+PDF via Matplotlib, or SVG via the standard library) with
  captions -> same-source Markdown report, plus staged checkpoints, an
  append-only ledger, a manifest and honest partial results.

Standard library only for the core; SciPy (Shapiro-Wilk) and Matplotlib
(PNG/PDF figures) are optional enhancements.
"""
import argparse
import csv
import hashlib
import html
import json
import math
import os
import platform
import re
import sqlite3
import statistics as st
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

VERSION = "2.0.0"
STAGES = ("import", "clean", "statistics", "figures", "report")
TASK_TYPES = ("full", "clean", "describe", "compare")


class PipelineError(Exception):
    pass


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def read_json(path):
    def reject(value):
        raise PipelineError("non-finite JSON number: " + value)
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(handle, parse_constant=reject)
    except (OSError, ValueError) as exc:
        raise PipelineError(f"cannot read JSON {path}: {exc}")


def append_jsonl(path, value):
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(canonical(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def write_csv(path, rows, columns=None):
    if columns is None:
        columns = []
        for row in rows:
            for key in row:
                if key not in columns:
                    columns.append(key)
    text = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", delete=False,
                                       dir=str(Path(path).parent), prefix=".csv-")
    try:
        with text as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: "" if row.get(k) is None else row.get(k) for k in columns})
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(text.name, path)
    finally:
        if os.path.exists(text.name):
            os.unlink(text.name)


def rel(path, out):
    return str(Path(path).relative_to(out)).replace(os.sep, "/")


def input_hash(path):
    p = Path(path)
    if not p.is_file():
        raise PipelineError(f"input is not a readable file: {p}")
    try:
        return digest_file(p)
    except OSError as exc:
        raise PipelineError(f"cannot hash input {p}: {exc}")


def cjk_chars_present(text):
    if not isinstance(text, str):
        return False
    return any("\u2e80" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" or
               "\uac00" <= ch <= "\ud7af" or "\uf900" <= ch <= "\ufaff" for ch in text)


def has_cjk(*values):
    return any(cjk_chars_present(value) for value in values)


def pick_cjk_font():
    """Return an installed Matplotlib-capable CJK font name, or None."""
    try:
        from matplotlib import font_manager
    except ImportError:
        return None
    names = {f.name for f in font_manager.fontManager.ttflist}
    for candidate in ("Noto Sans CJK SC", "Source Han Sans CN", "WenQuanYi Zen Hei",
                      "AR PL UMing CN", "Noto Sans CJK JP", "SimHei", "Microsoft YaHei", "PingFang SC"):
        if candidate in names:
            return candidate
    return None


def sqlite_schema(con):
    """Probe tables, declared column types, primary keys, foreign keys and row counts."""
    tables = []
    for (name, kind) in con.execute("SELECT name, type FROM sqlite_master "
                                    "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        quoted = '"' + name.replace('"', '""') + '"'
        try:
            columns = [dict(zip(("cid", "name", "declared_type", "notnull", "default", "pk"), row))
                       for row in con.execute("PRAGMA table_info(" + quoted + ")")]
        except sqlite3.Error:
            columns = []
        try:
            foreign_keys = [dict(zip(("id", "seq", "table", "from", "to", "on_update", "on_delete", "match"), row))
                            for row in con.execute("PRAGMA foreign_key_list(" + quoted + ")")]
        except sqlite3.Error:
            foreign_keys = []
        try:
            row_count = con.execute("SELECT COUNT(*) FROM " + quoted).fetchone()[0]
        except sqlite3.Error:
            row_count = None
        tables.append({"name": name, "type": kind, "columns": columns,
                       "foreign_keys": foreign_keys, "row_count": row_count})
    try:
        integrity = [row[0] for row in con.execute("PRAGMA quick_check")]
    except sqlite3.Error as exc:
        integrity = ["unavailable: " + str(exc)]
    return {"tables": tables, "quick_check": integrity}


def load_records(path, sqlite_table=None, sqlite_query=None, encoding="utf-8-sig", json_records_key=None):
    """Return raw records and source metadata; never silently repairs parse errors."""
    path = Path(path)
    suffix = path.suffix.lower()
    records = []
    metadata = {}
    try:
        if suffix in (".sqlite", ".sqlite3", ".db") or sqlite_table or sqlite_query:
            uri = path.resolve().as_uri() + "?mode=ro"
            try:
                con = sqlite3.connect(uri, uri=True)
            except sqlite3.Error as exc:
                raise PipelineError(f"SQLite connection failed: {type(exc).__name__}: {exc}")
            try:
                schema = sqlite_schema(con)
                auto_probed = False
                if sqlite_query:
                    if not re.match(r"^\s*(select|with)\b", sqlite_query, re.I):
                        raise PipelineError("SQLite query must be a single read-only SELECT/WITH statement")
                    sql = sqlite_query
                else:
                    if not sqlite_table:
                        names = [t["name"] for t in schema["tables"]]
                        if not names:
                            raise PipelineError("SQLite database has no user tables/views; "
                                                "set spec.input.table explicitly or check the file")
                        if len(names) > 1:
                            raise PipelineError("SQLite database has multiple tables and spec.input.table is unset; "
                                                "choose exactly one of: " + ", ".join(names))
                        sqlite_table = names[0]
                        auto_probed = True
                    if "\x00" in sqlite_table:
                        raise PipelineError("invalid SQLite table name")
                    sql = 'SELECT * FROM "' + sqlite_table.replace('"', '""') + '"'
                cursor = con.execute(sql)
                names = [d[0] for d in cursor.description or []]
                if not names:
                    raise PipelineError("query returned no columns")
                records = [dict(zip(names, row)) for row in cursor]
                metadata = {"format": "sqlite", "path": str(path), "sha256": input_hash(path),
                            "table": sqlite_table, "table_auto_probed": auto_probed,
                            "query": sqlite_query, "columns": names, "schema": schema}
            finally:
                con.close()
        elif suffix == ".json":
            value = read_json(path)
            key = json_records_key
            if isinstance(value, dict):
                if not key:
                    for probe in ("records", "rows", "data"):
                        if probe in value:
                            key = probe
                            break
                if key:
                    if key not in value:
                        raise PipelineError(f"JSON records key {key!r} not found at top level")
                    value = value[key]
                else:
                    lists = [(k, v) for k, v in value.items() if isinstance(v, list)]
                    if len(lists) == 1:
                        key = lists[0][0]
                        value = lists[0][1]
            if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
                raise PipelineError("JSON must be an array of objects or contain records/rows/data array")
            records = value
            metadata = {"format": "json", "path": str(path), "sha256": input_hash(path),
                        "encoding": "utf-8", "records_key": key}
        elif suffix in (".jsonl", ".ndjson"):
            parsed_lines = []
            with open(path, "r", encoding=encoding, newline="") as handle:
                for lineno, line in enumerate(handle, 1):
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError as exc:
                        raise PipelineError(f"JSONL line {lineno} is not valid JSON: {exc}")
                    parsed_lines.append(item)
            if parsed_lines and isinstance(parsed_lines[0], list):
                value = parsed_lines[0]
                if any(not isinstance(x, dict) for x in value):
                    raise PipelineError("JSONL array form must contain only objects")
                records = value
            else:
                for lineno, item in enumerate(parsed_lines, 1):
                    if not isinstance(item, dict):
                        raise PipelineError(f"JSONL line {lineno} is not an object")
                records = parsed_lines
            metadata = {"format": "jsonl", "path": str(path), "sha256": input_hash(path),
                        "encoding": encoding}
        elif suffix in (".csv", ".tsv", ".txt"):
            with open(path, "r", encoding=encoding, newline="") as handle:
                if suffix == ".tsv":
                    dialect = "excel-tab"
                else:
                    try:
                        dialect = csv.Sniffer().sniff(handle.read(8192), delimiters=",;\t|")
                    except csv.Error:
                        dialect = "excel"
                    handle.seek(0)
                reader = csv.DictReader(handle, dialect=dialect)
                if not reader.fieldnames or any(x is None or x == "" for x in reader.fieldnames):
                    raise PipelineError("CSV header is missing or empty")
                if len(set(reader.fieldnames)) != len(reader.fieldnames):
                    raise PipelineError("CSV contains duplicate header names")
                for line, row in enumerate(reader, 2):
                    if None in row:
                        raise PipelineError(f"CSV row {line} has more values than headers")
                    records.append(dict(row))
            metadata = {"format": suffix.lstrip("."), "path": str(path), "sha256": input_hash(path),
                        "encoding": encoding}
        else:
            raise PipelineError("unsupported input extension; use CSV/TSV/JSON/SQLite")
    except PipelineError:
        raise
    except UnicodeError as exc:
        raise PipelineError(f"input decoding failed ({encoding}): {exc}; set spec.input.encoding explicitly")
    except (OSError, csv.Error, sqlite3.Error) as exc:
        raise PipelineError(f"import failed: {type(exc).__name__}: {exc}")
    columns = []
    binary_coerced = set()
    for row in records:
        for key, value in row.items():
            if key not in columns:
                columns.append(key)
            if isinstance(value, bytes):
                binary_coerced.add(key)
                row[key] = value.decode("utf-8", errors="backslashreplace")
            if isinstance(value, (dict, list)):
                raise PipelineError(f"nested value in field {key!r}; flatten it and document the mapping")
    metadata["columns"] = columns
    if binary_coerced:
        metadata["binary_coerced"] = sorted(binary_coerced)
    return records, metadata


def missing(value, tokens):
    return value is None or (isinstance(value, str) and value.strip().casefold() in tokens)


def global_missing_tokens(spec):
    cleaning = spec.get("cleaning", {})
    return {str(x).strip().casefold() for x in cleaning.get("missing_tokens", ["", "NA", "N/A", "null"])}


def infer_field_type(name, values, tokens):
    non_missing = [v for v in values if not missing(v, tokens)]
    if not non_missing:
        return "text", "no non-missing values; kept as text"
    lowered = name.lower()
    if (lowered in {"id", "sample_id", "subject_id", "patient_id", "record_id", "row", "row_id",
                    "index", "rownum", "no", "num", "code", "编号", "序号", "样本编号"}) or (
            len({str(v) for v in non_missing}) == len(non_missing)):
        return "text", "identifier-like column (name or all values unique); kept as text"
    numeric = True
    for v in non_missing:
        if isinstance(v, bool):
            numeric = False
            break
        try:
            parsed = float(v) if not isinstance(v, str) else float(v.strip())
            if not math.isfinite(parsed):
                numeric = False
                break
        except (TypeError, ValueError):
            numeric = False
            break
    if numeric:
        return "number", "all non-missing values parse as finite numbers"
    if len({str(v) for v in non_missing}) <= 20:
        return "category", "few distinct values"
    return "text", "mixed or free-form values"


def resolve_mapping(rows, spec):
    configured = spec.get("fields", {})
    if not isinstance(configured, dict):
        raise PipelineError("spec.fields must be an object keyed by canonical field")
    sources = []
    for row in rows:
        for key in row:
            if key not in sources:
                sources.append(key)
    tokens = global_missing_tokens(spec)
    if not configured:
        configured = {}
        for key in sources:
            inferred, reason = infer_field_type(key, [r.get(key) for r in rows], tokens)
            configured[key] = {"source": key, "type": inferred, "inferred": True, "inference_reason": reason}
    mapping = {}
    for name, rule in configured.items():
        if isinstance(rule, str):
            rule = {"source": rule}
        if not isinstance(rule, dict):
            raise PipelineError(f"field mapping {name!r} must be a string or object")
        rule = dict(rule)
        rule.setdefault("source", name)
        rule.setdefault("type", "text")
        if rule["type"] not in ("number", "text", "category", "date", "id"):
            raise PipelineError(f"unsupported type for {name}: {rule['type']}")
        if rule["source"] not in sources:
            raise PipelineError(f"required source column {rule['source']!r} for {name!r} is absent; "
                                f"available columns: {sources}")
        mapping[name] = rule
    return mapping


def quantile(values, q):
    values = sorted(values)
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    pos = (len(values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def describe(values, missing_count=0):
    n = len(values)
    result = {"n": n, "missing": missing_count}
    if not n:
        return result
    result.update({"mean": st.fmean(values), "min": min(values), "q1": quantile(values, .25),
                   "median": quantile(values, .5), "q3": quantile(values, .75), "max": max(values)})
    result["sd"] = st.stdev(values) if n > 1 else None
    return result


def betacf(a, b, x):
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < 1e-300:
        d = 1e-300
    d = 1.0 / d
    h = d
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
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            return h
    raise PipelineError("incomplete beta failed to converge")


def betai(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return bt * betacf(a, b, x) / a
    return 1.0 - bt * betacf(b, a, 1.0 - x) / b


def t_two_p(t, df):
    return min(1.0, max(0.0, betai(df / 2, .5, df / (df + t * t))))


def t_ppf(probability, df):
    """Student-t quantile using the same incomplete-beta implementation as tests."""
    if not 0 < probability < 1 or not math.isfinite(df) or df <= 0:
        raise PipelineError("invalid Student-t quantile probability or df")
    if probability == .5:
        return 0.0
    def cdf(value):
        tail = .5 * betai(df / 2, .5, df / (df + value * value))
        return 1 - tail if value >= 0 else tail
    low, high = -1.0, 1.0
    while cdf(low) > probability:
        low *= 2
    while cdf(high) < probability:
        high *= 2
    for _ in range(100):
        middle = (low + high) / 2
        if cdf(middle) < probability:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def f_sf(f, df1, df2):
    if f <= 0:
        return 1.0
    return min(1.0, max(0.0, betai(df2 / 2, df1 / 2, df2 / (df1 * f + df2))))


def ordinary_anova(groups):
    groups = [g for g in groups if len(g) > 1]
    k = len(groups)
    if k < 2 or any(len(g) < 2 for g in groups):
        return {"status": "not_estimable", "reason": "each group needs at least two observations"}
    all_values = [x for g in groups for x in g]
    grand = st.fmean(all_values)
    ssb = sum(len(g) * (st.fmean(g) - grand) ** 2 for g in groups)
    ssw = sum(sum((x - st.fmean(g)) ** 2 for x in g) for g in groups)
    df1, df2 = k - 1, len(all_values) - k
    if df2 <= 0 or ssw <= 0:
        return {"status": "not_estimable", "reason": "zero within-group variance or insufficient residual df"}
    f = (ssb / df1) / (ssw / df2)
    return {"status": "ok", "F": f, "df1": df1, "df2": df2, "p": f_sf(f, df1, df2)}


def welch_anova(groups):
    groups = [g for g in groups if len(g) > 1]
    k = len(groups)
    if k < 2 or any(len(g) < 2 for g in groups):
        return {"status": "not_estimable", "reason": "each group needs at least two observations"}
    variances = [st.variance(g) for g in groups]
    if any(v <= 0 for v in variances):
        return {"status": "not_estimable", "reason": "Welch ANOVA requires nonzero within-group variances"}
    ns = [len(g) for g in groups]
    means = [st.fmean(g) for g in groups]
    weights = [n / v for n, v in zip(ns, variances)]
    sw = sum(weights)
    center = sum(w * m for w, m in zip(weights, means)) / sw
    correction = sum((1 - w / sw) ** 2 / (n - 1) for w, n in zip(weights, ns))
    a = sum(w * (m - center) ** 2 for w, m in zip(weights, means)) / (k - 1)
    b = 1 + 2 * (k - 2) * correction / (k * k - 1)
    f = a / b
    df2 = (k * k - 1) / (3 * correction)
    return {"status": "ok", "F": f, "df1": k - 1, "df2": df2, "p": f_sf(f, k - 1, df2)}


def compare_groups(rows, value, group):
    grouped = {}
    skipped = 0
    for row in rows:
        if row.get(value) is None or missing(row.get(group), {""}):
            skipped += 1
            continue
        grouped.setdefault(str(row[group]), []).append(float(row[value]))
    names = sorted(grouped)
    groups = [grouped[name] for name in names]
    result = {"value": value, "group": group, "excluded_missing": skipped,
              "groups": {name: describe(vals) for name, vals in grouped.items()}}
    if len(groups) < 2 or any(len(g) < 2 for g in groups):
        result["test"] = {"status": "not_estimable", "reason": "need at least two groups with n>=2"}
        return result
    if len(groups) == 2:
        a, b = groups
        va, vb = st.variance(a), st.variance(b)
        se2 = va / len(a) + vb / len(b)
        if se2 <= 0:
            result["test"] = {"status": "not_estimable", "reason": "zero standard error"}
        else:
            diff = st.fmean(a) - st.fmean(b)
            df = se2 ** 2 / ((va / len(a)) ** 2 / (len(a) - 1) + (vb / len(b)) ** 2 / (len(b) - 1))
            t = diff / math.sqrt(se2)
            pooled = ((len(a) - 1) * va + (len(b) - 1) * vb) / (len(a) + len(b) - 2)
            d = diff / math.sqrt(pooled) if pooled > 0 else None
            correction = 1 - 3 / (4 * (len(a) + len(b)) - 9)
            critical_t = t_ppf(.975, df)
            standard_error = math.sqrt(se2)
            result["test"] = {"status": "ok", "method": "Welch two-sided t-test", "t": t, "df": df,
                              "p": t_two_p(t, df), "mean_difference": diff,
                              "mean_difference_ci95_welch": {
                                  "method": "exact Welch-Satterthwaite confidence interval for the difference of independent means",
                                  "confidence_level": .95, "estimate": diff, "standard_error": standard_error,
                                  "df": df, "critical_t": critical_t,
                                  "low": diff - critical_t * standard_error, "high": diff + critical_t * standard_error},
                              "hedges_g": d * correction if d is not None else None,
                              "effect_direction": f"{names[0]} minus {names[1]}"}
    else:
        test = welch_anova(groups)
        test["method"] = "Welch one-way ANOVA"
        result["test"] = test
    levene = ordinary_anova([[abs(x - st.fmean(g)) for x in g] for g in groups])
    result["assumptions"] = {"independence": "not_testable_from_values; verify design",
                             "equal_variance_levene": levene,
                             "note": "Welch inference does not assume equal variances; inspect residuals and design"}
    try:
        from scipy import stats as scipy_stats  # optional
        normal = {}
        for name, values in grouped.items():
            if 3 <= len(values) <= 5000 and st.pvariance(values) > 0:
                test = scipy_stats.shapiro(values)
                normal[name] = {"status": "ok", "W": float(test.statistic), "p": float(test.pvalue)}
            else:
                normal[name] = {"status": "not_estimable", "reason": "need n=3..5000 and nonzero variance"}
        result["assumptions"]["shapiro"] = normal
    except ImportError:
        result["assumptions"]["shapiro"] = {"status": "unavailable",
                                             "reason": "SciPy not installed; normality not declared satisfied"}
    return result


def holm(comparisons):
    indexed = [(i, c["test"].get("p")) for i, c in enumerate(comparisons)
               if c.get("test", {}).get("status") == "ok" and c.get("test", {}).get("p") is not None]
    indexed.sort(key=lambda x: x[1])
    running = 0.0
    m = len(indexed)
    for rank, (index, p) in enumerate(indexed):
        running = max(running, min(1.0, (m - rank) * p))
        comparisons[index]["test"]["p_holm"] = running


def clean_data(raw, spec, out=None, write=True):
    if not raw:
        raise PipelineError("input contains zero records; no statistics or figures were invented")
    mapping = resolve_mapping(raw, spec)
    tokens = global_missing_tokens(spec)
    if write:
        write_json(out / "field_mapping.json", {"canonical_to_source": mapping,
                   "unmapped_source_columns": sorted(set().union(*(r.keys() for r in raw)) -
                                                     {r["source"] for r in mapping.values()}) if raw else []})
    cleaning = spec.get("cleaning", {})
    parse_policy = cleaning.get("on_parse_error", "error")
    if parse_policy not in ("error", "missing", "exclude"):
        raise PipelineError("cleaning.on_parse_error must be error, missing, or exclude")
    field_counts = {}
    for name in mapping:
        field_counts[name] = {"missing_raw": 0, "missing_retained": 0, "parse_errors": 0,
                              "changed_cells": 0, "outliers_flagged": 0, "outliers_excluded": 0}
    parsed, audits, changes = [], [], []
    for index, rawrow in enumerate(raw, 1):
        row, reasons = {}, []
        rawhash = digest_bytes(canonical(rawrow).encode("utf-8"))
        for name, rule in mapping.items():
            original = rawrow.get(rule["source"])
            local_tokens = tokens | {str(x).strip().casefold() for x in rule.get("missing_tokens", [])}
            if missing(original, local_tokens):
                field_counts[name]["missing_raw"] += 1
            value = original
            try:
                if missing(value, local_tokens):
                    value = None
                elif rule["type"] == "number":
                    if isinstance(value, bool):
                        raise ValueError("boolean is not a measurement")
                    value = float(str(value).strip()) if isinstance(value, str) else float(value)
                    if not math.isfinite(value):
                        raise ValueError("non-finite number")
                    value *= float(rule.get("scale", 1))
                else:
                    value = str(value).strip()
                if value != original:
                    changes.append({"source_row": index, "source_sha256": rawhash, "field": name,
                                    "source_field": rule["source"], "raw": original, "cleaned": value,
                                    "rule": "missing/parse/scale/strip"})
                    field_counts[name]["changed_cells"] += 1
            except (TypeError, ValueError) as exc:
                message = f"row {index}, field {name!r}, raw={original!r}: {exc}"
                if parse_policy == "error":
                    raise PipelineError("numeric parse failed; " + message +
                                        "; fix source or choose on_parse_error=missing/exclude explicitly")
                changes.append({"source_row": index, "source_sha256": rawhash, "field": name,
                                "raw": original, "cleaned": None, "rule": "parse_" + parse_policy,
                                "error": message})
                field_counts[name]["parse_errors"] += 1
                value = None
                if parse_policy == "exclude":
                    reasons.append("parse_error:" + name)
            row[name] = value
        row["_source_row"], row["_source_sha256"] = index, rawhash
        parsed.append(row)
        audits.append({"source_row": index, "source_sha256": rawhash, "action": "retained", "reasons": reasons})
    duplicate = cleaning.get("duplicates")
    duplicate_count = 0
    if duplicate:
        keys = duplicate.get("keys", [])
        if not keys or any(k not in mapping for k in keys):
            raise PipelineError("duplicates.keys must name mapped canonical fields")
        keep = duplicate.get("keep", "first")
        if keep not in ("first", "last"):
            raise PipelineError("duplicates.keep must be first or last")
        seen = {}
        for i, row in enumerate(parsed):
            key = tuple(row[k] for k in keys)
            if any(v is None for v in key):
                audits[i]["reasons"].append("duplicate_key_missing:not_deduplicated")
                continue
            if key in seen:
                duplicate_count += 1
                if keep == "first":
                    audits[i]["reasons"].append("duplicate_of_row:" + str(seen[key]))
                else:
                    previous = seen[key]
                    audits[previous]["reasons"].append("duplicate_of_row:" + str(row["_source_row"]))
                    seen[key] = row["_source_row"]
            else:
                seen[key] = row["_source_row"]
    active = [i for i, a in enumerate(audits) if not any(x.startswith(("duplicate_of", "parse_error")) for x in a["reasons"])]
    outlier_counts = {}
    outlier_excluded = {}
    for rule in cleaning.get("outliers", []):
        field = rule.get("field")
        if field not in mapping or mapping[field]["type"] != "number":
            raise PipelineError(f"outlier field must be a mapped numeric field: {field}")
        method, action = rule.get("method", "iqr"), rule.get("action", "flag")
        if method not in ("iqr", "zscore") or action not in ("flag", "exclude"):
            raise PipelineError("outlier method must be iqr/zscore and action flag/exclude")
        values = [parsed[i][field] for i in active if parsed[i].get(field) is not None]
        if len(values) < 4:
            outlier_counts[field] = 0
            continue
        if method == "iqr":
            k = float(rule.get("k", 1.5))
            q1, q3 = quantile(values, .25), quantile(values, .75)
            low, high = q1 - k * (q3 - q1), q3 + k * (q3 - q1)
            rule_text = f"IQR [{low:.12g}, {high:.12g}], k={k:g}"
        else:
            threshold = float(rule.get("threshold", 3))
            sd = st.stdev(values)
            mean = st.fmean(values)
            low, high = (mean - threshold * sd, mean + threshold * sd) if sd else (mean, mean)
            rule_text = f"mean±{threshold:g}*sample_sd [{low:.12g}, {high:.12g}]"
        count = 0
        for i in active:
            value = parsed[i].get(field)
            if value is not None and not low <= value <= high:
                parsed[i][field + "__outlier"] = True
                audits[i]["reasons"].append(f"outlier:{field}:{rule_text}")
                count += 1
                if action == "exclude":
                    audits[i]["reasons"].append("exclude_outlier:" + field)
        outlier_counts[field] = count
        outlier_excluded[field] = sum(1 for i in active if
                                      any(x == "exclude_outlier:" + field for x in audits[i]["reasons"]))
        active = [i for i in active if not any(x.startswith("exclude_outlier:") for x in audits[i]["reasons"])]
    cleaned = []
    for row, audit in zip(parsed, audits):
        excluded = any(x.startswith(("duplicate_of", "parse_error", "exclude_outlier")) for x in audit["reasons"])
        audit["action"] = "excluded" if excluded else "retained"
        if not excluded:
            cleaned.append(row)
    if not cleaned:
        raise PipelineError("all records were excluded; inspect row_audit.csv and change the explicit rules")
    for field, rule in mapping.items():
        field_counts[field]["outliers_flagged"] = outlier_counts.get(field, 0)
        field_counts[field]["outliers_excluded"] = outlier_excluded.get(field, 0)
    for row in cleaned:
        for field in mapping:
            if row.get(field) is None:
                field_counts[field]["missing_retained"] += 1
    columns = list(mapping) + [k for row in cleaned for k in row if k.endswith("__outlier")]
    columns = list(dict.fromkeys(columns)) + ["_source_row", "_source_sha256"]
    if write:
        write_csv(out / "cleaned.csv", cleaned, columns)
        write_json(out / "cleaned.json", cleaned)
        write_csv(out / "row_audit.csv", audits, ["source_row", "source_sha256", "action", "reasons"])
        atomic_text(out / "changes.jsonl", "".join(canonical(x) + "\n" for x in changes))
    exclusion_reasons = {}
    for audit in audits:
        for reason in audit["reasons"]:
            prefix = reason.split(":", 1)[0]
            exclusion_reasons[prefix] = exclusion_reasons.get(prefix, 0) + 1
    counts = {"input_rows": len(raw), "retained_rows": len(cleaned), "excluded_rows": len(raw) - len(cleaned),
              "duplicate_rows": duplicate_count, "outliers_flagged_by_field": outlier_counts,
              "changed_cells": len(changes)}
    summary = {"input_rows": len(raw), "retained_rows": len(cleaned),
               "excluded_rows": len(raw) - len(cleaned), "duplicate_rows": duplicate_count,
               "changed_cells": len(changes), "outliers_flagged_by_field": outlier_counts,
               "outliers_excluded_by_field": outlier_excluded, "exclusion_reasons": exclusion_reasons,
               "fields": field_counts}
    if write:
        write_json(out / "cleaning_summary.json", summary)
    return cleaned, counts, mapping, summary


def build_field_dictionary(raw, mapping, spec, counts):
    tokens = global_missing_tokens(spec)
    entries = {}
    for name, rule in mapping.items():
        raw_vals = [r.get(rule["source"]) for r in raw]
        local_tokens = tokens | {str(x).strip().casefold() for x in rule.get("missing_tokens", [])}
        non_missing = [v for v in raw_vals if not missing(v, local_tokens)]
        entry = {"source": rule["source"], "type": rule["type"], "unit": rule.get("unit"),
                 "scale": rule.get("scale", 1),
                 "semantics": "auto-inferred; verify against the task data dictionary" if rule.get("inferred")
                 else "explicit spec mapping",
                 "inferred": bool(rule.get("inferred")),
                 "inference_reason": rule.get("inference_reason"),
                 "non_null_raw": len(non_missing), "missing_raw": len(raw_vals) - len(non_missing),
                 "distinct_raw": len({str(v) for v in non_missing})}
        if rule["type"] == "number" and non_missing:
            try:
                nums = [float(v) if not isinstance(v, str) else float(v.strip()) for v in non_missing]
                nums = [n * float(rule.get("scale", 1)) for n in nums]
                if all(math.isfinite(n) for n in nums):
                    entry.update({"min": min(nums), "max": max(nums)})
            except (TypeError, ValueError):
                pass
        entry["examples"] = [str(v) for v in dict.fromkeys(str(v) for v in non_missing)][:3]
        entries[name] = entry
    return {"fields": entries, "row_counts": counts}


def analyze(rows, spec, mapping, counts, cleaning_summary, include_comparisons, scope, compute_stats=True):
    stat_spec = spec.get("statistics", {})
    result = {"method_version": VERSION, "scope": scope, "row_counts": counts,
              "quantile": "linear (type 7)", "sd": "sample, n-1",
              "cleaning_summary": cleaning_summary, "descriptive": {}, "comparisons": []}
    if compute_stats:
        numeric = stat_spec.get("numeric") or [k for k, v in mapping.items() if v["type"] == "number"]
        if any(k not in mapping or mapping[k]["type"] != "number" for k in numeric):
            raise PipelineError("statistics.numeric contains an unknown or nonnumeric field")
        result["descriptive"] = {k: describe([r[k] for r in rows if r.get(k) is not None],
                                  sum(r.get(k) is None for r in rows)) for k in numeric}
        if include_comparisons:
            for item in stat_spec.get("comparisons", []):
                value, group = item.get("value"), item.get("group")
                if value not in numeric or group not in mapping:
                    raise PipelineError(f"invalid comparison value/group: {value}/{group}")
                result["comparisons"].append(compare_groups(rows, value, group))
            holm(result["comparisons"])
            if not result["comparisons"]:
                result["comparisons_note"] = "no statistics.comparisons configured"
        else:
            result["comparisons_note"] = f"comparisons suppressed: task_type={scope}"
    else:
        result["statistics_note"] = f"statistics suppressed: task_type={scope}"
    return result


def svg_figure(chart, rows, path):
    kind = chart["type"]
    width, height = 900, 560
    left, top, pw, ph = 90, 65, 740, 380
    points, labels, boxes = [], [], []
    if kind == "boxplot":
        value, group = chart["value"], chart["group"]
        grouped = {}
        for r in rows:
            if r.get(value) is not None and not missing(r.get(group), {""}):
                grouped.setdefault(str(r[group]), []).append(float(r[value]))
        labels = sorted(grouped)
        boxes = [grouped[x] for x in labels]
        points = [x for g in boxes for x in g]
        xlabel, ylabel = group, value + (f" ({chart['unit']})" if chart.get("unit") else "")
    elif kind == "histogram":
        value = chart["value"]
        points = [float(r[value]) for r in rows if r.get(value) is not None]
        labels = [str(chart.get("bins", 10))]
        xlabel, ylabel = value, "count"
    elif kind == "scatter":
        points = [float(r[chart["y"]]) for r in rows if r.get(chart["x"]) is not None and r.get(chart["y"]) is not None]
        xlabel, ylabel = chart["x"], chart["y"]
    else:
        raise PipelineError("chart.type must be boxplot, histogram, or scatter")
    if not points:
        raise PipelineError(f"no plottable values for {kind}")
    ymin, ymax = min(points), max(points)
    pad = (ymax - ymin) * .06 or max(abs(ymax) * .1, 1)
    ymin, ymax = ymin - pad, ymax + pad
    def sy(y):
        return top + ph - (y - ymin) / (ymax - ymin) * ph
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             f'<text x="450" y="28" text-anchor="middle" font-size="20">{html.escape(chart.get("title", kind))}</text>',
             f'<line x1="{left}" y1="{top+ph}" x2="{left+pw}" y2="{top+ph}" stroke="black"/>',
             f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+ph}" stroke="black"/>']
    for tick in range(6):
        value = ymin + (ymax - ymin) * tick / 5
        y = sy(value)
        parts += [f'<line x1="{left-5}" y1="{y:.2f}" x2="{left+pw}" y2="{y:.2f}" stroke="#ddd"/>',
                  f'<text x="{left-10}" y="{y+4:.2f}" text-anchor="end" font-size="12">{value:.4g}</text>']
    if kind == "boxplot":
        step = pw / len(labels)
        for i, (name, vals) in enumerate(zip(labels, boxes)):
            center = left + step * (i + .5)
            q1, med, q3 = quantile(vals, .25), quantile(vals, .5), quantile(vals, .75)
            lo = min([x for x in vals if x >= q1 - 1.5 * (q3 - q1)] or [min(vals)])
            hi = max([x for x in vals if x <= q3 + 1.5 * (q3 - q1)] or [max(vals)])
            parts += [f'<line x1="{center}" y1="{sy(lo):.2f}" x2="{center}" y2="{sy(hi):.2f}" stroke="#345"/>',
                      f'<rect x="{center-35}" y="{sy(q3):.2f}" width="70" height="{max(1,sy(q1)-sy(q3)):.2f}" fill="#9bc" stroke="#345"/>',
                      f'<line x1="{center-35}" y1="{sy(med):.2f}" x2="{center+35}" y2="{sy(med):.2f}" stroke="#a22" stroke-width="3"/>',
                      f'<text x="{center}" y="{top+ph+25}" text-anchor="middle" font-size="13">{html.escape(name)} (n={len(vals)})</text>']
            parts += [f'<circle cx="{center}" cy="{sy(value):.2f}" r="4" fill="#a22" fill-opacity=".65"/>'
                      for value in vals if value < lo or value > hi]
    elif kind == "histogram":
        bins = int(chart.get("bins", 10))
        if bins < 1 or bins > 200:
            raise PipelineError("histogram bins must be 1..200")
        lo, hi = min(points), max(points)
        if lo == hi:
            lo, hi = lo - .5, hi + .5
        counts = [0] * bins
        for x in points:
            counts[min(bins - 1, int((x - lo) / (hi - lo) * bins))] += 1
        # Histogram uses count on y and value on x, unlike the shared preliminary scale.
        parts = parts[:4]
        maxcount = max(counts)
        for i in range(6):
            count = maxcount * i / 5
            y = top + ph - ph * i / 5
            parts += [f'<line x1="{left}" y1="{y}" x2="{left+pw}" y2="{y}" stroke="#ddd"/>',
                      f'<text x="{left-10}" y="{y+4}" text-anchor="end" font-size="12">{count:.3g}</text>']
        for i, count in enumerate(counts):
            x = left + pw * i / bins
            h = ph * count / maxcount
            parts.append(f'<rect x="{x+1:.2f}" y="{top+ph-h:.2f}" width="{pw/bins-2:.2f}" height="{h:.2f}" fill="#9bc"/>')
            parts.append(f'<text x="{x+pw/bins/2:.2f}" y="{top+ph+18}" text-anchor="middle" font-size="10">{lo+(hi-lo)*i/bins:.3g}</text>')
    else:
        pairs = [(float(r[chart["x"]]), float(r[chart["y"]])) for r in rows
                 if r.get(chart["x"]) is not None and r.get(chart["y"]) is not None]
        xmin, xmax = min(x for x, y in pairs), max(x for x, y in pairs)
        xpad = (xmax - xmin) * .05 or 1
        xmin, xmax = xmin - xpad, xmax + xpad
        for x, y in pairs:
            sx = left + (x - xmin) / (xmax - xmin) * pw
            parts.append(f'<circle cx="{sx:.2f}" cy="{sy(y):.2f}" r="4" fill="#268" fill-opacity=".65"/>')
        parts += [f'<text x="{left}" y="{top+ph+20}" font-size="12">{xmin:.4g}</text>',
                  f'<text x="{left+pw}" y="{top+ph+20}" text-anchor="end" font-size="12">{xmax:.4g}</text>']
    parts += [f'<text x="{left+pw/2}" y="525" text-anchor="middle" font-size="15">{html.escape(xlabel)}</text>',
              f'<text x="20" y="{top+ph/2}" text-anchor="middle" font-size="15" transform="rotate(-90 20 {top+ph/2})">{html.escape(ylabel)}</text>',
              f'<text x="450" y="550" text-anchor="middle" font-size="11">source=cleaned retained rows; generated by research_pipeline.py</text></svg>']
    atomic_text(path, "\n".join(parts) + "\n")


def pearson_r(xs, ys):
    n = len(xs)
    if n < 3:
        return None, None
    mx, my = st.fmean(xs), st.fmean(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0 or vy <= 0:
        return None, None
    r = max(-1.0, min(1.0, cov / math.sqrt(vx * vy)))
    if abs(r) >= 1:
        return r, 0.0
    t = r * math.sqrt((n - 2) / (1 - r * r))
    return r, t_two_p(t, n - 2)


def fmt6(value):
    return "NA" if value is None else f"{value:.6g}"


def build_caption(index, kind, chart, stats, data_rel):
    """Machine-generated figure caption; every quoted number comes from statistics.json."""
    if chart.get("caption"):
        return chart["caption"]
    if kind == "boxplot":
        comp = next((c for c in stats.get("comparisons", [])
                     if c.get("value") == chart["value"] and c.get("group") == chart["group"]), None)
        parts = [f"图{index}：{chart['value']} 按 {chart['group']} 分组的箱线图"]
        if comp:
            ns = [str(s["n"]) for s in comp.get("groups", {}).values()]
            parts.append("各组 n=" + "+".join(ns))
            test = comp.get("test", {})
            if test.get("status") == "ok":
                statistic = f"t={fmt6(test['t'])}" if "t" in test else f"F={fmt6(test['F'])}"
                parts.append(f"{test.get('method')} {statistic}，p={fmt6(test['p'])}"
                             f"，Holm 校正 p={fmt6(test.get('p_holm'))}")
            else:
                parts.append("组间检验不可估计：" + str(test.get("reason", "unknown")))
        return "；".join(parts) + f"。数据文件：{data_rel}。"
    if kind == "histogram":
        desc = stats.get("descriptive", {}).get(chart["value"], {})
        extra = ""
        if desc.get("n"):
            extra = f"（n={desc.get('n')}，均值 {fmt6(desc.get('mean'))}，SD {fmt6(desc.get('sd'))}）"
        return f"图{index}：{chart['value']} 分布直方图{extra}。数据文件：{data_rel}。"
    return f"图{index}：{chart['x']} 与 {chart['y']} 散点图。数据文件：{data_rel}。"


def figure_texts(kind, chart, selected):
    texts = [str(chart.get("title", kind))]
    if kind == "boxplot":
        texts.append(str(chart["group"]))
        texts.append(str(chart["value"]) + (f" ({chart['unit']})" if chart.get("unit") else ""))
        texts += sorted({str(r[chart["group"]]) for r in selected})
    elif kind == "histogram":
        texts.append(str(chart["value"]))
    else:
        texts.append(str(chart["x"]))
        texts.append(str(chart["y"]))
    return texts


def figure_output_plan(chart, selected, backend, kind):
    """Return (formats, warning) for the figure files this environment will actually produce."""
    if backend == "svg":
        return ["svg"], None
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        if backend == "matplotlib":
            raise PipelineError("Matplotlib requested but unavailable; use backend=svg or auto")
        return ["svg"], "Matplotlib unavailable; real SVG figure generated by standard-library fallback"
    if has_cjk(*figure_texts(kind, chart, selected)) and pick_cjk_font() is None:
        if backend == "matplotlib":
            raise PipelineError("Matplotlib requested but no CJK font is installed; use backend=svg or auto")
        return ["svg"], "CJK text present but no CJK font for Matplotlib; rendered SVG (viewer fonts) instead"
    return ["png", "pdf"], None


def check_image_file(path, fmt):
    if not path.is_file():
        return f"figure file missing: {path}"
    data = path.read_bytes()
    if len(data) < 20:
        return f"figure file too small: {path}"
    if fmt == "png" and data[:8] != b"\x89PNG\r\n\x1a\n":
        return f"not a valid PNG: {path}"
    if fmt == "pdf" and data[:5] != b"%PDF-":
        return f"not a valid PDF: {path}"
    if fmt == "svg" and b"<svg" not in data[:2000]:
        return f"not a valid SVG: {path}"
    return None


def matplotlib_figure(kind, chart, selected, png_path, pdf_path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rc = {"font.family": "sans-serif", "axes.unicode_minus": False}
    font = pick_cjk_font()
    if font:
        rc["font.sans-serif"] = [font]
    with matplotlib.rc_context(rc=rc):
        fig, ax = plt.subplots(figsize=(9, 5.5))
        if kind == "boxplot":
            labels = sorted({str(r[chart["group"]]) for r in selected})
            label_kw = ("tick_labels" if tuple(map(int, matplotlib.__version__.split(".")[:2])) >= (3, 9)
                        else "labels")
            ax.boxplot([[r[chart["value"]] for r in selected if str(r[chart["group"]]) == label]
                        for label in labels], showmeans=True, **{label_kw: labels})
            ax.set_xlabel(chart["group"])
            ax.set_ylabel(chart["value"] + (f" ({chart['unit']})" if chart.get("unit") else ""))
        elif kind == "histogram":
            ax.hist([r[chart["value"]] for r in selected], bins=int(chart.get("bins", 10)))
            ax.set_xlabel(chart["value"])
            ax.set_ylabel("count")
        else:
            ax.scatter([r[chart["x"]] for r in selected], [r[chart["y"]] for r in selected], alpha=.65)
            ax.set_xlabel(chart["x"])
            ax.set_ylabel(chart["y"])
        ax.set_title(chart.get("title", kind))
        fig.tight_layout()
        fig.savefig(png_path, dpi=160)
        fig.savefig(pdf_path)
        plt.close(fig)


def make_figures(rows, spec, stats, out):
    charts = spec.get("charts")
    if charts is None:
        charts = [{"type": "boxplot", "value": c["value"], "group": c["group"]}
                  for c in stats.get("comparisons", [])]
    if not isinstance(charts, list):
        raise PipelineError("spec.charts must be an array of chart objects")
    charts = list(charts)
    figures, warnings = [], []
    figdir = out / "figures"
    figdir.mkdir(exist_ok=True)
    for index, chart0 in enumerate(charts, 1):
        chart = dict(chart0)
        kind = chart.get("type")
        for required in (("value", "group") if kind == "boxplot" else ("value",) if kind == "histogram" else ("x", "y")):
            if required not in chart:
                raise PipelineError(f"chart {index} ({kind}) lacks {required}")
        if any(key not in rows[0] for key in ([chart["value"], chart["group"]] if kind == "boxplot" else
                                             [chart["value"]] if kind == "histogram" else [chart["x"], chart["y"]])):
            raise PipelineError(f"chart {index} references an unmapped field")
        stem = f"fig{index:02d}_{kind}"
        data_path = figdir / (stem + "_data.csv")
        fields = ["_source_row"] + ([chart["value"], chart["group"]] if kind == "boxplot" else
                                    [chart["value"]] if kind == "histogram" else [chart["x"], chart["y"]])
        selected = [{k: r.get(k) for k in fields} for r in rows
                    if all(r.get(k) is not None for k in fields if k != "_source_row")]
        write_csv(data_path, selected, fields)
        data_rel = rel(data_path, out)
        caption_source = "spec" if chart.get("caption") else "auto"
        caption = build_caption(index, kind, chart, stats, data_rel)
        chart["caption"] = caption
        backend = chart.get("backend", spec.get("figure_backend", "auto"))
        if backend not in ("auto", "svg", "matplotlib"):
            raise PipelineError("figure backend must be auto, svg, or matplotlib")
        chart["backend"] = backend
        formats, warning = figure_output_plan(chart, selected, backend, kind)
        if warning:
            warnings.append(f"figure {index}: {warning}")
        if formats == ["svg"]:
            image_path = figdir / (stem + ".svg")
            svg_figure(chart, rows, image_path)
            files = [(image_path, "svg")]
        else:
            image_path = figdir / (stem + ".png")
            pdf_path = figdir / (stem + ".pdf")
            matplotlib_figure(kind, chart, selected, image_path, pdf_path)
            files = [(image_path, "png"), (pdf_path, "pdf")]
        for file_path, fmt in files:
            problem = check_image_file(file_path, fmt)
            if problem:
                raise PipelineError(problem + "; no placeholder is accepted as a figure")
        figures.append({"index": index, "type": kind, "caption": caption, "caption_source": caption_source,
                        "path": rel(image_path, out), "sha256": digest_file(image_path),
                        "formats": [fmt for _, fmt in files],
                        "files": [{"path": rel(p, out), "format": fmt, "sha256": digest_file(p),
                                   "bytes": p.stat().st_size} for p, fmt in files],
                        "data_path": data_rel, "data_sha256": digest_file(data_path),
                        "source": "cleaned.json retained rows", "plotted_rows": len(selected),
                        "encoding": chart})
    write_json(out / "figures.json", {"figures": figures, "warnings": warnings})
    return figures, warnings


def fmt(value):
    return "NA" if value is None else f"{value:.6g}" if isinstance(value, float) else str(value)


def make_report(stats, figure_doc, spec, snapshot, field_dict, out, scope):
    figures = figure_doc.get("figures", [])
    lines = ["# 科研数据分析报告", "",
             f"> 任务类型：`{scope}`。本报告由 `statistics.json`、`figures.json`、`field_dictionary.json` 直接回填；"
             "正文不手工另算任何数字，全部数值可从统计 JSON 回算。", "",
             "## 输入与口径", "", f"- 输入：`{snapshot['input']['path']}`", f"- 输入 SHA-256：`{snapshot['input']['sha256']}`",
             f"- 配置 SHA-256：`{digest_bytes(canonical(spec).encode())}`", f"- 分位数：{stats['quantile']}；SD：{stats['sd']}",
             "- 统计和图形均使用清洗后 retained 行；排除原因见 `row_audit.csv`，原值变化见 `changes.jsonl`。", "",
             "## 清洗账本与 n 前后对照", "", "| 输入行 | 保留行 | 排除行 | 重复行 | 改变单元格 |", "|---:|---:|---:|---:|---:|"]
    c = stats["row_counts"]
    lines.append(f"| {c['input_rows']} | {c['retained_rows']} | {c['excluded_rows']} | {c['duplicate_rows']} | {c['changed_cells']} |")
    cs = stats.get("cleaning_summary") or {}
    if cs.get("exclusion_reasons"):
        lines += ["", "排除原因统计：" + "、".join(f"{k}×{v}" for k, v in sorted(cs["exclusion_reasons"].items())) + "。"]
    if cs.get("fields"):
        lines += ["", "## 字段级清洗对照", "", "| 字段 | 原始缺失 | 保留缺失 | 解析错误 | 异常标记 | 异常排除 | 改变单元格 |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for name, f in cs["fields"].items():
            lines.append(f"| {name} | {f['missing_raw']} | {f['missing_retained']} | {f['parse_errors']} | "
                         f"{f['outliers_flagged']} | {f['outliers_excluded']} | {f['changed_cells']} |")
    lines += ["", "## 字段字典", "", "| 规范字段 | 源字段 | 类型 | 单位 | 倍率 | 非空 | 去重值 | 语义 |",
              "|---|---|---|---|---|---|---|---|"]
    for name, e in field_dict["fields"].items():
        semantics = ("自动推断：" + str(e.get("inference_reason", ""))) if e.get("inferred") else "显式映射"
        lines.append(f"| {name} | {e['source']} | {e['type']} | {e.get('unit') or ''} | {fmt(e.get('scale'))} | "
                     f"{e['non_null_raw']} | {e['distinct_raw']} | {semantics} |")
    if stats["descriptive"]:
        lines += ["", "## 描述统计", "", "| 字段 | n | 缺失 | 均值 | SD | 中位数 | Q1 | Q3 | 最小 | 最大 |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for name, s in stats["descriptive"].items():
            lines.append("| " + " | ".join([name] + [fmt(s.get(k)) for k in ("n", "missing", "mean", "sd", "median", "q1", "q3", "min", "max")]) + " |")
    else:
        lines += ["", "## 描述统计", "", stats.get("statistics_note", "未配置数值字段。")]
    if stats["comparisons"]:
        lines += ["", "## 组间比较", "", "检验使用 Welch 方法，不假定方差齐性；独立性须由实验设计确认。Holm 校正在本次配置的全部可估计比较之间进行。", ""]
        for comp in stats["comparisons"]:
            lines += [f"### {comp['value']} × {comp['group']}", "", "| 组 | n | 均值 | SD | 中位数 |", "|---|---:|---:|---:|---:|"]
            for name, s in comp["groups"].items():
                lines.append(f"| {name} | {s['n']} | {fmt(s.get('mean'))} | {fmt(s.get('sd'))} | {fmt(s.get('median'))} |")
            test = comp["test"]
            if test["status"] == "ok":
                statistic = f"t={fmt(test['t'])}" if "t" in test else f"F={fmt(test['F'])}"
                lines += ["", f"- {test['method']}：{statistic}，p={fmt(test['p'])}，Holm p={fmt(test.get('p_holm'))}。"]
                if "hedges_g" in test:
                    interval = test["mean_difference_ci95_welch"]
                    lines.append(f"- 均值差={fmt(test['mean_difference'])}（{test['effect_direction']}），"
                                 f"Welch 95% CI=[{fmt(interval['low'])}, {fmt(interval['high'])}]"
                                 f"（标准误={fmt(interval['standard_error'])}，df={fmt(interval['df'])}，临界 t={fmt(interval['critical_t'])}），"
                                 f"Hedges g={fmt(test['hedges_g'])}。")
            else:
                lines += ["", f"- 不可估计：{test['reason']}"]
            lines.append("- 正态性、Levene 与独立性状态及原因完整保留在 `statistics.json`；未运行的检查不视为通过。")
    else:
        lines += ["", "## 组间比较", "", stats.get("comparisons_note", "未配置组间比较。")]
    lines += ["", "## 图形与源数据", ""]
    if not figures:
        note = figure_doc.get("skipped_note")
        lines.append(note if note else "未配置图形；未伪造预览。")
    for fig in figures:
        formats = ", ".join(f["format"] for f in fig["files"])
        lines += [f"### 图 {fig['index']}：{fig['type']}", "", fig["caption"], "",
                  f"![图 {fig['index']}]({fig['path']})",
                  f"- 格式：{formats}；图 SHA-256：`{fig['sha256']}`；绘制行数：{fig['plotted_rows']}。",
                  f"- 同源数据：`{fig['data_path']}`，SHA-256：`{fig['data_sha256']}`。", ""]
    lines += ["## 复核入口", "", "`field_mapping.json`、`field_dictionary.json`、`cleaning_summary.json`、`changes.jsonl`、`row_audit.csv`、`checkpoints/`、`ledger.jsonl` 与 `manifest.json` 共同构成证据链。",
              "运行 `python research_pipeline.py audit --out <输出目录>` 验证哈希和同源关系。", ""]
    atomic_text(out / "report.md", "\n".join(lines))


def known_artifacts(out):
    names = ["analysis_spec.json", "import_snapshot.json", "db_schema.json", "field_mapping.json",
             "field_dictionary.json", "cleaned.csv", "cleaned.json", "row_audit.csv", "changes.jsonl",
             "cleaning_summary.json", "statistics.json", "figures.json", "report.md"]
    paths = [out / x for x in names]
    paths += sorted((out / "checkpoints").glob("*.json")) if (out / "checkpoints").exists() else []
    paths += sorted((out / "figures").glob("*")) if (out / "figures").exists() else []
    if (out / "ledger.jsonl").exists():
        paths.append(out / "ledger.jsonl")
    return [p for p in paths if p.is_file()]


def result_payload(case, status, summary, out, scope, uncertainties=None, error=None):
    artifacts = [{"path": rel(p, out), "sha256": digest_file(p)} for p in known_artifacts(out)
                 if p.suffix != ".json" or p.parent.name != "checkpoints"]
    payload = {"case_id": (case or {}).get("case_id", "standalone"), "status": status, "scope": scope,
               "summary": summary, "artifacts": artifacts,
               "sources": ([{"path": str((case or {}).get("_input_path", "")), "role": "case"}]
                           if case else []),
               "uncertainties": uncertainties or [], "quality_checks": [], "change_records": "changes.jsonl"}
    if error:
        payload["error"] = error
    return payload


def execute(args):
    out = Path(args.out).resolve()
    source = Path(args.input).resolve()
    task_type = getattr(args, "task_type", "full")
    if task_type not in TASK_TYPES:
        raise PipelineError(f"unsupported task_type {task_type!r}; use one of {', '.join(TASK_TYPES)}")
    resume = bool(args.resume)
    state_path = out / "run_state.json"
    if state_path.exists():
        if not resume:
            raise PipelineError("output already has run_state.json; use --resume with identical input/spec/script/task_type or a new --out")
    else:
        if resume:
            raise PipelineError("--resume requires an existing run_state.json")
        if out.exists() and not out.is_dir():
            raise PipelineError(f"output path exists and is not a directory: {out}")
        if out.exists() and any(out.iterdir()):
            raise PipelineError("fresh output directory must be empty")
        out.mkdir(parents=True, exist_ok=True)
        (out / "checkpoints").mkdir()
        atomic_text(out / "ledger.jsonl", "")
    state = None
    case = None
    identity = None
    stage = "preflight"
    if state_path.exists():
        state = read_json(state_path)
    else:
        state = {"version": VERSION, "status": "running", "identity": None, "completed": [],
                 "started_at": utcnow(), "scope": task_type}
        write_json(state_path, state)
        write_json(out / "result.json", result_payload(None, "partial", "run initialized; analysis not complete",
                   out, task_type, ["partial placeholder saved before input validation"]))
    try:
        spec = read_json(args.spec)
        case = read_json(args.case) if args.case else None
        identity = {"input_sha256": input_hash(source),
                    "spec_sha256": digest_bytes(canonical(spec).encode()),
                    "script_sha256": digest_file(__file__),
                    "params_sha256": digest_bytes(canonical({"task_type": task_type}).encode())}
        if args.case:
            identity["case_sha256"] = digest_file(args.case)
    except Exception as exc:
        if resume:
            raise  # never mutate an existing run's state because of a botched preflight
        error = {"type": type(exc).__name__, "message": str(exc), "time": utcnow()}
        state["status"] = "partial"
        state["failed_stage"] = "preflight"
        state["error"] = error
        write_json(state_path, state)
        append_jsonl(out / "ledger.jsonl", {"time": utcnow(), "stage": "preflight", "status": "failed",
                                            "error": error, "identity": None})
        write_json(out / "result.json", result_payload(case, "partial", "failed at preflight (input/spec/case)",
                   out, task_type, ["fix the unreadable input/spec/case and use a new empty --out"], error))
        raise PipelineError(f"preflight failed: {type(exc).__name__}: {exc}")
    if resume and state.get("identity") != identity:
        raise PipelineError("resume identity mismatch: input/spec/script/case/task_type changed; "
                            "choose a new --out, never mix runs")
    try:
        if not resume:
            state.update({"version": VERSION, "status": "running", "identity": identity, "completed": [],
                          "started_at": utcnow(), "scope": task_type})
            write_json(out / "analysis_spec.json", spec)
            write_json(state_path, state)
            write_json(out / "result.json", result_payload(case, "partial", "input and spec accepted; running stages",
                       out, task_type, ["later stages or final contract validation remain"]))
        completed = set(state.get("completed", []))
        def done(name):
            if name not in completed:
                return False
            checkpoint = read_json(out / "checkpoints" / f"{STAGES.index(name)+1:02d}_{name}.json")
            for path, expected in checkpoint.get("outputs", {}).items():
                target = out / path
                if not target.is_file() or digest_file(target) != expected:
                    raise PipelineError(f"checkpoint {name} artifact mismatch: {path}; restore it or use a new output directory")
            return True
        def record(name, outputs):
            nonlocal state
            output_hashes = {rel(Path(p), out): digest_file(p) for p in outputs}
            event = {"time": utcnow(), "stage": name, "status": "complete", "outputs": output_hashes,
                     "identity": identity}
            write_json(out / "checkpoints" / f"{STAGES.index(name)+1:02d}_{name}.json", event)
            append_jsonl(out / "ledger.jsonl", event)
            state["completed"] = STAGES[:STAGES.index(name)+1]
            state["status"] = "partial"
            state["last_completed"] = name
            write_json(state_path, state)
            write_json(out / "result.json", result_payload(case, "partial", f"last completed stage: {name}",
                       out, task_type, ["later stages or final contract validation remain"]))
        stage = "import"
        if done(stage):
            snapshot = read_json(out / "import_snapshot.json")
        else:
            input_spec = spec.get("input", {})
            raw, metadata = load_records(source, input_spec.get("table"), input_spec.get("query"),
                                         input_spec.get("encoding", "utf-8-sig"))
            snapshot = {"input": metadata, "records": raw}
            write_json(out / "import_snapshot.json", snapshot)
            if metadata.get("format") == "sqlite":
                write_json(out / "db_schema.json", metadata.get("schema", {}))
            else:
                write_json(out / "db_schema.json", {"source_format": metadata.get("format"),
                                                    "tables": [], "note": "not a relational database; columns in import_snapshot.json"})
            record(stage, [out / "import_snapshot.json", out / "db_schema.json"])
        raw = snapshot["records"]
        stage = "clean"
        if done(stage):
            cleaned = read_json(out / "cleaned.json")
            stats_probe = read_json(out / "field_mapping.json")["canonical_to_source"]
            summary = read_json(out / "cleaning_summary.json")
            field_dict = read_json(out / "field_dictionary.json")
            counts = {k: summary[k] for k in ("input_rows", "retained_rows", "excluded_rows",
                                              "duplicate_rows", "outliers_flagged_by_field", "changed_cells")}
        else:
            cleaned, counts, stats_probe, summary = clean_data(raw, spec, out)
            field_dict = build_field_dictionary(raw, stats_probe, spec, counts)
            write_json(out / "field_dictionary.json", field_dict)
            record(stage, [out / x for x in ("field_mapping.json", "cleaned.csv", "cleaned.json",
                                             "row_audit.csv", "changes.jsonl", "cleaning_summary.json",
                                             "field_dictionary.json")])
        stage = "statistics"
        compute_stats = task_type in ("describe", "compare", "full")
        include_comparisons = task_type in ("compare", "full")
        if done(stage):
            stats = read_json(out / "statistics.json")
        else:
            if task_type == "compare" and not spec.get("statistics", {}).get("comparisons"):
                raise PipelineError("task_type=compare requires statistics.comparisons; use full for descriptive-only analysis")
            stats = analyze(cleaned, spec, stats_probe, counts, summary, include_comparisons, task_type, compute_stats)
            write_json(out / "statistics.json", stats)
            record(stage, [out / "statistics.json"])
        stage = "figures"
        do_figures = task_type in ("compare", "full")
        if done(stage):
            figure_doc = read_json(out / "figures.json")
        else:
            if do_figures:
                figures, figure_warnings = make_figures(cleaned, spec, stats, out)
                figure_doc = read_json(out / "figures.json")
            else:
                figure_doc = {"figures": [], "warnings": [f"figures skipped: task_type={task_type}"],
                              "skipped_note": f"图形未生成：task_type={task_type} 不要求图形。"}
                write_json(out / "figures.json", figure_doc)
            record(stage, [out / "figures.json"] + [out / f["data_path"] for f in figure_doc["figures"]]
                   + [out / m["path"] for f in figure_doc["figures"] for m in f["files"]])
        stage = "report"
        if done(stage):
            pass
        else:
            make_report(stats, figure_doc, spec, snapshot, field_dict, out, task_type)
            record(stage, [out / "report.md"])
        state["status"], state["completed"], state["finished_at"] = "complete", list(STAGES), utcnow()
        write_json(state_path, state)
        artifacts = known_artifacts(out)
        manifest = {"version": VERSION, "created_at": utcnow(), "scope": task_type,
                    "input": snapshot["input"], "identity": identity,
                    "python": platform.python_version(), "platform": platform.platform(),
                    "optional_dependencies": {"scipy": "used if importable", "matplotlib": "used if importable"},
                    "artifacts": {rel(p, out): {"sha256": digest_file(p), "bytes": p.stat().st_size} for p in artifacts},
                    "mutable_final_result": "result.json is intentionally excluded: Agent fills task-specific contract fields"}
        write_json(out / "manifest.json", manifest)
        uncertainties = [w for w in figure_doc.get("warnings", [])]
        for comp in stats["comparisons"]:
            if comp.get("assumptions", {}).get("shapiro", {}).get("status") == "unavailable":
                uncertainties.append("SciPy unavailable: Shapiro-Wilk not run; no normality pass claimed")
        if any(v.get("inferred") for v in stats_probe.values()):
            uncertainties.append("spec.fields was empty: field types auto-inferred; verify field_dictionary.json "
                                 "against the task data dictionary before publishing")
        gaps = []
        for comp in stats["comparisons"]:
            test = comp.get("test", {})
            if test.get("status") != "ok":
                gaps.append(f"{comp.get('value')} × {comp.get('group')}: {test.get('status')}: "
                            f"{test.get('reason', 'unknown')}")
        for name, desc in stats["descriptive"].items():
            if not desc.get("n"):
                gaps.append(f"descriptive field {name} has no usable values")
        uncertainties += gaps
        status = "partial" if gaps else "complete"
        final_result = result_payload(case, status, {
            "retained_rows": stats["row_counts"]["retained_rows"],
            "descriptive_fields": list(stats["descriptive"]), "comparison_count": len(stats["comparisons"]),
            "figure_count": len(figure_doc.get("figures", []))}, out, task_type, uncertainties)
        final_result["sources"] = [dict(snapshot["input"], role="primary_data"),
                                   {"path": "analysis_spec.json", "sha256": identity["spec_sha256"], "role": "analysis_rules"},
                                   {"path": "statistics.json", "role": "report_and_figure_values"},
                                   {"path": "field_dictionary.json", "role": "field_semantics_and_units"},
                                   {"path": "cleaning_summary.json", "role": "n_before_after_and_missing_outlier_strategy"}]
        write_json(out / "result.json", final_result)
        return 0
    except Exception as exc:
        if state is not None:
            state["status"] = "partial"
            state["failed_stage"] = stage
            state["error"] = {"type": type(exc).__name__, "message": str(exc), "time": utcnow()}
            write_json(state_path, state)
            append_jsonl(out / "ledger.jsonl", {"time": utcnow(), "stage": stage, "status": "failed",
                                                "error": state["error"], "identity": identity})
            write_json(out / "result.json", result_payload(case, "partial", f"failed at stage {stage}", out,
                       task_type, ["result is partial; inspect run_state.json and row_audit/changes before correcting input or rules"],
                       state["error"]))
        if isinstance(exc, PipelineError):
            raise
        raise PipelineError(f"{stage} failed: {type(exc).__name__}: {exc}")


def _audit_one_figure(out, fig, cleaned, stats, errors):
    """Validate one figure record: real files, hashes, source rows, caption and formats."""
    for file_meta in fig.get("files", []):
        target = out / file_meta["path"]
        problem = check_image_file(target, file_meta.get("format"))
        if problem:
            errors.append(problem)
        elif digest_file(target) != file_meta.get("sha256"):
            errors.append(f"figure file hash mismatch: {file_meta['path']}")
    primary = out / fig["path"]
    if fig["path"] not in [f["path"] for f in fig.get("files", [])]:
        errors.append(f"figure primary path is not among its files: {fig['path']}")
    elif not primary.is_file() or digest_file(primary) != fig.get("sha256"):
        errors.append(f"figure primary hash mismatch: {fig['path']}")
    data_target = out / fig["data_path"]
    if not data_target.is_file() or digest_file(data_target) != fig.get("data_sha256"):
        errors.append(f"figure/source mismatch: {fig['data_path']}")
    chart = fig.get("encoding", {})
    kind = fig.get("type")
    fields = ["_source_row"] + ([chart.get("value"), chart.get("group")] if kind == "boxplot" else
                                [chart.get("value")] if kind == "histogram" else [chart.get("x"), chart.get("y")])
    if any(not field for field in fields):
        errors.append(f"figure {fig.get('index')} has incomplete encoding")
        return
    selected = [{k: r.get(k) for k in fields} for r in cleaned
                if all(r.get(k) is not None for k in fields if k != "_source_row")]
    with tempfile.TemporaryDirectory(prefix="figure-audit-") as tmp:
        expected = Path(tmp) / "data.csv"
        write_csv(expected, selected, fields)
        if digest_file(expected) != fig["data_sha256"]:
            errors.append(f"figure data are not the current retained source rows: {fig['data_path']}")
    if len(selected) != fig.get("plotted_rows"):
        errors.append(f"figure plotted_rows is stale: {fig['path']}")
    if fig.get("caption_source") == "spec":
        expected_caption = chart.get("caption")
    else:
        chart_without_caption = {k: v for k, v in chart.items() if k != "caption"}
        expected_caption = build_caption(fig.get("index"), kind, chart_without_caption, stats, fig["data_path"])
    if expected_caption != fig.get("caption"):
        errors.append(f"figure caption is not the deterministic backfill of statistics.json: {fig['path']}")
    expected_formats, _ = figure_output_plan(chart, selected, chart.get("backend", "auto"), kind)
    if fig.get("formats") != expected_formats:
        errors.append(f"figure formats differ from what this environment produces: {fig['path']}")


def audit(out):
    out = Path(out).resolve()
    errors = []
    try:
        manifest = read_json(out / "manifest.json")
        state = read_json(out / "run_state.json")
        stats = read_json(out / "statistics.json")
        figure_doc = read_json(out / "figures.json")
        figures = figure_doc.get("figures", [])
        cleaned = read_json(out / "cleaned.json")
        spec = read_json(out / "analysis_spec.json")
        snapshot = read_json(out / "import_snapshot.json")
        mapping = read_json(out / "field_mapping.json")["canonical_to_source"]
        field_dict = read_json(out / "field_dictionary.json")
        summary_file = read_json(out / "cleaning_summary.json")
    except (PipelineError, KeyError, TypeError) as exc:
        return ["incomplete or unreadable audit inputs: " + str(exc)]
    scope = state.get("scope") or "full"
    if state.get("status") != "complete" or tuple(state.get("completed", [])) != STAGES:
        errors.append("run state is not complete with all five stages")
    if manifest.get("scope") != scope:
        errors.append("run state and manifest scopes differ")
    if state.get("identity") != manifest.get("identity"):
        errors.append("run state and manifest identities differ")
    if digest_bytes(canonical(spec).encode()) != manifest.get("identity", {}).get("spec_sha256"):
        errors.append("embedded analysis spec does not match manifest identity")
    if snapshot.get("input") != manifest.get("input"):
        errors.append("import snapshot and manifest input identities differ")
    for path, meta in manifest.get("artifacts", {}).items():
        target = out / path
        if not target.is_file():
            errors.append("missing artifact: " + path)
        elif digest_file(target) != meta.get("sha256"):
            errors.append("artifact hash mismatch: " + path)
    # Cleaning summary and field dictionary are recomputed from the import snapshot, not trusted from disk.
    try:
        recomputed_clean = clean_data(snapshot["records"], spec, None, write=False)
        rsummary = recomputed_clean[3]
        if canonical(rsummary) != canonical(stats.get("cleaning_summary")):
            errors.append("cleaning summary is stale")
        if canonical(rsummary) != canonical(summary_file):
            errors.append("cleaning_summary.json differs from recomputed cleaning")
        rdict = build_field_dictionary(snapshot["records"], mapping, spec, recomputed_clean[1])
        if canonical(rdict) != canonical(field_dict):
            errors.append("field dictionary is stale")
    except (PipelineError, KeyError, TypeError, ValueError) as exc:
        errors.append("cleaning recomputation failed: " + str(exc))
    for fig in figures:
        try:
            _audit_one_figure(out, fig, cleaned, stats, errors)
        except (PipelineError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"figure audit failed for {fig.get('path')}: {type(exc).__name__}: {exc}")
    if len(cleaned) != stats.get("row_counts", {}).get("retained_rows"):
        errors.append("cleaned rows differ from statistics row_counts")
    # Recompute from cleaned values, not just hashes, to detect plausible but stale science.
    try:
        compute_stats = scope in ("describe", "compare", "full")
        include_comparisons = scope in ("compare", "full")
        recomputed = analyze(cleaned, spec, mapping, stats["row_counts"], stats.get("cleaning_summary"),
                             include_comparisons, scope, compute_stats)
        if compute_stats:
            for field, old in stats.get("descriptive", {}).items():
                if canonical(recomputed["descriptive"].get(field)) != canonical(old):
                    errors.append("descriptive statistics are stale: " + field)
            for old, new in zip(stats.get("comparisons", []), recomputed["comparisons"]):
                for key in ("value", "group", "excluded_missing", "groups", "test"):
                    if canonical(old.get(key)) != canonical(new.get(key)):
                        errors.append(f"comparison {key} is stale: {old.get('value')}")
                if canonical(old.get("assumptions", {}).get("equal_variance_levene")) != canonical(new.get("assumptions", {}).get("equal_variance_levene")):
                    errors.append("Levene diagnostic is stale: " + old.get("value"))
            if len(stats.get("comparisons", [])) != len(recomputed["comparisons"]):
                errors.append("comparison count differs from embedded spec")
        with tempfile.TemporaryDirectory(prefix="report-audit-") as tmp:
            expected = Path(tmp) / "report.md"
            make_report(stats, figure_doc, spec, snapshot, field_dict, Path(tmp), scope)
            if not (out / "report.md").is_file() or digest_file(expected) != digest_file(out / "report.md"):
                errors.append("report.md is not the deterministic backfill of statistics.json/figures.json")
    except (PipelineError, KeyError, TypeError, ValueError) as exc:
        errors.append("scientific recomputation failed: " + str(exc))
    return errors


def run_and_audit(root, label, source, spec_path, task_type="full", case=None):
    """Helper used by self_test: fresh run, audit, and a same-identity resume."""
    out = root / label
    args = argparse.Namespace(input=str(source), spec=str(spec_path), out=str(out), case=case,
                              resume=False, task_type=task_type)
    assert execute(args) == 0
    assert not audit(out), audit(out)
    args.resume = True
    assert execute(args) == 0
    assert not audit(out), audit(out)
    return out


def expect_pipeline_failure(args, needle=""):
    try:
        execute(args)
        raise AssertionError("negative test unexpectedly succeeded")
    except PipelineError as exc:
        message = str(exc)
        assert needle in message, f"expected {needle!r} in {message!r}"
        return message
    except AssertionError:
        raise


def _auto_mentions(column, text):
    if not column:
        return 0
    pattern = re.escape(column) if len(column) > 3 else r"(?<![\w])" + re.escape(column) + r"(?![\w])"
    return len(re.findall(pattern, text, re.I))


def _auto_paths(case, task_text, work):
    suffixes = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".ndjson", ".db", ".sqlite", ".sqlite3"}
    text = json.dumps(case, ensure_ascii=False) + "\n" + task_text
    found = {}
    for item in re.findall(r"[\w./\\-]+\.(?:csv|tsv|txt|json|jsonl|ndjson|db|sqlite|sqlite3)", text, re.I):
        path = Path(item)
        options = [path] if path.is_absolute() else [Path("/input") / path, Path(work) / path,
                                                     Path(case.get("_case_dir", ".")) / path]
        for option in options:
            if option.is_file():
                found[str(option.resolve())] = 100
                break
    banned = {"case", "result", "manifest", "analysis_spec", "import_snapshot", "statistics", "figures",
              "field_mapping", "field_dictionary", "cleaning_summary", "db_schema", "run_state", "auto_spec",
              "auto_selection", "plot_data", "cleaned", "raw_snapshot", "source_map", "status"}
    for root in (Path("/input"), Path(work), Path(case.get("_case_dir", "."))):
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            try:
                if not path.is_file() or path.suffix.lower() not in suffixes or path.stem.lower() in banned:
                    continue
                if any(part in {"checkpoints", "__pycache__", ".git"} for part in path.parts):
                    continue
                found.setdefault(str(path.resolve()), 0)
            except OSError:
                continue
    return found


def _auto_spec(raw, text, path_bonus=0):
    mapping = resolve_mapping(raw, {"fields": {}})
    numeric = [name for name, rule in mapping.items() if rule["type"] == "number"]
    categorical = []
    for name, rule in mapping.items():
        if rule["type"] != "category":
            continue
        distinct = {str(row.get(rule["source"])) for row in raw if not missing(row.get(rule["source"]), {""})}
        if 1 < len(distinct) <= 20:
            categorical.append(name)
    def role_score(name, role):
        score = 10 * _auto_mentions(name, text)
        lowered = name.lower()
        if role == "group" and re.search(r"class|target|label|group|species|type|treatment|组|类|品种|处理", lowered):
            score += 5
        if role == "value" and re.search(r"strength|response|outcome|value|score|yield|强度|响应|结果|数值|测量", lowered):
            score += 3
        return score
    comparison = None
    if categorical and numeric:
        group = max(categorical, key=lambda c: (role_score(c, "group"), c))
        value = max(numeric, key=lambda c: (role_score(c, "value"), c))
        comparison = {"value": value, "group": group}
    charts = []
    if comparison:
        charts.append({"type": "boxplot", **comparison, "title": f"{comparison['value']} by {comparison['group']}"})
    elif len(numeric) >= 2:
        value = max(numeric, key=lambda c: (role_score(c, "value"), c))
        predictor = max((c for c in numeric if c != value), key=lambda c: (_auto_mentions(c, text), c))
        charts.append({"type": "scatter", "x": predictor, "y": value, "title": f"{value} versus {predictor}"})
    elif numeric:
        charts.append({"type": "histogram", "value": numeric[0], "title": f"Distribution of {numeric[0]}"})
    task_type = "full"
    if re.search(r"仅清洗|只清洗|clean(?:ing)? only", text, re.I):
        task_type = "clean"
    elif re.search(r"仅描述|只描述|descriptive only", text, re.I):
        task_type = "describe"
    spec = {"input": {"encoding": "utf-8-sig", "table": None, "query": None}, "fields": mapping,
            "cleaning": {"on_parse_error": "missing",
                         "outliers": [{"field": name, "method": "iqr", "k": 1.5, "action": "flag"} for name in numeric]},
            "statistics": {"numeric": numeric, "comparisons": [comparison] if comparison else []}, "charts": charts}
    score = path_bonus + (20 if charts else -100) + (20 if comparison else 0)
    if comparison:
        score += role_score(comparison["group"], "group") + role_score(comparison["value"], "value")
    return spec, {"numeric": numeric, "categorical": categorical, "comparison": comparison,
                  "charts": charts, "task_type": task_type, "score": score}


def _auto_result(case, analysis_dir, status, uncertainties, error=None):
    analysis_dir = Path(analysis_dir)
    stats = read_json(analysis_dir / "statistics.json") if (analysis_dir / "statistics.json").is_file() else {}
    figures_doc = read_json(analysis_dir / "figures.json") if (analysis_dir / "figures.json").is_file() else {}
    report_path = analysis_dir / "report.md"
    report = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
    figure_paths = [str(analysis_dir / f["path"]) for f in figures_doc.get("figures", [])]
    if error:
        uncertainties = list(uncertainties) + [error]
    def default(spec):
        kind = spec.get("type") if isinstance(spec, dict) else spec if isinstance(spec, str) else None
        return [] if kind == "array" else {} if kind == "object" else False if kind == "boolean" else ""
    def value(key, spec):
        lower, kind = key.lower(), spec.get("type") if isinstance(spec, dict) else None
        if "case_id" in lower:
            return case.get("case_id")
        if "status" in lower or "state" in lower:
            return status
        if re.search(r"stat|metric|result|统计|指标", lower):
            return stats if kind == "object" else str(analysis_dir / "statistics.json")
        if re.search(r"fig|plot|chart|image|图", lower):
            return figure_paths if kind == "array" else {"paths": figure_paths} if kind == "object" else (figure_paths[0] if figure_paths else "")
        if re.search(r"report|summary|interpret|conclusion|报告|总结|解释", lower):
            return report if kind != "object" and kind != "array" else {"text": report} if kind == "object" else [report]
        if re.search(r"audit|manifest|log|账本|清单", lower):
            return str(analysis_dir / "manifest.json")
        if re.search(r"clean|data|table|清洗|数据", lower):
            return str(analysis_dir / "cleaned.csv")
        if re.search(r"uncertain|limit|warning|reason|不确定|限制", lower):
            return uncertainties if kind == "array" else "; ".join(uncertainties)
        return default(spec)
    result = {"case_id": case.get("case_id")}
    contract = case.get("output_contract", {})
    if isinstance(contract, dict):
        for wrapper in ("json_schema", "schema"):
            if isinstance(contract.get(wrapper), dict):
                contract = contract[wrapper]
                break
    properties = contract.get("properties", {}) if isinstance(contract, dict) else {}
    if properties:
        for key, spec in properties.items():
            result[key] = value(key, spec)
    else:
        fields = contract.get("fields", contract.get("required_fields", contract)) if isinstance(contract, dict) else contract
        if isinstance(fields, dict):
            for key, spec in fields.items():
                if key not in {"type", "required", "$schema"}:
                    result[key] = value(key, spec)
        elif isinstance(fields, list):
            for key in fields:
                if isinstance(key, str):
                    result[key] = value(key, {})
    if not (isinstance(contract, dict) and contract.get("additionalProperties") is False):
        extras = {"status": status, "statistics": str(analysis_dir / "statistics.json"),
                  "report": str(report_path), "figures": figure_paths, "cleaned_data": str(analysis_dir / "cleaned.csv"),
                  "audit": str(analysis_dir / "manifest.json"), "uncertainties": uncertainties,
                  "change_record": ["automatic five-stage pipeline with deterministic audit"]}
        for key, item in extras.items():
            result.setdefault(key, item)
    return result


def run_auto(args):
    root = Path(args.out).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    case_path = Path(args.case).resolve()
    case = read_json(case_path)
    case["_case_dir"] = str(case_path.parent)
    task_text = Path(args.task).read_text(encoding="utf-8-sig") if args.task and Path(args.task).is_file() else ""
    text = task_text + "\n" + json.dumps({k: v for k, v in case.items() if k != "_case_dir"}, ensure_ascii=False)
    candidates, errors = [], []
    for path, bonus in _auto_paths(case, text, args.work).items():
        tables = [(None, None)]
        if Path(path).suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            try:
                con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
                tables = [(name, None) for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                con.close()
            except sqlite3.Error as exc:
                errors.append(f"{path}: {exc}")
                continue
        for table, query in tables:
            try:
                raw, metadata = load_records(path, table, query)
                spec, plan = _auto_spec(raw, text, bonus)
                spec["input"].update({"table": table, "query": query})
                candidates.append({"path": path, "table": table, "raw_rows": len(raw), "spec": spec,
                                   "plan": plan, "metadata": metadata})
            except (PipelineError, OSError, ValueError, sqlite3.Error) as exc:
                errors.append(f"{path} {table or ''}: {exc}")
    candidates.sort(key=lambda c: (-c["plan"]["score"], c["path"], str(c["table"])))
    selection = [{"source": c["path"], "table": c["table"], "rows": c["raw_rows"], **c["plan"]} for c in candidates]
    write_json(root / "auto_selection.json", {"chosen": selection[0] if selection else None,
               "alternatives": selection[1:], "discovery_errors": errors})
    write_json(root / "result.json", _auto_result(case, root / "analysis", "partial", ["analysis has not completed"]))
    final_status, final_uncertainties, analysis_dir = "failed", list(errors), root / "analysis"
    for index, candidate in enumerate(candidates[:3], 1):
        analysis_dir = root / ("analysis" if index == 1 else f"analysis_fallback_{index}")
        spec_path = root / f"auto_spec_{index}.json"
        write_json(spec_path, candidate["spec"])
        ns = argparse.Namespace(input=candidate["path"], spec=str(spec_path), out=str(analysis_dir),
                                case=str(case_path), resume=False, task_type=candidate["plan"]["task_type"])
        try:
            execute(ns)
            audit_errors = audit(str(analysis_dir))
            result = read_json(analysis_dir / "result.json")
            final_status = "complete" if result.get("status") == "complete" and not audit_errors else "partial"
            final_uncertainties = result.get("uncertainties", []) + audit_errors
            write_json(root / "auto_spec.json", candidate["spec"])
            break
        except PipelineError as exc:
            final_uncertainties.append(f"{candidate['path']}: {exc}")
    else:
        analysis_dir = root / "analysis"
    result = _auto_result(case, analysis_dir, final_status, final_uncertainties,
                          None if candidates else "no readable tabular data found")
    write_json(root / "result.json", result)
    print(f"AUTO {final_status.upper()}: {root / 'result.json'}")
    return 0


def self_test():
    with tempfile.TemporaryDirectory(prefix="research-pipeline-selftest-") as tmp:
        root = Path(tmp)
        # Independent fixed Welch reference (A=[1,2,3], B=[4,5,8]); constants
        # come from the Welch-Satterthwaite equations and a t(0.975, df) table.
        reference = compare_groups([{"value": x, "group": g} for g, values in
                                    (("A", [1, 2, 3]), ("B", [4, 5, 8])) for x in values], "value", "group")
        ref_test = reference["test"]
        interval = ref_test["mean_difference_ci95_welch"]
        assert abs(ref_test["mean_difference"] + 3.666666666666667) < 1e-14
        assert abs(interval["df"] - 2.8764044943820224) < 1e-14
        assert abs(interval["critical_t"] - 3.2612224260627936) < 5e-12
        assert abs(interval["standard_error"] - math.sqrt(1.7777777777777777)) < 1e-14
        assert abs(interval["low"] + 8.014963234750391) < 1e-11
        assert abs(interval["high"] - 0.6816299014170575) < 1e-11
        assert abs(t_ppf(.975, 10) - 2.228138851986273) < 1e-12
        zero = compare_groups([{"value": 1, "group": "A"}, {"value": 1, "group": "A"},
                               {"value": 2, "group": "B"}, {"value": 2, "group": "B"}], "value", "group")
        assert zero["test"]["status"] == "not_estimable" and zero["test"]["reason"] == "zero standard error"
        assert "mean_difference_ci95_welch" not in zero["test"]
        rows = [{"id": str(i), "value": value, "class": group, "x": float(i)}
                for i, (value, group) in enumerate([(1, "A"), (2, "A"), (3, "A"), (4, "B"), (5, "B"), (8, "B")], 1)]
        rows.append(dict(rows[0]))
        spec = {"fields": {"id": "id", "value": {"source": "value", "type": "number"},
                            "class": {"source": "class", "type": "category"},
                            "x": {"source": "x", "type": "number"}},
                "cleaning": {"duplicates": {"keys": ["id"], "keep": "first"}},
                "statistics": {"numeric": ["value", "x"], "comparisons": [{"value": "value", "group": "class"}]},
                "charts": [{"type": "boxplot", "value": "value", "group": "class", "backend": "svg"},
                           {"type": "histogram", "value": "value", "backend": "svg"}]}
        spec_path = root / "spec.json"
        write_json(spec_path, spec)
        csv_path = root / "input.csv"
        write_csv(csv_path, rows)
        json_path = root / "input.json"
        write_json(json_path, rows)
        db_path = root / "input.sqlite"
        con = sqlite3.connect(db_path)
        con.execute("CREATE TABLE observations (id TEXT, value REAL, class TEXT, x REAL)")
        con.executemany("INSERT INTO observations VALUES (?,?,?,?)", [[r[k] for k in ("id", "value", "class", "x")] for r in rows])
        con.commit()
        con.close()
        # Positive: CSV / JSON / SQLite(auto-probed table) / SQLite explicit table / SQLite query.
        base = dict(spec)
        base["input"] = {}
        base_spec_path = root / "base-spec.json"
        write_json(base_spec_path, base)
        outputs = []
        for label in ("csv", "json"):
            out = run_and_audit(root, label, {"csv": csv_path, "json": json_path}[label], base_spec_path, "full")
            outputs.append(out)
        sqlite_auto = run_and_audit(root, "sqlite", db_path, base_spec_path, "full")
        snap = read_json(sqlite_auto / "import_snapshot.json")
        assert snap["input"]["table_auto_probed"] is True and snap["input"]["table"] == "observations"
        assert any(t["name"] == "observations" for t in snap["input"]["schema"]["tables"])
        table_spec = dict(spec)
        table_spec["input"] = {"table": "observations"}
        table_spec_path = root / "table-spec.json"
        write_json(table_spec_path, table_spec)
        query_spec = dict(spec)
        query_spec["input"] = {"query": "SELECT id, value, class, x FROM observations"}
        query_spec_path = root / "query-spec.json"
        write_json(query_spec_path, query_spec)
        for label, sp in (("sqlite-table", table_spec_path), ("sqlite-query", query_spec_path)):
            out = run_and_audit(root, label, db_path, sp, "full")
            outputs.append(out)
        stats0 = read_json(outputs[0] / "statistics.json")
        for out in outputs:
            stats = read_json(out / "statistics.json")
            assert stats["row_counts"]["retained_rows"] == 6
            assert abs(stats["descriptive"]["value"]["mean"] - 23/6) < 1e-12
            assert stats["comparisons"][0]["test"]["method"] == "Welch two-sided t-test"
            assert stats["comparisons"][0]["test"]["mean_difference_ci95_welch"]["confidence_level"] == .95
            assert "Welch 95% CI=" in (out / "report.md").read_text(encoding="utf-8")
            assert abs(stats["comparisons"][0]["test"]["p"] - 0.07414349300099184) < 1e-14
            assert abs(stats["comparisons"][0]["test"]["p"] - stats0["comparisons"][0]["test"]["p"]) < 1e-14
            assert stats["cleaning_summary"]["fields"]["value"]["missing_raw"] == 0
            assert (out / "figures" / "fig01_boxplot.svg").stat().st_size > 100
        # Scoped task types.
        clean_out = run_and_audit(root, "scope-clean", csv_path, base_spec_path, "clean")
        clean_stats = read_json(clean_out / "statistics.json")
        assert clean_stats["descriptive"] == {} and clean_stats["comparisons"] == []
        assert read_json(clean_out / "figures.json")["figures"] == []
        describe_out = run_and_audit(root, "scope-describe", csv_path, base_spec_path, "describe")
        describe_stats = read_json(describe_out / "statistics.json")
        assert describe_stats["descriptive"] and describe_stats["comparisons"] == []
        compare_out = run_and_audit(root, "scope-compare", csv_path, base_spec_path, "compare")
        assert read_json(compare_out / "statistics.json")["comparisons"][0]["test"]["status"] == "ok"
        no_comp_spec = dict(base)
        no_comp_spec["statistics"] = {"numeric": ["value"]}
        no_comp_spec_path = root / "no-comp-spec.json"
        write_json(no_comp_spec_path, no_comp_spec)
        expect_pipeline_failure(argparse.Namespace(input=str(csv_path), spec=str(no_comp_spec_path),
                                out=str(root / "no-comp-out"), case=None, resume=False, task_type="compare"),
                                "task_type=compare requires statistics.comparisons")
        assert read_json(root / "no-comp-out" / "result.json")["status"] == "partial"
        # Multi-table SQLite: ambiguity must be explicit; PK/FK must be recorded.
        multi_db = root / "multi.sqlite"
        con = sqlite3.connect(multi_db)
        con.execute("CREATE TABLE batches (batch_id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("CREATE TABLE measurements (id INTEGER PRIMARY KEY, batch_id INTEGER REFERENCES batches(batch_id), value REAL)")
        con.execute("INSERT INTO batches VALUES (1, 'A')")
        con.execute("INSERT INTO measurements VALUES (1, 1, 10.0)")
        con.commit()
        con.close()
        expect_pipeline_failure(argparse.Namespace(input=str(multi_db), spec=str(base_spec_path),
                                out=str(root / "multi-ambiguous"), case=None, resume=False, task_type="full"),
                                "multiple tables")
        assert read_json(root / "multi-ambiguous" / "result.json")["status"] == "partial"
        assert read_json(root / "multi-ambiguous" / "run_state.json")["failed_stage"] == "import"
        multi_spec = dict(spec)
        multi_spec["fields"] = {"id": "id", "value": {"source": "value", "type": "number"},
                                "batch_id": {"source": "batch_id", "type": "number"}}
        multi_spec["statistics"] = {"numeric": ["value"]}
        multi_spec["charts"] = [{"type": "histogram", "value": "value", "backend": "svg"}]
        multi_spec["input"] = {"table": "measurements"}
        multi_spec_path = root / "multi-spec.json"
        write_json(multi_spec_path, multi_spec)
        multi_out = run_and_audit(root, "multi-table", multi_db, multi_spec_path, "full")
        schema = read_json(multi_out / "import_snapshot.json")["input"]["schema"]
        meas = next(t for t in schema["tables"] if t["name"] == "measurements")
        assert any(col["name"] == "id" and col["pk"] == 1 for col in meas["columns"])
        assert any(fk["table"] == "batches" and fk["from"] == "batch_id" for fk in meas["foreign_keys"])
        assert (multi_out / "db_schema.json").is_file()
        # CJK captions and titles: real files must exist, with formats recorded.
        cjk_spec = dict(spec)
        cjk_spec["charts"] = [{"type": "boxplot", "value": "value", "group": "class",
                               "title": "各组测量值对比", "unit": "MPa", "backend": "auto"},
                              {"type": "histogram", "value": "value", "title": "测量值分布", "backend": "auto"}]
        cjk_spec_path = root / "cjk-spec.json"
        write_json(cjk_spec_path, cjk_spec)
        cjk_out = run_and_audit(root, "cjk", csv_path, cjk_spec_path, "full")
        fig_doc = read_json(cjk_out / "figures.json")
        for fig in fig_doc["figures"]:
            assert fig["caption"] and "图" in fig["caption"]
            for file_meta in fig["files"]:
                target = cjk_out / file_meta["path"]
                assert target.is_file() and target.stat().st_size > 100, target
            if "svg" in fig["formats"]:
                svg_bytes = (cjk_out / fig["files"][0]["path"]).read_bytes()
                assert "对比" in svg_bytes.decode("utf-8") or "分布" in svg_bytes.decode("utf-8")
            else:
                assert fig["formats"] == ["png", "pdf"]
        report = (cjk_out / "report.md").read_text(encoding="utf-8")
        assert fig_doc["figures"][0]["caption"] in report
        assert "图 1" in report
        # Auto-inferred fields when spec.fields is empty.
        infer_spec = {"cleaning": {"duplicates": {"keys": ["id"], "keep": "first"}},
                      "statistics": {"numeric": ["value"]}}
        infer_spec_path = root / "infer-spec.json"
        write_json(infer_spec_path, infer_spec)
        infer_out = run_and_audit(root, "infer", csv_path, infer_spec_path, "full")
        infer_mapping = read_json(infer_out / "field_mapping.json")["canonical_to_source"]
        assert infer_mapping["value"]["type"] == "number" and infer_mapping["value"].get("inferred")
        assert infer_mapping["id"]["type"] == "text"
        assert read_json(infer_out / "field_dictionary.json")["fields"]["value"]["inferred"]
        # Resume with a changed task_type must be refused (parameter hash in identity)
        # and must not mutate the previously completed run state.
        try:
            execute(argparse.Namespace(input=str(csv_path), spec=str(base_spec_path), out=str(compare_out),
                    case=None, resume=True, task_type="full"))
            raise AssertionError("task_type change was incorrectly resumed")
        except PipelineError as exc:
            assert "resume identity mismatch" in str(exc)
        assert read_json(compare_out / "run_state.json")["status"] == "complete"
        assert not audit(compare_out)
        # Tamper negatives: modified artifacts must break audit and safe resume.
        good = root / "csv"
        target = good / "cleaned.csv"
        original = target.read_bytes()
        target.write_bytes(original + b"tamper\n")
        assert audit(good), "tamper negative test was not detected"
        try:
            execute(argparse.Namespace(input=str(csv_path), spec=str(base_spec_path), out=str(good),
                    case=None, resume=True, task_type="full"))
            raise AssertionError("checkpoint tamper was incorrectly resumed")
        except PipelineError:
            assert "artifact mismatch" in read_json(good / "run_state.json")["error"]["message"]
        target.write_bytes(original)
        assert execute(argparse.Namespace(input=str(csv_path), spec=str(base_spec_path), out=str(good),
                       case=None, resume=True, task_type="full")) == 0
        assert not audit(good)
        # Even if an attacker updates manifest hashes, independent recomputation rejects stale science.
        stats_path, manifest_path = good / "statistics.json", good / "manifest.json"
        stats_original, manifest_original = stats_path.read_bytes(), manifest_path.read_bytes()
        stale = read_json(stats_path)
        stale["descriptive"]["value"]["mean"] += 1
        write_json(stats_path, stale)
        changed_manifest = read_json(manifest_path)
        changed_manifest["artifacts"]["statistics.json"]["sha256"] = digest_file(stats_path)
        write_json(manifest_path, changed_manifest)
        assert any("descriptive statistics are stale" in x for x in audit(good))
        stats_path.write_bytes(stats_original)
        manifest_path.write_bytes(manifest_original)
        assert not audit(good)
        # Synchronized tampering of figure caption + manifest hash is still rejected.
        fig_doc_path = good / "figures.json"
        fig_original, manifest_original = fig_doc_path.read_bytes(), manifest_path.read_bytes()
        tampered_figs = read_json(fig_doc_path)
        tampered_figs["figures"][0]["caption"] += " tampered"
        write_json(fig_doc_path, tampered_figs)
        changed_manifest = read_json(manifest_path)
        changed_manifest["artifacts"]["figures.json"]["sha256"] = digest_file(fig_doc_path)
        write_json(manifest_path, changed_manifest)
        assert any("caption is not the deterministic backfill" in x for x in audit(good))
        fig_doc_path.write_bytes(fig_original)
        manifest_path.write_bytes(manifest_original)
        assert not audit(good)
        # Report tampering breaks deterministic backfill.
        report_path = good / "report.md"
        report_original = report_path.read_bytes()
        report_path.write_bytes(report_original + b"tamper\n")
        assert any("report.md is not the deterministic backfill" in x for x in audit(good))
        report_path.write_bytes(report_original)
        assert not audit(good)
        # Missing column.
        bad_spec = dict(spec)
        bad_spec["fields"] = {"required": {"source": "does_not_exist", "type": "number"}}
        bad_path = root / "bad.json"
        write_json(bad_path, bad_spec)
        expect_pipeline_failure(argparse.Namespace(input=str(csv_path), spec=str(bad_path),
                                out=str(root / "badout"), case=None, resume=False, task_type="full"),
                                "is absent")
        assert read_json(root / "badout" / "result.json")["status"] == "partial"
        assert read_json(root / "badout" / "run_state.json")["failed_stage"] == "clean"
        # Malformed number.
        malformed = [dict(r) for r in rows]
        malformed[0]["value"] = "not-a-number"
        malformed_path = root / "malformed.csv"
        write_csv(malformed_path, malformed)
        expect_pipeline_failure(argparse.Namespace(input=str(malformed_path), spec=str(spec_path),
                                out=str(root / "badnum"), case=None, resume=False, task_type="full"),
                                "numeric parse failed")
        assert read_json(root / "badnum" / "run_state.json")["failed_stage"] == "clean"
        # Empty input.
        empty_path = root / "empty.json"
        write_json(empty_path, [])
        expect_pipeline_failure(argparse.Namespace(input=str(empty_path), spec=str(spec_path),
                                out=str(root / "emptyout"), case=None, resume=False, task_type="full"),
                                "zero records")
        assert read_json(root / "emptyout" / "result.json")["status"] == "partial"
        # Header-only CSV.
        header_only = root / "header-only.csv"
        header_only.write_text("id,value,class,x\n", encoding="utf-8")
        expect_pipeline_failure(argparse.Namespace(input=str(header_only), spec=str(spec_path),
                                out=str(root / "headerout"), case=None, resume=False, task_type="full"),
                                "zero records")
        # Bad encoding.
        bad_encoding = root / "bad-encoding.csv"
        bad_encoding.write_bytes(b"col\ncaf\xe9\n")
        expect_pipeline_failure(argparse.Namespace(input=str(bad_encoding), spec=str(base_spec_path),
                                out=str(root / "encodingout"), case=None, resume=False, task_type="full"),
                                "input decoding failed")
        assert read_json(root / "encodingout" / "run_state.json")["failed_stage"] == "import"
        # SQLite connection failure: file exists but is not a valid database.
        corrupt_db = root / "corrupt.sqlite"
        corrupt_db.write_bytes(b"this is not a sqlite database file at all")
        expect_pipeline_failure(argparse.Namespace(input=str(corrupt_db), spec=str(base_spec_path),
                                out=str(root / "sqlitefail"), case=None, resume=False, task_type="full"),
                                "not a database")
        assert read_json(root / "sqlitefail" / "run_state.json")["failed_stage"] == "import"
        assert read_json(root / "sqlitefail" / "result.json")["status"] == "partial"
        # Unreadable input file: explicit preflight partial.
        expect_pipeline_failure(argparse.Namespace(input=str(root / "missing.sqlite"), spec=str(base_spec_path),
                                out=str(root / "nofileout"), case=None, resume=False, task_type="full"),
                                "preflight failed")
        assert read_json(root / "nofileout" / "run_state.json")["failed_stage"] == "preflight"
        # All rows excluded.
        all_bad = [dict(r) for r in rows]
        for r in all_bad:
            r["value"] = "bad"
        all_bad_path = root / "all-bad.csv"
        write_csv(all_bad_path, all_bad)
        exclude_spec = {"fields": {"id": "id", "value": {"source": "value", "type": "number"}},
                        "cleaning": {"on_parse_error": "exclude"}}
        exclude_spec_path = root / "exclude-spec.json"
        write_json(exclude_spec_path, exclude_spec)
        expect_pipeline_failure(argparse.Namespace(input=str(all_bad_path), spec=str(exclude_spec_path),
                                out=str(root / "allexcluded"), case=None, resume=False, task_type="full"),
                                "all records were excluded")
        # Division-by-zero class: constant group yields not_estimable, an explicit honest partial.
        const_rows = [{"id": str(i), "value": v, "class": "A"} for i, v in enumerate([1.0, 2.0, 3.0, 4.0], 1)]
        const_path = root / "const.csv"
        write_csv(const_path, const_rows)
        const_spec = {"fields": {"id": "id", "value": {"source": "value", "type": "number"},
                                 "class": {"source": "class", "type": "category"}},
                      "statistics": {"numeric": ["value"], "comparisons": [{"value": "value", "group": "class"}]},
                      "charts": [{"type": "boxplot", "value": "value", "group": "class", "backend": "svg"}]}
        const_spec_path = root / "const-spec.json"
        write_json(const_spec_path, const_spec)
        const_out = run_and_audit(root, "constant-group", const_path, const_spec_path, "full")
        const_stats = read_json(const_out / "statistics.json")
        assert const_stats["comparisons"][0]["test"]["status"] == "not_estimable"
        assert read_json(const_out / "run_state.json")["status"] == "complete"
        assert read_json(const_out / "result.json")["status"] == "partial"
        assert any("not_estimable" in u for u in read_json(const_out / "result.json")["uncertainties"])
        # Unreadable spec -> explicit preflight partial.
        expect_pipeline_failure(argparse.Namespace(input=str(csv_path), spec=str(root / "no-such-spec.json"),
                                out=str(root / "preflightout"), case=None, resume=False, task_type="full"),
                                "preflight failed")
        assert read_json(root / "preflightout" / "run_state.json")["failed_stage"] == "preflight"
        # Unknown task type is a CLI usage error.
        try:
            main(["run", "--input", str(csv_path), "--spec", str(spec_path), "--out", str(root / "bogus-task"),
                  "--task-type", "bogus"])
            raise AssertionError("bogus task type was accepted")
        except SystemExit as exc:
            assert exc.code == 2
        # Case-driven auto mode: explicit source wins over other test artifacts.
        auto_case = root / "auto_case.json"
        auto_task = root / "auto_task.md"
        auto_out = root / "auto_output"
        auto_case.write_text(json.dumps({"case_id": "auto-pipeline", "files": [str(csv_path)],
            "output_contract": {"type": "object", "required": ["case_id", "statistics", "report", "figures", "status"],
            "properties": {"case_id": {"type": "string"}, "statistics": {"type": "object"},
            "report": {"type": "string"}, "figures": {"type": "array"}, "status": {"type": "string"}}}}), encoding="utf-8")
        auto_task.write_text("Compare value across class groups; retain the full reproducible pipeline.", encoding="utf-8")
        assert main(["--case", str(auto_case), "--task", str(auto_task), "--work", str(root), "--out", str(auto_out)]) == 0
        auto_result = read_json(auto_out / "result.json")
        assert auto_result["case_id"] == "auto-pipeline" and auto_result["status"] in {"complete", "partial"}
        assert isinstance(auto_result["statistics"], dict) and isinstance(auto_result["figures"], list)
        assert (auto_out / "analysis" / "report.md").is_file()
        assert read_json(auto_out / "auto_selection.json")["chosen"]["comparison"] == {"value": "value", "group": "class"}
        import verify_contract
        contract_errors = verify_contract.verify(read_json(auto_case), auto_result)
        assert not contract_errors, contract_errors
    print("research_pipeline self-test: PASS (CSV/JSON/SQLite auto-probe+table+query, PK/FK schema, scoped task types, "
          "CJK captions, PNG/PDF/SVG formats, field inference, resume identity, stale-stats/caption/report/tamper "
          "negatives, empty/header-only/bad-encoding/missing-column/SQLite-failure/all-excluded/constant-group/preflight negatives)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  python research_pipeline.py run --input data.csv --spec spec.json --task-type full --case case.json --out /app/work/run\n"
               "  python research_pipeline.py run --input data.sqlite --spec spec.json --task-type compare --case case.json --out /app/work/run\n"
               "  python research_pipeline.py run --input data.csv --spec spec.json --task-type clean --out /app/work/run\n"
               "  python research_pipeline.py run --input data.csv --spec spec.json --out /app/work/run --resume\n"
               "  python research_pipeline.py audit --out /app/work/run\n"
               "  python research_pipeline.py --self-test --version --help\n"
               "  python verify_contract.py --case /input/case.json --result /app/output/result.json --self-test --help")
    parser.add_argument("--self-test", action="store_true", help="run positive and negative tests in a temporary directory")
    parser.add_argument("--case", help="auto mode: case.json; requires --task, --work and --out")
    parser.add_argument("--task", help="auto mode: task.md used to infer fields, comparisons and charts")
    parser.add_argument("--work", help="auto mode: working directory scanned together with /input and the case directory")
    parser.add_argument("--out", help="auto mode: final output directory, including result.json and analysis/")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="execute or checkpoint-resume an analysis")
    run.add_argument("--input", required=True, help="CSV/TSV/JSON or SQLite file")
    run.add_argument("--spec", required=True, help="UTF-8 JSON mapping/rules/statistics/charts specification")
    run.add_argument("--case", help="optional case.json used to copy case_id into partial/final result")
    run.add_argument("--out", required=True, help="new/empty output directory, or prior run with --resume")
    run.add_argument("--task-type", choices=TASK_TYPES, default="full",
                     help="full: clean+describe+infer+figures+report; compare: requires statistics.comparisons; "
                          "describe: descriptive statistics only; clean: cleaning ledger and field dictionary only")
    run.add_argument("--resume", action="store_true", help="resume only if input/spec/script/case/task_type hashes match")
    check = sub.add_parser("audit", help="verify manifest, checkpoint artifacts, figures, cleaning summary and statistics")
    check.add_argument("--out", required=True, help="output directory produced by a run command")
    args = parser.parse_args(argv)
    if args.self_test:
        if args.command:
            parser.error("--self-test cannot be combined with a command")
        return self_test()
    if args.case and not args.command:
        if not args.task or not args.work or not args.out:
            parser.error("auto mode requires --case, --task, --work and --out")
        return run_auto(args)
    if not args.command:
        parser.print_help()
        return 2
    try:
        if args.command == "run":
            return execute(args)
        errors = audit(args.out)
        if errors:
            print("AUDIT FAIL", file=sys.stderr)
            for error in errors:
                print("- " + error, file=sys.stderr)
            return 1
        print("AUDIT PASS: identities, manifest, five checkpoints, figure sources, cleaning summary, recomputed statistics and report backfill")
        return 0
    except PipelineError as exc:
        print("PIPELINE ERROR: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
