#!/usr/bin/env python3
"""Audit unified scientific SVG/PNG figures, asset mappings, and style rules.

The audit is intentionally deterministic and uses only the Python standard
library. It complements, rather than replaces, visual scientific review and
verify_contract.py. Expected SVG semantics are documented in SKILL.md.
"""

import argparse
import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET


HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
COLOR_FUNCTIONS = re.compile(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", re.I)
PAINT_PROPERTIES = {"fill", "stroke", "color", "stop-color", "flood-color", "lighting-color"}
GRAPHICS = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line", "text"}


def load_json(path):
    def reject_constant(value):
        raise ValueError("non-finite JSON number: " + value)

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key: " + key)
            result[key] = value
        return result

    with open(path, encoding="utf-8-sig") as handle:
        return json.load(
            handle, parse_constant=reject_constant, object_pairs_hook=unique_object
        )


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def local_name(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def normalize_color(value):
    value = value.strip()
    if HEX_COLOR.fullmatch(value):
        return value.upper()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", value):
        return ("#" + "".join(char * 2 for char in value[1:])).upper()
    match = COLOR_FUNCTIONS.match(value)
    if match and all(0 <= int(match.group(i)) <= 255 for i in range(1, 4)):
        return "#" + "".join(f"{int(match.group(i)):02X}" for i in range(1, 4))
    return None


def svg_dimensions(root):
    view_box = root.get("viewBox")
    if view_box:
        try:
            values = [float(item) for item in re.split(r"[\s,]+", view_box.strip())]
            if len(values) == 4 and values[2] > 0 and values[3] > 0:
                return values[2], values[3]
        except ValueError:
            pass
    dimensions = []
    for name in ("width", "height"):
        match = NUMBER.match(root.get(name, "").strip())
        if not match:
            return None
        value = float(match.group(0))
        if not math.isfinite(value) or value <= 0:
            return None
        dimensions.append(value)
    return tuple(dimensions)


def png_dimensions(path):
    with open(path, "rb") as handle:
        header = handle.read(24)
    if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ValueError("not a PNG with a valid IHDR header")
    width, height = struct.unpack(">II", header[16:24])
    if width < 1 or height < 1:
        raise ValueError("PNG has zero width or height")
    return width, height


def declarations(element):
    """Yield inline and simple style-block CSS declarations."""
    inline = element.get("style", "")
    if inline:
        yield inline, "inline style"
    if local_name(element.tag) == "style" and element.text:
        yield element.text, "style block"


def style_values(root):
    paints = []
    fonts = []
    for element in root.iter():
        for name, value in element.attrib.items():
            attribute = local_name(name)
            if attribute in PAINT_PROPERTIES:
                paints.append((attribute, value, local_name(element.tag)))
            elif attribute == "font-family":
                fonts.append((value, local_name(element.tag)))
        for css, origin in declarations(element):
            for match in re.finditer(
                r"(?:^|[;{}\s])(fill|stroke|color|stop-color|flood-color|lighting-color|font-family)\s*:\s*([^;{}]+)",
                css,
                re.I,
            ):
                prop, value = match.group(1).lower(), match.group(2).strip()
                if prop == "font-family":
                    fonts.append((value, origin))
                else:
                    paints.append((prop, value, origin))
    return paints, fonts


def resolve_source(value, case_path):
    path = Path(value)
    return path.resolve() if path.is_absolute() else (case_path.parent / path).resolve()


def resolve_output(value, output_dir, errors, context):
    path = Path(value)
    path = path.resolve() if path.is_absolute() else (output_dir / path).resolve()
    try:
        path.relative_to(output_dir)
    except ValueError:
        errors.append(f"{context}: output path escapes --output: {value}")
    if path.is_symlink():
        errors.append(f"{context}: symbolic-link output is not accepted: {value}")
    if not path.is_file():
        errors.append(f"{context}: missing output file: {value}")
    return path


def require_hash(record, source, errors, context):
    expected = record.get("sha256", record.get("source_sha256"))
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        errors.append(f"{context}: missing valid SHA-256")
    elif not source.is_file():
        errors.append(f"{context}: source does not exist: {source}")
    elif sha256(source) != expected.lower():
        errors.append(f"{context}: source SHA-256 mismatch: {source}")


def unique_records(records, key, errors, context):
    seen = {}
    if not isinstance(records, list):
        errors.append(f"{context}: must be an array")
        return seen
    for index, record in enumerate(records):
        if not isinstance(record, dict) or not isinstance(record.get(key), str) or not record[key]:
            errors.append(f"{context}[{index}]: missing string {key}")
            continue
        identity = record[key]
        if identity in seen:
            errors.append(f"{context}: duplicate {key} {identity!r}")
        else:
            seen[identity] = record
    return seen


def audit_svg(stage, svg_path, png_path, palette, families, output_dir, errors):
    figure = stage.get("figure_id", "<unknown>")
    context = f"stage {figure}"
    if not svg_path.is_file() or not png_path.is_file():
        return
    try:
        root = ET.parse(svg_path).getroot()
    except (ET.ParseError, OSError) as exc:
        errors.append(f"{context}: invalid SVG: {exc}")
        return
    if local_name(root.tag) != "svg":
        errors.append(f"{context}: root element is not svg")
        return
    if root.get("data-figure-id") != figure:
        errors.append(f"{context}: SVG data-figure-id does not match stage")

    dimensions = svg_dimensions(root)
    if dimensions is None:
        errors.append(f"{context}: SVG lacks positive viewBox or numeric width/height")
    try:
        png_size = png_dimensions(png_path)
    except (OSError, ValueError) as exc:
        errors.append(f"{context}: invalid PNG preview: {exc}")
        return
    if dimensions:
        svg_ratio = dimensions[0] / dimensions[1]
        png_ratio = png_size[0] / png_size[1]
        if abs(svg_ratio - png_ratio) / svg_ratio > 0.02:
            errors.append(f"{context}: SVG and PNG aspect ratios differ")
        orientation = stage.get("orientation")
        actual = "landscape" if svg_ratio > 1.02 else "portrait" if svg_ratio < 0.98 else "square"
        if orientation in {"landscape", "portrait", "square"} and actual != orientation:
            errors.append(f"{context}: expected {orientation}, got {actual}")
    else:
        orientation = stage.get("orientation")
        ratio = png_size[0] / png_size[1]
        actual = "landscape" if ratio > 1.02 else "portrait" if ratio < 0.98 else "square"
        if orientation in {"landscape", "portrait", "square"} and actual != orientation:
            errors.append(f"{context}: PNG expected {orientation}, got {actual}")

    elements = list(root.iter())
    if not any(local_name(element.tag) in GRAPHICS for element in elements):
        errors.append(f"{context}: SVG is raster-only or has no editable graphics/text")
    has_raster = any(local_name(element.tag) == "image" for element in elements)
    has_vector = any(local_name(element.tag) in GRAPHICS - {"text"} for element in elements)
    if has_raster and not has_vector:
        errors.append(f"{context}: raster-backed SVG lacks editable vector graphics; text alone is insufficient")
    for element in elements:
        name = local_name(element.tag)
        if name in {"script", "foreignObject"}:
            errors.append(f"{context}: forbidden non-portable element <{name}>")
        if name == "image":
            href = element.get("href", element.get("{http://www.w3.org/1999/xlink}href", ""))
            if href and not href.startswith("data:image/"):
                errors.append(f"{context}: raster image must be embedded, not externally linked")

    expected = stage.get("expected")
    if not isinstance(expected, dict):
        errors.append(f"{context}: expected structure is missing")
        return
    expected_nodes = unique_records(expected.get("nodes"), "object_id", errors, context + " nodes")
    expected_arrows = unique_records(expected.get("arrows"), "arrow_id", errors, context + " arrows")
    expected_labels = unique_records(expected.get("labels"), "label_id", errors, context + " labels")

    actual_nodes = {}
    actual_arrows = {}
    actual_labels = {}
    for element in elements:
        role = element.get("data-role")
        if role == "node":
            identity = element.get("data-object-id")
            if not identity or identity in actual_nodes:
                errors.append(f"{context}: missing/duplicate SVG object_id {identity!r}")
            else:
                actual_nodes[identity] = element
        elif role == "arrow":
            identity = element.get("data-arrow-id")
            if not identity or identity in actual_arrows:
                errors.append(f"{context}: missing/duplicate SVG arrow_id {identity!r}")
            else:
                actual_arrows[identity] = element
        if local_name(element.tag) == "text":
            identity = element.get("data-label-id")
            if not identity or identity in actual_labels:
                errors.append(f"{context}: missing/duplicate SVG label_id {identity!r}")
            else:
                actual_labels[identity] = "".join(element.itertext())

    for kind, wanted, actual in (
        ("node", expected_nodes, actual_nodes),
        ("arrow", expected_arrows, actual_arrows),
        ("label", expected_labels, actual_labels),
    ):
        for identity in sorted(wanted.keys() - actual.keys()):
            errors.append(f"{context}: missing {kind} {identity!r}")
        for identity in sorted(actual.keys() - wanted.keys()):
            errors.append(f"{context}: unexpected {kind} {identity!r}")
    for identity, record in expected_arrows.items():
        element = actual_arrows.get(identity)
        if element is None:
            continue
        for endpoint in ("from", "to"):
            if element.get("data-" + endpoint) != record.get(endpoint):
                errors.append(f"{context}: arrow {identity!r} changes {endpoint} endpoint")
    for identity, record in expected_labels.items():
        if identity in actual_labels and actual_labels[identity] != record.get("text"):
            errors.append(
                f"{context}: label {identity!r} changed: expected {record.get('text')!r}, got {actual_labels[identity]!r}"
            )

    for prop, value, where in style_values(root)[0]:
        if value.strip().lower() in {"none", "transparent", "currentcolor", "inherit"}:
            continue
        if value.strip().startswith("url(#"):
            continue
        color = normalize_color(value)
        if color is None:
            errors.append(f"{context}: unsupported {prop} paint {value!r} in {where}; use palette HEX")
        elif color not in palette:
            errors.append(f"{context}: non-palette {prop} color {color} in {where}")
    for value, where in style_values(root)[1]:
        used = [item.strip().strip("'\"") for item in value.split(",") if item.strip()]
        if not used or any(item.casefold() not in families for item in used):
            errors.append(f"{context}: non-configured font-family {value!r} in {where}")


def audit(case_path, output_dir, mapping_path, style_path, result_path):
    errors = []
    case_path = Path(case_path).resolve()
    output_dir = Path(output_dir).resolve()
    mapping_path = Path(mapping_path).resolve()
    style_path = Path(style_path).resolve()
    result_path = Path(result_path).resolve()
    try:
        case = load_json(case_path)
        mapping = load_json(mapping_path)
        style = load_json(style_path)
        result = load_json(result_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return ["input error: " + str(exc)]
    if not isinstance(case, dict) or not isinstance(mapping, dict) or not isinstance(style, dict) or not isinstance(result, dict):
        return ["case, mapping, style and result must all contain JSON objects"]

    case_id = case.get("case_id")
    if mapping.get("case_id") != case_id:
        errors.append("mapping case_id differs from input case_id")
    if result.get("case_id") != case_id:
        errors.append("result case_id differs from input case_id")

    palette_records = style.get("palette")
    palette = set()
    if not isinstance(palette_records, dict) or len(palette_records) < 2:
        errors.append("style palette must contain at least two named HEX colors")
    else:
        for name, value in palette_records.items():
            color = normalize_color(value) if isinstance(value, str) else None
            if not color or not HEX_COLOR.fullmatch(value):
                errors.append(f"style palette {name!r} must be a six-digit HEX color")
            else:
                palette.add(color)
    typography = style.get("typography")
    family_values = typography.get("families") if isinstance(typography, dict) else None
    families = set()
    if not isinstance(family_values, list) or not family_values or not all(isinstance(item, str) and item for item in family_values):
        errors.append("style typography.families must be a non-empty string array")
    else:
        families = {item.casefold() for item in family_values}
    for key in ("sizes_pt",):
        if not isinstance(typography, dict) or not isinstance(typography.get(key), dict) or not typography[key]:
            errors.append(f"style typography.{key} must be a non-empty object")
    for key in ("strokes", "object_styles", "layout_invariants"):
        if not isinstance(style.get(key), dict) or not style[key]:
            errors.append(f"style {key} must be a non-empty object")

    assets = unique_records(mapping.get("assets"), "asset_id", errors, "assets")
    stages = unique_records(mapping.get("stages"), "figure_id", errors, "stages")
    if not stages:
        errors.append("mapping must contain at least one stage")
    style_refs = mapping.get("style_references")
    if not isinstance(style_refs, list):
        errors.append("style_references must be an array")
        style_refs = []

    global_references = set()
    for asset_id, asset in assets.items():
        if not isinstance(asset.get("source"), str):
            errors.append(f"asset {asset_id}: missing source")
            continue
        source = resolve_source(asset["source"], case_path)
        require_hash(asset, source, errors, f"asset {asset_id}")
        global_references.add(source)
        if not isinstance(asset.get("scientific_identity"), str) or not asset["scientific_identity"]:
            errors.append(f"asset {asset_id}: scientific_identity is required")
    for index, reference in enumerate(style_refs):
        if not isinstance(reference, dict) or not isinstance(reference.get("source"), str):
            errors.append(f"style_references[{index}]: missing source")
            continue
        source = resolve_source(reference["source"], case_path)
        require_hash(reference, source, errors, f"style_references[{index}]")
        global_references.add(source)
    for figure, stage in stages.items():
        if not isinstance(stage.get("source"), str):
            errors.append(f"stage {figure}: missing source")
            continue
        source = resolve_source(stage["source"], case_path)
        require_hash(stage, source, errors, f"stage {figure}")
        global_references.add(source)

    uses = set()
    for asset_id, asset in assets.items():
        asset_uses = asset.get("uses")
        if not isinstance(asset_uses, list):
            errors.append(f"asset {asset_id}: uses must be an array")
            continue
        for index, use in enumerate(asset_uses):
            if not isinstance(use, dict) or not all(isinstance(use.get(key), str) for key in ("figure_id", "object_id", "role")):
                errors.append(f"asset {asset_id} uses[{index}]: figure_id/object_id/role are required")
                continue
            key = (use["figure_id"], use["object_id"], use["role"], asset_id)
            if key in uses:
                errors.append(f"asset {asset_id}: duplicate use {key[:3]}")
            uses.add(key)
            if use["figure_id"] not in stages:
                errors.append(f"asset {asset_id}: use refers to unknown figure {use['figure_id']!r}")

    for figure, stage in stages.items():
        if not isinstance(stage.get("svg"), str) or not isinstance(stage.get("png"), str):
            errors.append(f"stage {figure}: svg and png paths are required")
            continue
        svg_path = resolve_output(stage["svg"], output_dir, errors, f"stage {figure} SVG")
        png_path = resolve_output(stage["png"], output_dir, errors, f"stage {figure} PNG")
        references = stage.get("reference_images")
        resolved_references = set()
        if not isinstance(references, list) or not references:
            errors.append(f"stage {figure}: reference_images must be a non-empty array")
            references = []
        for index, value in enumerate(references):
            if not isinstance(value, str):
                errors.append(f"stage {figure} reference_images[{index}]: not a string")
                continue
            source = resolve_source(value, case_path)
            resolved_references.add(source)
            if not source.is_file():
                errors.append(f"stage {figure}: missing reference image {value}")
        for missing in sorted(global_references - resolved_references, key=str):
            errors.append(f"stage {figure}: required original/asset/style reference not recorded: {missing}")
        expected = stage.get("expected")
        nodes = expected.get("nodes", []) if isinstance(expected, dict) else []
        known_node_ids = set()
        if isinstance(nodes, list):
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                object_id = node.get("object_id")
                known_node_ids.add(object_id)
                asset_id = node.get("asset_id")
                if asset_id is not None:
                    if asset_id not in assets:
                        errors.append(f"stage {figure} node {object_id}: unknown asset_id {asset_id!r}")
                    elif (figure, object_id, "node", asset_id) not in uses:
                        errors.append(f"stage {figure} node {object_id}: reciprocal asset use is missing")
        for use_figure, object_id, role, asset_id in sorted(uses):
            if use_figure == figure and role == "node":
                node = next((item for item in nodes if isinstance(item, dict) and item.get("object_id") == object_id), None)
                if node is None or node.get("asset_id") != asset_id:
                    errors.append(f"asset {asset_id}: use {figure}/{object_id} is absent from expected nodes")
        audit_svg(stage, svg_path, png_path, palette, families, output_dir, errors)

    def check_result_paths(value, path="$"):
        if isinstance(value, dict):
            for key, child in value.items():
                check_result_paths(child, path + "." + key)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                check_result_paths(child, f"{path}[{index}]")
        elif isinstance(value, str) and value.lower().endswith((".svg", ".png")):
            resolve_output(value, output_dir, errors, "result " + path)

    check_result_paths(result)
    return errors


def make_png(path, width, height):
    """Create a valid RGB PNG for isolated self-tests, without dependencies."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    scanline = b"\x00" + b"\xff\xff\xff" * width
    payload = b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
            chunk(b"IDAT", zlib.compress(scanline * height)),
            chunk(b"IEND", b""),
        ]
    )
    path.write_bytes(payload)


def _auto_style(input_style, roots):
    """Build conservative style tokens; only explicit color_map and font family are mutable."""
    palette, families, sizes, strokes = {}, [], {}, {}
    color_map = {}
    def walk(value, key=""):
        if isinstance(value, dict):
            for child_key, child in value.items():
                lowered = child_key.lower()
                if lowered in {"color_map", "colour_map", "color_mapping"} and isinstance(child, dict):
                    for source, target in child.items():
                        if normalize_color(str(source)) and normalize_color(str(target)):
                            color_map[normalize_color(str(source))] = normalize_color(str(target))
                if isinstance(child, str) and HEX_COLOR.fullmatch(child.strip()):
                    palette[child_key] = child.upper()
                if "font" in lowered and "famil" in lowered:
                    values = child if isinstance(child, list) else [child] if isinstance(child, str) else []
                    families.extend(item.strip() for item in values if isinstance(item, str) and item.strip())
                if "font" in lowered and "size" in lowered and isinstance(child, (int, float)):
                    sizes[child_key] = child
                if "stroke" in lowered and "width" in lowered and isinstance(child, (int, float)):
                    strokes[child_key] = child
                walk(child, lowered)
        elif isinstance(value, list):
            if "font" in key and "famil" in key:
                families.extend(item.strip() for item in value if isinstance(item, str) and item.strip())
            for child in value:
                walk(child, key)
    walk(input_style)
    for root in roots:
        paints, font_values = style_values(root)
        for index, (_, value, _) in enumerate(paints):
            color = normalize_color(value)
            if color:
                palette.setdefault(f"source_{len(palette)}", color)
        for value, _ in font_values:
            families.extend(item.strip().strip("'\"") for item in value.split(",") if item.strip())
        for element in root.iter():
            for attribute, target in (("font-size", sizes), ("stroke-width", strokes)):
                raw = element.get(attribute)
                if raw:
                    match = NUMBER.match(raw)
                    if match:
                        try:
                            target.setdefault(f"source_{len(target)}", float(match.group(0)))
                        except ValueError:
                            pass
    if len(palette) < 2:
        palette.setdefault("paper", "#FFFFFF")
        palette.setdefault("ink", "#000000")
    families = list(dict.fromkeys(families)) or ["sans-serif"]
    sizes = sizes or {"inherited_or_unspecified": 0}
    strokes = strokes or {"preserve_source": True}
    return {"schema_version": "1.0", "palette": palette,
            "typography": {"families": families, "sizes_pt": sizes},
            "strokes": strokes, "object_styles": {"default": "preserve geometry and scientific semantics"},
            "layout_invariants": {"viewBox": "preserve", "text": "preserve", "topology": "preserve"},
            "explicit_color_map": color_map}, families, color_map


def _auto_svg(source, target, figure_id, families, color_map):
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    tree = ET.parse(source)
    root = tree.getroot()
    root.set("data-figure-id", figure_id)
    labels = []
    target_family = families[0] if families else None
    for element in root.iter():
        name = local_name(element.tag)
        if name == "text":
            label_id = element.get("data-label-id") or f"label-{len(labels)+1}"
            element.set("data-label-id", label_id)
            labels.append({"label_id": label_id, "text": "".join(element.itertext())})
            if target_family:
                element.set("font-family", target_family)
        for attribute in list(element.attrib):
            short = local_name(attribute)
            value = element.get(attribute, "")
            if short in PAINT_PROPERTIES and normalize_color(value) in color_map:
                element.set(attribute, color_map[normalize_color(value)])
        if element.get("style"):
            css = element.get("style")
            for source_color, target_color in color_map.items():
                css = re.sub(re.escape(source_color), target_color, css, flags=re.I)
            if target_family:
                css = re.sub(r"font-family\s*:\s*[^;]+", "font-family:" + target_family, css, flags=re.I)
            element.set("style", css)
    tree.write(target, encoding="utf-8", xml_declaration=True)
    return root, labels


def _render_svg(svg_path, png_path, work):
    convert = shutil.which("convert") or shutil.which("magick")
    if convert:
        command = [convert]
        if Path(convert).name == "magick":
            command.append("convert")
        command += ["-background", "white", str(svg_path), str(png_path)]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=45)
            if completed.returncode == 0 and png_path.is_file() and png_path.stat().st_size:
                return {"renderer": command[0], "status": "complete"}
        except (OSError, subprocess.TimeoutExpired):
            pass
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if office:
        render_dir = Path(work) / (svg_path.stem + "_render")
        render_dir.mkdir(parents=True, exist_ok=True)
        try:
            completed = subprocess.run([office, "--headless", f"-env:UserInstallation=file://{Path(work)/'lo_profile'}",
                       "--convert-to", "png", "--outdir", str(render_dir), str(svg_path)], capture_output=True, text=True, timeout=60)
            produced = render_dir / (svg_path.stem + ".png")
            if completed.returncode == 0 and produced.is_file():
                shutil.copyfile(produced, png_path)
                return {"renderer": office, "status": "complete"}
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"renderer": None, "status": "partial", "reason": "no successful SVG renderer"}


def _auto_result(case, stages, style, mapping, status, uncertainties):
    contract = case.get("output_contract", {})
    if isinstance(contract, dict):
        for wrapper in ("json_schema", "schema"):
            if isinstance(contract.get(wrapper), dict):
                contract = contract[wrapper]
                break
    figure_items = [{"figure_id": s["figure_id"], "svg": s["svg"], "png": s["png"], "status": s["status"]} for s in stages]
    def default(spec):
        kind = spec.get("type") if isinstance(spec, dict) else spec if isinstance(spec, str) else None
        return [] if kind == "array" else {} if kind == "object" else False if kind == "boolean" else ""
    def value(key, spec):
        lower = key.lower()
        kind = spec.get("type") if isinstance(spec, dict) else spec if isinstance(spec, str) else None
        if "case_id" in lower:
            return case.get("case_id")
        if "status" in lower or "state" in lower:
            return status
        if re.search(r"fig|image|svg|png|图", lower):
            if kind == "string":
                return figure_items[0]["svg"] if figure_items else ""
            if kind == "object":
                return {"items": figure_items}
            return figure_items
        if "style" in lower or "样式" in lower:
            return style if kind == "object" else "style_config.json"
        if "asset" in lower or "mapping" in lower or "素材" in lower:
            return mapping if kind == "object" else "asset_to_stage.json"
        if re.search(r"uncertain|limit|warning|reason|note", lower):
            return uncertainties if kind == "array" else "; ".join(uncertainties)
        return default(spec)
    result = {"case_id": case.get("case_id")}
    properties = contract.get("properties", {}) if isinstance(contract, dict) else {}
    fields = properties or (contract.get("fields", contract.get("required_fields", contract)) if isinstance(contract, dict) else {})
    if isinstance(fields, dict):
        for key, spec in fields.items():
            if key not in {"type", "required", "$schema", "additionalProperties"}:
                result[key] = value(key, spec)
    elif isinstance(fields, list):
        for key in fields:
            if isinstance(key, str):
                result[key] = value(key, {})
    if not (isinstance(contract, dict) and contract.get("additionalProperties") is False):
        for key, item in {"status": status, "figures": figure_items, "style_config": "style_config.json",
                          "asset_to_stage": "asset_to_stage.json", "uncertainties": uncertainties}.items():
            result.setdefault(key, item)
    return result


def run_auto(args):
    case_path = Path(args.case).resolve()
    out = Path(args.output).resolve()
    work = Path(args.work).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    case = load_json(case_path)
    task_text = Path(args.task).read_text(encoding="utf-8-sig") if args.task and Path(args.task).is_file() else ""
    roots = [case_path.parent, Path("/input"), work]
    files = {}
    for root in roots:
        if root.is_dir():
            for path in root.rglob("*"):
                try:
                    if path.is_file() and path.suffix.lower() in {".svg", ".json", ".csv"} and out not in path.parents:
                        files.setdefault(str(path.resolve()), path.resolve())
                except OSError:
                    pass
    sources = sorted((p for p in files.values() if p.name.startswith("series_") and p.suffix.lower() == ".svg"), key=lambda p: p.name)
    if not sources:
        excluded = {"sample_tube.svg", "incubator.svg", "plate_reader.svg", "style.svg"}
        sources = sorted((p for p in files.values() if p.suffix.lower() == ".svg" and p.name not in excluded), key=lambda p: p.name)
    source_set = set(sources)
    asset_paths = sorted((p for p in files.values() if p.suffix.lower() == ".svg" and p not in source_set and p.name != "style.svg"), key=lambda p: p.name)
    style_path = next((p for p in files.values() if p.name == "style.json"), None)
    input_style = load_json(style_path) if style_path else {}
    parsed = []
    for source in sources:
        try:
            parsed.append((source, ET.parse(source).getroot()))
        except (ET.ParseError, OSError):
            continue
    style, families, color_map = _auto_style(input_style, [root for _, root in parsed])
    assets = [{"asset_id": p.stem, "source": str(p), "sha256": sha256(p),
               "scientific_identity": p.stem.replace("_", " "), "uses": []} for p in asset_paths]
    style_references = [{"source": str(style_path), "sha256": sha256(style_path)}] if style_path else []
    stages, uncertainties = [], []
    for source, _ in parsed:
        figure_id = source.stem
        svg_name, png_name = source.name, source.stem + ".png"
        root, labels = _auto_svg(source, out / svg_name, figure_id, families, color_map)
        render = _render_svg(out / svg_name, out / png_name, work)
        if render["status"] != "complete":
            uncertainties.append(f"{figure_id}: {render.get('reason', 'PNG rendering failed')}")
        references = [str(source)] + [str(p) for p in asset_paths] + ([str(style_path)] if style_path else [])
        stages.append({"figure_id": figure_id, "source": str(source), "source_sha256": sha256(source),
            "svg": svg_name, "png": png_name, "orientation": "landscape" if svg_dimensions(root) and svg_dimensions(root)[0] > svg_dimensions(root)[1] else "portrait" if svg_dimensions(root) and svg_dimensions(root)[0] < svg_dimensions(root)[1] else "square",
            "reference_images": references, "expected": {"nodes": [], "arrows": [], "labels": labels},
            "status": render["status"], "preservation": {"non_target": "source geometry and text preserved", "notes": "deterministic SVG baseline; visual review still required"},
            "rendering": render})
    mapping = {"schema_version": "1.0", "case_id": case.get("case_id"), "assets": assets,
               "style_references": style_references, "stages": stages}
    semantic_pending = bool(asset_paths or any(p.name == "terms.csv" for p in files.values()))
    if semantic_pending:
        uncertainties.append("asset/term mappings require confirmed object-level editing; automatic baseline does not claim those edits")
    (out / "asset_to_stage.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "style_config.json").write_text(json.dumps(style, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not stages:
        uncertainties.append("no readable source SVG figures found")
    provisional = _auto_result(case, stages, style, mapping, "partial", uncertainties)
    (out / "result.json").write_text(json.dumps(provisional, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    audit_errors = audit(case_path, out, out / "asset_to_stage.json", out / "style_config.json", out / "result.json") if stages else ["no stages"]
    final_status = "complete" if not audit_errors and not semantic_pending else "partial"
    final_uncertainties = uncertainties + audit_errors
    result = _auto_result(case, stages, style, mapping, final_status, final_uncertainties)
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "auto_audit.json").write_text(json.dumps({"status": final_status, "errors": audit_errors,
        "uncertainties": final_uncertainties, "semantic_edit_pending": semantic_pending}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"AUTO SERIES {final_status.upper()}: {out / 'result.json'}")
    return 0


def write_test_case(root, svg_text):
    input_dir = root / "input"
    output_dir = root / "output"
    input_dir.mkdir()
    output_dir.mkdir()
    source = input_dir / "source.svg"
    asset = input_dir / "asset.svg"
    reference = input_dir / "style.svg"
    for path in (source, asset, reference):
        path.write_text("<svg xmlns='http://www.w3.org/2000/svg'><path d='M0 0L1 1'/></svg>", encoding="utf-8")
    case = {"case_id": "self-test", "output_contract": {"fields": {"case_id": "string", "figures": "array"}}}
    (input_dir / "case.json").write_text(json.dumps(case), encoding="utf-8")
    (output_dir / "figure.svg").write_text(svg_text, encoding="utf-8")
    make_png(output_dir / "figure.png", 240, 120)
    mapping = {
        "schema_version": "1.0",
        "case_id": "self-test",
        "assets": [{
            "asset_id": "A", "source": "asset.svg", "sha256": sha256(asset),
            "scientific_identity": "demo object",
            "uses": [{"figure_id": "F", "object_id": "n1", "role": "node"}],
        }],
        "style_references": [{"source": "style.svg", "sha256": sha256(reference)}],
        "stages": [{
            "figure_id": "F", "source": "source.svg", "source_sha256": sha256(source),
            "svg": "figure.svg", "png": "figure.png", "orientation": "landscape",
            "reference_images": ["source.svg", "asset.svg", "style.svg"],
            "expected": {
                "nodes": [{"object_id": "n1", "asset_id": "A"}, {"object_id": "n2"}],
                "arrows": [{"arrow_id": "e1", "from": "n1", "to": "n2"}],
                "labels": [{"label_id": "l1", "text": "Exact α label"}],
            },
            "status": "complete", "preservation": {"non_target": "unchanged", "notes": "self-test"},
        }],
    }
    style = {
        "schema_version": "1.0",
        "palette": {"primary": "#2563EB", "ink": "#172033", "paper": "#FFFFFF"},
        "typography": {"families": ["Arial"], "sizes_pt": {"label": 12}},
        "strokes": {"width": 1.5},
        "object_styles": {"default": {"fill": "paper", "stroke": "ink"}},
        "layout_invariants": {"orientation": "preserve"},
    }
    result = {"case_id": "self-test", "figures": [{"svg": "figure.svg", "png": "figure.png"}]}
    (output_dir / "mapping.json").write_text(json.dumps(mapping), encoding="utf-8")
    (output_dir / "style.json").write_text(json.dumps(style), encoding="utf-8")
    (output_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return (
        input_dir / "case.json", output_dir, output_dir / "mapping.json",
        output_dir / "style.json", output_dir / "result.json",
    )


def self_test():
    good_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120" data-figure-id="F">
<rect x="1" y="1" width="238" height="118" fill="#FFFFFF" stroke="#172033"/>
<g data-role="node" data-object-id="n1"><rect x="20" y="35" width="60" height="40" fill="#2563EB" stroke="#172033"/></g>
<g data-role="node" data-object-id="n2"><rect x="160" y="35" width="60" height="40" fill="#2563EB" stroke="#172033"/></g>
<path data-role="arrow" data-arrow-id="e1" data-from="n1" data-to="n2" d="M80 55L160 55" fill="none" stroke="#172033"/>
<text data-label-id="l1" x="20" y="20" fill="#172033" font-family="Arial" font-size="12">Exact α label</text>
</svg>"""
    with tempfile.TemporaryDirectory() as temporary:
        arguments = write_test_case(Path(temporary), good_svg)
        good_errors = audit(*arguments)
        assert not good_errors, "positive case failed: " + "; ".join(good_errors)
        print("audit_series self-test positive: PASS")

    with tempfile.TemporaryDirectory() as temporary:
        bad_svg = good_svg.replace("Exact α label", "Changed label").replace("#2563EB", "#FF0000")
        bad_svg = bad_svg.replace('data-to="n2"', 'data-to="n1"').replace("Arial", "Comic Sans")
        arguments = write_test_case(Path(temporary), bad_svg)
        bad_errors = audit(*arguments)
        assert any("label 'l1' changed" in error for error in bad_errors), bad_errors
        assert any("non-palette" in error for error in bad_errors), bad_errors
        assert any("changes to endpoint" in error for error in bad_errors), bad_errors
        assert any("non-configured font" in error for error in bad_errors), bad_errors
        print("audit_series self-test negative content/style: PASS (expected violations found)")

    with tempfile.TemporaryDirectory() as temporary:
        raster_only = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120" data-figure-id="F">
<image href="data:image/png;base64,AA==" width="240" height="120"/>
<text data-label-id="l1" fill="#172033" font-family="Arial">A text overlay is not vector artwork</text></svg>"""
        arguments = write_test_case(Path(temporary), raster_only)
        errors = audit(*arguments)
        assert any("raster-backed SVG lacks editable vector graphics" in error for error in errors), errors
        print("audit_series self-test negative raster wrapper: PASS (expected violation found)")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        inputs, output, work = root / "inputs", root / "auto_output", root / "work"
        inputs.mkdir()
        (inputs / "series_a.svg").write_text("""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120"><rect width="240" height="120" fill="#FFFFFF" stroke="#172033"/><path d="M20 60H200" stroke="#172033"/><text x="20" y="30" font-family="Arial" font-size="12">Exact α label</text></svg>""", encoding="utf-8")
        (inputs / "style.json").write_text(json.dumps({"font_family": "DejaVu Sans", "palette": {"paper": "#FFFFFF", "ink": "#172033"}}), encoding="utf-8")
        case = {"case_id": "auto-series", "output_contract": {"type": "object", "required": ["case_id", "figures", "status"],
                "properties": {"case_id": {"type": "string"}, "figures": {"type": "array"}, "status": {"type": "string"}}}}
        case_path = inputs / "case.json"
        case_path.write_text(json.dumps(case), encoding="utf-8")
        task_path = inputs / "task.md"
        task_path.write_text("Unify the series style while preserving every label and path.", encoding="utf-8")
        args = argparse.Namespace(case=str(case_path), task=str(task_path), work=str(work), output=str(output))
        assert run_auto(args) == 0
        result = load_json(output / "result.json")
        assert result["case_id"] == "auto-series" and result["status"] in {"complete", "partial"}
        assert (output / "series_a.svg").is_file() and (output / "asset_to_stage.json").is_file()
        assert "Exact α label" in (output / "series_a.svg").read_text(encoding="utf-8")
        import verify_contract
        errors = verify_contract.verify(case, result)
        assert not errors, errors
        if (output / "series_a.png").is_file():
            assert not audit(case_path, output, output / "asset_to_stage.json", output / "style_config.json", output / "result.json")
        # Public manifest variants: extra series, designated assets and terms force honest semantic pending.
        (inputs / "series_b.svg").write_text((inputs / "series_a.svg").read_text(encoding="utf-8"), encoding="utf-8")
        (inputs / "sample_tube.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 20'><rect width='10' height='20' fill='#FFFFFF' stroke='#172033'/></svg>", encoding="utf-8")
        (inputs / "assets_map.json").write_text(json.dumps({"tube": "sample_tube.svg"}), encoding="utf-8")
        (inputs / "terms.csv").write_text("source,target\nold,new\n", encoding="utf-8")
        pending_output = root / "auto_output_pending"
        pending_args = argparse.Namespace(case=str(case_path), task=str(task_path), work=str(root / "pending_work"), output=str(pending_output))
        assert run_auto(pending_args) == 0
        pending_result = load_json(pending_output / "result.json")
        pending_audit = load_json(pending_output / "auto_audit.json")
        assert pending_result["status"] == "partial" and pending_audit["semantic_edit_pending"] is True
        assert (pending_output / "series_b.svg").is_file() and (pending_output / "asset_to_stage.json").is_file()
        print("audit_series self-test automatic SVG baseline: PASS")
    print("audit_series self-test: PASS")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="Path to input case.json; relative sources resolve beside it")
    parser.add_argument("--output", help="Directory containing final SVG and PNG outputs")
    parser.add_argument("--mapping", help="Path to asset_to_stage.json or case-equivalent mapping")
    parser.add_argument("--style", help="Path to style_config.json or case-equivalent style rules")
    parser.add_argument("--result", help="Path to result.json; referenced SVG/PNG paths are checked")
    parser.add_argument("--task", help="Auto mode: task.md; requires --case, --work and --output")
    parser.add_argument("--work", help="Auto mode: writable working directory")
    parser.add_argument("--self-test", action="store_true", help="Run isolated positive and negative audit tests")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.case and args.work and args.output and not any((args.mapping, args.style, args.result)):
        if not args.task:
            parser.error("auto mode requires --case, --task, --work and --output")
        return run_auto(args)
    if not all((args.case, args.output, args.mapping, args.style, args.result)):
        parser.error("--case, --output, --mapping, --style and --result are required unless --self-test is used")
    errors = audit(args.case, args.output, args.mapping, args.style, args.result)
    if errors:
        print("SERIES AUDIT FAIL", file=sys.stderr)
        for error in errors:
            print("- " + error, file=sys.stderr)
        return 1
    print("SERIES AUDIT PASS (visual scientific review and contract verification still required)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
