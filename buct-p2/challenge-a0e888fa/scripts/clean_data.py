#!/usr/bin/env python3
"""Deterministic, workorder-led cleaning for published aggregate tables.

Standard library only. Source values are never statistically imputed.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path, PurePath

VERSION = "2.2.1"
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FILES = 256
MAX_ROWS = 250000
TABLE_EXTENSIONS = {".csv", ".tsv", ".txt", ".json", ".jsonl"}
DOC_EXTENSIONS = {".md", ".json", ".txt", ".yaml", ".yml"}
CONFIG_WORDS = ("workorder", "work_order", "dictionary", "schema", "rules", "rule", "工单", "字典", "规则")
MISSING_ACTIONS = {"blank", "missing", "set_missing", "clear", "empty", "置空", "置为空", "设为缺失", "转为缺失", "置缺失", "缺失"}
RANGE_EXCLUDE = {"exclude", "drop", "remove", "quarantine", "剔除", "删除", "排除", "隔离"}
KEEP_WORDS = {"keep", "retain", "flag", "mark", "保留", "标记", "保留并标记", "标记保留", "仅标记"}
VALUE_COLUMNS = {"value", "result", "measurement", "measurement_value", "observed_value", "reading", "数值", "测定值", "测量值", "结果"}
METRIC_COLUMNS = {"metric", "indicator", "parameter", "analyte", "item", "test_item", "指标", "项目", "参数", "检测项目"}
UNIT_COLUMNS = {"unit", "units", "source_unit", "单位", "原始单位"}

# Exact factors to mg/L. No molar conversion is guessed without chemistry metadata.
CONCENTRATION = {
    "mg/l": Decimal("1"), "ug/ml": Decimal("1"), "μg/ml": Decimal("1"),
    "µg/ml": Decimal("1"), "g/l": Decimal("1000"), "mg/ml": Decimal("1000"),
    "ng/ml": Decimal("0.001"), "ug/l": Decimal("0.001"), "μg/l": Decimal("0.001"),
    "ng/l": Decimal("0.000001"), "pg/ml": Decimal("0.000001"),
    "mg/dl": Decimal("10"), "ug/dl": Decimal("0.01"), "ng/dl": Decimal("0.0001"),
    "g/ml": Decimal("1000000"),
}
DIMENSIONLESS = {"": Decimal("1"), "1": Decimal("1"), "ph": Decimal("1"),
                 "mg/l": Decimal("1"), "ug/ml": Decimal("1")}


def norm(value) -> str:
    s = unicodedata.normalize("NFKC", "" if value is None else str(value))
    return re.sub(r"\s+", " ", s).strip().casefold()


def key_norm(value) -> str:
    return re.sub(r"[^0-9a-z_\u4e00-\u9fff]+", "_", norm(value)).strip("_")


def unit_norm(value) -> str:
    s = norm(value).replace("μ", "u").replace("µ", "u").replace("／", "/")
    s = s.replace("·", "").replace(" ", "")
    s = re.sub(r"(?:milli|micro|nano|pico)?grams?", lambda m: {"milligram": "mg", "milligrams": "mg", "microgram": "ug", "micrograms": "ug", "nanogram": "ng", "nanograms": "ng", "picogram": "pg", "picograms": "pg", "gram": "g", "grams": "g"}.get(m.group(0), m.group(0)), s)
    s = s.replace("liter", "l").replace("litre", "l").replace("deciliter", "dl").replace("decilitre", "dl")
    s = s.replace(".", "")
    aliases = {"mgl-1": "mg/l", "ugml-1": "ug/ml", "ugl-1": "ug/l", "ngml-1": "ng/ml", "ngl-1": "ng/l",
               "gl-1": "g/l", "mgml-1": "mg/ml", "mgdl-1": "mg/dl", "pgml-1": "pg/ml"}
    return aliases.get(s, s)


def json_text(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def atomic_json(path: Path, obj) -> None:
    atomic_text(path, json_text(obj))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def decimal_text(value: Decimal) -> str:
    if value == 0:
        return "0"
    s = format(value.normalize(), "f")
    return s


def parse_decimal(value):
    if isinstance(value, bool) or value is None:
        raise InvalidOperation("not numeric")
    s = unicodedata.normalize("NFKC", str(value)).strip().replace("−", "-").replace("–", "-")
    s = re.sub(r"\s+", "", s)
    if not s:
        raise InvalidOperation("empty")
    if "," in s:
        if not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?\d+)?", s):
            raise InvalidOperation("ambiguous comma")
        s = s.replace(",", "")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", s):
        raise InvalidOperation("not a plain decimal")
    return Decimal(s)


def conversion_factor(source, target, explicit=None):
    if explicit not in (None, ""):
        return parse_decimal(explicit), "workorder_explicit_factor"
    src, dst = unit_norm(source), unit_norm(target)
    if src == dst:
        return Decimal("1"), "same_unit"
    if src in CONCENTRATION and dst in CONCENTRATION:
        return CONCENTRATION[src] / CONCENTRATION[dst], "exact_mass_concentration_identity"
    if src in {"ph", ""} and dst in {"ph", ""}:
        return Decimal("1"), "dimensionless_identity"
    raise ValueError(f"No safe conversion for {source!r} -> {target!r}; explicit dimensionally valid factor required")


def convert_decimal(value, source, target, explicit=None):
    number = parse_decimal(value)
    factor, basis = conversion_factor(source, target, explicit)
    with localcontext() as ctx:
        ctx.prec = max(50, len(number.as_tuple().digits) + len(factor.as_tuple().digits) + 12)
        result = number * factor
    return decimal_text(result), factor, basis


def split_header_unit(column):
    m = re.match(r"^(.*?)\s*[\(\[【]([^)\]】]+)[)\]】]\s*$", str(column).strip())
    return (m.group(1).strip(), m.group(2).strip()) if m else (str(column).strip(), "")


def deep_items(obj, path="$"):
    if isinstance(obj, dict):
        yield path, obj
        for k, v in obj.items():
            yield from deep_items(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from deep_items(v, f"{path}[{i}]")


def pick(d, names, default=None):
    wanted = {key_norm(x) for x in names}
    for k, v in d.items():
        if key_norm(k) in wanted:
            return v
    return default


def as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        return [x.strip() for x in re.split(r"[,，;；|]", value) if x.strip()]
    return [value]


def find_case_id(case):
    if isinstance(case, dict):
        for key in ("case_id", "caseId"):
            if case.get(key) not in (None, ""):
                return str(case[key])
        for wrapper in ("case", "payload", "input", "instance", "data"):
            child = case.get(wrapper)
            if isinstance(child, dict):
                found = find_case_id(child)
                if found:
                    return found
        for key, child in case.items():
            if key != "output_contract" and isinstance(child, dict):
                found = find_case_id(child)
                if found:
                    return found
        contract = find_contract(case)
        if isinstance(contract, dict):
            value = pick(contract, ("case_id", "caseId"))
            if isinstance(value, (str, int)) and str(value):
                return str(value)
    return ""


def find_contract(case):
    if not isinstance(case, dict):
        return {}
    if "output_contract" in case:
        return case["output_contract"]
    for wrapper in ("case", "payload", "instance", "task", "data", "input"):
        if isinstance(case.get(wrapper), dict) and "output_contract" in case[wrapper]:
            return case[wrapper]["output_contract"]
    for key, child in case.items():
        if key != "output_contract" and isinstance(child, dict):
            found = find_contract(child)
            if found:
                return found
    return {}


def config_role(path: Path, hint="") -> bool:
    text = (path.name + " " + hint).casefold()
    return any(word in text for word in CONFIG_WORDS)


def safe_within(path: Path, roots):
    try:
        resolved = path.resolve()
        return any(resolved == root or root in resolved.parents for root in roots)
    except (OSError, RuntimeError):
        return False


def discover_files(case_path, task_path, work, out_dir, case):
    """Discover only bounded input roots; output and generated work are pruned."""
    out = out_dir.resolve()
    roots = []
    for root in (case_path.parent, Path("/input"), work):
        try:
            r = root.resolve()
            if r.exists() and r.is_dir() and r != out and out not in r.parents and r not in roots:
                roots.append(r)
        except OSError:
            pass
    found, hints = {}, {}
    for root in roots:
        for base, dirs, files in os.walk(root, followlinks=False):
            base_path = Path(base)
            kept = []
            for d in dirs:
                p = base_path / d
                try:
                    rp = p.resolve()
                    generated_snapshot = base_path.resolve() == work.resolve() and d == "input_snapshot"
                    if rp != out and out not in rp.parents and not generated_snapshot and not p.is_symlink():
                        kept.append(d)
                except OSError:
                    pass
            dirs[:] = kept
            for name in files:
                p = base_path / name
                try:
                    rp = p.resolve()
                    if rp in (case_path.resolve(), task_path.resolve()) or rp == out or out in rp.parents:
                        continue
                    in_generated_work = safe_within(rp, [work.resolve()]) and not safe_within(rp, [case_path.parent.resolve(), Path("/input").resolve()])
                    if in_generated_work and (name in {"run_summary.json", "verification.json", "driver_traceback.log"} or (p.suffix.casefold() in {".json", ".jsonl"} and not config_role(p))):
                        # Arbitrary work JSON is often a prior verification/log. Explicit case references are added later.
                        continue
                    if p.suffix.casefold() not in TABLE_EXTENSIONS | DOC_EXTENSIONS:
                        continue
                    if p.stat().st_size > MAX_FILE_BYTES:
                        continue
                    found[str(rp)] = rp
                except OSError:
                    continue
                if len(found) >= MAX_FILES:
                    break
            if len(found) >= MAX_FILES:
                break
    # Explicit case references take precedence and supply role hints, but remain sandboxed.
    for path, obj in deep_items(case):
        if not isinstance(obj, dict):
            continue
        for k, v in obj.items():
            if isinstance(v, str) and ("file" in key_norm(k) or "path" in key_norm(k)):
                candidate = Path(v)
                options = [candidate] if candidate.is_absolute() else [case_path.parent / candidate, Path("/input") / candidate, work / candidate]
                for p in options:
                    try:
                        rp = p.resolve()
                        if rp.exists() and rp.is_file() and safe_within(rp, roots) and rp != out and out not in rp.parents:
                            found[str(rp)] = rp
                            hints[str(rp)] = f"{path}.{k}"
                            break
                    except OSError:
                        pass
    return sorted(found.values(), key=lambda p: str(p)), hints, roots


def encoding_score(text):
    """Score plausibility, never correctness; ambiguous decodes require review."""
    cjk = sum("\u4e00" <= c <= "\u9fff" for c in text)
    latin = sum("a" <= c.casefold() <= "z" for c in text)
    accented_latin = sum(c in "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞßàáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ" for c in text)
    mojibake = sum(c in "ÃÂ¿½" for c in text)
    controls = sum(ord(c) < 32 and c not in "\t\r\n" for c in text)
    return latin + 2 * cjk + 3 * accented_latin - 2 * mojibake - 12 * controls - 20 * text.count("\ufffd")


def decode_bytes(data: bytes):
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig", []
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return data.decode("utf-32"), "utf-32", []
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16", []
    if len(data) > 4:
        if data[0:4:2] == b"\x00\x00" or data[1:4:2] == b"\x00\x00":
            encodings = ("utf-16-be", "utf-16-le") if data[0:4:2] == b"\x00\x00" else ("utf-16-le", "utf-16-be")
            for enc in encodings:
                try:
                    text = data.decode(enc)
                    if text.count("\x00") <= max(1, len(text) // 100):
                        return text, enc, ["NUL-pattern encoding detection; BOM absent"]
                except UnicodeDecodeError:
                    pass
    errors = []
    try:
        text = data.decode("utf-8")
        controls = sum(ord(c) < 32 and c not in "\r\n\t" for c in text)
        if controls <= max(2, len(text) // 1000):
            # Strict UTF-8 is strong evidence. Identical ASCII decodes under
            # legacy codecs are not encoding ambiguity.
            return text, "utf-8", []
        errors.append("utf-8: excess controls")
    except (UnicodeDecodeError, UnicodeError) as exc:
        errors.append(f"utf-8: {exc.__class__.__name__}")

    candidates = []
    for enc in ("gb18030", "big5", "cp1252"):
        try:
            text = data.decode(enc)
            controls = sum(ord(c) < 32 and c not in "\r\n\t" for c in text)
            if controls > max(2, len(text) // 1000) or "\ufffd" in text:
                raise UnicodeError("excess controls or replacement characters")
            if all(text != old_text for _, old_text, _ in candidates):
                candidates.append((enc, text, encoding_score(text)))
        except (UnicodeDecodeError, UnicodeError) as exc:
            errors.append(f"{enc}: {exc.__class__.__name__}")
    if candidates:
        best = max(enumerate(candidates), key=lambda item: (item[1][2], -item[0]))[1]
        warnings = list(errors)
        if len(candidates) > 1:
            scores = ", ".join(f"{enc}={score}" for enc, _, score in candidates)
            warnings.append(f"AMBIGUOUS_ENCODING: multiple distinct plausible decodes ({scores}); provisional={best[0]}; original bytes preserved; manual review required")
            return best[1], "ambiguous:" + best[0], warnings
        return best[1], best[0], warnings
    return data.decode("utf-8", errors="replace"), "utf-8-replace", errors + ["LOSSY_DECODE: original bytes preserved; manual review required"]


def detect_delimiter(text):
    sample = text[:131072]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
        return dialect.delimiter
    except csv.Error:
        pass
    lines = [line for line in sample.splitlines() if line.strip()][:100]
    scores = []
    for delim in ",\t;|":
        counts = [line.count(delim) for line in lines]
        positive = [n for n in counts if n]
        if positive:
            mode = Counter(positive).most_common(1)[0]
            scores.append((mode[1] * mode[0], mode[1], mode[0], delim))
    return max(scores)[-1] if scores and max(scores)[1] >= 2 else ","


def text_score(s):
    cjk = sum("\u4e00" <= c <= "\u9fff" for c in s)
    bad = sum(c in "ÃÂæçåäèéï¿½" for c in s)
    controls = sum(ord(c) < 32 and c not in "\t\r\n" for c in s)
    return cjk * 4 - bad * 2 - controls * 8


def repair_mojibake(value):
    s = str(value)
    if not s or not any(ord(c) > 127 for c in s):
        return s
    candidates = []
    for enc in ("latin1", "cp1252", "gb18030"):
        try:
            fixed = s.encode(enc).decode("utf-8")
            if fixed != s:
                candidates.append(fixed)
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    if not candidates:
        return s
    best = max(candidates, key=text_score)
    return best if text_score(best) > text_score(s) + 3 else s


def markdown_tables(text):
    lines = text.splitlines()
    tables, i = [], 0
    while i + 1 < len(lines):
        if "|" in lines[i] and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1]) and "|" in lines[i + 1]:
            headers = [x.strip() for x in lines[i].strip().strip("|").split("|")]
            rows, i = [], i + 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                vals = [x.strip() for x in lines[i].strip().strip("|").split("|")]
                if len(vals) == len(headers):
                    rows.append(dict(zip(headers, vals)))
                i += 1
            if rows:
                tables.append(rows)
        else:
            i += 1
    return tables


def parse_json_or_jsonl(path, text):
    if path.suffix.casefold() == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        return rows, []
    try:
        return json.loads(text), []
    except json.JSONDecodeError as exc:
        return None, [f"JSON parse failed: {exc}"]


def new_rule(name, source):
    return {"name": str(name), "aliases": {norm(name), norm(split_header_unit(name)[0])},
            "target_unit": "", "source_unit": "", "factor": None, "factors": {},
            "min": None, "max": None, "range_action": "flag", "missing_sentinels": set(),
            "missing_action": "blank", "rename": "", "source": source,
            "sources": [source] if source else [], "decimal_places": None}


def action_norm(value, default=""):
    if isinstance(value, bool):
        return "flag" if value else "keep"
    s = norm(value).replace(" ", "_")
    aliases = {"set-null": "blank", "set_null": "blank", "null": "blank",
               "convert": "convert_unit", "unit_conversion": "convert_unit", "单位换算": "convert_unit", "单位转换": "convert_unit",
               "dedup": "deduplicate", "de_duplicate": "deduplicate", "去重": "deduplicate", "重复记录处理": "deduplicate",
               "validate_range": "range_check", "qc": "range_check", "范围检查": "range_check", "异常值处理": "range_check",
               "handle_missing": "missing", "缺失处理": "missing", "缺失值处理": "missing",
               "保留第一条": "keep_first", "保留最后一条": "keep_last", "保留最完整": "keep_most_complete", "人工复核": "manual_review"}
    return aliases.get(s, s or default)


def parse_range(value):
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return value[0], value[1]
    if isinstance(value, dict):
        return pick(value, ("min", "lower", "minimum")), pick(value, ("max", "upper", "maximum"))
    if isinstance(value, str):
        nums = re.findall(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value)
        if len(nums) >= 2:
            return nums[0], nums[1]
    return None, None


def parse_natural_sentinels(line, source, line_no):
    """Parse only a complete, explicitly labelled sentinel-list clause."""
    tail = re.split(r"[:：=]", line, maxsplit=1)
    if len(tail) != 2:
        return [], f"Ambiguous natural-language missing-sentinel declaration at {source}:line {line_no}: missing ':' or '='; no sentinels imported"
    rest = tail[1].strip()
    # A new sentence/semicolon or a labelled range clause is outside the list.
    boundary = re.search(
        r"[;；。]|\.\s+(?=\S)|[,，]\s*(?=(?:valid\s*range|reference\s*range|range|qc\s*range|有效范围|参考范围|范围|缺失处理)(?:\s|[:=：]|$))",
        rest, re.I)
    clause = rest[:boundary.start()].strip() if boundary else rest
    token = r"(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)|NA|N/A|null|NaN|None)"
    if not clause or not re.fullmatch(rf"\s*{token}(?:\s*[,，|]\s*{token})*\s*", clause, re.I):
        return [], f"Ambiguous natural-language missing-sentinel list at {source}:line {line_no}: {rest!r}; no sentinels imported and no values modified by this declaration"
    values = [part.strip() for part in re.split(r"[,，|]", clause) if part.strip()]
    return values, ""


def extract_config(objects, texts):
    rules, config = {}, {"business_keys": [], "deduplicate": False, "duplicate_action": "flag",
                         "keep": "first", "conflict_resolution": "", "global_sentinels": set(),
                         "global_sentinel_sources": [], "steps": [], "issues": [], "sources": []}
    rule_keys = {"field", "column", "metric", "parameter", "analyte", "indicator", "name", "字段", "字段名", "指标", "指标名", "项目"}
    control_keys = {"target_unit", "output_unit", "standard_unit", "to_unit", "source_unit", "from_unit", "conversion_factor", "factor", "min", "max", "minimum", "maximum", "valid_range", "range", "qc_range", "missing_values", "missing_sentinels", "missing_tokens", "missing_markers", "sentinels", "range_action", "qc_action", "invalid_action", "目标单位", "原始单位", "换算系数", "下限", "上限", "缺失值", "缺失编码"}

    def get_rule(name, source):
        aliases = {norm(name), norm(split_header_unit(name)[0])}
        found = None
        for rule in rules.values():
            if rule["aliases"] & aliases:
                found = rule
                break
        if not found:
            found = new_rule(name, source)
            rules[str(name)] = found
        found["aliases"].update(a for a in aliases if a)
        if source and source not in found["sources"]:
            found["sources"].append(source)
        return found

    def visit(obj, path):
        if isinstance(obj, list):
            for i, item in enumerate(obj):
                visit(item, f"{path}[{i}]")
            return
        if not isinstance(obj, dict):
            return
        keys = {key_norm(k) for k in obj}
        name = pick(obj, rule_keys)
        if name not in (None, "") and keys & {key_norm(x) for x in control_keys}:
            rule = get_rule(name, path)
            config["sources"].append(path)
            target = pick(obj, ("target_unit", "output_unit", "standard_unit", "canonical_unit", "to_unit", "目标单位", "统一单位"))
            source_unit = pick(obj, ("source_unit", "input_unit", "from_unit", "original_unit", "原始单位"))
            if target in (None, "") and pick(obj, ("unit", "单位")) not in (None, "") and ("unit" in keys or "单位" in keys):
                target = pick(obj, ("unit", "单位"))
            if target not in (None, ""):
                rule["target_unit"] = str(target)
            if source_unit not in (None, ""):
                rule["source_unit"] = str(source_unit)
            factor = pick(obj, ("conversion_factor", "factor", "multiplier", "scale", "换算系数", "转换系数"))
            if factor not in (None, ""):
                try:
                    rule["factor"] = str(parse_decimal(factor))
                except InvalidOperation:
                    config["issues"].append(f"Invalid factor at {path}: {factor}")
            if source_unit and target:
                try:
                    f, _ = conversion_factor(source_unit, target, factor)
                    rule["factors"][unit_norm(source_unit)] = str(f)
                except (ValueError, InvalidOperation) as exc:
                    config["issues"].append(f"{path}: {exc}")
            lo = pick(obj, ("min", "minimum", "lower", "valid_min", "qc_min", "下限"))
            hi = pick(obj, ("max", "maximum", "upper", "valid_max", "qc_max", "上限"))
            rlo, rhi = parse_range(pick(obj, ("valid_range", "range", "qc_range", "有效范围", "参考范围")))
            rule["min"] = lo if lo is not None else (rule["min"] if rlo is None else rlo)
            rule["max"] = hi if hi is not None else (rule["max"] if rhi is None else rhi)
            action = pick(obj, ("out_of_range_action", "range_action", "invalid_action", "qc_action", "on_out_of_range", "异常处理", "超范围处理"))
            if action not in (None, ""):
                rule["range_action"] = action_norm(action, "flag")
            sent = pick(obj, ("missing_values", "missing_sentinels", "missing_tokens", "missing_markers", "null_tokens", "sentinels", "null_values", "缺失值", "缺失标记", "缺失编码"))
            rule["missing_sentinels"].update(str(x) for x in as_list(sent))
            ma = pick(obj, ("missing_action", "on_missing", "缺失处理"))
            if ma not in (None, ""):
                rule["missing_action"] = action_norm(ma, "blank")
            places = pick(obj, ("decimal_places", "output_decimals", "小数位"))
            if places not in (None, ""):
                try:
                    rule["decimal_places"] = int(places)
                except (ValueError, TypeError):
                    config["issues"].append(f"Invalid decimal_places at {path}")
            if action_norm(pick(obj, ("action", "操作"))) in {"rename", "重命名"}:
                rename = pick(obj, ("canonical_name", "output_name", "to", "target", "新字段名"))
                if rename:
                    rule["rename"] = str(rename)
        # Workorder conversion step can define a rule even without a dictionary entry.
        action = action_norm(pick(obj, ("action", "operation", "step", "操作", "动作")))
        if action:
            step = {"step_id": f"S{len(config['steps']) + 1:03d}", "action": action, "source": path,
                    "target": pick(obj, ("field", "column", "metric", "fields", "columns"))}
            if name not in (None, ""):
                step["rule_name"] = str(name)
            config["steps"].append(step)
            config["sources"].append(path)
            if action == "deduplicate":
                config["deduplicate"] = True
                config["duplicate_action"] = "deduplicate"
            if action in {"first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete"}:
                config["deduplicate"] = True
                config["duplicate_action"] = action
                config["keep"] = action.replace("keep_", "")
            if action in {"convert_unit", "range_check", "rename"} and name in (None, ""):
                config["issues"].append(f"Explicit {action} at {path} has no field/metric target; not executed")
            if action == "missing" and name in (None, ""):
                sent = pick(obj, ("sentinels", "values", "missing_values", "missing_tokens", "missing_markers", "缺失值", "缺失编码"))
                if sent is None:
                    config["issues"].append(f"Explicit missing step at {path} has neither a field target nor sentinel values; not executed")
                else:
                    config["global_sentinels"].update(str(x) for x in as_list(sent))
                    config["global_sentinel_sources"].append(path)
            if action in {"convert_unit", "range_check", "missing", "rename"} and name not in (None, ""):
                rule = get_rule(name, path)
                src = pick(obj, ("source_unit", "from_unit", "from", "原始单位"))
                dst = pick(obj, ("target_unit", "to_unit", "to", "目标单位"))
                fac = pick(obj, ("factor", "conversion_factor", "multiplier", "换算系数"))
                if src:
                    rule["source_unit"] = str(src)
                if dst:
                    rule["target_unit"] = str(dst)
                if fac not in (None, ""):
                    try:
                        rule["factor"] = str(parse_decimal(fac))
                        if src and dst:
                            rule["factors"][unit_norm(src)] = str(parse_decimal(fac))
                    except InvalidOperation:
                        config["issues"].append(f"Invalid factor at {path}")
                if action == "range_check":
                    lo = pick(obj, ("min", "lower", "minimum", "下限"))
                    hi = pick(obj, ("max", "upper", "maximum", "上限"))
                    rlo, rhi = parse_range(pick(obj, ("range", "valid_range", "范围")))
                    if lo is not None or rlo is not None:
                        rule["min"] = lo if lo is not None else rlo
                    if hi is not None or rhi is not None:
                        rule["max"] = hi if hi is not None else rhi
                    rule["range_action"] = action_norm(pick(obj, ("on_fail", "invalid_action", "range_action", "then", "超范围处理")), rule["range_action"])
                if action == "missing":
                    rule["missing_sentinels"].update(str(x) for x in as_list(pick(obj, ("sentinels", "values", "missing_values", "missing_tokens", "missing_markers", "缺失值", "缺失编码"))))
                    rule["missing_action"] = action_norm(pick(obj, ("on_missing", "missing_action", "then", "处理方式")), "blank")
                if action == "rename":
                    rule["rename"] = str(pick(obj, ("to", "output_name", "canonical_name", "新字段名"), ""))
            elif action not in {"deduplicate", "convert_unit", "range_check", "missing", "rename", "flag", "keep", "validate", "export", "report", "first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete"}:
                config["issues"].append(f"Unsupported explicit workorder action {action!r} at {path}; not executed")
        keys_value = pick(obj, ("business_key", "business_keys", "primary_key", "dedup_key", "dedup_keys", "duplicate_key", "unique_key", "业务主键", "主键", "去重键"))
        if keys_value not in (None, ""):
            config["sources"].append(path)
            for item in as_list(keys_value):
                if isinstance(item, str):
                    for part in re.split(r"\s*\+\s*", item):
                        if part and part not in config["business_keys"]:
                            config["business_keys"].append(part)
        dup = pick(obj, ("duplicate_action", "dedup_action", "on_duplicate", "duplicates", "duplicate_policy", "重复处理", "去重"))
        if isinstance(dup, dict):
            visit(dup, path + ".duplicates")
        elif dup not in (None, ""):
            config["sources"].append(path)
            if isinstance(dup, bool):
                config["deduplicate"] = dup
            else:
                da = action_norm(dup)
                config["duplicate_action"] = da
                config["deduplicate"] = da not in {"flag", "keep", "false", "none", "保留", "标记"}
                if da in {"first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete"}:
                    config["keep"] = da.replace("keep_", "")
        keep = pick(obj, ("keep", "keep_rule", "retain", "保留规则"))
        if isinstance(keep, str) and action_norm(keep) in {"first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete"}:
            config["sources"].append(path)
            config["keep"] = action_norm(keep).replace("keep_", "")
            config["deduplicate"] = True
        conflict = pick(obj, ("conflict_action", "on_conflict", "conflict_resolution", "duplicate_conflict_action", "冲突处理"))
        if conflict not in (None, ""):
            config["sources"].append(path)
            config["conflict_resolution"] = action_norm(conflict)
            if config["conflict_resolution"] in {"first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete", "deduplicate"}:
                config["deduplicate"] = True
                if config["conflict_resolution"] != "deduplicate":
                    config["keep"] = config["conflict_resolution"].replace("keep_", "")
        global_sent = pick(obj, ("null_sentinels", "global_missing_values"))
        if name in (None, ""):
            global_sent = pick(obj, ("missing_sentinels",), global_sent)
        if global_sent is not None:
            config["global_sentinels"].update(str(x) for x in as_list(global_sent))
            config["global_sentinel_sources"].append(path)
            config["sources"].append(path)
        for k, v in obj.items():
            # Do not reinterpret actual records as global workorders merely because they contain a value field.
            if isinstance(v, (dict, list)):
                visit(v, f"{path}.{k}")

    for source, obj in objects:
        visit(obj, source)
    for source, text in texts:
        # Structured JSON was visited above; never reinterpret its pretty-printed
        # keys, arrays, or subsequent fields as a natural-language clause.
        if Path(source).suffix.casefold() in {".json", ".jsonl"}:
            continue
        for i, table in enumerate(markdown_tables(text)):
            visit(table, f"{source}#markdown_table_{i + 1}")
        for line_no, line in enumerate(text.splitlines(), 1):
            if re.search(r"缺失(?:值|标记)|missing(?:_|\s)*(?:sentinel|value)", line, re.I):
                values, issue = parse_natural_sentinels(line, source, line_no)
                if issue:
                    config["issues"].append(issue)
                if values:
                    config["global_sentinels"].update(values)
                    config["global_sentinel_sources"].append(f"{source}:line {line_no}")
                    config["sources"].append(f"{source}:line {line_no}")
            m = re.search(r"(?:business\s*key|primary\s*key|dedup(?:licate)?\s*key|业务主键|去重键)\s*[:：=]\s*([A-Za-z0-9_,， +]+)", line, re.I)
            if m:
                config["sources"].append(f"{source}:line {line_no}")
                for item in re.split(r"[,，+ ]+", m.group(1).strip()):
                    if item and item not in config["business_keys"]:
                        config["business_keys"].append(item)
    config["sources"] = sorted(set(config["sources"]))
    config["global_sentinel_sources"] = sorted(set(config["global_sentinel_sources"]))
    return list(rules.values()), config


def serializable_rule(rule):
    out = dict(rule)
    out["aliases"] = sorted(out["aliases"])
    out["missing_sentinels"] = sorted(out["missing_sentinels"])
    return out


def read_table(path, encoding=None, delimiter=None):
    data = path.read_bytes()
    if encoding:
        text, detected, warnings = data.decode(encoding), str(encoding), ["Explicit caller-supplied encoding"]
    else:
        text, detected, warnings = decode_bytes(data)
    ambiguous = detected.startswith("ambiguous:") or detected == "utf-8-replace"
    repair_value = (lambda value: str(value)) if ambiguous else repair_mojibake
    delim = delimiter or detect_delimiter(text)
    import io
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    try:
        raw_headers = next(reader)
    except StopIteration:
        raise ValueError("empty file")
    if not raw_headers or all(not x.strip() for x in raw_headers):
        raise ValueError("empty header")
    if len(raw_headers) < 2:
        raise ValueError("not enough columns for a delimited table")
    headers, repaired_headers, header_changes = [], [], []
    seen = Counter()
    for i, raw in enumerate(raw_headers):
        fixed = repair_value(raw).strip().lstrip("\ufeff") or f"column_{i + 1}"
        repaired_headers.append(fixed)
        seen[fixed] += 1
        header = fixed if seen[fixed] == 1 else f"{fixed}__{seen[fixed]}"
        headers.append(header)
        if raw != fixed or raw in headers[:i]:
            header_changes.append((i, raw, header))
    rows, structural = [], []
    for values in reader:
        if not values or all(v == "" for v in values):
            continue
        source_row = reader.line_num
        if len(rows) >= MAX_ROWS:
            structural.append(f"row cap {MAX_ROWS} reached; remaining rows not processed")
            break
        vals = list(values)
        if len(vals) < len(headers):
            structural.append(f"line {source_row}: {len(headers) - len(vals)} missing trailing cells padded")
            vals += [""] * (len(headers) - len(vals))
        overflow = []
        if len(vals) > len(headers):
            overflow = vals[len(headers):]
            structural.append(f"line {source_row}: {len(overflow)} overflow cells retained in __overflow")
            vals = vals[:len(headers)]
        raw = {h: vals[i] for i, h in enumerate(headers)}
        if overflow:
            raw["__overflow"] = json.dumps(overflow, ensure_ascii=False)
        rows.append({"raw": raw, "values": {k: repair_value(v) for k, v in raw.items()},
                     "source_row": source_row, "active": True, "qc": set(), "key": ""})
    if any("__overflow" in row["raw"] for row in rows):
        headers.append("__overflow")
        for row in rows:
            row["raw"].setdefault("__overflow", "")
            row["values"].setdefault("__overflow", "")
    return {"name": path.stem, "path": str(path), "headers": headers, "raw_headers": raw_headers,
            "repaired_headers": repaired_headers, "header_changes": header_changes, "rows": rows,
            "encoding": detected, "delimiter": delim, "decode_warnings": warnings,
            "structural_issues": structural, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def embedded_tables(case):
    tables = []
    table_keys = {"rows", "records", "table", "table_data", "tabular_data", "data"}
    for path, obj in deep_items(case):
        if not isinstance(obj, dict):
            continue
        for k, v in obj.items():
            if key_norm(k) not in table_keys or not isinstance(v, list) or not v:
                continue
            if not all(isinstance(x, dict) for x in v):
                continue
            # Rule/dictionary lists are configuration, not measurements.
            if any(pick(x, ("target_unit", "conversion_factor", "valid_range", "missing_sentinels")) is not None for x in v):
                continue
            headers = []
            for row in v:
                for h in row:
                    if str(h) not in headers:
                        headers.append(str(h))
            if len(headers) < 2:
                continue
            rows = []
            for i, row in enumerate(v, 1):
                raw = {h: "" if row.get(h) is None else str(row.get(h, "")) for h in headers}
                rows.append({"raw": raw, "values": dict(raw), "source_row": i, "active": True, "qc": set(), "key": ""})
            tables.append({"name": "case_" + re.sub(r"\W+", "_", k), "path": f"case.json#{path}.{k}",
                           "headers": headers, "raw_headers": headers, "repaired_headers": headers,
                           "header_changes": [], "rows": rows, "encoding": "json-unicode", "delimiter": "json",
                           "decode_warnings": [], "structural_issues": [], "sha256": "", "bytes": 0})
    return tables


def match_rule(column, row, rules):
    base, header_unit = split_header_unit(column)
    candidates = {norm(column), norm(base)}
    for rule in rules:
        if candidates & rule["aliases"]:
            return rule, header_unit
    # Long-format aggregate table: value + metric + unit columns.
    if norm(base) in {norm(x) for x in VALUE_COLUMNS}:
        metric_col = next((c for c in row["values"] if norm(split_header_unit(c)[0]) in {norm(x) for x in METRIC_COLUMNS}), None)
        if metric_col:
            metric = norm(row["values"].get(metric_col, ""))
            for rule in rules:
                if metric in rule["aliases"]:
                    return rule, header_unit
    return None, header_unit


def resolve_column(name, headers):
    for h in headers:
        if h == name or norm(h) == norm(name) or norm(split_header_unit(h)[0]) == norm(name):
            return h
    return None


def sentinel_match(value, sentinels):
    stripped = unicodedata.normalize("NFKC", str(value)).strip()
    for sentinel in sentinels:
        if stripped.casefold() == str(sentinel).strip().casefold():
            return True
        try:
            if parse_decimal(stripped) == parse_decimal(sentinel):
                return True
        except InvalidOperation:
            pass
    return False


def add_event(events, table, row, column, original, before, after, action, category, reason, rule_source="", source_unit="", target_unit="", factor=""):
    events.append({"table": table["name"], "source_file": table["path"], "source_row": row["source_row"],
                   "business_key": row.get("key", ""), "column": column, "original_value": original,
                   "before_value": before, "cleaned_value": after, "action": action, "category": category,
                   "reason": reason, "rule_source": rule_source, "source_unit": source_unit,
                   "target_unit": target_unit, "factor": factor})


def row_complete(row):
    return sum(str(v).strip() != "" for v in row["values"].values())


def signature(row, headers):
    values = []
    for h in headers:
        if h == "__overflow":
            continue
        cleaned = row["values"].get(h, "")
        raw = row["raw"].get(h, "")
        # Distinct nonempty values cleared as missing/invalid remain a conflict, not a false exact duplicate.
        values.append("CLEARED:" + norm(raw) if not str(cleaned).strip() and str(raw).strip() else norm(cleaned))
    return tuple(values)


def process_table(table, rules, config):
    events, issues = [], list(table["structural_issues"])
    issues.extend(f"{table['name']}: {warning}" for warning in table.get("decode_warnings", [])
                  if warning.startswith(("AMBIGUOUS_ENCODING:", "LOSSY_DECODE:")))
    headers = list(table["headers"])
    for i, raw, header in table["header_changes"]:
        dummy = {"source_row": 0, "key": ""}
        add_event(events, table, dummy, header, raw, raw, header, "header_normalize", "format", "Header repaired/trimmed/disambiguated")
    for row in table["rows"]:
        for h in headers:
            original = row["raw"].get(h, "")
            before = original
            after = row["values"].get(h, "")
            if before != after:
                add_event(events, table, row, h, original, before, after, "encoding_repair", "format", "Conservative reversible codec attempt improved mojibake score")
        key_cols = [resolve_column(k, headers) for k in config["business_keys"]]
        key_cols = [x for x in key_cols if x]
        if config["business_keys"] and len(key_cols) != len(config["business_keys"]):
            issues.append(f"Business key columns missing in {table['name']}: {config['business_keys']}")
        row["key"] = "\u001f".join(norm(row["values"].get(c, "")) for c in key_cols) if key_cols else ""

    # Missing sentinels are declared metadata, never inferred from a distribution.
    def missing_rule_source(rule):
        sources = list(config.get("global_sentinel_sources", []))
        if rule and rule.get("source"):
            sources.insert(0, rule["source"])
        return ";".join(dict.fromkeys(sources))

    for row in table["rows"]:
        for h in headers:
            rule, _ = match_rule(h, row, rules)
            sentinels = set(config["global_sentinels"])
            if rule:
                sentinels |= rule["missing_sentinels"]
            original = row["raw"].get(h, "")
            value = row["values"].get(h, "")
            is_blank = not value.strip()
            is_sentinel = bool(sentinels) and sentinel_match(value, sentinels)
            if not is_blank and not is_sentinel:
                continue
            if is_blank:
                row["qc"].add("missing_blank")
                # A structural blank is counted but not rewritten.
                continue
            action = rule["missing_action"] if rule else "blank"
            before = value
            if action in MISSING_ACTIONS:
                row["values"][h] = ""
                row["qc"].add("missing_sentinel")
                add_event(events, table, row, h, original, before, "", "missing_blank", "missing", "Declared missing sentinel cleared; no replacement inferred", missing_rule_source(rule))
            elif action in RANGE_EXCLUDE:
                row["active"] = False
                row["qc"].add("missing_excluded")
                add_event(events, table, row, h, original, before, before, "row_exclude_missing", "missing", "Explicit workorder excluded missing record", missing_rule_source(rule))
            elif action in KEEP_WORDS:
                row["qc"].add("missing_sentinel_retained")
                add_event(events, table, row, h, original, before, before, "missing_flag", "missing", "Explicit workorder retained sentinel", missing_rule_source(rule))
            else:
                row["qc"].add("missing_action_unsupported")
                issues.append(f"Unsupported missing action {action!r}; sentinel retained")
                add_event(events, table, row, h, original, before, before, "missing_flag", "missing", "Unsupported action; fail closed", missing_rule_source(rule))

    # Unit conversion and explicit physical/QC limits use Decimal, never binary float.
    for row in table["rows"]:
        if not row["active"]:
            continue
        unit_col = next((c for c in headers if norm(split_header_unit(c)[0]) in {norm(x) for x in UNIT_COLUMNS}), None)
        for h in headers:
            if h == unit_col or h == "__overflow":
                continue
            rule, header_unit = match_rule(h, row, rules)
            if not rule or not rule["target_unit"]:
                continue
            value = row["values"].get(h, "")
            if not value.strip():
                continue
            long_value = norm(split_header_unit(h)[0]) in {norm(x) for x in VALUE_COLUMNS}
            base_name = split_header_unit(h)[0]
            specific_names = {norm(base_name + suffix) for suffix in ("_unit", " unit", "_units", " units", "单位")}
            field_unit_col = next((c for c in headers if norm(c) in specific_names), None)
            source_unit = row["values"].get(field_unit_col, "") if field_unit_col else ""
            if not source_unit and unit_col and long_value:
                source_unit = row["values"].get(unit_col, "")
            source_unit = source_unit or header_unit or rule["source_unit"]
            target = rule["target_unit"]
            unit_target_col = field_unit_col or (unit_col if long_value else None)
            if not source_unit and unit_norm(target) == "ph":
                source_unit = "pH"
            if not source_unit:
                row["qc"].add("unit_unknown")
                issues.append(f"{table['name']} row {row['source_row']} {h}: source unit unknown; value retained")
                continue
            explicit = rule["factors"].get(unit_norm(source_unit), rule["factor"])
            original = row["raw"].get(h, "")
            try:
                converted, factor, basis = convert_decimal(value, source_unit, target, explicit)
                rounding_note = ""
                if rule["decimal_places"] is not None:
                    quantum = Decimal(1).scaleb(-rule["decimal_places"])
                    converted = format(Decimal(converted).quantize(quantum), "f")
                    rounding_note = f"; explicit decimal_places={rule['decimal_places']}, rounding=ROUND_HALF_EVEN"
                if unit_norm(source_unit) != unit_norm(target) or converted != value:
                    row["values"][h] = converted
                    add_event(events, table, row, h, original, value, converted, "unit_convert", "unit", basis + rounding_note, rule["source"], source_unit, target, str(factor))
                if unit_target_col and row["values"].get(unit_target_col) != target:
                    unit_original = row["raw"].get(unit_target_col, "")
                    unit_before = row["values"].get(unit_target_col, "")
                    row["values"][unit_target_col] = target
                    add_event(events, table, row, unit_target_col, unit_original, unit_before, target, "unit_label", "unit", "Unit label synchronized after value conversion", rule["source"], unit_before, target, str(factor))
            except (ValueError, InvalidOperation) as exc:
                row["qc"].add("unit_conversion_failed")
                issues.append(f"{table['name']} row {row['source_row']} {h}: {exc}; value retained")
                add_event(events, table, row, h, original, value, value, "unit_conversion_failed", "unit", str(exc), rule["source"], source_unit, target)

    # QC ranges are independent of whether a unit conversion was requested.
    for row in table["rows"]:
        if not row["active"]:
            continue
        for h in headers:
            if h == "__overflow":
                continue
            rule, _ = match_rule(h, row, rules)
            if not rule or (rule["min"] in (None, "") and rule["max"] in (None, "")):
                continue
            current = row["values"].get(h, "")
            if not current.strip():
                continue
            try:
                number = parse_decimal(current)
                lo = parse_decimal(rule["min"]) if rule["min"] not in (None, "") else None
                hi = parse_decimal(rule["max"]) if rule["max"] not in (None, "") else None
            except InvalidOperation:
                row["qc"].add("nonnumeric_qc")
                issues.append(f"{table['name']} row {row['source_row']} {h}: nonnumeric value retained for QC review")
                continue
            if (lo is not None and number < lo) or (hi is not None and number > hi):
                action = rule["range_action"]
                original = row["raw"].get(h, "")
                before = row["values"].get(h, "")
                row["qc"].add("out_of_range")
                if action in RANGE_EXCLUDE:
                    row["active"] = False
                    add_event(events, table, row, h, original, before, before, "row_exclude_range", "range", f"Outside explicit inclusive range [{lo}, {hi}]", rule["source"])
                elif action in MISSING_ACTIONS:
                    row["values"][h] = ""
                    add_event(events, table, row, h, original, before, "", "invalid_blank", "range", f"Outside explicit inclusive range [{lo}, {hi}]; cleared without imputation", rule["source"])
                elif action in KEEP_WORDS or action in {"", "flag_out_of_range"}:
                    add_event(events, table, row, h, original, before, before, "range_flag", "range", f"Outside explicit inclusive range [{lo}, {hi}]; retained", rule["source"])
                else:
                    issues.append(f"Unsupported range action {action!r}; out-of-range value retained and flagged")
                    add_event(events, table, row, h, original, before, before, "range_flag", "range", "Unsupported action; fail closed", rule["source"])

    # Business-key duplicates are compared after canonical unit conversion.
    key_cols = [resolve_column(k, headers) for k in config["business_keys"]]
    key_cols = [x for x in key_cols if x]
    groups = defaultdict(list)
    if key_cols:
        for row in table["rows"]:
            if row["active"] and row["key"] and all(str(row["values"].get(c, "")).strip() for c in key_cols):
                groups[row["key"]].append(row)
    duplicate_groups = []
    conflict_count = 0
    for key, members in sorted(groups.items()):
        if len(members) < 2:
            continue
        sigs = {signature(row, headers) for row in members}
        conflict = len(sigs) > 1
        conflict_count += int(conflict)
        resolution = config["conflict_resolution"] if conflict else config["duplicate_action"]
        authorized_conflict_actions = {"first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete", "deduplicate", "resolve"}
        may_resolve = config["deduplicate"] and (not conflict or config["conflict_resolution"] in authorized_conflict_actions)
        group_info = {"business_key": key, "source_rows": [r["source_row"] for r in members],
                      "conflicting": conflict, "action": "pending"}
        for row in members:
            row["qc"].add("duplicate_conflict" if conflict else "duplicate")
        if may_resolve:
            keep_mode = config["keep"]
            if resolution in {"last", "keep_last"}:
                winner = members[-1]
            elif resolution in {"most_complete", "keep_most_complete"} or keep_mode == "most_complete":
                winner = max(enumerate(members), key=lambda x: (row_complete(x[1]), -x[0]))[1]
            else:
                winner = members[0]
            group_info["kept_source_row"] = winner["source_row"]
            group_info["action"] = "explicit_resolve_conflict" if conflict else "deduplicate"
            for row in members:
                if row is winner:
                    continue
                row["active"] = False
                add_event(events, table, row, "", "", "", "", "duplicate_conflict_quarantine" if conflict else "duplicate_quarantine", "duplicate", f"Business-key duplicate; kept source row {winner['source_row']} by explicit {keep_mode} policy")
        else:
            group_info["action"] = "conflict_retained_for_review" if conflict else "flag_only"
            if conflict:
                issues.append(f"Unresolved conflicting business key {key!r} in {table['name']}; all records retained")
            for row in members:
                add_event(events, table, row, "", "", "", "", "duplicate_conflict_flag" if conflict else "duplicate_flag", "duplicate", "No silent selection of conflicting records" if conflict else "Duplicates flagged; workorder did not authorize removal")
        duplicate_groups.append(group_info)

    # Explicit schema renaming is last and collision-safe.
    renames, rename_sources = {}, {}
    for h in list(headers):
        probe = {"values": {h: ""}}
        rule, _ = match_rule(h, probe, rules)
        if rule and rule["rename"]:
            new = rule["rename"].strip()
            if not new or (new in headers and new != h):
                issues.append(f"Unsafe rename {h!r} -> {new!r} rejected")
                continue
            renames[h] = new
            rename_sources[h] = rule["source"]
    if renames:
        for row in table["rows"]:
            for old, new in renames.items():
                before = row["values"].get(old, "")
                row["values"][new] = before
                add_event(events, table, row, new, row["raw"].get(old, ""), before, before, "column_rename", "schema", f"Explicit workorder rename from {old}", rename_sources[old])
        headers = [renames.get(h, h) for h in headers]
    table["output_headers"] = headers
    table["duplicate_groups"] = duplicate_groups
    table["conflict_groups"] = conflict_count
    return events, issues


def rule_fields(rule, tables):
    """Evidence that a rule actually matched input columns or long-format metrics."""
    matched = []
    for table in tables:
        columns = set()
        probes = table["rows"] or [{"values": {}}]
        for row in probes:
            for header in table["headers"]:
                found, _ = match_rule(header, row, [rule])
                if found is not None:
                    columns.add(header)
        if columns:
            matched.append({"table": table["name"], "columns": sorted(columns)})
    return matched


def assess_coverage(tables, rules, config, events):
    """Fail closed unless every explicit step has provenance and execution scope."""
    coverage, issues = [], []
    supported = {"deduplicate", "convert_unit", "range_check", "missing", "rename", "flag", "keep",
                 "validate", "export", "report", "first", "last", "most_complete", "keep_first",
                 "keep_last", "keep_most_complete"}
    steps = list(config["steps"])
    if config["deduplicate"] and not any(s["action"] in {"deduplicate", "first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete"} for s in steps):
        steps.append({"step_id": "POLICY_DEDUP", "action": "deduplicate", "source": ";".join(config["sources"]),
                      "target": list(config["business_keys"])})
    for step in steps:
        action = step["action"]
        limitations = []
        evidence = {"source": step.get("source", ""), "event_count": 0}
        rule = next((r for r in rules if str(r["name"]) == str(step.get("rule_name", ""))), None)
        if not step.get("source"):
            limitations.append("missing provenance source")
        if action not in supported:
            limitations.append(f"unsupported explicit action {action!r}")
        elif action in {"convert_unit", "range_check", "missing", "rename"}:
            if action == "missing" and rule is None:
                if not config["global_sentinels"]:
                    limitations.append("missing global or field-level sentinel rule")
                else:
                    evidence["scope"] = "all input columns"
                    evidence["sentinels"] = sorted(config["global_sentinels"])
            elif rule is None:
                limitations.append("named field rule is absent")
            else:
                fields = rule_fields(rule, tables)
                evidence["matched_fields"] = fields
                if not fields:
                    limitations.append(f"rule {rule['name']!r} matched no input field/metric")
                if action == "convert_unit" and not rule["target_unit"]:
                    limitations.append("conversion rule lacks target_unit")
                if action == "range_check":
                    if rule["min"] in (None, "") and rule["max"] in (None, ""):
                        limitations.append("range rule lacks both min and max")
                    if rule["range_action"] not in RANGE_EXCLUDE | MISSING_ACTIONS | KEEP_WORDS | {"", "flag_out_of_range"}:
                        limitations.append(f"unsupported range action {rule['range_action']!r}")
                if action == "missing":
                    if not (rule["missing_sentinels"] or config["global_sentinels"]):
                        limitations.append("missing rule declares no sentinels")
                    if rule["missing_action"] not in RANGE_EXCLUDE | MISSING_ACTIONS | KEEP_WORDS:
                        limitations.append(f"unsupported missing action {rule['missing_action']!r}")
                if action == "rename" and not rule["rename"].strip():
                    limitations.append("rename rule lacks a nonempty destination")
        elif action in {"deduplicate", "first", "last", "most_complete", "keep_first", "keep_last", "keep_most_complete"}:
            if not config["business_keys"]:
                limitations.append("duplicate policy has no business key")
            else:
                evidence["business_keys"] = list(config["business_keys"])
                evidence["tables"] = []
                for table in tables:
                    resolved = [resolve_column(k, table["headers"]) for k in config["business_keys"]]
                    evidence["tables"].append({"table": table["name"], "key_columns": resolved})
                    if not all(resolved):
                        limitations.append(f"business key coverage absent in table {table['name']!r}")
                evidence["duplicate_groups"] = sum(len(t["duplicate_groups"]) for t in tables)
        elif action == "validate":
            evidence["requirement"] = "independent verifier PASS; FAIL downgrades result and quality report"
        elif action == "export":
            evidence["tables"] = [t["name"] for t in tables]
            if not tables:
                limitations.append("no table available to export")
        elif action == "report":
            evidence["requirement"] = "counts, field evidence, limitations and coverage are emitted"
        else:
            evidence["effect"] = "explicit retain/flag policy; no unauthorized value change"
        if rule is not None:
            source = step.get("source", "")
            evidence["event_count"] = sum(e.get("rule_source", "") == source for e in events)
        entry = dict(step)
        entry["covered"] = not limitations
        entry["limitations"] = limitations
        entry["evidence"] = evidence
        coverage.append(entry)
        for limitation in limitations:
            issues.append(f"{step['step_id']} {action} at {step.get('source', '<unknown>')}: {limitation}")

    rule_coverage = []
    for rule in rules:
        fields = rule_fields(rule, tables)
        operations = []
        if rule["target_unit"]:
            operations.append("convert_unit")
        if rule["min"] not in (None, "") or rule["max"] not in (None, ""):
            operations.append("range_check")
        if rule["missing_sentinels"]:
            operations.append("missing")
        if rule["rename"]:
            operations.append("rename")
        limitations = [] if fields else ["rule matched no input field/metric"]
        if not rule.get("source") or not rule.get("sources"):
            limitations.append("missing rule provenance source")
        if rule["range_action"] not in RANGE_EXCLUDE | MISSING_ACTIONS | KEEP_WORDS | {"", "flag_out_of_range"}:
            limitations.append(f"unsupported range action {rule['range_action']!r}")
        if rule["missing_action"] not in RANGE_EXCLUDE | MISSING_ACTIONS | KEEP_WORDS:
            limitations.append(f"unsupported missing action {rule['missing_action']!r}")
        rule_coverage.append({"rule": rule["name"], "source": rule["source"], "sources": list(rule.get("sources", [])),
                              "operations": operations, "matched_fields": fields, "covered": not limitations,
                              "limitations": limitations})
        for limitation in limitations:
            issues.append(f"Rule {rule['name']!r} from {rule['source']}: {limitation}")
    return {"steps": coverage, "rules": rule_coverage,
            "global_policy": {"sentinel_scope": "all input columns" if config["global_sentinels"] else "none",
                              "sentinels": sorted(config["global_sentinels"]),
                              "sources": config["global_sentinel_sources"]}}, sorted(set(issues))


def csv_text(headers, rows):
    import io
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=headers, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({h: row.get(h, "") for h in headers})
    return buf.getvalue()


def safe_name(name, used):
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "table"
    candidate, i = base, 2
    while candidate in used:
        candidate = f"{base}_{i}"
        i += 1
    used.add(candidate)
    return candidate


def write_outputs(tables, events, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    change_headers = ["change_id", "table", "source_file", "source_row", "business_key", "column", "original_value", "before_value", "cleaned_value", "action", "category", "reason", "rule_source", "source_unit", "target_unit", "factor"]
    change_rows = []
    for i, event in enumerate(events, 1):
        change_rows.append({"change_id": f"C{i:06d}", **event})
    atomic_text(out_dir / "changes.csv", csv_text(change_headers, change_rows))
    raw_rows = []
    master_rows, quarantine_rows = [], []
    all_headers, used = [], set()
    table_files = []
    for table in tables:
        name = safe_name(table["name"], used)
        headers = table["output_headers"]
        for h in headers:
            if h not in all_headers:
                all_headers.append(h)
        for row in table["rows"]:
            for original_h in table["headers"]:
                raw_rows.append({"table": table["name"], "source_file": table["path"], "source_row": row["source_row"],
                                 "column": original_h, "raw_value": row["raw"].get(original_h, "")})
        active = [r for r in table["rows"] if r["active"]]
        inactive = [r for r in table["rows"] if not r["active"]]
        for collection, is_master in ((active, True), (inactive, False)):
            for row in collection:
                out = {"source_file": table["path"], "source_row": row["source_row"],
                       **{h: row["values"].get(h, "") for h in headers},
                       "qc_flags": ";".join(sorted(row["qc"]))}
                (master_rows if is_master else quarantine_rows).append(out)
        table_rows = [{"source_row": r["source_row"], **{h: r["values"].get(h, "") for h in headers},
                       "qc_flags": ";".join(sorted(r["qc"]))} for r in active]
        rel = f"tables/{name}_cleaned.csv"
        atomic_text(out_dir / rel, csv_text(["source_row"] + headers + ["qc_flags"], table_rows))
        table_files.append(rel)
    master_headers = ["source_file", "source_row"] + all_headers + ["qc_flags"]
    atomic_text(out_dir / "cleaned.csv", csv_text(master_headers, master_rows))
    atomic_text(out_dir / "quarantine.csv", csv_text(master_headers, quarantine_rows))
    atomic_text(out_dir / "raw_values.csv", csv_text(["table", "source_file", "source_row", "column", "raw_value"], raw_rows))
    return {"raw_rows": raw_rows, "master_rows": master_rows, "quarantine_rows": quarantine_rows,
            "master_headers": master_headers, "table_files": table_files, "change_rows": change_rows}


def field_report(tables, events, output_data):
    fields = []
    for table in tables:
        for h in table["output_headers"]:
            # Map renamed fields back to the original raw column for input counts.
            source_h = h
            for event in reversed(events):
                if event["table"] == table["name"] and event["column"] == h and event["action"] == "column_rename":
                    source_h = event["reason"].split("from ", 1)[-1]
                    break
            input_cells = sum(1 for r in table["rows"] if source_h in r["raw"])
            output_nonmissing = sum(1 for r in output_data["master_rows"] if r["source_file"] == table["path"] and str(r.get(h, "")).strip())
            field_events = [e for e in events if e["table"] == table["name"] and e["column"] in {h, source_h}]
            blank_rows = {r["source_row"] for r in table["rows"] if not str(r["raw"].get(source_h, "")).strip()}
            missing_rows = blank_rows | {e["source_row"] for e in field_events if e["category"] == "missing"}
            range_rows = {e["source_row"] for e in field_events if e["category"] == "range"}
            missing_cells = len(missing_rows)
            fields.append({"table": table["name"], "column": h, "input_cells": input_cells,
                           "missing_cells": missing_cells,
                           "missing_rate": missing_cells / input_cells if input_cells else 0,
                           "out_of_range_cells": len(range_rows),
                           "unit_conversions": sum(e["action"] == "unit_convert" for e in field_events),
                           "change_events": len(field_events),
                           "output_nonmissing_cells": output_nonmissing})
    return fields


_MISSING = object()
SCHEMA_MARKERS = {"$schema", "$ref", "$defs", "definitions", "type", "properties", "required", "items", "default", "const", "enum"}
SCHEMA_KEYS = SCHEMA_MARKERS | {"description", "title", "examples", "required_fields", "required_outputs"}
SCHEMA_UNSUPPORTED = {"allOf", "anyOf", "oneOf", "not", "additionalProperties", "patternProperties",
                      "prefixItems", "unevaluatedProperties", "minItems", "maxItems", "minimum", "maximum", "pattern",
                      "format", "uniqueItems", "multipleOf", "propertyNames", "contains", "if", "then", "else",
                      "dependentRequired", "dependentSchemas"}


def is_schema(spec):
    return isinstance(spec, dict) and bool((SCHEMA_MARKERS | SCHEMA_UNSUPPORTED) & set(spec))


def resolve_local_ref(root, pointer):
    if not isinstance(pointer, str) or not pointer.startswith("#/"):
        raise ValueError(f"unsupported nonlocal $ref {pointer!r}")
    current = root
    for raw in pointer[2:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and int(token) < len(current):
            current = current[int(token)]
        else:
            raise ValueError(f"unresolvable local $ref {pointer!r}")
    return current


def schema_json_equal(actual, expected):
    """JSON Schema equality: booleans are not numbers; containers compare recursively."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == expected
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, list):
        return len(actual) == len(expected) and all(schema_json_equal(a, b) for a, b in zip(actual, expected))
    if isinstance(actual, dict):
        return actual.keys() == expected.keys() and all(schema_json_equal(actual[k], expected[k]) for k in actual)
    return actual == expected


def fill_contract_value(value, spec, root, path, issues, key="", depth=0, ref_stack=()):
    """Recursively add missing values; existing values are retained and typed later."""
    if depth > 64:
        issues.append(f"{path}: schema nesting exceeds 64 levels; fail closed")
        return None if value is _MISSING else value
    if is_schema(spec):
        unsupported = sorted(set(spec) - SCHEMA_KEYS)
        for keyword in unsupported:
            issues.append(f"{path}: unsupported JSON Schema keyword {keyword!r}; fail closed")
        if value is _MISSING and "default" in spec:
            value = copy.deepcopy(spec["default"])
        if "const" in spec:
            if value is _MISSING:
                value = copy.deepcopy(spec["const"])
            elif not schema_json_equal(value, spec["const"]):
                issues.append(f"{path}: actual value does not equal schema const; actual value retained")
        if "enum" in spec:
            choices = spec["enum"]
            if not isinstance(choices, list) or not choices:
                issues.append(f"{path}: enum must be a nonempty array; fail closed")
                choices = []
            if value is _MISSING and choices:
                value = copy.deepcopy(choices[0])
            elif value is not _MISSING and choices and not any(schema_json_equal(value, choice) for choice in choices):
                issues.append(f"{path}: actual value is not in schema enum; actual value retained")
        if "$ref" in spec:
            try:
                target = resolve_local_ref(root, spec["$ref"])
                if value is _MISSING and spec["$ref"] in ref_stack:
                    issues.append(f"{path}: recursive required $ref has no finite default; fail closed")
                    return None
                filled = fill_contract_value(value, target, root, path, issues, key, depth + 1,
                                             ref_stack + (spec["$ref"],) if value is _MISSING else ref_stack)
                # JSON Schema $ref siblings are independent constraints. Apply
                # required/properties/type and unsupported siblings after the
                # target instead of silently discarding them. const/enum above
                # have already been checked and must not be applied twice.
                siblings = {k: v for k, v in spec.items()
                            if k not in {"$ref", "const", "enum", "default", "description", "title", "examples"}}
                if is_schema(siblings):
                    filled = fill_contract_value(filled, siblings, root, path, issues, key, depth + 1, ref_stack)
                return filled
            except ValueError as exc:
                issues.append(f"{path}: {exc}; fail closed")
                return None if value is _MISSING else value
        typ = norm(spec.get("type", ""))
        if isinstance(spec.get("type"), list):
            issues.append(f"{path}: union type lists are unsupported; fail closed")
            typ = ""
        if not typ:
            typ = "object" if "properties" in spec or "required" in spec else ("array" if "items" in spec else "")
        if typ and typ not in {"object", "array", "string", "str", "number", "integer", "boolean", "null"}:
            issues.append(f"{path}: unsupported JSON Schema type {typ!r}; fail closed")
            return None if value is _MISSING else value
        if typ == "object":
            if value is _MISSING:
                value = {}
            if not isinstance(value, dict):
                issues.append(f"{path}: expected object, actual {type(value).__name__}; actual value retained")
                return value
            properties = spec.get("properties", {})
            if not isinstance(properties, dict):
                issues.append(f"{path}: properties must be an object; fail closed")
                properties = {}
            required = spec.get("required", [])
            if not isinstance(required, list) or not all(isinstance(x, str) for x in required):
                issues.append(f"{path}: required must be a list of strings; fail closed")
                required = []
            for name, child in properties.items():
                child_value = value.get(name, _MISSING)
                value[name] = fill_contract_value(child_value, child, root, f"{path}.{name}", issues,
                                                  key_norm(name), depth + 1, ref_stack)
            for name in required:
                if name not in value:
                    value[name] = fill_contract_value(_MISSING, None, root, f"{path}.{name}", issues,
                                                      key_norm(name), depth + 1, ref_stack)
            return value
        if typ == "array":
            if value is _MISSING:
                value = []
            if not isinstance(value, list):
                issues.append(f"{path}: expected array, actual {type(value).__name__}; actual value retained")
                return value
            items = spec.get("items")
            if isinstance(items, list):
                issues.append(f"{path}: tuple-form items is unsupported; fail closed")
            elif items is not None:
                for index, item in enumerate(value):
                    value[index] = fill_contract_value(item, items, root, f"{path}[{index}]", issues,
                                                       key, depth + 1, ref_stack)
            return value
        if value is not _MISSING:
            valid = ((typ in {"string", "str"} and isinstance(value, str)) or
                     (typ == "number" and isinstance(value, (int, float)) and not isinstance(value, bool)) or
                     (typ == "integer" and isinstance(value, int) and not isinstance(value, bool)) or
                     (typ == "boolean" and isinstance(value, bool)) or
                     (typ == "null" and value is None) or not typ)
            if not valid:
                issues.append(f"{path}: expected {typ}, actual {type(value).__name__}; actual value retained")
            return value
        if typ in {"string", "str"}:
            return ""
        if typ in {"number", "integer"}:
            return 0
        if typ == "boolean":
            return False
        if typ == "null":
            return None
        return copy.deepcopy(spec.get("default", ""))
    if isinstance(spec, dict):
        if value is _MISSING:
            value = {}
        if not isinstance(value, dict):
            issues.append(f"{path}: expected legacy object, actual {type(value).__name__}; actual value retained")
            return value
        for name, child in spec.items():
            if name in {"description", "required", "type"}:
                continue
            value[name] = fill_contract_value(value.get(name, _MISSING), child, root, f"{path}.{name}", issues,
                                              key_norm(name), depth + 1, ref_stack)
        return value
    if value is not _MISSING:
        return value
    if isinstance(spec, list):
        return []
    if isinstance(spec, bool):
        return False
    if spec is None or isinstance(spec, (str, int, float)):
        return 0 if key in {"row_count", "input_rows", "output_rows"} else ""
    return None


def contract_default(spec, key=""):
    return fill_contract_value(_MISSING, spec, spec, "$", [], key)


def artifact_records(out_dir):
    records = []
    for name in ("cleaned.csv", "quarantine.csv", "raw_values.csv", "quality_report.json", "cleaning_plan.json", "changes.csv", "input_manifest.json"):
        p = out_dir / name
        if p.exists():
            records.append({"path": name, "sha256": sha256(p), "bytes": p.stat().st_size})
    return records


def build_result(case, case_id, status, summary, out_dir, errors, uncertainties):
    """Recursively fill the contract without replacing any actual value."""
    contract_issues = []
    result = {"case_id": case_id, "status": status, "summary": summary,
              "sources": [], "uncertainty": uncertainties, "errors": errors,
              "artifacts": artifact_records(out_dir), "no_imputation": True}
    for key, name in (("cleaned_csv", "cleaned.csv"), ("quality_report", "quality_report.json"),
                      ("change_log", "changes.csv"), ("cleaning_plan", "cleaning_plan.json")):
        if (out_dir / name).is_file():
            result[key] = name
    manifest_path = out_dir / "input_manifest.json"
    if manifest_path.exists():
        result["sources"] = json.loads(manifest_path.read_text(encoding="utf-8")).get("inputs", [])
    contract = find_contract(case)
    required, specs = [], {}
    root_standard = False
    if isinstance(contract, list):
        required = [str(x) for x in contract]
    elif isinstance(contract, dict):
        req = pick(contract, ("required_fields", "required_outputs"), [])
        required = [str(x) for x in as_list(req)]
        root_standard = bool({"$schema", "$ref", "$defs", "definitions", "type", "properties", "items", "const", "enum"} & set(contract))
        properties = contract.get("properties")
        if isinstance(properties, dict):
            specs.update(properties)
        if isinstance(contract.get("required"), list):
            required += [str(x) for x in contract["required"]]
        if not root_standard:
            for k, spec in contract.items():
                if k not in {"required_fields", "required_outputs", "required", "properties", "description", "type"}:
                    specs[k] = spec
    known = {
        "cleaned_data": "cleaned.csv", "cleaned_file": "cleaned.csv", "cleaned_table": "cleaned.csv",
        "report": "quality_report.json", "quality_report_path": "quality_report.json",
        "changes": "changes.csv", "change_log_path": "changes.csv", "plan": "cleaning_plan.json",
        "cleaning_plan": "cleaning_plan.json",
    }
    # Populate genuine driver values before recursive filling. Nested and actual
    # caller/manifest values are subsequently visited but never replaced.
    for key in specs:
        nk = key_norm(key)
        if nk in known and (out_dir / known[nk]).is_file():
            result.setdefault(key, known[nk])
        elif nk in {"row_count", "output_rows"}:
            try:
                result.setdefault(key, sum(1 for _ in csv.DictReader((out_dir / "cleaned.csv").open(encoding="utf-8"))))
            except OSError:
                result.setdefault(key, 0)
    if root_standard:
        result = fill_contract_value(result, contract, contract, "$", contract_issues)
    else:
        for key, spec in specs.items():
            nk = key_norm(key)
            result[key] = fill_contract_value(result.get(key, _MISSING), spec, contract,
                                              f"$.{key}", contract_issues, nk)
    for key in required:
        if key not in result:
            result[key] = contract_default(None, key_norm(key))
    if not (out_dir / "cleaning_plan.json").is_file():
        removed = result.pop("cleaning_plan", None)
        if result.get("plan") in (None, "", "cleaning_plan.json"):
            result.pop("plan", None)
        if removed is not None:
            contract_issues.append("cleaning_plan.json does not exist; nonexistent emergency artifact reference removed")
    result["case_id"] = case_id  # Exact source identifier always beats a schema default.
    if contract_issues and status == "success":
        status = "partial"
    combined_errors = list(dict.fromkeys(list(errors) + contract_issues))
    combined_uncertainty = list(dict.fromkeys(list(uncertainties) + contract_issues))
    result["status"] = status
    result["uncertainty"] = combined_uncertainty
    result["errors"] = combined_errors
    if contract_issues:
        result["contract_issues"] = contract_issues
    return result


def run_verifier(case_path, out_dir, work):
    verifier = Path(__file__).with_name("verify_contract.py")
    if not verifier.exists():
        return {"status": "FAIL", "errors": ["Independent verifier resource missing"]}
    dest = work / "verification.json"
    try:
        proc = subprocess.run([sys.executable, str(verifier), "--case", str(case_path), "--out-dir", str(out_dir), "--write", str(dest)],
                              text=True, capture_output=True, timeout=60, check=False)
        if dest.exists():
            return json.loads(dest.read_text(encoding="utf-8"))
        return {"status": "FAIL", "errors": ["Verifier did not write a result"], "stdout": proc.stdout[-1000:], "stderr": proc.stderr[-1000:]}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        return {"status": "FAIL", "errors": [f"Verifier execution failed: {exc}"]}


def reconcile_verification(result, verification, out_dir):
    """A verifier FAIL is a limitation in both public status-bearing files."""
    result["verification"] = verification
    if verification.get("status") == "PASS":
        return result
    detail = "; ".join(str(x) for x in verification.get("errors", [])[:5]) or "no verifier detail"
    message = "Independent contract/consistency verification failed: " + detail
    result["status"] = "failed" if result.get("status") == "failed" else "partial"
    result["errors"] = list(dict.fromkeys(list(result.get("errors", [])) + [message]))
    result["uncertainty"] = list(dict.fromkeys(list(result.get("uncertainty", [])) + [message]))
    report_path = out_dir / "quality_report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["status"] = result["status"]
        report["issues"] = list(dict.fromkeys(list(report.get("issues", [])) + [message]))
        report["uncertainty"] = list(dict.fromkeys(list(report.get("uncertainty", [])) + [message]))
        atomic_json(report_path, report)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        result["errors"].append(f"Could not downgrade unreadable quality_report.json: {exc}")
    # The report changed, so its previously recorded artifact hash is stale.
    result["artifacts"] = artifact_records(out_dir)
    return result


def execute(args):
    case_path, task_path = Path(args.case).resolve(), Path(args.task).resolve()
    work, out_dir = Path(args.work).resolve(), Path(args.out_dir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    if out_dir == case_path.parent or out_dir in case_path.parents:
        raise ValueError("Output directory must not contain or replace the input case")
    case = json.loads(case_path.read_text(encoding="utf-8-sig"))
    case_id = find_case_id(case)
    task_text = task_path.read_text(encoding="utf-8-sig") if task_path.exists() else ""
    files, hints, roots = discover_files(case_path, task_path, work, out_dir, case)
    objects, texts, tables, manifest, errors = [(str(case_path), case)], [(str(task_path), task_text)] if task_path.exists() else [], [], [], []
    if not case_id:
        errors.append("case_id is absent; result retains an empty identifier for manual review")
    if task_path.exists():
        manifest.append({"path": str(task_path), "role": "task", "sha256": sha256(task_path), "bytes": task_path.stat().st_size})
    snapshot = work / "input_snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    for path in files:
        role_hint = hints.get(str(path), "")
        is_config = config_role(path, role_hint)
        try:
            text, encoding, warnings = decode_bytes(path.read_bytes())
            copy_name = sha256(path)[:12] + "_" + path.name
            snapshot_path = snapshot / copy_name
            shutil.copy2(path, snapshot_path)
            manifest.append({"path": str(path), "role": "config" if is_config else "candidate_table", "sha256": sha256(path),
                             "bytes": path.stat().st_size, "encoding": encoding, "decode_warnings": warnings,
                             "snapshot_path": str(snapshot_path), "original_bytes_preserved": True})
            severe_decode = [w for w in warnings if w.startswith(("AMBIGUOUS_ENCODING:", "LOSSY_DECODE:"))]
            if severe_decode and (is_config or path.suffix.casefold() in {".json", ".jsonl"}):
                errors.extend(f"{path}: {w}" for w in severe_decode)
            if is_config and severe_decode:
                errors.append(f"{path}: ambiguous/lossy configuration was not executed; manual transcoding review required")
                continue
            if path.suffix.casefold() in {".json", ".jsonl"}:
                obj, parse_errors = parse_json_or_jsonl(path, text)
                errors.extend(f"{path}: {x}" for x in parse_errors)
                if obj is not None:
                    objects.append((str(path), obj))
                    if not is_config:
                        tables.extend(embedded_tables({path.stem: obj}))
            if path.suffix.casefold() in DOC_EXTENSIONS and not severe_decode:
                texts.append((str(path), text))
            if not is_config and path.suffix.casefold() in {".csv", ".tsv", ".txt"}:
                try:
                    table = read_table(path)
                    table["delimiter"] = "\t" if path.suffix.casefold() == ".tsv" else table["delimiter"]
                    table["snapshot_path"] = str(snapshot_path)
                    tables.append(table)
                except (ValueError, csv.Error, UnicodeError) as exc:
                    errors.append(f"{path}: not used as a table: {exc}")
        except (OSError, UnicodeError) as exc:
            errors.append(f"{path}: read failed: {exc}")
    tables.extend(embedded_tables(case))
    # Deduplicate identical discovery paths and embedded object paths.
    unique = {}
    for table in tables:
        unique[table["path"]] = table
    tables = [unique[k] for k in sorted(unique)]
    rules, config = extract_config(objects, texts)
    errors.extend(config["issues"])
    if not config["sources"]:
        errors.append("No explicit workorder/dictionary/rules provenance discovered; success is forbidden and requested-step coverage cannot be established")
    plan = {"driver_version": VERSION, "case_id": case_id, "no_imputation": True,
            "provenance": config["sources"],
            "authority": "Explicit workorder/dictionary/rules only; no distribution-derived cleaning",
            "execution_order": ["decode_and_snapshot", "declared_missing_sentinels", "Decimal_unit_conversion", "explicit_range_QC", "business_key_duplicates", "explicit_renames", "export_and_independent_verify"],
            "business_keys": config["business_keys"], "duplicate_policy": {"enabled": config["deduplicate"], "action": config["duplicate_action"], "keep": config["keep"], "conflict_resolution": config["conflict_resolution"] or "retain_all_and_flag"},
            "global_missing_sentinels": sorted(config["global_sentinels"]),
            "global_missing_sentinel_sources": config["global_sentinel_sources"], "rules": [serializable_rule(r) for r in rules],
            "workorder_steps": config["steps"], "unsupported_or_invalid_rules": config["issues"],
            "discovered_input_roots": [str(x) for x in roots]}
    atomic_json(out_dir / "cleaning_plan.json", plan)
    atomic_json(out_dir / "input_manifest.json", {"inputs": manifest, "source_snapshot_dir": str(snapshot), "case_sha256": sha256(case_path), "task_sha256": sha256(task_path) if task_path.exists() else ""})
    if not tables:
        errors.append("No supported tabular input found (CSV/TSV/TXT or embedded JSON records); no scientific values were fabricated")
        report = {"case_id": case_id, "status": "failed", "counts": {"tables": 0, "input_rows": 0, "output_rows": 0, "quarantined_rows": 0, "input_cells": 0, "change_events": 0, "missing_cells": 0, "out_of_range_cells": 0}, "fields": [], "by_action": {}, "issues": errors, "no_imputation": True}
        atomic_json(out_dir / "quality_report.json", report)
        for name, headers in (("cleaned.csv", ["source_file", "source_row", "qc_flags"]), ("quarantine.csv", ["source_file", "source_row", "qc_flags"]), ("changes.csv", ["change_id"]), ("raw_values.csv", ["table", "source_file", "source_row", "column", "raw_value"])):
            if not (out_dir / name).exists():
                atomic_text(out_dir / name, csv_text(headers, []))
        result = build_result(case, case_id, "failed", "No tabular input; contract-filled failure result", out_dir, errors, errors)
        atomic_json(out_dir / "result.json", result)
        verification = run_verifier(case_path, out_dir, work)
        result = reconcile_verification(result, verification, out_dir)
        atomic_json(out_dir / "result.json", result)
        return 2
    all_events, issues = [], list(errors)
    for table in tables:
        events, table_issues = process_table(table, rules, config)
        all_events.extend(events)
        issues.extend(table_issues)
    output_data = write_outputs(tables, all_events, out_dir)
    coverage, coverage_issues = assess_coverage(tables, rules, config, all_events)
    issues.extend(coverage_issues)
    issues = list(dict.fromkeys(issues))
    plan["coverage"] = coverage
    atomic_json(out_dir / "cleaning_plan.json", plan)
    conflicts = sum(t["conflict_groups"] for t in tables)
    status = "partial" if conflicts or issues else "success"
    fields = field_report(tables, all_events, output_data)
    counts = {"tables": len(tables), "input_rows": sum(len(t["rows"]) for t in tables),
              "output_rows": len(output_data["master_rows"]), "quarantined_rows": len(output_data["quarantine_rows"]),
              "input_cells": len(output_data["raw_rows"]), "change_events": len(all_events),
              "changed_cells": sum(1 for e in all_events if e["column"] and e["original_value"] != e["cleaned_value"]),
              "unit_conversions": sum(e["action"] == "unit_convert" for e in all_events),
              "missing_cells": sum(f["missing_cells"] for f in fields),
              "out_of_range_cells": sum(f["out_of_range_cells"] for f in fields),
              "missing_events": sum(e["category"] == "missing" for e in all_events),
              "range_events": sum(e["category"] == "range" for e in all_events),
              "duplicate_events": sum(e["category"] == "duplicate" for e in all_events),
              "conflicting_duplicate_groups": conflicts}
    report = {"case_id": case_id, "status": status, "counts": counts, "by_action": dict(sorted(Counter(e["action"] for e in all_events).items())),
              "fields": fields,
              "duplicate_groups": [{"table": t["name"], **g} for t in tables for g in t["duplicate_groups"]],
              "input_tables": [{"name": t["name"], "path": t["path"], "sha256": t["sha256"], "encoding": t["encoding"], "delimiter": t["delimiter"], "structural_issues": t["structural_issues"], "decode_warnings": t["decode_warnings"]} for t in tables],
              "issues": issues, "uncertainty": issues, "no_imputation": True,
              "provenance": config["sources"], "coverage": coverage,
              "interpretation": "Published aggregate transcriptions only. Missing/invalid values are not replaced; flags are not evidence of experimental error."}
    atomic_json(out_dir / "quality_report.json", report)
    summary = f"{counts['output_rows']}/{counts['input_rows']} records in cleaned.csv; {counts['change_events']} ledger events; {conflicts} conflicting duplicate groups retained/resolved only as authorized"
    result = build_result(case, case_id, status, summary, out_dir, issues if status == "failed" else [], issues)
    if result["status"] != report["status"]:
        report["status"] = result["status"]
        contract_issues = result.get("contract_issues", [])
        report["issues"] = list(dict.fromkeys(list(report.get("issues", [])) + contract_issues))
        report["uncertainty"] = list(dict.fromkeys(list(report.get("uncertainty", [])) + contract_issues))
        atomic_json(out_dir / "quality_report.json", report)
        result["artifacts"] = artifact_records(out_dir)
    atomic_json(out_dir / "result.json", result)
    verification = run_verifier(case_path, out_dir, work)
    result = reconcile_verification(result, verification, out_dir)
    atomic_json(out_dir / "result.json", result)
    atomic_json(work / "run_summary.json", {"case_id": case_id, "status": result["status"], "counts": counts, "verification": verification, "issues": result.get("uncertainty", issues)})
    return 0 if result["status"] != "failed" else 2


def self_test():
    failures, details = [], []

    def check(name, condition, evidence=""):
        details.append({"test": name, "status": "PASS" if condition else "FAIL", "evidence": evidence})
        if not condition:
            failures.append(name)

    converted, factor, _ = convert_decimal("2.5", "ng/mL", "mg/L")
    check("unit_ng_mL_to_mg_L", converted == "0.0025" and factor == Decimal("0.001"), converted)
    converted, _, _ = convert_decimal("1.2300", "μg/mL", "mg/L")
    check("unit_micro_equivalence_no_precision_loss", converted == "1.23", converted)
    try:
        convert_decimal("1", "mmol/L", "mg/L")
        check("unit_unknown_dimension_negative", False, "unsafe conversion accepted")
    except ValueError:
        check("unit_unknown_dimension_negative", True, "mmol/L -> mg/L rejected without molar mass")

    _, natural = extract_config([], [("task.md", "Missing sentinels: -999, -99. Valid range: 0 to 14.")])
    check("natural_sentinel_clause_stops_before_range", natural["global_sentinels"] == {"-999", "-99"},
          repr(sorted(natural["global_sentinels"])))
    _, ambiguous_sentinel = extract_config([], [("task.md", "Missing sentinels: -999 or perhaps 0")])
    check("natural_sentinel_ambiguity_is_named", not ambiguous_sentinel["global_sentinels"] and
          any("Ambiguous natural-language" in x for x in ambiguous_sentinel["issues"]), ambiguous_sentinel["issues"])
    _, prose_zero = extract_config([], [("task.md", "Handle missing values -999; the valid measurement range is 0 to 14.")])
    check("unlabelled_prose_never_imports_true_zero", not prose_zero["global_sentinels"] and
          any("Ambiguous natural-language" in x for x in prose_zero["issues"]), prose_zero["issues"])
    ambiguous_table = {"name": "ambiguous_text", "path": "synthetic", "headers": ["value"], "header_changes": [],
                       "structural_issues": [], "decode_warnings": [],
                       "rows": [{"raw": {"value": "-999"}, "values": {"value": "-999"}, "source_row": 2, "active": True, "qc": set(), "key": ""},
                                {"raw": {"value": "0"}, "values": {"value": "0"}, "source_row": 3, "active": True, "qc": set(), "key": ""}]}
    ambiguous_events, ambiguous_issues = process_table(ambiguous_table, [], ambiguous_sentinel)
    check("ambiguous_sentinel_modifies_nothing", [r["values"]["value"] for r in ambiguous_table["rows"]] == ["-999", "0"] and
          not ambiguous_events and not ambiguous_issues, "both -999 and true 0 retained; declaration issue is surfaced by extract_config")

    nested_schema = {"$defs": {"item": {"type": "object", "required": ["count", "code", "mode", "flag"],
                                         "properties": {"count": {"type": "integer"}, "label": {"type": "string"},
                                                        "code": {"const": "observation"}, "mode": {"enum": ["kept", "review"]},
                                                        "flag": {"const": False}}}},
                     "type": "object", "required": ["case_id", "status", "nested"],
                     "properties": {"case_id": {"type": "string", "default": "WRONG"},
                                    "status": {"type": "string", "enum": ["success", "partial", "failed"]},
                                    "nested": {"type": "object", "required": ["items"],
                                               "properties": {"items": {"type": "array", "items": {"$ref": "#/$defs/item"}},
                                                              "title": {"type": "string"}}}}}
    actual = {"case_id": "Case-Sensitive", "status": "partial", "nested": {"title": "KEEP", "items": [
        {"count": 7, "label": "actual", "code": "observation", "mode": "review", "flag": False},
        {"count": 0}]}}
    nested_issues = []
    filled = fill_contract_value(actual, nested_schema, nested_schema, "$", nested_issues)
    check("recursive_fill_preserves_actual_values", not nested_issues and filled["case_id"] == "Case-Sensitive" and
          filled["status"] == "partial" and filled["nested"]["title"] == "KEEP" and
          filled["nested"]["items"] == [{"count": 7, "label": "actual", "code": "observation", "mode": "review", "flag": False},
                                        {"count": 0, "label": "", "code": "observation", "mode": "kept", "flag": False}], repr(filled))
    constrained_issues = []
    constrained = fill_contract_value({"case_id": "Actual", "status": "invalid", "nested": {"items": [
        {"count": 1, "code": "different", "mode": "other", "flag": True}]}}, nested_schema, nested_schema, "$", constrained_issues)
    check("const_enum_mismatch_surfaces_without_overwrite", constrained["status"] == "invalid" and
          constrained["nested"]["items"][0]["code"] == "different" and constrained["nested"]["items"][0]["flag"] is True and
          any("const" in x for x in constrained_issues) and any("enum" in x for x in constrained_issues), constrained_issues)
    unsupported_issues = []
    unsupported_actual = fill_contract_value(7, {"oneOf": [{"type": "integer"}, {"type": "string"}]}, {}, "$.choice", unsupported_issues)
    check("unsupported_schema_fails_closed_without_overwrite", unsupported_actual == 7 and
          any("oneOf" in x for x in unsupported_issues), unsupported_issues)
    # A local reference cannot hide sibling required/properties constraints.
    sibling_schema = {"$defs": {"base": {"type": "object"}},
                      "$ref": "#/$defs/base", "required": ["value"],
                      "properties": {"value": {"const": "kept"}}}
    sibling_issues = []
    sibling_filled = fill_contract_value(_MISSING, sibling_schema, sibling_schema, "$", sibling_issues)
    check("local_ref_siblings_filled_recursively", sibling_filled == {"value": "kept"} and not sibling_issues,
          repr((sibling_filled, sibling_issues)))
    sibling_bad_issues = []
    sibling_bad = fill_contract_value({"value": "other"}, sibling_schema, sibling_schema, "$", sibling_bad_issues)
    check("local_ref_sibling_const_preserved_as_issue", sibling_bad["value"] == "other" and
          any("const" in issue for issue in sibling_bad_issues), repr((sibling_bad, sibling_bad_issues)))

    with tempfile.TemporaryDirectory(prefix="skill_clean_selftest_", dir="/tmp") as td:
        root = Path(td)
        inp, out, work = root / "input", root / "output", root / "work"
        inp.mkdir()
        (inp / "values.csv").write_text("sample_id,conc,unit,pH\n A ,2,ng/mL,7\nA,2,ng/mL,7\nB,-999,ng/mL,99\nC,0,ng/mL,6\n", encoding="utf-8")
        workorder = {"business_key": "sample_id", "duplicate_action": "deduplicate", "keep": "first",
                     "global_missing_values": ["-999"],
                     "metrics": [{"metric": "conc", "source_unit": "ng/mL", "target_unit": "mg/L", "min": 0, "max": 14, "range_action": "flag"},
                                 {"metric": "pH", "min": 0, "max": 14, "range_action": "flag"}]}
        (inp / "workorder.json").write_text(json_text(workorder), encoding="utf-8")
        case = {"case_id": "SYNTHETIC_SELF_TEST", "output_contract": {
            "$defs": {"flag": {"type": "object", "required": ["name", "enabled"],
                                "properties": {"name": {"type": "string"}, "enabled": {"type": "boolean"}}}},
            "type": "object", "required": ["case_id", "status", "summary", "nested", "required_extra"],
            "properties": {"case_id": {"type": "string", "default": "WRONG_PLACEHOLDER"},
                           "status": {"type": "string"}, "summary": {"type": "string"},
                           "artifacts": {"type": "array", "items": {"type": "object", "required": ["path"],
                               "properties": {"path": {"type": "string"}, "sha256": {"type": "string"}, "bytes": {"type": "integer"}}}},
                           "sources": {"type": "array", "items": {"type": "object", "required": ["path", "role"],
                               "properties": {"path": {"type": "string"}, "role": {"type": "string"}}}},
                           "uncertainty": {"type": "array", "items": {"type": "string"}},
                           "required_extra": {"type": "array", "items": {"type": "string"}},
                           "nested": {"type": "object", "required": ["flags"],
                                      "properties": {"flags": {"type": "array", "items": {"$ref": "#/$defs/flag"}}}}}}}
        (inp / "case.json").write_text(json_text(case), encoding="utf-8")
        (inp / "task.md").write_text("Synthetic self-test; not an official case.\n", encoding="utf-8")
        ns = argparse.Namespace(case=str(inp / "case.json"), task=str(inp / "task.md"), work=str(work), out_dir=str(out))
        rc = execute(ns)
        rows = list(csv.DictReader((out / "cleaned.csv").open(encoding="utf-8")))
        changes = list(csv.DictReader((out / "changes.csv").open(encoding="utf-8")))
        check("end_to_end_contract_fill", rc == 0 and (out / "result.json").exists(), f"rc={rc}")
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        check("contract_case_id_and_setdefault", result.get("case_id") == "SYNTHETIC_SELF_TEST" and result.get("required_extra") == [], f"case_id={result.get('case_id')}, required_extra={result.get('required_extra')}")
        check("recursive_nested_contract_and_exact_case_id", result.get("nested") == {"flags": []} and result.get("case_id") != "WRONG_PLACEHOLDER", repr(result.get("nested")))
        first_report = json.loads((out / "quality_report.json").read_text(encoding="utf-8"))
        check("fully_covered_valid_fixture_can_succeed", result.get("status") == "success" and result.get("verification", {}).get("status") == "PASS" and
              bool(first_report.get("provenance")) and all(x["covered"] for x in first_report["coverage"]["steps"]), result.get("status"))
        by_sample = defaultdict(list)
        for row in rows:
            by_sample[norm(row["sample_id"])].append(row)
        check("duplicate_business_key_positive", len(by_sample["a"]) == 1, f"A rows={len(by_sample['a'])}")
        b = by_sample["b"][0]
        check("missing_sentinel_and_no_imputation", b["conc"] == "" and not any("imput" in e["action"] for e in changes), f"B.conc={b['conc']!r}")
        check("true_zero_not_missing", by_sample["c"][0]["conc"] == "0", by_sample["c"][0]["conc"])
        check("range_flag_not_population_outlier", "out_of_range" in b["pH"] or "out_of_range" in b["qc_flags"], b["qc_flags"])
        check("independent_verifier_PASS", result.get("verification", {}).get("status") == "PASS", f"status={result.get('verification', {}).get('status')}, errors={result.get('verification', {}).get('errors')}")
        report_path = out / "quality_report.json"
        original_report = report_path.read_text(encoding="utf-8")
        tampered = json.loads(original_report)
        tampered["counts"]["output_rows"] += 1
        atomic_json(report_path, tampered)
        proc = subprocess.run([sys.executable, str(Path(__file__).with_name("verify_contract.py")), "--case", str(inp / "case.json"), "--out-dir", str(out)], capture_output=True, text=True, check=False)
        check("independent_verifier_FAIL_negative", proc.returncode != 0 and '"FAIL"' in proc.stdout, proc.stdout[-500:])
        report_path.write_text(original_report, encoding="utf-8")

        # Conflicting business keys fail closed without an explicit conflict policy.
        (inp / "values.csv").write_text("sample_id,conc,unit\nA,1,ng/mL\nA,2,ng/mL\n", encoding="utf-8")
        (inp / "workorder.json").write_text(json_text({"business_key": "sample_id", "duplicate_action": "deduplicate", "keep": "first", "metrics": [{"metric": "conc", "source_unit": "ng/mL", "target_unit": "mg/L"}]}), encoding="utf-8")
        out2, work2 = root / "output_conflict", root / "work_conflict"
        ns = argparse.Namespace(case=str(inp / "case.json"), task=str(inp / "task.md"), work=str(work2), out_dir=str(out2))
        execute(ns)
        conflict_rows = list(csv.DictReader((out2 / "cleaned.csv").open(encoding="utf-8")))
        conflict_result = json.loads((out2 / "result.json").read_text(encoding="utf-8"))
        check("conflicting_duplicates_negative_fail_closed", len(conflict_rows) == 2 and conflict_result["status"] == "partial" and all("duplicate_conflict" in r["qc_flags"] for r in conflict_rows), f"rows={len(conflict_rows)}, status={conflict_result['status']}")

        # Missing tables must still produce an honest, contract-filled result.
        empty_in = root / "empty_input"
        empty_in.mkdir()
        empty_case = {"case_id": "NO_TABLE", "output_contract": ["case_id", "status", "uncertainty"]}
        (empty_in / "case.json").write_text(json_text(empty_case), encoding="utf-8")
        (empty_in / "task.md").write_text("No table.\n", encoding="utf-8")
        ns = argparse.Namespace(case=str(empty_in / "case.json"), task=str(empty_in / "task.md"), work=str(root / "empty_work"), out_dir=str(root / "empty_output"))
        no_table_rc = execute(ns)
        no_table = json.loads((root / "empty_output" / "result.json").read_text(encoding="utf-8"))
        check("no_table_honest_FAIL_with_contract", no_table_rc == 2 and no_table["case_id"] == "NO_TABLE" and no_table["status"] == "failed" and no_table["uncertainty"] and no_table.get("verification", {}).get("status") == "PASS", f"rc={no_table_rc}, verification={no_table.get('verification', {}).get('status')}")

        # A readable table without explicit configuration must never report success.
        plain_in = root / "plain_input"
        plain_in.mkdir()
        (plain_in / "case.json").write_text(json_text({"case_id": "NO_CONFIG", "output_contract": ["case_id", "status"]}), encoding="utf-8")
        (plain_in / "task.md").write_text("Clean the table.\n", encoding="utf-8")
        (plain_in / "values.csv").write_text("sample_id,value\nA,0\n", encoding="utf-8")
        plain_out, plain_work = root / "plain_output", root / "plain_work"
        plain_rc = execute(argparse.Namespace(case=str(plain_in / "case.json"), task=str(plain_in / "task.md"), work=str(plain_work), out_dir=str(plain_out)))
        plain_result = json.loads((plain_out / "result.json").read_text(encoding="utf-8"))
        plain_report = json.loads((plain_out / "quality_report.json").read_text(encoding="utf-8"))
        check("no_provenance_cannot_succeed", plain_rc == 0 and plain_result["status"] == "partial" and plain_report["status"] == "partial" and
              any("No explicit workorder/dictionary/rules provenance" in x for x in plain_report["issues"]), plain_result["status"])

        # Unsupported and unmatched explicit steps carry named coverage failures.
        uncovered_in = root / "uncovered_input"
        uncovered_in.mkdir()
        (uncovered_in / "case.json").write_text(json_text({"case_id": "UNCOVERED", "output_contract": ["case_id", "status"]}), encoding="utf-8")
        (uncovered_in / "task.md").write_text("Execute every workorder step.\n", encoding="utf-8")
        (uncovered_in / "values.csv").write_text("sample_id,value\nA,0\n", encoding="utf-8")
        (uncovered_in / "workorder.json").write_text(json_text({"steps": [
            {"action": "convert_unit", "field": "ghost", "from": "ng/mL", "to": "mg/L"},
            {"action": "explode", "field": "value"}]}), encoding="utf-8")
        uncovered_out, uncovered_work = root / "uncovered_output", root / "uncovered_work"
        execute(argparse.Namespace(case=str(uncovered_in / "case.json"), task=str(uncovered_in / "task.md"), work=str(uncovered_work), out_dir=str(uncovered_out)))
        uncovered_result = json.loads((uncovered_out / "result.json").read_text(encoding="utf-8"))
        uncovered_plan = json.loads((uncovered_out / "cleaning_plan.json").read_text(encoding="utf-8"))
        uncovered_rows = list(csv.DictReader((uncovered_out / "cleaned.csv").open(encoding="utf-8")))
        check("unsupported_and_missing_rule_steps_partial", uncovered_result["status"] == "partial" and
              len(uncovered_plan["coverage"]["steps"]) == 2 and all(not x["covered"] for x in uncovered_plan["coverage"]["steps"]) and
              any("unsupported explicit action" in limitation for step in uncovered_plan["coverage"]["steps"] for limitation in step["limitations"]) and
              uncovered_rows[0]["value"] == "0", uncovered_result["uncertainty"])

        # Inject a verifier failure after an otherwise successful run; both statuses must downgrade.
        verify_in = root / "verify_input"
        verify_in.mkdir()
        (verify_in / "case.json").write_text(json_text({"case_id": "VERIFY_DOWNGRADE", "output_contract": ["case_id", "status"]}), encoding="utf-8")
        (verify_in / "task.md").write_text("Apply the explicit range rule.\n", encoding="utf-8")
        (verify_in / "values.csv").write_text("sample_id,value\nA,0\n", encoding="utf-8")
        (verify_in / "workorder.json").write_text(json_text({"metrics": [{"metric": "value", "min": 0, "max": 1, "range_action": "flag"}]}), encoding="utf-8")
        verify_out, verify_work = root / "verify_output", root / "verify_work"
        real_run_verifier = globals()["run_verifier"]
        try:
            globals()["run_verifier"] = lambda case_path, out_dir, work: {"status": "FAIL", "errors": ["injected verifier failure"]}
            execute(argparse.Namespace(case=str(verify_in / "case.json"), task=str(verify_in / "task.md"), work=str(verify_work), out_dir=str(verify_out)))
        finally:
            globals()["run_verifier"] = real_run_verifier
        verify_result = json.loads((verify_out / "result.json").read_text(encoding="utf-8"))
        verify_report = json.loads((verify_out / "quality_report.json").read_text(encoding="utf-8"))
        report_hashes = {x["path"]: x["sha256"] for x in verify_result["artifacts"]}
        check("verifier_failure_downgrades_result_and_report", verify_result["status"] == "partial" and verify_report["status"] == "partial" and
              any("injected verifier failure" in x for x in verify_result["errors"]) and
              any("injected verifier failure" in x for x in verify_report["issues"]) and
              report_hashes.get("quality_report.json") == sha256(verify_out / "quality_report.json"), "result/report partial; refreshed report hash")

        # Latin bytes with several legal legacy decodes are provisional and partial, never silent.
        latin_in = root / "latin_input"
        latin_in.mkdir()
        latin_bytes = "name,value\nSão Paulo,1\n".encode("cp1252")
        (latin_in / "case.json").write_text(json_text({"case_id": "LATIN_AMBIGUOUS", "output_contract": ["case_id", "status"]}), encoding="utf-8")
        (latin_in / "task.md").write_text("Apply the explicit range rule.\n", encoding="utf-8")
        (latin_in / "values.csv").write_bytes(latin_bytes)
        (latin_in / "workorder.json").write_text(json_text({"metrics": [{"metric": "value", "min": 0, "max": 2, "range_action": "flag"}]}), encoding="utf-8")
        latin_out, latin_work = root / "latin_output", root / "latin_work"
        execute(argparse.Namespace(case=str(latin_in / "case.json"), task=str(latin_in / "task.md"), work=str(latin_work), out_dir=str(latin_out)))
        latin_result = json.loads((latin_out / "result.json").read_text(encoding="utf-8"))
        latin_report = json.loads((latin_out / "quality_report.json").read_text(encoding="utf-8"))
        latin_manifest = json.loads((latin_out / "input_manifest.json").read_text(encoding="utf-8"))
        latin_source = next(x for x in latin_manifest["inputs"] if x["path"].endswith("values.csv"))
        latin_cleaned = list(csv.DictReader((latin_out / "cleaned.csv").open(encoding="utf-8")))
        check("ambiguous_encoding_partial_and_original_bytes_preserved", latin_result["status"] == "partial" and
              latin_report["status"] == "partial" and latin_report["input_tables"][0]["encoding"] == "ambiguous:cp1252" and
              any("AMBIGUOUS_ENCODING" in x and "gb18030=" in x and "manual review required" in x for x in latin_report["issues"]) and
              latin_cleaned[0]["name"] == "São Paulo" and
              Path(latin_source["snapshot_path"]).read_bytes() == latin_bytes and (latin_in / "values.csv").read_bytes() == latin_bytes,
              latin_report["input_tables"][0]["encoding"])

        unsupported_case = {"case_id": "UNSUPPORTED_SCHEMA", "output_contract": {"type": "object", "required": ["choice"],
                            "properties": {"choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]}}}}
        unsupported_result = build_result(unsupported_case, "UNSUPPORTED_SCHEMA", "success", "synthetic", out, [], [])
        check("unsupported_contract_downgrades_generation", unsupported_result["status"] == "partial" and
              any("oneOf" in x for x in unsupported_result.get("contract_issues", [])), unsupported_result["status"])

        # Last-resort exception output must not advertise a plan it never wrote.
        emergency_in = root / "emergency_input"
        emergency_in.mkdir()
        (emergency_in / "case.json").write_text("{malformed", encoding="utf-8")
        emergency_out, emergency_work = root / "emergency_output", root / "emergency_work"
        emergency = subprocess.run([sys.executable, str(Path(__file__)), "--case", str(emergency_in / "case.json"),
                                    "--task", str(emergency_in / "missing_task.md"), "--work", str(emergency_work),
                                    "--out-dir", str(emergency_out)], capture_output=True, text=True, timeout=30, check=False)
        emergency_result = json.loads((emergency_out / "result.json").read_text(encoding="utf-8"))
        check("emergency_omits_nonexistent_cleaning_plan", emergency.returncode == 2 and "cleaning_plan" not in emergency_result and
              not (emergency_out / "cleaning_plan.json").exists() and
              all(x.get("path") != "cleaning_plan.json" for x in emergency_result["artifacts"]), emergency.stderr[-200:])
    summary = {"status": "PASS" if not failures else "FAIL", "tests": details, "failures": failures}
    print(json_text(summary))
    return 0 if not failures else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--task", default="/input/task.md")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--out-dir", default="/app/output")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    try:
        return execute(args)
    except Exception as exc:
        # Last-resort contract fill, including malformed JSON and permission/read failures.
        out_dir = Path(args.out_dir)
        work = Path(args.work)
        try:
            work.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            case, case_id = {}, ""
            try:
                case = json.loads(Path(args.case).read_text(encoding="utf-8-sig"))
                case_id = find_case_id(case)
            except Exception:
                pass
            error = f"{exc.__class__.__name__}: {exc}"
            atomic_text(work / "driver_traceback.log", traceback.format_exc())
            report = {"case_id": case_id, "status": "failed", "counts": {"tables": 0, "input_rows": 0, "output_rows": 0, "quarantined_rows": 0, "input_cells": 0, "change_events": 0, "missing_cells": 0, "out_of_range_cells": 0}, "fields": [], "by_action": {}, "issues": [error], "no_imputation": True}
            atomic_json(out_dir / "quality_report.json", report)
            for name, headers in (("cleaned.csv", ["source_file", "source_row", "qc_flags"]), ("quarantine.csv", ["source_file", "source_row", "qc_flags"]), ("changes.csv", ["change_id"]), ("raw_values.csv", ["table", "source_file", "source_row", "column", "raw_value"])):
                atomic_text(out_dir / name, csv_text(headers, []))
            result = build_result(case, case_id, "failed", error, out_dir, [error], [error])
            atomic_json(out_dir / "result.json", result)
        except Exception:
            print(traceback.format_exc(), file=sys.stderr)
        print(f"ERROR: {exc}; see {out_dir / 'result.json'}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
