#!/usr/bin/env python3
"""Validate result.json against the case identifier and its output contract."""
import argparse
import json
import math
import sys
import tempfile
from pathlib import Path


def load_json(path):
    def reject(value):
        raise ValueError("non-finite JSON number: " + value)
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle, parse_constant=reject)


def type_ok(value, expected):
    types = {
        "object": dict, "array": list, "string": str,
        "boolean": bool, "null": type(None),
    }
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return expected in types and isinstance(value, types[expected])


def validate_schema(value, schema, path="$"):
    """Validate a conservative JSON-Schema subset; unknown keywords are not fatal."""
    errors = []
    if not isinstance(schema, dict):
        return errors
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: value is not in enum")
    expected = schema.get("type")
    if expected:
        choices = expected if isinstance(expected, list) else [expected]
        if not any(type_ok(value, item) for item in choices):
            errors.append(f"{path}: expected type {expected}, got {type(value).__name__}")
            return errors
    if isinstance(value, dict):
        required = schema.get("required", [])
        if isinstance(required, list):
            for key in required:
                if key not in value:
                    errors.append(f"{path}: missing required field {key!r}")
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            for key, child in properties.items():
                if key in value:
                    errors.extend(validate_schema(value[key], child, f"{path}.{key}"))
        if schema.get("additionalProperties") is False and isinstance(properties, dict):
            for key in value.keys() - properties.keys():
                errors.append(f"{path}: unexpected field {key!r}")
        for rule, limit, label in (("minProperties", lambda n: len(value) >= n, "minimum"), ("maxProperties", lambda n: len(value) <= n, "maximum")):
            if rule in schema and not limit(schema[rule]):
                errors.append(f"{path}: violates {rule}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: fewer than minItems")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than maxItems")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                errors.extend(validate_schema(item, schema["items"], f"{path}[{index}]"))
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than minLength")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than maxLength")
        if schema.get("pattern"):
            import re
            try:
                if not re.search(schema["pattern"], value):
                    errors.append(f"{path}: does not match pattern")
            except re.error as exc:
                errors.append(f"{path}: invalid contract pattern: {exc}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above maximum")
    for keyword in ("allOf",):
        for child in schema.get(keyword, []):
            errors.extend(validate_schema(value, child, path))
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema:
            matches = sum(not validate_schema(value, child, path) for child in schema[keyword])
            if (keyword == "anyOf" and matches < 1) or (keyword == "oneOf" and matches != 1):
                errors.append(f"{path}: fails {keyword}")
    return errors


def normalize_contract(contract):
    """Return (schema, explicitly required top-level fields)."""
    if isinstance(contract, list):
        return {}, [x for x in contract if isinstance(x, str)]
    if not isinstance(contract, dict):
        return {}, []
    for key in ("json_schema", "schema"):
        if isinstance(contract.get(key), dict):
            return contract[key], []
    schema_keys = {"type", "properties", "required", "items", "$schema", "allOf", "anyOf", "oneOf"}
    if schema_keys & contract.keys():
        return contract, []
    fields = contract.get("fields", contract.get("required_fields"))
    if isinstance(fields, list):
        return {}, [x for x in fields if isinstance(x, str)]
    if isinstance(fields, dict):
        contract = fields
    required = []
    properties = {}
    for key, spec in contract.items():
        required.append(key)
        if isinstance(spec, str) and spec in {"object", "array", "string", "boolean", "number", "integer", "null"}:
            properties[key] = {"type": spec}
        elif isinstance(spec, dict):
            child = dict(spec)
            if child.pop("required", True) is False:
                required.remove(key)
            properties[key] = child
    return {"type": "object", "properties": properties}, required


def verify(case, result):
    errors = []
    if not isinstance(case, dict):
        return ["case.json must contain an object"]
    if not isinstance(result, dict):
        return ["result.json must contain an object"]
    case_id = case.get("case_id")
    if case_id is None:
        errors.append("case.json: missing case_id")
    elif result.get("case_id") != case_id:
        errors.append(f"case_id mismatch: expected {case_id!r}, got {result.get('case_id')!r}")
    schema, required = normalize_contract(case.get("output_contract", {}))
    for key in required:
        if key not in result:
            errors.append(f"$: missing required field {key!r}")
    if schema:
        errors.extend(validate_schema(result, schema))
        if required and isinstance(schema.get("properties"), dict):
            for key in required:
                if key in result and key in schema["properties"]:
                    errors.extend(validate_schema(result[key], schema["properties"][key], f"$.{key}"))
    return errors


def self_test():
    case = {"case_id": "demo", "output_contract": {"type": "object", "required": ["case_id", "items"], "properties": {"case_id": {"type": "string"}, "items": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["value"], "properties": {"value": {"type": "number"}}}}}}}
    good = {"case_id": "demo", "items": [{"value": 1.5}], "status": "partial"}
    assert not verify(case, good), verify(case, good)
    assert verify(case, {"case_id": "wrong", "items": []})
    assert verify(case, {"case_id": "demo", "items": [{"value": "1.5"}]})
    fields = {"case_id": "demo", "output_contract": {"fields": {"answer": "string", "notes": {"type": "array", "required": False}}}}
    assert not verify(fields, {"case_id": "demo", "answer": "ok"})
    assert verify(fields, {"case_id": "demo"})
    with tempfile.TemporaryDirectory() as tmp:
        cp, rp = Path(tmp, "case.json"), Path(tmp, "result.json")
        cp.write_text(json.dumps(case), encoding="utf-8")
        rp.write_text(json.dumps(good), encoding="utf-8")
        assert not verify(load_json(cp), load_json(rp))
    print("verify_contract self-test: PASS")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="Path to input case.json")
    parser.add_argument("--result", help="Path to output result.json")
    parser.add_argument("--self-test", action="store_true", help="Run built-in positive and negative tests")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.case or not args.result:
        parser.error("--case and --result are required unless --self-test is used")
    try:
        errors = verify(load_json(args.case), load_json(args.result))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"CONTRACT ERROR: {exc}", file=sys.stderr)
        return 2
    if errors:
        print("CONTRACT FAIL", file=sys.stderr)
        for error in errors:
            print("- " + error, file=sys.stderr)
        return 1
    print("CONTRACT PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
