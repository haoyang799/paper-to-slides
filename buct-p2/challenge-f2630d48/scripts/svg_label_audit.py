#!/usr/bin/env python3
"""Audit exact SVG labels, declared language version, fixed artwork, and text boxes."""
import argparse
import copy
import json
import math
import sys
import tempfile
from pathlib import Path
import xml.etree.ElementTree as ET


LANGUAGES = {"en", "zh", "bilingual"}
BOX_ATTRS = ("x", "y", "dx", "dy")


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def load_json(path):
    with open(path, encoding="utf-8-sig") as handle:
        return json.load(handle)


def load_svg(path):
    root = ET.parse(path).getroot()
    if local_name(root.tag) != "svg":
        raise ValueError(f"{path}: root element is not SVG")
    return root


def id_index(root):
    result = {}
    duplicates = set()
    for element in root.iter():
        identifier = element.get("id")
        if identifier:
            if identifier in result:
                duplicates.add(identifier)
            else:
                result[identifier] = element
    if duplicates:
        raise ValueError("duplicate SVG id(s): " + ", ".join(sorted(duplicates)))
    return result


def text_lines(element):
    """Return visible lines; inline tspans stay inline, positioned tspans are lines."""
    if local_name(element.tag) != "text":
        raise ValueError(f"label id {element.get('id')!r} is not an SVG text element")
    children = [child for child in element if local_name(child.tag) == "tspan"]
    positioned = bool(children) and all(
        any(name in child.attrib for name in BOX_ATTRS) for child in children
    )
    if not positioned:
        # This deliberately joins legal inline/subscript/superscript tspans.
        return ["".join(element.itertext()).strip()]
    lines = []
    leading = (element.text or "").strip()
    if leading:
        lines.append(leading)
    for child in children:
        lines.append("".join(child.itertext()).strip())
        tail = (child.tail or "").strip()
        if tail:
            # Non-whitespace tail text after a positioned tspan is a separate chunk,
            # not something to discard silently.
            lines.append(tail)
    return lines


def expected_lines(label):
    has_text = "text" in label
    has_lines = "lines" in label
    if has_text == has_lines:
        raise ValueError(f"label {label.get('id')!r}: specify exactly one of text or lines")
    if has_text:
        if not isinstance(label["text"], str) or not label["text"]:
            raise ValueError(f"label {label.get('id')!r}: text must be a non-empty string")
        return [label["text"]]
    lines = label["lines"]
    if (not isinstance(lines, list) or not lines or
            any(not isinstance(line, str) or not line for line in lines)):
        raise ValueError(f"label {label.get('id')!r}: lines must be non-empty strings")
    return list(lines)


def canonical(element, mutable=frozenset()):
    """Canonicalize XML while hiding only explicitly mutable label-owned elements."""
    identifier = element.get("id")
    if identifier in mutable:
        return ET.Element(element.tag, {"id": identifier})
    result = ET.Element(element.tag, dict(sorted(element.attrib.items())))
    if element.text and (element.text.strip() or local_name(element.tag) == "text"):
        result.text = element.text
    for child in element:
        result.append(canonical(child, mutable))
        if child.tail and child.tail.strip():
            result[-1].tail = child.tail
    return result


def canonical_string(element, mutable=frozenset()):
    return ET.tostring(canonical(element, mutable), encoding="unicode")


def number(value, description):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{description} must be a finite number")
    return float(value)


def box(value, description):
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError(f"{description} must be [x, y, width, height]")
    x, y, width, height = [number(item, description) for item in value]
    if width < 0 or height < 0:
        raise ValueError(f"{description}: width and height must be non-negative")
    return x, y, width, height


def overlap(first, second):
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def distance(first, second):
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    dx = max(ax - (bx + bw), bx - (ax + aw), 0.0)
    dy = max(ay - (by + bh), by - (ay + ah), 0.0)
    return math.hypot(dx, dy)


def check_boxes(label_id, label_box, other_id, other_box, minimum_gap, errors, kind):
    if overlap(label_box, other_box):
        errors.append(f"{kind}: {label_id!r} overlaps {other_id!r}")
    elif distance(label_box, other_box) < minimum_gap:
        errors.append(f"{kind}: {label_id!r} is closer than minimum_gap to {other_id!r}")


def audit(before_root, after_root, spec):
    if not isinstance(spec, dict):
        raise ValueError("spec must contain a JSON object")
    language = spec.get("language")
    if language not in LANGUAGES:
        raise ValueError("spec.language must be en, zh, or bilingual")
    labels = spec.get("labels")
    if not isinstance(labels, list) or not labels or any(not isinstance(x, dict) for x in labels):
        raise ValueError("spec.labels must be a non-empty array of objects")
    label_ids = [label.get("id") for label in labels]
    if any(not isinstance(x, str) or not x for x in label_ids) or len(set(label_ids)) != len(label_ids):
        raise ValueError("label ids must be unique non-empty strings")
    extra_mutable = spec.get("mutable_ids", [])
    protected = spec.get("protected_ids", [])
    keep_clear = spec.get("keep_clear", [])
    if not isinstance(extra_mutable, list) or any(not isinstance(x, str) or not x for x in extra_mutable):
        raise ValueError("mutable_ids must be an array of non-empty strings")
    if not isinstance(protected, list) or any(not isinstance(x, str) or not x for x in protected):
        raise ValueError("protected_ids must be an array of non-empty strings")
    if not isinstance(keep_clear, list) or any(not isinstance(x, dict) for x in keep_clear):
        raise ValueError("keep_clear must be an array of objects")
    mutable = set(label_ids) | set(extra_mutable)
    if mutable & set(protected):
        raise ValueError("an id cannot be both mutable and protected")
    minimum_gap = number(spec.get("minimum_gap", 0), "minimum_gap")
    if minimum_gap < 0:
        raise ValueError("minimum_gap cannot be negative")

    before = id_index(before_root)
    after = id_index(after_root)
    for identifier in extra_mutable:
        for side, index in (("before", before), ("after", after)):
            if identifier in index:
                element = index[identifier]
                if local_name(element.tag) in {"svg", "g"} or len(element):
                    raise ValueError(
                        f"mutable id {identifier!r} in {side} SVG must be leaf label-owned artwork, not a container"
                    )
    errors = []
    label_results = []
    declared_languages = set()
    measured_boxes = {}

    for label, identifier in zip(labels, label_ids):
        lines = expected_lines(label)
        declared = label.get("lang")
        if declared not in LANGUAGES:
            raise ValueError(f"label {identifier!r}: lang must be en, zh, or bilingual")
        declared_languages.update({"en", "zh"} if declared == "bilingual" else {declared})
        if language != "bilingual" and declared != language:
            errors.append(f"language: label {identifier!r} declares {declared}, required {language}")
        if identifier not in before or identifier not in after:
            errors.append(f"label {identifier!r}: id must exist in both before and after SVG")
            continue
        actual = text_lines(after[identifier])
        passed = actual == lines
        if not passed:
            errors.append(f"label {identifier!r}: expected lines {lines!r}, got {actual!r}")
        measured_boxes[identifier] = box(label.get("bbox"), f"label {identifier!r} bbox")
        label_results.append({
            "id": identifier, "lang": declared, "expected_lines": lines,
            "actual_lines": actual, "bbox": list(measured_boxes[identifier]), "pass": passed,
        })

    language_pass = not any(item.startswith("language:") for item in errors)
    if language == "bilingual" and declared_languages != {"en", "zh"}:
        errors.append("language: bilingual output requires declared English and Chinese content")
        language_pass = False

    missing_before = sorted(mutable - before.keys())
    missing_after = sorted(mutable - after.keys())
    if missing_before:
        errors.append("mutable id(s) absent before: " + ", ".join(missing_before))
    if missing_after:
        errors.append("mutable id(s) absent after: " + ", ".join(missing_after))
    structure_pass = canonical_string(before_root, mutable) == canonical_string(after_root, mutable)
    if not structure_pass:
        errors.append("non-target structure: XML differs outside mutable label-owned ids")

    protected_results = []
    for identifier in protected:
        present = identifier in before and identifier in after
        unchanged = present and canonical_string(before[identifier]) == canonical_string(after[identifier])
        if not unchanged:
            errors.append(f"protected id {identifier!r}: missing or changed")
        protected_results.append({"id": identifier, "unchanged": unchanged})

    clear_boxes = {}
    for item in keep_clear:
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in clear_boxes:
            raise ValueError("keep_clear ids must be unique non-empty strings")
        clear_boxes[identifier] = box(item.get("bbox"), f"keep_clear {identifier!r} bbox")
    ids = list(measured_boxes)
    for index, first in enumerate(ids):
        for second in ids[index + 1:]:
            check_boxes(first, measured_boxes[first], second, measured_boxes[second],
                        minimum_gap, errors, "text boxes")
        for other, other_box in clear_boxes.items():
            check_boxes(first, measured_boxes[first], other, other_box,
                        minimum_gap, errors, "keep-clear")
    layout_pass = not any(item.startswith(("text boxes:", "keep-clear:")) for item in errors)
    return {
        "status": "fail" if errors else "pass",
        "language": {
            "required": language, "declared_content": sorted(declared_languages),
            "pass": language_pass,
        },
        "labels": label_results,
        "non_target_structure": {"pass": structure_pass, "mutable_ids": sorted(mutable)},
        "protected": protected_results,
        "layout": {
            "pass": layout_pass, "minimum_gap": minimum_gap,
            "label_pairs_checked": len(ids) * (len(ids) - 1) // 2,
            "keep_clear_regions_checked": len(ids) * len(clear_boxes),
        },
        "errors": errors,
        "notes": [
            "Text comparison is exact after trimming only XML indentation at line ends.",
            "Inline tspans are joined; positioned tspans are treated as separate lines.",
            "Boxes and keep-clear regions are measured values supplied by the caller, not font estimates.",
        ],
    }


def self_test():
    before_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 160">
      <rect id="cell" x="20" y="70" width="360" height="70" fill="#dff"/>
      <path id="arrow" d="M80 45 L100 70" stroke="#000"/>
      <text id="target" x="20" y="30" font-size="16">Oxygn evolution</text>
      <text id="fixed" x="280" y="30" font-size="16">Cathode</text>
    </svg>"""
    after_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 160">
      <rect id="cell" x="20" y="70" width="360" height="70" fill="#dff"/>
      <path id="arrow" d="M80 45 L100 70" stroke="#000"/>
      <text id="target" x="20" y="20" font-size="16"><tspan x="20" y="20">Oxygen evolution</tspan><tspan x="20" dy="18">析氧反应</tspan></text>
      <text id="fixed" x="280" y="30" font-size="16">Cathode</text>
    </svg>"""
    spec = {
        "language": "bilingual", "minimum_gap": 2,
        "labels": [
            {"id": "target", "lines": ["Oxygen evolution", "析氧反应"],
             "lang": "bilingual", "bbox": [15, 5, 145, 40]},
            {"id": "fixed", "text": "Cathode", "lang": "en", "bbox": [280, 10, 75, 20]},
        ],
        "protected_ids": ["cell", "arrow"],
        "keep_clear": [{"id": "cell-region", "bbox": [20, 70, 360, 70]}],
    }
    with tempfile.TemporaryDirectory() as tmp:
        before_path = Path(tmp, "before.svg")
        after_path = Path(tmp, "after.svg")
        before_path.write_text(before_svg, encoding="utf-8")
        after_path.write_text(after_svg, encoding="utf-8")
        before = load_svg(before_path)
        good = audit(before, load_svg(after_path), spec)
        assert good["status"] == "pass", good

        wrong = copy.deepcopy(spec)
        wrong["labels"][0]["lines"] = ["Oxygen evolution", "析氧"]
        assert any("expected lines" in x for x in audit(before, load_svg(after_path), wrong)["errors"])

        wrong_language = copy.deepcopy(spec)
        wrong_language["language"] = "zh"
        assert any(x.startswith("language:") for x in audit(before, load_svg(after_path), wrong_language)["errors"])

        changed_arrow = after_svg.replace("M80 45 L100 70", "M80 45 L120 70")
        after_path.write_text(changed_arrow, encoding="utf-8")
        changed = audit(before, load_svg(after_path), spec)
        assert any(x.startswith("non-target structure:") for x in changed["errors"])
        assert any(x.startswith("protected id 'arrow'") for x in changed["errors"])

        after_path.write_text(after_svg, encoding="utf-8")
        crowded = copy.deepcopy(spec)
        crowded["labels"][1]["bbox"] = [100, 10, 100, 30]
        assert any(x.startswith("text boxes:") for x in audit(before, load_svg(after_path), crowded)["errors"])

        inline_svg = """<svg xmlns="http://www.w3.org/2000/svg"><text id="target">CO<tspan baseline-shift="sub">2</tspan></text></svg>"""
        after_path.write_text(inline_svg, encoding="utf-8")
        inline_spec = {"language": "en", "labels": [{"id": "target", "text": "CO2", "lang": "en", "bbox": [0, 0, 20, 10]}]}
        inline_result = audit(ET.fromstring(inline_svg), load_svg(after_path), inline_spec)
        assert inline_result["status"] == "pass", inline_result

        container_svg = """<svg xmlns="http://www.w3.org/2000/svg"><g id="label-group"><rect x="0" y="0" width="20" height="10"/></g><text id="target">A</text></svg>"""
        container_spec = {"language": "en", "labels": [{"id": "target", "text": "A", "lang": "en", "bbox": [0, 0, 10, 10]}], "mutable_ids": ["label-group"]}
        try:
            audit(ET.fromstring(container_svg), ET.fromstring(container_svg), container_spec)
        except ValueError as exc:
            assert "not a container" in str(exc)
        else:
            raise AssertionError("a mutable container could hide non-target artwork")
    print("svg_label_audit self-test: PASS (exact text, tspans, language, structure, overlap, container guard)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", help="Original SVG; target ids must already exist")
    parser.add_argument("--after", help="Edited SVG to audit")
    parser.add_argument("--spec", help="UTF-8 JSON label/language/box specification")
    parser.add_argument("--report", help="Write the JSON audit report here")
    parser.add_argument("--self-test", action="store_true", help="Run positive and negative built-in tests")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.before or not args.after or not args.spec:
        parser.error("--before, --after and --spec are required unless --self-test is used")
    try:
        report = audit(load_svg(args.before), load_svg(args.after), load_json(args.spec))
    except (OSError, ValueError, ET.ParseError, json.JSONDecodeError) as exc:
        print(f"SVG AUDIT ERROR: {exc}", file=sys.stderr)
        return 2
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if report["errors"]:
        print("SVG AUDIT FAIL", file=sys.stderr)
        for error in report["errors"]:
            print("- " + error, file=sys.stderr)
        return 1
    print("SVG AUDIT PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
