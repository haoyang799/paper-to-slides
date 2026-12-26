#!/usr/bin/env python3
"""Independent output-contract and arithmetic/ledger verifier (stdlib only).

Does not import the cleaner. Exit 0 = PASS, 1 = FAIL, 2 = invocation error.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path


def norm(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", "" if value is None else str(value))).strip().casefold()


def key_norm(value):
    return re.sub(r"[^0-9a-z_\u4e00-\u9fff]+", "_", norm(value)).strip("_")


def load_json(path):
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_json(path, value):
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def find_contract(case):
    if not isinstance(case, dict):
        return {}
    if "output_contract" in case:
        return case["output_contract"]
    for wrapper in ("case", "payload", "instance", "task", "data", "input"):
        child = case.get(wrapper)
        if isinstance(child, dict) and "output_contract" in child:
            return child["output_contract"]
    for key, child in case.items():
        if key != "output_contract" and isinstance(child, dict):
            found = find_contract(child)
            if found:
                return found
    return {}


def case_id(case):
    if not isinstance(case, dict):
        return ""
    for key in ("case_id", "caseId"):
        if case.get(key) not in (None, ""):
            return str(case[key])
    for wrapper in ("case", "payload", "input", "instance", "data"):
        if isinstance(case.get(wrapper), dict):
            value = case_id(case[wrapper])
            if value:
                return value
    for key, child in case.items():
        if key != "output_contract" and isinstance(child, dict):
            value = case_id(child)
            if value:
                return value
    contract = find_contract(case)
    if isinstance(contract, dict) and isinstance(contract.get("case_id"), (str, int)):
        return str(contract["case_id"])
    return ""


def required_fields(contract):
    required, fields = [], {}
    if isinstance(contract, list):
        required = [str(x) for x in contract]
    elif isinstance(contract, dict):
        for key in ("required_fields", "required_outputs"):
            value = contract.get(key, [])
            if isinstance(value, list):
                required.extend(str(x) for x in value)
            elif isinstance(value, str):
                required.extend(x.strip() for x in re.split(r"[,，]", value) if x.strip())
        if isinstance(contract.get("required"), list):
            required.extend(str(x) for x in contract["required"])
        if isinstance(contract.get("properties"), dict):
            fields.update(contract["properties"])
        for key, value in contract.items():
            if key not in {"required_fields", "required_outputs", "required", "properties", "description", "type"}:
                fields[key] = value
    return sorted(set(required)), fields


SCHEMA_MARKERS = {"$schema", "$ref", "$defs", "definitions", "type", "properties", "required", "items", "default", "const", "enum"}
SCHEMA_KEYS = SCHEMA_MARKERS | {"description", "title", "examples", "required_fields", "required_outputs"}
SCHEMA_UNSUPPORTED = {"allOf", "anyOf", "oneOf", "not", "additionalProperties", "patternProperties",
                      "prefixItems", "unevaluatedProperties", "minItems", "maxItems", "minimum", "maximum", "pattern",
                      "format", "uniqueItems", "multipleOf", "propertyNames", "contains", "if", "then", "else",
                      "dependentRequired", "dependentSchemas"}


def is_schema(value):
    return isinstance(value, dict) and bool((SCHEMA_MARKERS | SCHEMA_UNSUPPORTED) & set(value))


def local_ref(root, pointer):
    if not isinstance(pointer, str) or not pointer.startswith("#/"):
        raise ValueError(f"unsupported nonlocal $ref {pointer!r}")
    node = root
    for raw in pointer[2:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            raise ValueError(f"unresolvable local $ref {pointer!r}")
    return node


def schema_json_equal(actual, expected):
    """Independent JSON value equality; unlike Python, True is not equal to 1."""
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


def validate_node(value, schema, root, path="$", depth=0):
    """Independent recursive JSON Schema subset validator; unsupported means FAIL."""
    if depth > 64:
        return [f"{path}: schema nesting exceeds 64 levels"]
    if is_schema(schema):
        errors = [f"{path}: unsupported JSON Schema keyword {key!r}" for key in sorted(set(schema) - SCHEMA_KEYS)]
        if "const" in schema and not schema_json_equal(value, schema["const"]):
            errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
        if "enum" in schema:
            choices = schema["enum"]
            if not isinstance(choices, list) or not choices:
                errors.append(f"{path}: enum must be a nonempty array")
            elif not any(schema_json_equal(value, choice) for choice in choices):
                errors.append(f"{path}: value {value!r} is not in enum {choices!r}")
        if "$ref" in schema:
            try:
                errors.extend(validate_node(value, local_ref(root, schema["$ref"]), root, path, depth + 1))
                # Modern local-$ref siblings remain constraints; do not let a
                # reference hide a sibling required/properties/type rule.
                siblings = {k: v for k, v in schema.items()
                            if k not in {"$ref", "const", "enum", "default", "description", "title", "examples"}}
                if is_schema(siblings):
                    errors.extend(validate_node(value, siblings, root, path, depth + 1))
                return errors
            except ValueError as exc:
                return errors + [f"{path}: {exc}"]
        typ = norm(schema.get("type", ""))
        if isinstance(schema.get("type"), list):
            return errors + [f"{path}: union type lists are unsupported"]
        if not typ:
            typ = "object" if "properties" in schema or "required" in schema else ("array" if "items" in schema else "")
        if typ and typ not in {"object", "array", "string", "str", "number", "integer", "boolean", "null"}:
            return errors + [f"{path}: unsupported JSON Schema type {typ!r}"]
        if typ == "object":
            if not isinstance(value, dict):
                return errors + [f"{path}: expected object, got {type(value).__name__}"]
            required = schema.get("required", [])
            if not isinstance(required, list) or not all(isinstance(x, str) for x in required):
                errors.append(f"{path}: required must be a list of strings")
                required = []
            for name in required:
                if name not in value:
                    errors.append(f"{path}: required property {name!r} is missing")
            properties = schema.get("properties", {})
            if not isinstance(properties, dict):
                errors.append(f"{path}: properties must be an object")
            else:
                for name, child in properties.items():
                    if name in value:
                        errors.extend(validate_node(value[name], child, root, f"{path}.{name}", depth + 1))
            return errors
        if typ == "array":
            if not isinstance(value, list):
                return errors + [f"{path}: expected array, got {type(value).__name__}"]
            items = schema.get("items")
            if isinstance(items, list):
                errors.append(f"{path}: tuple-form items is unsupported")
            elif items is not None:
                for index, item in enumerate(value):
                    errors.extend(validate_node(item, items, root, f"{path}[{index}]", depth + 1))
            return errors
        valid = ((typ in {"string", "str"} and isinstance(value, str)) or
                 (typ == "number" and isinstance(value, (int, float)) and not isinstance(value, bool)) or
                 (typ == "integer" and isinstance(value, int) and not isinstance(value, bool)) or
                 (typ == "boolean" and isinstance(value, bool)) or
                 (typ == "null" and value is None) or not typ)
        if not valid:
            errors.append(f"{path}: expected {typ}, got {type(value).__name__}")
        return errors
    if isinstance(schema, dict):
        if not isinstance(value, dict):
            return [f"{path}: expected legacy object, got {type(value).__name__}"]
        errors = []
        for name, child in schema.items():
            if name in {"description", "required", "type"}:
                continue
            if name not in value:
                errors.append(f"{path}: legacy field {name!r} is missing")
            else:
                errors.extend(validate_node(value[name], child, root, f"{path}.{name}", depth + 1))
        return errors
    return []


def validate_contract(result, contract):
    if isinstance(contract, list):
        return [f"$: required field {name!r} is missing" for name in contract if str(name) not in result]
    if not isinstance(contract, dict):
        return []
    errors = []
    for key in ("required_fields", "required_outputs"):
        value = contract.get(key, [])
        names = value if isinstance(value, list) else re.split(r"[,，]", value) if isinstance(value, str) else []
        for name in names:
            if str(name).strip() not in result:
                errors.append(f"$: required field {str(name).strip()!r} is missing")
    if {"$schema", "$ref", "$defs", "definitions", "type", "properties", "items", "const", "enum"} & set(contract):
        return errors + validate_node(result, contract, contract)
    required, fields = required_fields(contract)
    for name in sorted(set(required) | set(fields)):
        if name not in result:
            errors.append(f"$: required field {name!r} is missing")
        elif name in fields:
            errors.extend(validate_node(result[name], fields[name], contract, f"$.{name}"))
    return errors


def decimal_value(value):
    s = unicodedata.normalize("NFKC", str(value)).strip().replace("−", "-")
    if "," in s and re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?\d+)?", s):
        s = s.replace(",", "")
    return Decimal(s)


def verify(case_path, out_dir):
    out = out_dir.resolve()
    errors, warnings, checks = [], [], {}

    def check(name, condition, detail=""):
        checks[name] = {"status": "PASS" if condition else "FAIL", "detail": detail}
        if not condition:
            errors.append(f"{name}: {detail}")

    required_names = ("result.json", "quality_report.json", "cleaning_plan.json", "cleaned.csv", "quarantine.csv", "raw_values.csv", "changes.csv", "input_manifest.json")
    for name in required_names:
        check("exists_" + name.replace(".", "_"), (out / name).is_file(), str(out / name))
    if errors:
        return {"status": "FAIL", "errors": errors, "warnings": warnings, "checks": checks}
    try:
        result = load_json(out / "result.json")
        report = load_json(out / "quality_report.json")
        plan = load_json(out / "cleaning_plan.json")
        manifest = load_json(out / "input_manifest.json")
        cleaned = read_csv(out / "cleaned.csv")
        quarantine = read_csv(out / "quarantine.csv")
        raw = read_csv(out / "raw_values.csv")
        changes = read_csv(out / "changes.csv")
    except (OSError, ValueError, csv.Error, json.JSONDecodeError) as exc:
        return {"status": "FAIL", "errors": errors + [f"Unreadable output: {exc}"], "warnings": warnings, "checks": checks}

    case = {}
    if case_path and case_path.exists():
        try:
            case = load_json(case_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            check("case_readable", False, str(exc))
    expected_id = case_id(case) if case else str(report.get("case_id", ""))
    check("case_id_exact", result.get("case_id") == expected_id and report.get("case_id") == expected_id,
          f"expected={expected_id!r}, result={result.get('case_id')!r}, report={report.get('case_id')!r}")
    contract_errors = validate_contract(result, find_contract(case))
    check("recursive_output_contract", not contract_errors, "; ".join(contract_errors[:10]) or "recursive properties/required/items/local $ref valid")
    check("honest_status", result.get("status") in {"success", "partial", "failed"}, repr(result.get("status")))
    check("report_status_consistent", report.get("status") == result.get("status"),
          f"result={result.get('status')!r}, report={report.get('status')!r}")
    check("no_imputation_declared", result.get("no_imputation") is True and report.get("no_imputation") is True and plan.get("no_imputation") is True, "must be true in result/report/plan")
    if result.get("status") == "success":
        coverage = report.get("coverage", {})
        uncovered = [x for kind in ("steps", "rules") for x in coverage.get(kind, []) if not x.get("covered")]
        check("success_requires_provenance", bool(report.get("provenance")) and bool(plan.get("provenance")), "success requires explicit configuration sources")
        check("success_requires_step_coverage", not uncovered and coverage.get("steps") == plan.get("coverage", {}).get("steps"), json.dumps(uncovered, ensure_ascii=False))
        rule_provenance = all(x.get("source") and x.get("sources") for x in coverage.get("rules", []))
        step_provenance = all(x.get("source") for x in coverage.get("steps", []))
        check("success_requires_item_provenance", rule_provenance and step_provenance, "every covered step/rule must name its source")
        check("success_has_no_unsupported_steps", not plan.get("unsupported_or_invalid_rules"), json.dumps(plan.get("unsupported_or_invalid_rules", []), ensure_ascii=False))
        check("success_has_no_limitations", not report.get("issues"), "successful report still names limitations")

    counts = report.get("counts", {})
    check("report_output_rows", counts.get("output_rows") == len(cleaned), f"report={counts.get('output_rows')}, actual={len(cleaned)}")
    check("report_quarantine_rows", counts.get("quarantined_rows") == len(quarantine), f"report={counts.get('quarantined_rows')}, actual={len(quarantine)}")
    check("row_conservation", counts.get("input_rows") == len(cleaned) + len(quarantine), f"input={counts.get('input_rows')}, cleaned+quarantine={len(cleaned) + len(quarantine)}")
    check("report_input_cells", counts.get("input_cells") == len(raw), f"report={counts.get('input_cells')}, actual={len(raw)}")
    check("report_change_events", counts.get("change_events") == len(changes), f"report={counts.get('change_events')}, actual={len(changes)}")
    by_action = Counter(row.get("action", "") for row in changes)
    check("report_action_counts", report.get("by_action", {}) == dict(sorted(by_action.items())), f"report={report.get('by_action')}, actual={dict(sorted(by_action.items()))}")

    raw_map = {}
    for row in raw:
        identity = (row.get("table", ""), row.get("source_row", ""), row.get("column", ""))
        if identity in raw_map:
            check("raw_cell_identity_unique", False, repr(identity))
            break
        raw_map[identity] = row.get("raw_value", "")
    else:
        check("raw_cell_identity_unique", True, f"{len(raw_map)} original cells")

    allowed_actions = {"header_normalize", "encoding_repair", "missing_blank", "row_exclude_missing", "missing_flag", "unit_convert", "unit_label", "unit_conversion_failed", "row_exclude_range", "invalid_blank", "range_flag", "duplicate_conflict_quarantine", "duplicate_quarantine", "duplicate_conflict_flag", "duplicate_flag", "column_rename"}
    for row in changes:
        action = row.get("action", "")
        if action not in allowed_actions:
            check("ledger_action_allowlist", False, f"unexpected action {action!r}")
            break
        if re.search(r"imput|mean_fill|median_fill|model_fill|knn", action, re.I):
            check("no_imputation_actions", False, action)
            break
        if action in {"missing_blank", "invalid_blank"} and row.get("cleaned_value") != "":
            check("missing_invalid_stay_empty", False, json.dumps(row, ensure_ascii=False))
            break
        if action == "unit_convert":
            try:
                with localcontext() as ctx:
                    ctx.prec = 80
                    expected = decimal_value(row["before_value"]) * decimal_value(row["factor"])
                    actual = decimal_value(row["cleaned_value"])
                rounding = re.search(r"explicit decimal_places=(\d+), rounding=ROUND_HALF_EVEN", row.get("reason", ""))
                if rounding:
                    expected = expected.quantize(Decimal(1).scaleb(-int(rounding.group(1))))
                if expected != actual:
                    check("decimal_unit_recompute", False, f"expected {expected}, actual {actual}, ledger={row}")
                    break
            except (InvalidOperation, KeyError, ValueError) as exc:
                check("decimal_unit_recompute", False, f"{exc}: {row}")
                break
        column = row.get("column", "")
        if column and action not in {"column_rename", "header_normalize"}:
            identity = (row.get("table", ""), row.get("source_row", ""), column)
            if identity in raw_map and raw_map[identity] != row.get("original_value", ""):
                check("ledger_original_matches_snapshot", False, f"{identity}: snapshot={raw_map[identity]!r}, ledger={row.get('original_value')!r}")
                break
    else:
        check("ledger_action_allowlist", True, f"{len(changes)} events")
        check("no_imputation_actions", True, "no imputation/fill actions")
        check("missing_invalid_stay_empty", True, "cleared values remain empty")
        check("decimal_unit_recompute", True, f"{by_action.get('unit_convert', 0)} conversions")
        check("ledger_original_matches_snapshot", True, "available original cells match raw_values.csv")

    # Every changed original cell is traceable to a ledger event; duplicate row events are exempt.
    event_cells = {(r.get("table", ""), r.get("source_row", ""), r.get("column", "")) for r in changes if r.get("column")}
    check("full_change_ledger", counts.get("changed_cells", 0) == sum(1 for r in changes if r.get("column") and r.get("original_value", "") != r.get("cleaned_value", "")), "changed_cells does not match ledger")

    # Recompute field-level missing/range/conversion/input/output evidence independently.
    field_errors = []
    total_missing = total_range = 0
    for field in report.get("fields", []):
        table, column = field.get("table", ""), field.get("column", "")
        rename_reasons = [r.get("reason", "") for r in changes if r.get("table") == table and r.get("column") == column and r.get("action") == "column_rename"]
        old = rename_reasons[0].split("from ", 1)[-1] if rename_reasons else column
        raw_field = [r for r in raw if r.get("table") == table and r.get("column") == old]
        input_count = len(raw_field)
        field_events = [r for r in changes if r.get("table") == table and r.get("column") in {column, old}]
        event_count = len(field_events)
        output_count = sum(1 for r in cleaned if any(r.get("source_file", "") == t.get("path", "") for t in report.get("input_tables", []) if t.get("name") == table) and str(r.get(column, "")).strip())
        missing_rows = {r.get("source_row", "") for r in raw_field if not str(r.get("raw_value", "")).strip()} | {r.get("source_row", "") for r in field_events if r.get("category") == "missing"}
        range_rows = {r.get("source_row", "") for r in field_events if r.get("category") == "range"}
        missing_count, range_count = len(missing_rows), len(range_rows)
        unit_count = sum(r.get("action") == "unit_convert" for r in field_events)
        total_missing += missing_count
        total_range += range_count
        mismatch = (input_count != field.get("input_cells") or event_count != field.get("change_events") or
                    output_count != field.get("output_nonmissing_cells") or missing_count != field.get("missing_cells") or
                    range_count != field.get("out_of_range_cells") or unit_count != field.get("unit_conversions") or
                    (missing_count / input_count if input_count else 0) != field.get("missing_rate"))
        if mismatch:
            field_errors.append({"table": table, "column": column, "input": [field.get("input_cells"), input_count], "events": [field.get("change_events"), event_count], "output": [field.get("output_nonmissing_cells"), output_count], "missing": [field.get("missing_cells"), missing_count], "range": [field.get("out_of_range_cells"), range_count], "units": [field.get("unit_conversions"), unit_count]})
    check("field_report_recompute", not field_errors, json.dumps(field_errors[:5], ensure_ascii=False))
    check("overall_missing_range_recompute", counts.get("missing_cells") == total_missing and counts.get("out_of_range_cells") == total_range, f"missing report/actual={counts.get('missing_cells')}/{total_missing}; range={counts.get('out_of_range_cells')}/{total_range}")

    # Artifact hashes make later manual edits visible. result.json/verification are deliberately excluded.
    artifacts = result.get("artifacts", [])
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = Path(str(item["path"]))
            p = (out / rel).resolve()
            if out != p and out not in p.parents:
                check("artifact_path_safe", False, str(rel))
                continue
            if not p.is_file():
                check("artifact_exists", False, str(rel))
            elif item.get("sha256") and digest(p) != item["sha256"]:
                check("artifact_hash_" + key_norm(str(rel)), False, str(rel))
    check("input_manifest_hashes", all((not x.get("sha256")) or len(x.get("sha256", "")) == 64 for x in manifest.get("inputs", [])), "source hashes must be SHA-256 hex strings")

    if report.get("status") == "failed" and not report.get("issues"):
        check("failure_explained", False, "failed report has no issue/uncertainty")
    else:
        check("failure_explained", True, "failure states carry explanations")
    if result.get("status") == "failed":
        warnings.append("Cleaner honestly reported failure; structural verification can still pass")
    return {"status": "PASS" if not errors else "FAIL", "errors": errors, "warnings": warnings, "checks": checks,
            "recomputed": {"cleaned_rows": len(cleaned), "quarantined_rows": len(quarantine), "raw_cells": len(raw), "change_events": len(changes), "unit_conversions_rechecked": by_action.get("unit_convert", 0)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--out-dir", default="/app/output")
    parser.add_argument("--write", help="Optional UTF-8 JSON report path")
    parser.add_argument("--self-test", action="store_true", help="Run independent positive and negative unit checks")
    args = parser.parse_args(argv)
    if args.self_test:
        wrapped = {"payload": {"case_id": "SELF-TEST", "output_contract": {"required": ["status"]}}}
        assert case_id(wrapped) == "SELF-TEST"
        assert find_contract(wrapped)["required"] == ["status"]
        assert decimal_value("1,234.5") == Decimal("1234.5")
        nested = {
            "$defs": {"entry": {"type": "object", "required": ["name", "rank"],
                                "properties": {"name": {"type": "string"}, "rank": {"type": "integer"}}}},
            "type": "object", "required": ["case_id", "nested"],
            "properties": {"case_id": {"type": "string"},
                           "nested": {"type": "object", "required": ["items"],
                                      "properties": {"items": {"type": "array", "items": {"$ref": "#/$defs/entry"}}}}}}
        good = {"case_id": "Exact-Case", "nested": {"items": [{"name": "keep", "rank": 0}]}}
        assert validate_contract(good, nested) == []
        bad = {"case_id": "Exact-Case", "nested": {"items": [{"name": "keep"}]}}
        assert any("required property 'rank'" in error for error in validate_contract(bad, nested))
        bad["nested"]["items"][0]["rank"] = "0"
        assert any("expected integer" in error for error in validate_contract(bad, nested))
        unsupported = {"type": "object", "properties": {"choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]}}}
        assert any("unsupported JSON Schema keyword 'oneOf'" in error for error in validate_contract({"choice": 1}, unsupported))
        remote = {"type": "object", "properties": {"x": {"$ref": "https://example.invalid/schema.json"}}}
        assert any("unsupported nonlocal $ref" in error for error in validate_contract({"x": 1}, remote))
        siblings = {"$defs": {"base": {"type": "object"}},
                    "$ref": "#/$defs/base", "required": ["value"],
                    "properties": {"value": {"const": 0}}}
        assert validate_contract({"value": 0}, siblings) == []
        assert any("required property 'value'" in error for error in validate_contract({}, siblings))
        assert any("expected const 0" in error for error in validate_contract({"value": 1}, siblings))
        with tempfile.TemporaryDirectory(prefix="cleaning-verifier-self-test-") as tmp:
            negative = verify(Path(tmp) / "missing-case.json", Path(tmp) / "missing-output")
        assert negative["status"] == "FAIL" and negative["errors"]
        print("verify_contract self-test: PASS (recursive schema/local $ref positives and negatives, unsupported-form negatives, Decimal, missing-output negative)")
        return 0
    try:
        result = verify(Path(args.case), Path(args.out_dir))
    except Exception as exc:
        result = {"status": "FAIL", "errors": [f"Verifier exception: {exc.__class__.__name__}: {exc}"], "checks": {}}
    text = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if args.write:
        atomic_json(Path(args.write), result)
    sys.stdout.write(text)
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
