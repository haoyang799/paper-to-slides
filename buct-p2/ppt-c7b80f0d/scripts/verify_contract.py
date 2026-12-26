#!/usr/bin/env python3
"""Validate result.json against case_id and the original output_contract.

Standard library only. The validator implements a conservative JSON-Schema subset;
unsupported annotation keywords are ignored, while malformed supported rules fail.
"""
import argparse
import json
import math
import re
import sys
import tempfile
from pathlib import Path


def load_json(path):
    def reject(value):
        raise ValueError("non-finite JSON number: " + value)
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle, parse_constant=reject)


def type_ok(value, expected):
    types = {"object": dict, "array": list, "string": str,
             "boolean": bool, "null": type(None)}
    if expected == "number":
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value))
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return expected in types and isinstance(value, types[expected])


def _resolve_ref(root, ref):
    """Resolve a local JSON Pointer, including object keys and array indices."""
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    node = root
    for raw in ref[2:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and re.fullmatch(r"0|[1-9]\d*", key):
            index = int(key)
            if index >= len(node):
                return None
            node = node[index]
        else:
            return None
    return node if isinstance(node, dict) else None


def validate_schema(value, schema, path="$", root=None, depth=0):
    """Validate common data keywords without pretending to be a full JSON Schema engine."""
    errors = []
    if not isinstance(schema, dict):
        return errors
    if depth > 80:
        return [path + ": schema recursion limit exceeded"]
    root = root or schema
    if "$ref" in schema:
        target = _resolve_ref(root, schema["$ref"])
        if target is None:
            errors.append(path + ": unsupported or unresolved local $ref " + repr(schema["$ref"]))
        else:
            errors.extend(validate_schema(value, target, path, root, depth + 1))
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema:
        if not isinstance(schema["enum"], list) or value not in schema["enum"]:
            errors.append(f"{path}: value is not in enum")
    expected = schema.get("type")
    if expected:
        choices = expected if isinstance(expected, list) else [expected]
        if not any(isinstance(item, str) and type_ok(value, item) for item in choices):
            errors.append(f"{path}: expected type {expected}, got {type(value).__name__}")
            return errors
    if isinstance(value, dict):
        required = schema.get("required", [])
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    errors.append(f"{path}: missing required field {key!r}")
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            for key, child in properties.items():
                if key in value:
                    errors.extend(validate_schema(value[key], child, f"{path}.{key}", root, depth + 1))
        if schema.get("additionalProperties") is False and isinstance(properties, dict):
            for key in value.keys() - properties.keys():
                errors.append(f"{path}: unexpected field {key!r}")
        dependent = schema.get("dependentRequired", {})
        if isinstance(dependent, dict):
            for key, requirements in dependent.items():
                if key in value and isinstance(requirements, list):
                    for other in requirements:
                        if isinstance(other, str) and other not in value:
                            errors.append(f"{path}: {key!r} requires {other!r}")
        for rule, comparison, label in (
                ("minProperties", lambda n, limit: n >= limit, "minimum"),
                ("maxProperties", lambda n, limit: n <= limit, "maximum")):
            if rule in schema:
                try:
                    if not comparison(len(value), schema[rule]):
                        errors.append(f"{path}: violates {rule}")
                except TypeError:
                    errors.append(f"{path}: invalid {rule}")
    if isinstance(value, list):
        for rule, passes in (("minItems", lambda limit: len(value) >= limit),
                             ("maxItems", lambda limit: len(value) <= limit)):
            if rule in schema:
                try:
                    if not passes(schema[rule]):
                        errors.append(f"{path}: violates {rule}")
                except TypeError:
                    errors.append(f"{path}: invalid {rule}")
        if schema.get("uniqueItems") is True:
            encoded = [json.dumps(item, sort_keys=True, ensure_ascii=False) for item in value]
            if len(encoded) != len(set(encoded)):
                errors.append(f"{path}: items are not unique")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                errors.extend(validate_schema(item, schema["items"], f"{path}[{index}]", root, depth + 1))
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list):
            for index, child in enumerate(prefix[:len(value)]):
                errors.extend(validate_schema(value[index], child, f"{path}[{index}]", root, depth + 1))
    if isinstance(value, str):
        for rule, passes in (("minLength", lambda limit: len(value) >= limit),
                             ("maxLength", lambda limit: len(value) <= limit)):
            if rule in schema:
                try:
                    if not passes(schema[rule]):
                        errors.append(f"{path}: violates {rule}")
                except TypeError:
                    errors.append(f"{path}: invalid {rule}")
        if schema.get("pattern"):
            try:
                if not re.search(schema["pattern"], value):
                    errors.append(f"{path}: does not match pattern")
            except (re.error, TypeError) as exc:
                errors.append(f"{path}: invalid contract pattern: {exc}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        for rule, passes in (("minimum", lambda limit: value >= limit),
                             ("maximum", lambda limit: value <= limit),
                             ("exclusiveMinimum", lambda limit: value > limit),
                             ("exclusiveMaximum", lambda limit: value < limit)):
            if rule in schema:
                try:
                    if not passes(schema[rule]):
                        errors.append(f"{path}: violates {rule}")
                except TypeError:
                    errors.append(f"{path}: invalid {rule}")
        if "multipleOf" in schema:
            try:
                quotient = value / schema["multipleOf"]
                if not math.isclose(quotient, round(quotient), abs_tol=1e-9):
                    errors.append(f"{path}: is not a multipleOf value")
            except (TypeError, ZeroDivisionError):
                errors.append(f"{path}: invalid multipleOf")
    for child in schema.get("allOf", []):
        errors.extend(validate_schema(value, child, path, root, depth + 1))
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema and isinstance(schema[keyword], list):
            matches = sum(not validate_schema(value, child, path, root, depth + 1)
                          for child in schema[keyword])
            if (keyword == "anyOf" and matches < 1) or (keyword == "oneOf" and matches != 1):
                errors.append(f"{path}: fails {keyword}")
    if "not" in schema and not validate_schema(value, schema["not"], path, root, depth + 1):
        errors.append(f"{path}: matches forbidden 'not' schema")
    return errors


def normalize_contract(contract):
    """Return (schema, explicitly required top-level fields), preserving the original schema."""
    if isinstance(contract, list):
        return {}, [x for x in contract if isinstance(x, str)]
    if not isinstance(contract, dict):
        return {}, []
    for key in ("json_schema", "schema"):
        if isinstance(contract.get(key), dict):
            return contract[key], []
    schema_keys = {"type", "properties", "required", "items", "$schema", "$ref",
                   "allOf", "anyOf", "oneOf", "not", "$defs", "definitions"}
    if schema_keys & contract.keys():
        return contract, []
    fields = contract.get("fields", contract.get("required_fields"))
    if isinstance(fields, list):
        return {}, [x for x in fields if isinstance(x, str)]
    if isinstance(fields, dict):
        contract = fields
    required, properties = [], {}
    for key, spec in contract.items():
        if not isinstance(key, str):
            continue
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
    if not isinstance(case, dict):
        return ["case.json must contain an object"]
    if not isinstance(result, dict):
        return ["result.json must contain an object"]
    errors = []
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
                    errors.extend(validate_schema(result[key], schema["properties"][key], f"$.{key}", schema))
    return errors


def self_test():
    case = {"case_id": "demo", "output_contract": {
        "type": "object", "required": ["case_id", "items", "meta"],
        "properties": {"case_id": {"type": "string"},
                       "items": {"type": "array", "minItems": 1, "uniqueItems": True,
                                 "items": {"$ref": "#/$defs/item"}},
                       "meta": {"type": "object", "required": ["status"],
                                "properties": {"status": {"enum": ["success", "partial"]}},
                                "additionalProperties": False}},
        "$defs": {"item": {"type": "object", "required": ["value"],
                           "properties": {"value": {"type": "number", "minimum": 0}}}}}}
    good = {"case_id": "demo", "items": [{"value": 1.5}], "meta": {"status": "partial"}}
    assert not verify(case, good), verify(case, good)
    assert verify(case, {"case_id": "wrong", "items": [], "meta": {"status": "partial"}})
    assert verify(case, {"case_id": "demo", "items": [{"value": "1.5"}], "meta": {"status": "partial"}})
    assert verify(case, {"case_id": "demo", "items": ["not-an-object"], "meta": {"status": "partial"}})
    assert verify(case, {"case_id": "demo", "items": [{"value": -1}], "meta": {"status": "bad", "extra": 1}})
    # Local refs must be resolved recursively before object/items validation;
    # JSON Pointer array indices are valid too. Object items reject strings.
    recursive = {"case_id": "demo", "output_contract": {
        "allOf": [{"$ref": "#/definitions/0"}],
        "definitions": [{"type": "object", "required": ["artifacts", "status"],
                         "properties": {
                             "artifacts": {"type": "array", "minItems": 1,
                                           "items": {"$ref": "#/definitions/1"}},
                             "status": {"const": "success"}}},
                        {"type": "object", "required": ["path"],
                         "properties": {"path": {"type": "string"}},
                         "additionalProperties": False}]}}
    assert not verify(recursive, {"case_id": "demo", "artifacts": [{"path": "presentation.pptx"}],
                                  "status": "success"})
    for actual_status in ("partial", "failed"):
        errors = verify(recursive, {"case_id": "demo", "artifacts": ["not-an-object"],
                                    "status": actual_status})
        assert any("expected type object" in error for error in errors), errors
        assert any("expected const 'success'" in error for error in errors), errors
    assert verify(recursive, {"case_id": "demo", "artifacts": [], "status": "success"})
    unresolved = {"case_id": "demo", "output_contract": {"$ref": "#/definitions/missing"}}
    assert any("unresolved local $ref" in error for error in verify(unresolved, {"case_id": "demo"}))
    fields = {"case_id": "demo", "output_contract": {"fields": {
        "answer": "string", "notes": {"type": "array", "required": False}}}}
    assert not verify(fields, {"case_id": "demo", "answer": "ok"})
    assert verify(fields, {"case_id": "demo"})
    assert verify(fields, {"case_id": "demo", "answer": 3})
    with tempfile.TemporaryDirectory(prefix="contract-self-test-") as tmp:
        cp, rp = Path(tmp, "case.json"), Path(tmp, "result.json")
        cp.write_text(json.dumps(case), encoding="utf-8")
        rp.write_text(json.dumps(good), encoding="utf-8")
        assert not verify(load_json(cp), load_json(rp))
    print("verify_contract self-test: PASS (positive, negative, recursive/array-pointer $ref, object items, const status, fields)")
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
