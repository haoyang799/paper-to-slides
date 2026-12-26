#!/usr/bin/env python3
"""Validate result.json against the case identifier and its output contract."""
import argparse
import json
import math
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote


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


def resolve_schema(schema, root_schema=None):
    """Resolve a local JSON-Pointer $ref chain, retaining modern sibling keywords."""
    if not isinstance(schema, dict):
        return schema
    root = root_schema if isinstance(root_schema, dict) else schema
    seen = set()

    def resolve(current):
        if not isinstance(current, dict) or "$ref" not in current:
            return current
        reference = current["$ref"]
        if not isinstance(reference, str) or reference != "#" and not reference.startswith("#/"):
            raise ValueError("only local JSON-Pointer $ref values are supported: %r" % (reference,))
        if reference in seen:
            raise ValueError("circular $ref chain without value descent: " + reference)
        seen.add(reference)
        target = root
        if reference != "#":
            pointer = unquote(reference[1:])
            for raw in pointer.lstrip("/").split("/"):
                token = raw.replace("~1", "/").replace("~0", "~")
                try:
                    if isinstance(target, list):
                        target = target[int(token)]
                    elif isinstance(target, dict):
                        target = target[token]
                    else:
                        raise KeyError(token)
                except (KeyError, IndexError, ValueError, TypeError) as exc:
                    raise ValueError("unresolvable local $ref: " + reference) from exc
        if not isinstance(target, dict):
            raise ValueError("local $ref does not identify a schema object: " + reference)
        resolved = dict(resolve(target))
        siblings = {key: child for key, child in current.items() if key != "$ref"}
        # Modern $ref siblings are independent constraints, not replacement values.
        return {"allOf": [resolved, siblings]} if siblings else resolved

    return resolve(schema)


def _artifact_path_field(schema, key, path):
    if any(schema.get(marker) is True for marker in ("artifact_path", "x-artifact-path", "file_path")):
        return True
    normalized = key.lower()
    if normalized in {"path", "file", "file_path", "artifact_path"}:
        return True
    return bool(re.search(
        r"artifact|output|files?|pptx?|presentation|deck|pdf|png|preview|render|evidence|ledger|"
        r"slide_plan|audit|run_log|change_log|deck_diff|snapshot", normalized))


def _validate_artifact_path(value, schema, path, key, output_root):
    """Declared artifact strings must identify real regular files contained by output."""
    if output_root is None or not isinstance(value, str) or not _artifact_path_field(schema, key, path):
        return []
    if not value.strip():
        return [path + ": declared artifact path is empty"]
    root = Path(output_root).resolve()
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return [path + ": artifact path escapes output directory"]
    if not resolved.is_file():
        return [path + ": declared artifact does not exist as a file under output: " + value]
    return []


def validate_schema(value, schema, path="$", root_schema=None, output_root=None, key=""):
    """Validate local refs and a conservative JSON-Schema subset; unknown keywords are not fatal."""
    errors = []
    if not isinstance(schema, dict):
        return errors
    root_schema = root_schema if isinstance(root_schema, dict) else schema
    try:
        schema = resolve_schema(schema, root_schema)
    except ValueError as exc:
        return [path + ": " + str(exc)]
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
                    errors.extend(validate_schema(value[key], child, f"{path}.{key}", root_schema, output_root, key))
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
                errors.extend(validate_schema(item, schema["items"], f"{path}[{index}]", root_schema, output_root, key))
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than minLength")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than maxLength")
        if schema.get("pattern"):
            try:
                if not re.search(schema["pattern"], value):
                    errors.append(f"{path}: does not match pattern")
            except re.error as exc:
                errors.append(f"{path}: invalid contract pattern: {exc}")
        errors.extend(_validate_artifact_path(value, schema, path, key, output_root))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above maximum")
    for keyword in ("allOf",):
        for child in schema.get(keyword, []):
            errors.extend(validate_schema(value, child, path, root_schema, output_root, key))
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema:
            matches = sum(not validate_schema(value, child, path, root_schema, output_root, key)
                          for child in schema[keyword])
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
    # A contract may be only a root $ref plus its definitions.  Omitting these
    # markers would misclassify the schema as a legacy field map and demand
    # literal "$ref"/"$defs" output properties instead of validating the target.
    schema_keys = {"type", "properties", "required", "items", "$schema", "$ref", "$defs",
                   "definitions", "const", "enum", "allOf", "anyOf", "oneOf", "not"}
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


def verify(case, result, output_root=None):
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
        errors.extend(validate_schema(result, schema, root_schema=schema, output_root=output_root))
        if required and isinstance(schema.get("properties"), dict):
            for key in required:
                if key in result and key in schema["properties"]:
                    errors.extend(validate_schema(result[key], schema["properties"][key], f"$.{key}",
                                                  schema, output_root, key))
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
    # Recursive local refs must reach nested objects/items, and artifact paths must
    # be real files beneath the result's output directory rather than plausible strings.
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp, "output")
        out.mkdir()
        (out / "presentation.pptx").write_bytes(b"current")
        (out / "slide-001.png").write_bytes(b"current")
        outside = Path(tmp, "outside.pdf")
        outside.write_bytes(b"outside")
        ref_case = {
            "case_id": "refs",
            "output_contract": {
                "type": "object", "required": ["case_id", "artifacts"],
                "$defs": {
                    "Path": {"type": "string", "minLength": 1},
                    "PathAlias": {"$ref": "#/$defs/Path"},
                    "Artifact": {"type": "object", "required": ["path"],
                                 "properties": {"path": {"$ref": "#/$defs/PathAlias"},
                                                "kind": {"const": "current"}}},
                    "ArtifactAlias": {"$ref": "#/$defs/Artifact", "required": ["kind"]},
                    "Artifacts": {"type": "object", "required": ["pptx", "png"],
                                  "properties": {
                                      "pptx": {"$ref": "#/$defs/ArtifactAlias"},
                                      "png": {"type": "array", "minItems": 1,
                                              "items": {"$ref": "#/$defs/Artifact"}}}}
                },
                "properties": {"case_id": {"type": "string"},
                               "artifacts": {"$ref": "#/$defs/Artifacts"}}
            }
        }
        ref_good = {"case_id": "refs", "artifacts": {
            "pptx": {"path": "presentation.pptx", "kind": "current"},
            "png": [{"path": "slide-001.png", "kind": "current"}]}}
        assert not verify(ref_case, ref_good, out), verify(ref_case, ref_good, out)
        missing_nested = json.loads(json.dumps(ref_good))
        del missing_nested["artifacts"]["pptx"]["path"]
        assert any("missing required field 'path'" in error for error in verify(ref_case, missing_nested, out))
        missing_sibling_required = json.loads(json.dumps(ref_good))
        del missing_sibling_required["artifacts"]["pptx"]["kind"]
        assert any("missing required field 'kind'" in error for error in
                   verify(ref_case, missing_sibling_required, out))
        wrong_const = json.loads(json.dumps(ref_good))
        wrong_const["artifacts"]["png"][0]["kind"] = "stale"
        assert any("expected const" in error for error in verify(ref_case, wrong_const, out))
        wrong_type = json.loads(json.dumps(ref_good))
        wrong_type["artifacts"]["png"][0]["path"] = 7
        assert any("expected type string" in error for error in verify(ref_case, wrong_type, out))
        object_as_string = json.loads(json.dumps(ref_good))
        object_as_string["artifacts"]["pptx"] = "presentation.pptx"
        assert any("expected type object" in error for error in verify(ref_case, object_as_string, out))
        missing_array_object_field = json.loads(json.dumps(ref_good))
        del missing_array_object_field["artifacts"]["png"][0]["path"]
        assert any("missing required field 'path'" in error for error in
                   verify(ref_case, missing_array_object_field, out))
        directory_path = json.loads(json.dumps(ref_good))
        directory_path["artifacts"]["png"][0]["path"] = "."
        assert any("does not exist as a file" in error for error in verify(ref_case, directory_path, out))
        for bad_path in ("missing.png", "../outside.pdf", str(outside), ""):
            bad = json.loads(json.dumps(ref_good))
            bad["artifacts"]["png"][0]["path"] = bad_path
            assert any("artifact" in error for error in verify(ref_case, bad, out)), bad_path
        cyclic = {"case_id": "cycle", "output_contract": {
            "$defs": {"A": {"$ref": "#/$defs/B"}, "B": {"$ref": "#/$defs/A"}},
            "type": "object", "properties": {"case_id": {"type": "string"},
                                               "value": {"$ref": "#/$defs/A"}}}}
        assert any("circular $ref" in error for error in verify(cyclic, {"case_id": "cycle", "value": 1}))
        # A root that consists only of $ref/$defs is a schema, not a legacy map
        # requiring literal "$ref" and "$defs" fields in the result.
        root_ref = {"case_id": "root-ref", "output_contract": {
            "$defs": {"Result": {"type": "object", "required": ["case_id", "delivery"],
                                  "properties": {"case_id": {"type": "string"},
                                                 "delivery": {"$ref": "#/$defs/Artifact"}}},
                      "Artifact": {"type": "object", "required": ["path"],
                                   "properties": {"path": {"type": "string"}}}},
            "$ref": "#/$defs/Result"}}
        root_good = {"case_id": "root-ref", "delivery": {"path": "presentation.pptx"}}
        assert not verify(root_ref, root_good, out), verify(root_ref, root_good, out)
        assert verify(root_ref, {"case_id": "root-ref", "delivery": "presentation.pptx"}, out)
        assert any("missing required field 'path'" in error for error in
                   verify(root_ref, {"case_id": "root-ref", "delivery": {}}, out))
    print("verify_contract self-test: PASS (nested and root-only local refs, artifact existence)")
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
        errors = verify(load_json(args.case), load_json(args.result), Path(args.result).resolve().parent)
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
