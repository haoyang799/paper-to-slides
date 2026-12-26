#!/usr/bin/env python3
"""Evidence-bound, template-inheriting research-paper slide builder.

Standard-library OPC editor. pdftotext is optional for real PDF anchors; LibreOffice,
pdfinfo and pdftoppm are optional for real PDF/PNG rendering. Automatic planning is an
extractive fallback, not a substitute for the Agent's contribution-driven plan.
"""
import argparse
import copy
import hashlib
import json
import math
import os
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from difflib import SequenceMatcher, unified_diff
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

VERSION = "2.1.2"
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}
RID = "{%s}id" % NS["r"]
EMBED = "{%s}embed" % NS["r"]
LINK = "{%s}link" % NS["r"]
REL_SLIDE = NS["r"] + "/slide"
SCIENCE_SUFFIXES = {".pdf", ".txt", ".md", ".tex", ".csv", ".tsv"}
GENERATED_NAMES = {
    "presentation.pptx", "presentation.pdf", "result.json", "audit.json",
    "run_log.json", "evidence_map.json", "narrative_plan.json", "source_ledger.json",
    "uncertainty_ledger.json", "extracted_sources.json", "adaptation_diff.json",
}


def qn(prefix, tag):
    return "{%s}%s" % (NS[prefix], tag)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def dump_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def xml_fingerprint(data):
    root = ET.fromstring(data)
    def normalize(node):
        return (node.tag, tuple(sorted(node.attrib.items())),
                (node.text or "") if (node.text or "").strip() else "",
                (node.tail or "") if (node.tail or "").strip() else "",
                tuple(normalize(child) for child in node))
    return sha256(json.dumps(normalize(root), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def rels_name(part):
    if not part:
        return "_rels/.rels"
    return posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")


def resolve_target(source_part, target):
    target = unquote(urlsplit(target).path)
    resolved = (posixpath.normpath(target.lstrip("/")) if target.startswith("/") else
                posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target)))
    if resolved in ("", ".", "..") or resolved.startswith("../"):
        raise ValueError("relationship escapes package: " + target)
    return resolved


def png_size(data):
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def jpeg_size(data):
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    pos, sof = 2, {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while pos + 3 < len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker, pos = data[pos], pos + 1
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > len(data):
            break
        length = struct.unpack(">H", data[pos:pos + 2])[0]
        if length < 2 or pos + length > len(data):
            break
        if marker in sof and length >= 7:
            height, width = struct.unpack(">HH", data[pos + 3:pos + 7])
            return width, height
        pos += length
    return None


def gif_size(data):
    return struct.unpack("<HH", data[6:10]) if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a") else None


def image_size(data):
    for parser in (png_size, jpeg_size, gif_size):
        size = parser(data)
        if size and min(size) > 0:
            return size
    return None


class Package:
    def __init__(self, path):
        self.path = Path(path)
        self.errors, self.warnings = [], []
        self._xml, self._rels = {}, {}
        self.zip = zipfile.ZipFile(self.path)
        names = [info.filename for info in self.zip.infolist() if not info.is_dir()]
        self.names = set(names)
        seen = set()
        for name in names:
            if name in seen:
                self.error("duplicate_part", "ZIP contains duplicate part: " + name)
            seen.add(name)
            if name.startswith("/") or ".." in PurePosixPath(name).parts:
                self.error("unsafe_part_name", "Unsafe package part name: " + name)

    def close(self):
        self.zip.close()

    def error(self, code, message, slide=None):
        item = {"code": code, "message": message}
        if slide is not None:
            item["slide"] = slide
        self.errors.append(item)

    def warn(self, code, message, slide=None):
        item = {"code": code, "message": message}
        if slide is not None:
            item["slide"] = slide
        self.warnings.append(item)

    def read(self, part):
        return self.zip.read(part)

    def xml(self, part):
        if part not in self._xml:
            if part not in self.names:
                raise KeyError("missing XML part: " + part)
            try:
                self._xml[part] = ET.fromstring(self.read(part))
            except ET.ParseError as exc:
                raise ValueError("malformed XML %s: %s" % (part, exc)) from exc
        return self._xml[part]

    def relationships(self, part):
        if part in self._rels:
            return self._rels[part]
        result, name = [], rels_name(part)
        if name not in self.names:
            self._rels[part] = result
            return result
        for node in self.xml(name).findall("rel:Relationship", NS):
            record = {"id": node.get("Id"), "type": node.get("Type", ""),
                      "target": node.get("Target", ""), "mode": node.get("TargetMode", "Internal"),
                      "resolved": None}
            if record["mode"].lower() != "external":
                try:
                    record["resolved"] = resolve_target(part, record["target"])
                except ValueError as exc:
                    self.error("bad_relationship", "%s %s: %s" % (name, record["id"], exc))
            result.append(record)
        self._rels[part] = result
        return result

    def rel_of_type(self, part, suffix):
        return [r for r in self.relationships(part) if r["type"].endswith("/" + suffix)]

    def check_relationships(self):
        checked = external = 0
        for name in sorted(n for n in self.names if n.endswith(".rels")):
            if name == "_rels/.rels":
                source = ""
            else:
                directory, filename = posixpath.split(name)
                if posixpath.basename(directory) != "_rels" or not filename.endswith(".rels"):
                    continue
                source = posixpath.join(posixpath.dirname(directory), filename[:-5])
            ids = set()
            for rel in self.relationships(source):
                checked += 1
                if rel["id"] in ids:
                    self.error("duplicate_relationship_id", "%s repeats %s" % (rels_name(source), rel["id"]))
                ids.add(rel["id"])
                if rel["mode"].lower() == "external":
                    external += 1
                elif rel["resolved"] and rel["resolved"] not in self.names:
                    self.error("missing_part", "%s %s targets missing %s" % (rels_name(source), rel["id"], rel["resolved"]))
        return {"checked": checked, "external": external}

    def slide_parts(self):
        presentation = self.xml("ppt/presentation.xml")
        rels = {r["id"]: r for r in self.relationships("ppt/presentation.xml")}
        result = []
        for index, node in enumerate(presentation.findall("p:sldIdLst/p:sldId", NS), 1):
            rel = rels.get(node.get(RID))
            if rel is None or not rel["type"].endswith("/slide") or not rel["resolved"]:
                self.error("slide_relationship", "Slide %d has no valid relationship" % index, index)
            else:
                result.append(rel["resolved"])
        return result

    def slide_size(self):
        size = self.xml("ppt/presentation.xml").find("p:sldSz", NS)
        if size is None:
            raise ValueError("presentation.xml has no p:sldSz")
        return int(size.get("cx")), int(size.get("cy"))

    def chain(self, slide, index):
        result, current = {"layout": None, "master": None, "theme": None}, slide
        for key, kind in (("layout", "slideLayout"), ("master", "slideMaster"), ("theme", "theme")):
            rels = self.rel_of_type(current, kind)
            if len(rels) != 1 or not rels[0]["resolved"]:
                self.error("broken_inheritance", "Slide %d: %s needs one internal %s" % (index, current, kind), index)
                break
            current = rels[0]["resolved"]
            result[key] = current
            if current not in self.names:
                break
        return result


def placeholder(shape):
    node = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
    if node is None:
        node = shape.find("p:nvPicPr/p:nvPr/p:ph", NS)
    return None if node is None else {"type": node.get("type", "body"), "idx": node.get("idx")}


def same_placeholder(left, right):
    if left is None or right is None:
        return False
    if left["idx"] is not None or right["idx"] is not None:
        return left["idx"] == right["idx"]
    return left["type"] == right["type"] or {left["type"], right["type"]} <= {"title", "ctrTitle"}


def geometry(shape):
    tag = local(shape.tag)
    xfrm = (shape.find("p:xfrm", NS) if tag == "graphicFrame" else
            shape.find("p:grpSpPr/a:xfrm", NS) if tag == "grpSp" else shape.find("p:spPr/a:xfrm", NS))
    if xfrm is None:
        return None
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        return tuple(int(v) for v in (off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy")))
    except (TypeError, ValueError):
        return None


def crop_fractions(pic):
    node = pic.find("p:blipFill/a:srcRect", NS)
    if node is None:
        return 0.0, 0.0, 0.0, 0.0
    values = []
    for key in ("l", "t", "r", "b"):
        try:
            values.append(int(node.get(key, "0")) / 100000.0)
        except ValueError:
            values.append(0.0)
    return tuple(values)


def shape_text(shape):
    return "\n".join("".join(t.text or "" for t in p.findall(".//a:t", NS))
                     for p in shape.findall(".//a:p", NS)).strip()


def speaker_notes_text(root):
    shapes = root.findall(".//p:sp", NS)
    body = [shape for shape in shapes if (placeholder(shape) or {}).get("type") == "body"]
    selected = body or [shape for shape in shapes if (placeholder(shape) or {}).get("type") not in {"sldNum", "dt", "hdr", "ftr"}]
    return "\n".join(filter(None, (shape_text(shape) for shape in selected))).strip()


def normalized_prose(text):
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", text)).lower()


def inspect_slide(pkg, slide, index, slide_size, min_font_pt, aspect_tolerance, require_notes):
    width, height = slide_size
    root, chain = pkg.xml(slide), pkg.chain(slide, index)
    record = {"index": index, "part": slide, **chain, "hashes": {}, "fingerprints": {},
              "placeholders": [], "out_of_bounds": [], "font_sizes_pt": [], "images": [],
              "notes": {"present": False, "text_characters": 0}, "text": ""}
    for key in ("layout", "master", "theme"):
        if chain[key] in pkg.names:
            data = pkg.read(chain[key])
            record["hashes"][key + "_sha256"] = sha256(data)
            record["fingerprints"][key] = xml_fingerprint(data)
    layout_placeholders = []
    if chain["layout"] in pkg.names:
        layout_placeholders = [placeholder(s) for s in pkg.xml(chain["layout"]).findall("p:cSld/p:spTree/*", NS)]
        layout_placeholders = [p for p in layout_placeholders if p]
    tree = root.find("p:cSld/p:spTree", NS)
    shapes = list(tree) if tree is not None else []
    slide_placeholders, texts = [], []
    for shape_index, shape in enumerate(shapes, 1):
        ph = placeholder(shape)
        if ph:
            slide_placeholders.append(ph)
            record["placeholders"].append(dict(ph))
            if not any(same_placeholder(ph, candidate) for candidate in layout_placeholders):
                pkg.error("orphan_placeholder", "Slide %d placeholder %r is absent from layout" % (index, ph), index)
        text = shape_text(shape)
        if text:
            texts.append(text)
        box = geometry(shape)
        if box is None:
            continue
        x, y, cx, cy = box
        tolerance = 12700
        if cx <= 0 or cy <= 0:
            record["out_of_bounds"].append({"shape": shape_index, "box_emu": box})
            pkg.error("invalid_geometry", "Slide %d shape %d has non-positive extent" % (index, shape_index), index)
        elif x < -tolerance or y < -tolerance or x + cx > width + tolerance or y + cy > height + tolerance:
            record["out_of_bounds"].append({"shape": shape_index, "box_emu": box})
            pkg.error("out_of_bounds", "Slide %d shape %d exceeds slide bounds" % (index, shape_index), index)
    record["text"] = "\n".join(texts)
    if layout_placeholders and not slide_placeholders:
        pkg.warn("no_slide_placeholders", "Slide %d has no inherited placeholders" % index, index)
    for node in root.findall(".//a:rPr[@sz]", NS) + root.findall(".//a:defRPr[@sz]", NS) + root.findall(".//a:endParaRPr[@sz]", NS):
        try:
            points = int(node.get("sz")) / 100.0
        except ValueError:
            pkg.error("bad_font_size", "Slide %d has non-numeric font size" % index, index)
            continue
        record["font_sizes_pt"].append(points)
        if points < min_font_pt:
            pkg.error("font_too_small", "Slide %d has %.2f pt text below %.2f pt" % (index, points, min_font_pt), index)
    slide_rels = {r["id"]: r for r in pkg.relationships(slide)}
    for pic_index, pic in enumerate(root.findall(".//p:pic", NS), 1):
        item = {"index": pic_index, "resource": None, "status": "unchecked"}
        record["images"].append(item)
        blip = pic.find("p:blipFill/a:blip", NS)
        if blip is None:
            pkg.error("missing_image_reference", "Slide %d picture has no a:blip" % index, index)
            continue
        rid = blip.get(EMBED)
        if not rid:
            item["status"] = "external_link" if blip.get(LINK) else "missing"
            pkg.error("missing_image_reference", "Slide %d picture must embed its image" % index, index)
            continue
        rel = slide_rels.get(rid)
        if rel is None or not rel["resolved"]:
            pkg.error("missing_image_relationship", "Slide %d picture references unknown %s" % (index, rid), index)
            continue
        item["resource"] = rel["resolved"]
        if rel["resolved"] not in pkg.names:
            item["status"] = "missing"
            continue
        data = pkg.read(rel["resolved"])
        item.update({"bytes": len(data), "sha256": sha256(data)})
        size = image_size(data)
        if size is None:
            item["status"] = "dimensions_unsupported"
            pkg.warn("image_dimension_skipped", "Slide %d image dimensions unsupported; inspect rendering" % index, index)
            continue
        box = geometry(pic)
        if box is None or min(box[2:]) <= 0:
            item["status"] = "no_explicit_geometry"
            continue
        left, top, right, bottom = crop_fractions(pic)
        visible_w, visible_h = 1.0 - left - right, 1.0 - top - bottom
        if min(*size, visible_w, visible_h) <= 0:
            pkg.error("invalid_crop", "Slide %d picture has invalid crop" % index, index)
            continue
        expected = float(size[0]) * visible_w / (float(size[1]) * visible_h)
        actual = box[2] / box[3]
        deviation = abs(actual / expected - 1.0)
        item.update({"native_size": list(size), "crop": [left, top, right, bottom],
                     "relative_deviation": deviation, "status": "checked"})
        if deviation > aspect_tolerance:
            pkg.error("aspect_ratio", "Slide %d picture aspect deviation %.3f exceeds %.3f" % (index, deviation, aspect_tolerance), index)
    notes_rels = pkg.rel_of_type(slide, "notesSlide")
    if len(notes_rels) == 1 and notes_rels[0]["resolved"] in pkg.names:
        notes_part = notes_rels[0]["resolved"]
        text = speaker_notes_text(pkg.xml(notes_part))
        record["notes"] = {"present": True, "part": notes_part, "text_characters": len(text)}
        if require_notes and not text:
            pkg.error("notes_empty", "Slide %d notes contain no text" % index, index)
        slide_norm, notes_norm = normalized_prose(record["text"]), normalized_prose(text)
        if text and slide_norm and notes_norm and len(notes_norm) > 20:
            similarity = SequenceMatcher(None, slide_norm, notes_norm).ratio()
            record["notes"]["slide_similarity"] = round(similarity, 4)
            if similarity > 0.92 or notes_norm == slide_norm:
                pkg.error("notes_redundant", "Slide %d notes duplicate page text" % index, index)
    elif require_notes:
        pkg.error("notes_missing", "Slide %d has no resolvable notes slide" % index, index)
    return record


def baseline_parts(pkg):
    result = {"layout": set(), "master": set(), "theme": set()}
    patterns = {"layout": r"^ppt/slideLayouts/[^/]+\.xml$", "master": r"^ppt/slideMasters/[^/]+\.xml$", "theme": r"^ppt/theme/[^/]+\.xml$"}
    for kind, pattern in patterns.items():
        for name in pkg.names:
            if re.fullmatch(pattern, name):
                result[kind].add(xml_fingerprint(pkg.read(name)))
    return result


def audit(path, baseline=None, expected_slides=None, min_font_pt=10.0, aspect_tolerance=0.02, require_notes=True):
    pkg, base = Package(path), None
    try:
        if not {"[Content_Types].xml", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"} <= pkg.names:
            raise ValueError("not a PowerPoint package: required parts missing")
        relationship_summary = pkg.check_relationships()
        overrides = {n.get("PartName", "").lstrip("/"): n.get("ContentType") for n in pkg.xml("[Content_Types].xml").findall("ct:Override", NS)}
        slide_size, slides = pkg.slide_size(), pkg.slide_parts()
        if expected_slides is not None and len(slides) != expected_slides:
            pkg.error("slide_count", "Expected %d slides, found %d" % (expected_slides, len(slides)))
        base_hashes = None
        if baseline:
            base = Package(baseline)
            base.check_relationships()
            base_hashes, base_size = baseline_parts(base), base.slide_size()
            pkg.errors.extend({"code": "baseline_" + e["code"], "message": e["message"]} for e in base.errors)
            if base_size != slide_size:
                pkg.error("slide_size_mismatch", "Slide size differs from baseline")
        records = []
        for index, slide in enumerate(slides, 1):
            if overrides.get(slide) != "application/vnd.openxmlformats-officedocument.presentationml.slide+xml":
                pkg.error("content_type", "Slide %d lacks the correct Content Types override" % index, index)
            record = inspect_slide(pkg, slide, index, slide_size, min_font_pt, aspect_tolerance, require_notes)
            notes_part = record["notes"].get("part")
            if notes_part and overrides.get(notes_part) != "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml":
                pkg.error("content_type", "Slide %d notes lack the correct Content Types override" % index, index)
            if base_hashes is not None:
                matches = {}
                for kind in ("layout", "master", "theme"):
                    digest = record["fingerprints"].get(kind)
                    matches[kind] = bool(digest and digest in base_hashes[kind])
                    if not matches[kind]:
                        pkg.error("baseline_mismatch", "Slide %d %s is not inherited from baseline" % (index, kind), index)
                record["baseline_match"] = matches
            records.append(record)
        return {"tool": "paper_slides", "version": VERSION, "pptx": str(path),
                "baseline": str(baseline) if baseline else None,
                "status": "PASS" if not pkg.errors else "FAIL", "slide_count": len(records),
                "slide_size_emu": {"cx": slide_size[0], "cy": slide_size[1]},
                "checks": {"relationships": relationship_summary, "min_font_pt": min_font_pt,
                           "aspect_tolerance": aspect_tolerance, "notes_required": require_notes,
                           "content_types": True, "baseline_comparison": bool(base_hashes)},
                "slides": records, "errors": pkg.errors, "warnings": pkg.warnings,
                "summary": {"errors": len(pkg.errors), "warnings": len(pkg.warnings)}}
    finally:
        if base is not None:
            base.close()
        pkg.close()


# -------------------------- input discovery and constraints --------------------------

def _role(key, path):
    value = (str(key) + " " + path.name).lower()
    if re.search(r"starting|start_deck|existing_deck|起始|原稿|待修改", value):
        return "starting_deck"
    if re.search(r"template|master|模板|母版", value):
        return "template"
    if re.search(r"supp|appendix|补充|附录", value):
        return "supplement"
    if re.search(r"task|任务", value):
        return "task"
    return "paper"


def _resolve_file(value, case_dir):
    if not isinstance(value, str) or len(value) > 4096 or "\x00" in value:
        return None
    path = Path(value)
    candidates = [path] if path.is_absolute() else [case_dir / path, Path("/input") / path]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            pass
    return None


def discover_inputs(case, case_path, task_path, work, output):
    case_dir = case_path.parent
    explicit, excluded = [], []
    def excluded_record(path, reason):
        excluded.append({"path": str(path), "reason": reason})
    def walk(value, key="case"):
        if key in {"output_contract", "expected_output", "outputs"}:
            return
        if isinstance(value, dict):
            for child_key, child in value.items():
                walk(child, str(child_key))
        elif isinstance(value, list):
            for child in value:
                walk(child, key)
        elif isinstance(value, str):
            path = _resolve_file(value, case_dir)
            if path is None:
                return
            if path.suffix.lower() not in SCIENCE_SUFFIXES | {".pptx"}:
                return
            if path.name.lower() in GENERATED_NAMES or re.fullmatch(r"slide-\d+\.png", path.name.lower()):
                excluded_record(path, "generated output name")
            elif task_path and path == task_path.resolve():
                excluded_record(path, "task text is constraints, never scientific evidence")
            elif key == "case_id":
                excluded_record(path, "identifier, not an input role")
            else:
                explicit.append({"path": path, "role": _role(key, path), "case_key": key})
    walk(case)
    roots = []
    for root in (case_dir, Path("/input")):
        try:
            resolved = root.resolve()
            if resolved.is_dir() and resolved not in roots:
                roots.append(resolved)
        except OSError:
            pass
    discovered = []
    for root in roots:
        for path in sorted(root.rglob("*")):
            try:
                resolved = path.resolve()
                if not path.is_file() or path.suffix.lower() not in SCIENCE_SUFFIXES | {".pptx"}:
                    continue
                if output == resolved or output in resolved.parents or work == resolved or work in resolved.parents:
                    excluded_record(resolved, "generated work/output tree excluded")
                elif resolved.name.lower() in GENERATED_NAMES:
                    excluded_record(resolved, "generated output excluded")
                elif task_path and resolved == task_path.resolve():
                    excluded_record(resolved, "task text excluded from evidence")
                elif resolved == case_path.resolve():
                    excluded_record(resolved, "case manifest excluded from evidence")
                else:
                    discovered.append({"path": resolved, "role": _role("discovered", resolved), "case_key": None})
            except OSError:
                continue
    def unique(entries):
        result, seen = [], set()
        for entry in entries:
            if entry["path"] not in seen:
                seen.add(entry["path"])
                result.append(entry)
        return result
    explicit, discovered = unique(explicit), unique(discovered)
    explicit_science = [e for e in explicit if e["path"].suffix.lower() in SCIENCE_SUFFIXES and e["role"] != "task"]
    if explicit_science:
        source_entries = explicit_science
        for entry in discovered:
            if entry["path"].suffix.lower() in SCIENCE_SUFFIXES and entry["path"] not in {e["path"] for e in explicit_science}:
                excluded_record(entry["path"], "explicit case sources take precedence over discovered material")
    else:
        source_entries = [e for e in discovered if e["path"].suffix.lower() in SCIENCE_SUFFIXES and e["role"] != "task"]
    priority = {"paper": 0, "supplement": 1, "template": 2, "starting_deck": 2}
    source_entries.sort(key=lambda e: (0 if e["path"].suffix.lower() == ".pdf" else 1,
                                       priority.get(e["role"], 0), str(e["path"])))
    pptx_entries = unique(explicit + [e for e in discovered if e["path"].suffix.lower() == ".pptx"])
    pptx_entries = [e for e in pptx_entries if e["path"].suffix.lower() == ".pptx"]
    starting = next((e for e in pptx_entries if e["role"] == "starting_deck"), None)
    templates = [e for e in pptx_entries if e["role"] != "starting_deck"]
    templates.sort(key=lambda e: (0 if e["case_key"] else 1, 0 if e["role"] == "template" else 1, str(e["path"])))
    baseline = starting or (templates[0] if templates else None)
    return {"sources": source_entries, "baseline": baseline, "preserve_starting_deck": starting is not None,
            "excluded": excluded, "explicit_source_precedence": bool(explicit_science)}


def constraints(case, task_text):
    values = {}
    def walk(value, key=""):
        if key == "output_contract":
            return
        if isinstance(value, dict):
            for child_key, child in value.items():
                walk(child, str(child_key).lower())
        elif isinstance(value, list):
            for child in value:
                walk(child, key)
        elif key in {"slide_count", "slides", "n_slides", "page_count", "exact_slides", "max_slides"} and isinstance(value, int) and not isinstance(value, bool):
            values.setdefault("max_slides" if key == "max_slides" else "slide_count", value)
        elif key in {"audience", "target_audience"} and isinstance(value, str):
            values.setdefault("audience", value)
        elif key in {"time_minutes", "duration_minutes", "presentation_minutes"} and isinstance(value, (int, float)):
            values.setdefault("time_minutes", value)
    walk(case)
    slide_count, basis = values.get("slide_count"), "case.json" if "slide_count" in values else None
    if slide_count is None:
        patterns = [r"(?:exactly|exact|total\s+of|共|严格(?:为|是)?|页数(?:为|是|[:：])?)\s*[:：]?\s*(\d{1,2})\s*(?:slides?|页)?",
                    r"(\d{1,2})\s*(?:slides?|页)"]
        for pattern in patterns:
            match = re.search(pattern, task_text, re.I)
            if match:
                slide_count, basis = int(match.group(1)), "task.md"
                break
    if slide_count is None and values.get("max_slides"):
        slide_count, basis = values["max_slides"], "case maximum used as target"
    inferred = slide_count is None
    slide_count = 8 if inferred else slide_count
    if not isinstance(slide_count, int) or not 1 <= slide_count <= 60:
        raise ValueError("required slide count is absent or outside 1–60")
    if values.get("max_slides") and slide_count > values["max_slides"]:
        raise ValueError("slide count exceeds case maximum")
    time_minutes = values.get("time_minutes")
    if time_minutes is None:
        match = re.search(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|分钟)", task_text, re.I)
        if match:
            time_minutes = float(match.group(1))
    audience = values.get("audience")
    if not audience:
        match = re.search(r"(?:audience|听众|汇报对象)\s*[:：]\s*([^\n.;。]+)", task_text, re.I)
        audience = match.group(1).strip() if match else "unspecified research audience"
    return {"slide_count": slide_count, "slide_count_basis": basis or "fallback default",
            "slide_count_inferred": inferred, "audience": audience, "time_minutes": time_minutes,
            "max_slides": values.get("max_slides")}


# -------------------------- source extraction and evidence --------------------------

def _classify(text):
    lower = text.lower()
    if re.search(r"schematic|illustration|conceptual diagram|示意图|原理图|框架图", lower):
        return "schematic"
    if re.search(r"previous work|prior work|et al\.|\[[0-9,– -]+\]|已有研究|前人|相关工作", lower):
        return "cited_work"
    if re.search(r"limitation|limited to|caveat|future work|局限|限制|未来工作", lower):
        return "limitation"
    if re.search(r"\bwe\b|\bour\b|本文|我们", lower) and re.search(r"result|show|achiev|outperform|increase|decrease|demonstrat|结果|表明|实现|提升|降低", lower):
        return "own_result"
    if re.search(r"\bwe\b|\bour\b|本文|我们", lower) and re.search(r"propose|present|method|approach|model|方法|模型|提出", lower):
        return "own_method"
    return "unclassified"


def _locators(text):
    patterns = [r"\b(?:Fig(?:ure)?s?\.?\s*[A-Z]?[0-9]+[a-z]?(?:\s*[-–]\s*[A-Z0-9]+)?)",
                r"\b(?:Tables?\.?\s*[A-Z]?[0-9]+[a-z]?)",
                r"\b(?:Eq(?:uation)?s?\.?\s*\(?[A-Z]?[0-9]+[a-z]?\)?)",
                r"(?:图|表|公式)\s*[A-Z]?[0-9]+[a-z]?"]
    found = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            value = re.sub(r"\s+", " ", match.group(0)).strip()
            if value not in found:
                found.append(value)
    return found


def _section_before(text, position):
    section = None
    heading = re.compile(r"^\s*((?:\d+(?:\.\d+)*[. ]+)?(?:abstract|introduction|related work|background|methods?|methodology|experiments?|results?|discussion|conclusions?|limitations?|references|appendix|摘要|引言|相关工作|方法|实验|结果|讨论|结论|局限|参考文献|附录))\b", re.I)
    for line in text[:position].splitlines():
        match = heading.match(line)
        if match and len(line.strip()) < 160:
            section = match.group(1).strip()
    return section


def _units_from_pdf(source_id, text):
    units = []
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    splitter = re.compile(r"(?<=[.!?。！？])(?:\s+|\n)|\n{2,}")
    for page_number, page in enumerate(pages, 1):
        cursor = 0
        for raw in splitter.split(page):
            position = page.find(raw, cursor)
            cursor = max(cursor, position + len(raw))
            clean = re.sub(r"\s+", " ", raw).strip()
            if not 20 <= len(clean) <= 1400:
                continue
            section = _section_before(page, max(position, 0))
            units.append({"id": "", "source_id": source_id, "text": clean,
                          "anchor": {"pdf_page": page_number}, "section": section,
                          "locators": _locators(clean), "evidence_class": _classify(clean),
                          "is_references": bool(section and re.search(r"references|参考文献", section, re.I))})
    return units, len(pages)


def _units_from_lines(source_id, text):
    units, buffer, start = [], [], None
    def flush(end):
        nonlocal buffer, start
        if buffer and start is not None:
            clean = re.sub(r"\s+", " ", " ".join(buffer)).strip()
            if 8 <= len(clean) <= 1400:
                units.append({"id": "", "source_id": source_id, "text": clean,
                              "anchor": {"line_start": start, "line_end": end}, "section": None,
                              "locators": _locators(clean), "evidence_class": _classify(clean),
                              "is_references": False})
        buffer, start = [], None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            flush(number - 1)
        else:
            if start is None:
                start = number
            buffer.append(line.strip())
            if re.search(r"[.!?。！？]$", line.strip()) or sum(len(x) for x in buffer) > 700:
                flush(number)
    flush(len(text.splitlines()))
    return units, None


def extract_sources(entries, work):
    Path(work).mkdir(parents=True, exist_ok=True)
    ledger, units = [], []
    for index, entry in enumerate(entries, 1):
        path, source_id = entry["path"], "S%d" % index
        item = {"source_id": source_id, "path": str(path), "file_name": path.name,
                "role": entry["role"], "case_key": entry["case_key"],
                "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()),
                "format": path.suffix.lower().lstrip("."), "extraction_status": "not_attempted",
                "extraction_method": None, "page_count": None}
        text, error = "", None
        if path.suffix.lower() == ".pdf":
            tool = shutil.which("pdftotext")
            if not tool:
                error = "pdftotext unavailable; PDF page anchors were not invented"
            else:
                try:
                    completed = subprocess.run([tool, "-layout", str(path), "-"], capture_output=True, text=True, timeout=90)
                    item["extraction_method"] = "pdftotext -layout (1-based PDF pages)"
                    if completed.returncode == 0:
                        text = completed.stdout
                    else:
                        error = "pdftotext failed: " + completed.stderr[-500:]
                except (OSError, subprocess.TimeoutExpired) as exc:
                    error = "PDF extraction failed: " + str(exc)
        else:
            try:
                text = path.read_text(encoding="utf-8-sig")
                item["extraction_method"] = "UTF-8 text with original 1-based line ranges"
            except (OSError, UnicodeError) as exc:
                error = "text extraction failed: " + str(exc)
        if text.strip():
            if path.suffix.lower() == ".pdf":
                extracted, page_count = _units_from_pdf(source_id, text)
                item["page_count"] = page_count
            else:
                extracted, _ = _units_from_lines(source_id, text)
            for unit_index, unit in enumerate(extracted, 1):
                anchor = unit["anchor"]
                if "pdf_page" in anchor:
                    unit["id"] = "%s:p%04d:u%04d" % (source_id, anchor["pdf_page"], unit_index)
                else:
                    unit["id"] = "%s:l%04d-l%04d:u%04d" % (source_id, anchor["line_start"], anchor["line_end"], unit_index)
                unit["source_file"] = str(path)
                unit["source_role"] = entry["role"]
            units.extend(extracted)
            item["unit_count"] = len(extracted)
            item["extraction_status"] = "success" if extracted else "no_usable_text"
            if not extracted:
                item["warning"] = "Extraction returned no usable evidence units; no anchors inferred"
        else:
            item["unit_count"] = 0
            item["extraction_status"] = "failed"
            item["error"] = error or "source contained no readable text"
        ledger.append(item)
    payload = {"tool": "paper_slides", "version": VERSION, "sources": ledger, "units": units,
               "anchor_policy": "Only observed PDF pages, original text line ranges, and explicit figure/table/equation labels are emitted."}
    dump_json(Path(work) / "extracted_sources.json", payload)
    return ledger, units


def _evidence_record(unit):
    return {"evidence_id": unit["id"], "source_id": unit["source_id"], "source_file": unit["source_file"],
            "source_role": unit["source_role"], "anchor": copy.deepcopy(unit["anchor"]),
            "section": unit.get("section"), "locators": list(unit.get("locators", [])),
            "verbatim_excerpt": unit["text"], "evidence_class": unit.get("evidence_class", "unclassified")}


NUMBER = re.compile(r"(?<![\w])(?:±\s*)?[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:\s*[eE×x]\s*10\s*\^?\s*[+-]?\d+)?(?:\s*(?:%|‰|ms|s|min|h|Hz|kHz|MHz|GHz|eV|keV|MeV|GeV|mV|V|mA|A|nA|µA|μA|nm|µm|μm|mm|cm|m|km|mg|g|kg|mol|mM|μM|µM|K|°C|K|Pa|kPa|MPa|GPa|bar|K|fps|GB|MB|KB|ppb|ppm))?", re.I)


def numeric_tokens(text):
    tokens = []
    for match in NUMBER.finditer(text):
        prefix = text[max(0, match.start() - 12):match.start()].lower()
        token = match.group(0).strip()
        if re.search(r"(?:fig(?:ure)?|table|eq(?:uation)?|图|表|公式)\s*$", prefix):
            continue
        if token and token not in tokens:
            tokens.append(token)
    return tokens


def _numeric_checks(text, evidence):
    haystack = unicodedata.normalize("NFKC", " ".join(e["verbatim_excerpt"] for e in evidence))
    compact_haystack = re.sub(r"\s+", "", haystack).lower()
    checks = []
    for token in numeric_tokens(text):
        compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", token)).lower()
        matched = bool(evidence) and compact in compact_haystack
        checks.append({"token": token, "status": "matched" if matched else "not_verified"})
    return checks


def _anchor_text(evidence):
    labels = []
    for item in evidence:
        anchor = item["anchor"]
        where = "PDF p. %d" % anchor["pdf_page"] if "pdf_page" in anchor else "lines %d–%d" % (anchor["line_start"], anchor["line_end"])
        extra = "; " + ", ".join(item["locators"]) if item["locators"] else ""
        label = "%s %s%s" % (item["source_id"], where, extra)
        if label not in labels:
            labels.append(label)
    return "; ".join(labels)


def _notes(record):
    role = record.get("role", "evidence")
    transitions = {"title": "Move from the paper identity to the unresolved research need.",
                   "problem": "Next, state what the authors contribute rather than surveying the whole field.",
                   "contribution": "Now show only the method components needed to test these contributions.",
                   "method": "The next page tests whether the method actually supports the central claim.",
                   "result": "Use this evidence to delimit the conclusion, then check robustness or the next contribution.",
                   "limitation": "Close by separating what the evidence establishes from what remains open.",
                   "conclusion": "Stop at the supported takeaway; invite questions on the cited backup evidence."}
    notes = {"emphasis": "Explain the causal or evidential link; do not read the page text aloud.",
             "transition": transitions.get(role, transitions["result"]),
             "caveat": "Treat each evidence class literally: cited work, schematics, and own results are not interchangeable.",
             "backup": _anchor_text(record.get("evidence", [])) or "No verified source anchor; flag this page for scientific review."}
    return notes


def automatic_plan(units, constraints):
    usable = [u for u in units if not u.get("is_references")]
    primary = [u for u in usable if u.get("source_role") == "paper"] or usable
    n = constraints["slide_count"]
    if n == 1:
        roles = ["conclusion"]
    elif n == 2:
        roles = ["problem", "conclusion"]
    elif n == 3:
        roles = ["problem", "result", "conclusion"]
    elif n == 4:
        roles = ["title", "problem", "result", "limitation"]
    else:
        roles = ["title", "problem"]
        if n >= 7:
            roles.append("contribution")
        if n >= 5:
            roles.append("method")
        reserved_end = 2 if n >= 6 else 1
        remaining = n - len(roles) - reserved_end
        roles.extend(["result"] * max(1, remaining))
        if n >= 6:
            roles.append("limitation")
        roles.append("conclusion")
        roles = roles[:n]
    cues = {"problem": r"problem|challenge|however|remain|lack|question|问题|挑战|不足|尚未",
            "contribution": r"we present|we propose|our contribution|contributions|本文|提出|贡献",
            "method": r"method|approach|model|algorithm|dataset|experimental setup|方法|模型|实验设置",
            "result": r"we show|results?|outperform|achiev|increase|decrease|significant|demonstrat|结果|表明|提升|降低",
            "limitation": r"limitation|limited to|caveat|future work|restrict|局限|限制|未来工作",
            "conclusion": r"conclusion|in summary|overall|we demonstrate|结论|综上|总之"}
    used, records = set(), []
    for index, role in enumerate(roles):
        if role == "title" and primary:
            candidates = sorted(primary, key=lambda u: (u["anchor"].get("pdf_page", 1), len(u["text"])))
            chosen = candidates[0]
        else:
            def score(unit):
                if unit["id"] in used:
                    return -1e9
                value = 0
                if role in cues and re.search(cues[role], unit["text"], re.I):
                    value += 8
                if role == "result":
                    value += 3 * bool(unit["locators"]) + 2 * bool(numeric_tokens(unit["text"]))
                    value += 3 * (unit["evidence_class"] == "own_result")
                if role == "limitation":
                    value += 4 * (unit["evidence_class"] == "limitation")
                if unit.get("source_role") == "paper":
                    value += 1
                if len(unit["text"]) > 450:
                    value -= 2
                return value
            chosen = max(usable, key=score, default=None)
            if chosen is not None and score(chosen) < 4 and role not in {"limitation", "conclusion"}:
                chosen = None
        evidence = [_evidence_record(chosen)] if chosen is not None else []
        if chosen is not None:
            used.add(chosen["id"])
            title_source = chosen["text"]
            bullets = ([] if role == "title" else
                       [{"text": chosen["text"], "evidence": evidence, "evidence_class": chosen["evidence_class"]}])
        else:
            title_source = "Source support not established"
            bullets = [{"text": "No matching source statement was extracted; inspect the actual paper before presenting this page.",
                        "evidence": [], "evidence_class": "unclassified"}]
        title = title_source if len(title_source) <= 92 else title_source[:89].rsplit(" ", 1)[0] + "…"
        if role != "title":
            title = {"problem": "Research need: ", "contribution": "Contribution: ", "method": "Method evidence: ",
                     "result": "Key evidence: ", "limitation": "Limitations: ", "conclusion": "Supported takeaway: "}.get(role, "") + title
        record = {"slide": index + 1, "role": role, "title": title, "purpose": role,
                  "bullets": bullets, "evidence": evidence, "visual": None}
        record["numeric_checks"] = _numeric_checks(title + "\n" + "\n".join(b["text"] for b in bullets), evidence)
        record["speaker_notes"] = _notes(record)
        records.append(record)
    contribution_units = [r["evidence"][0]["verbatim_excerpt"] for r in records if r["role"] == "contribution" and r["evidence"]]
    return {"planning_mode": "automatic_extractive_fallback_requires_agent_review",
            "audience": constraints["audience"], "time_minutes": constraints["time_minutes"],
            "slide_count": n, "contributions": contribution_units, "slides": records}


def curated_plan(raw, units, constraints):
    if not isinstance(raw, dict) or not isinstance(raw.get("slides"), list):
        raise ValueError("curated plan must be an object with a slides array")
    if len(raw["slides"]) != constraints["slide_count"]:
        raise ValueError("curated plan has %d slides; exact requirement is %d" % (len(raw["slides"]), constraints["slide_count"]))
    by_id = {u["id"]: u for u in units}
    allowed_classes = {"own_result", "own_method", "cited_work", "schematic", "limitation", "context", "unclassified"}
    records, unresolved = [], []
    def resolve(ids, slide):
        result = []
        for evidence_id in ids:
            if evidence_id in by_id:
                result.append(_evidence_record(by_id[evidence_id]))
            else:
                unresolved.append("slide %d: unknown evidence_id %s" % (slide, evidence_id))
        return result
    for index, item in enumerate(raw["slides"], 1):
        if not isinstance(item, dict) or not str(item.get("title", "")).strip():
            raise ValueError("slide %d needs a non-empty title" % index)
        slide_evidence = resolve(item.get("evidence_ids", []), index)
        bullets = []
        for bullet in item.get("bullets", []):
            if isinstance(bullet, str):
                text, ids, evidence_class = bullet, [], None
            elif isinstance(bullet, dict):
                text, ids, evidence_class = str(bullet.get("text", "")), bullet.get("evidence_ids", []), bullet.get("evidence_class")
            else:
                raise ValueError("slide %d contains an invalid bullet" % index)
            evidence = resolve(ids, index) if ids else copy.deepcopy(slide_evidence)
            classes = {e["evidence_class"] for e in evidence}
            evidence_class = evidence_class or (classes.pop() if len(classes) == 1 else "unclassified")
            if evidence_class not in allowed_classes:
                raise ValueError("slide %d has unsupported evidence_class %s" % (index, evidence_class))
            bullets.append({"text": text.strip(), "evidence": evidence, "evidence_class": evidence_class})
        visual = None
        if item.get("visual") is not None:
            if not isinstance(item["visual"], dict):
                raise ValueError("slide %d visual must be an object" % index)
            raw_visual = item["visual"]
            visual_evidence = resolve(raw_visual.get("evidence_ids", []), index) if raw_visual.get("evidence_ids") else copy.deepcopy(slide_evidence)
            visual = {key: raw_visual.get(key) for key in ("kind", "asset", "caption") if raw_visual.get(key) is not None}
            visual["evidence_class"] = raw_visual.get("evidence_class", "unclassified")
            if visual["evidence_class"] not in allowed_classes:
                raise ValueError("slide %d visual has unsupported evidence_class" % index)
            visual["evidence"] = visual_evidence
        evidence = copy.deepcopy(slide_evidence)
        seen = {entry["evidence_id"] for entry in evidence}
        for source_list in [bullet["evidence"] for bullet in bullets] + ([visual["evidence"]] if visual else []):
            for entry in source_list:
                if entry["evidence_id"] not in seen:
                    seen.add(entry["evidence_id"])
                    evidence.append(entry)
        record = {"slide": index, "role": item.get("role", "evidence"), "title": item["title"].strip(),
                  "purpose": item.get("purpose", ""), "bullets": bullets, "evidence": evidence,
                  "visual": visual, "speaker_notes": item.get("speaker_notes") or _notes({"role": item.get("role"), "evidence": evidence}),
                  "speaker_notes_provided": bool(item.get("speaker_notes"))}
        numeric_text = record["title"] + "\n" + "\n".join(b["text"] for b in bullets)
        if visual and visual.get("caption"):
            numeric_text += "\n" + str(visual["caption"])
        record["numeric_checks"] = _numeric_checks(numeric_text, evidence)
        records.append(record)
    contributions = []
    for item in raw.get("contributions", []):
        if isinstance(item, dict):
            statement = str(item.get("statement", "")).strip()
            contribution_evidence = resolve(item.get("evidence_ids", []), 0)
        else:
            statement, contribution_evidence = str(item).strip(), []
        contributions.append({"statement": statement, "evidence": contribution_evidence,
                              "numeric_checks": _numeric_checks(statement, contribution_evidence)})
    if unresolved:
        raise ValueError("unresolved evidence references: " + "; ".join(unresolved[:12]))
    return {"planning_mode": "agent_curated_evidence_bound", "audience": constraints["audience"],
            "time_minutes": constraints["time_minutes"], "slide_count": len(records),
            "contributions": contributions, "slides": records}


# -------------------------- editable OPC presentation generation --------------------------

def _set_shape_text(shape, lines, size, bullet=False):
    tx = shape.find("p:txBody", NS)
    if tx is None:
        # A placeholder without txBody is still an authorized editable target.  Do
        # not silently skip its curated title/body merely because the source deck
        # omitted the optional empty text body.
        if local(shape.tag) != "sp":
            raise ValueError("cannot write text to a non-shape element")
        tx = ET.Element(qn("p", "txBody"))
        ET.SubElement(tx, qn("a", "bodyPr"))
        ET.SubElement(tx, qn("a", "lstStyle"))
        style = shape.find("p:style", NS)
        if style is None:
            shape.append(tx)
        else:
            shape.insert(list(shape).index(style), tx)
    old_paragraphs = list(tx.findall("a:p", NS))
    template_ppr = copy.deepcopy(old_paragraphs[0].find("a:pPr", NS)) if old_paragraphs else None
    template_rpr = copy.deepcopy(old_paragraphs[0].find("a:r/a:rPr", NS)) if old_paragraphs else None
    for paragraph in old_paragraphs:
        tx.remove(paragraph)
    for line in lines or [""]:
        paragraph = ET.SubElement(tx, qn("a", "p"))
        if bullet and template_ppr is None:
            ppr = ET.SubElement(paragraph, qn("a", "pPr"), {"marL": "228600", "indent": "-228600"})
            ET.SubElement(ppr, qn("a", "buChar"), {"char": "•"})
        elif template_ppr is not None:
            paragraph.append(copy.deepcopy(template_ppr))
        run = ET.SubElement(paragraph, qn("a", "r"))
        props = copy.deepcopy(template_rpr) if template_rpr is not None else ET.Element(qn("a", "rPr"))
        props.set("lang", "en-US")
        props.set("sz", str(int(size * 100)))
        run.append(props)
        text = ET.SubElement(run, qn("a", "t"))
        text.text = line


def _group_tree(root):
    tree = ET.SubElement(ET.SubElement(root, qn("p", "cSld")), qn("p", "spTree"))
    ET.SubElement(tree, qn("p", "nvGrpSpPr"))
    group = ET.SubElement(tree, qn("p", "grpSpPr"))
    xfrm = ET.SubElement(group, qn("a", "xfrm"))
    for tag in ("off", "ext", "chOff", "chExt"):
        ET.SubElement(xfrm, qn("a", tag), {"x": "0", "y": "0"} if tag in {"off", "chOff"} else {"cx": "0", "cy": "0"})
    return tree


def _plain_textbox(shape_id, name, box, lines, size, bullet=False):
    sp = ET.Element(qn("p", "sp"))
    nv = ET.SubElement(sp, qn("p", "nvSpPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": str(shape_id), "name": name})
    ET.SubElement(nv, qn("p", "cNvSpPr"))
    ET.SubElement(nv, qn("p", "nvPr"))
    sppr = ET.SubElement(sp, qn("p", "spPr"))
    xfrm = ET.SubElement(sppr, qn("a", "xfrm"))
    ET.SubElement(xfrm, qn("a", "off"), {"x": str(box[0]), "y": str(box[1])})
    ET.SubElement(xfrm, qn("a", "ext"), {"cx": str(box[2]), "cy": str(box[3])})
    tx = ET.SubElement(sp, qn("p", "txBody"))
    ET.SubElement(tx, qn("a", "bodyPr"), {"wrap": "square"})
    ET.SubElement(tx, qn("a", "lstStyle"))
    _set_shape_text(sp, lines, size, bullet)
    return sp


def _picture(rid, box):
    pic = ET.Element(qn("p", "pic"))
    nv = ET.SubElement(pic, qn("p", "nvPicPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": "20", "name": "Source evidence visual"})
    ET.SubElement(nv, qn("p", "cNvPicPr"))
    ET.SubElement(nv, qn("p", "nvPr"))
    fill = ET.SubElement(pic, qn("p", "blipFill"))
    ET.SubElement(fill, qn("a", "blip"), {EMBED: rid})
    ET.SubElement(fill, qn("a", "stretch"))
    sppr = ET.SubElement(pic, qn("p", "spPr"))
    xfrm = ET.SubElement(sppr, qn("a", "xfrm"))
    ET.SubElement(xfrm, qn("a", "off"), {"x": str(box[0]), "y": str(box[1])})
    ET.SubElement(xfrm, qn("a", "ext"), {"cx": str(box[2]), "cy": str(box[3])})
    return pic


def _notes_xml(notes):
    root = ET.Element(qn("p", "notes"))
    tree = _group_tree(root)
    sp = ET.SubElement(tree, qn("p", "sp"))
    nv = ET.SubElement(sp, qn("p", "nvSpPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": "2", "name": "Scientific speaker notes"})
    ET.SubElement(nv, qn("p", "cNvSpPr"))
    nvpr = ET.SubElement(nv, qn("p", "nvPr"))
    ET.SubElement(nvpr, qn("p", "ph"), {"type": "body", "idx": "1"})
    ET.SubElement(sp, qn("p", "spPr"))
    tx = ET.SubElement(sp, qn("p", "txBody"))
    ET.SubElement(tx, qn("a", "bodyPr"))
    ET.SubElement(tx, qn("a", "lstStyle"))
    if isinstance(notes, str):
        lines = [notes]
    else:
        labels = (("emphasis", "Emphasis"), ("transition", "Transition"), ("caveat", "Caveat"), ("backup", "Backup"))
        lines = ["%s: %s" % (label, notes.get(key, "")) for key, label in labels if notes.get(key)]
    _set_shape_text(sp, lines or ["Scientific review required."], 12)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _layout_choice(parts, title=False):
    names = sorted(name for name in parts if re.fullmatch(r"ppt/slideLayouts/slideLayout\d+\.xml", name))
    if not names:
        raise ValueError("baseline has no real slide layout")
    def score(name):
        root = ET.fromstring(parts[name])
        kinds = {(placeholder(s) or {}).get("type") for s in root.findall("p:cSld/p:spTree/p:sp", NS)}
        return ((3 if "ctrTitle" in kinds else 2 if "title" in kinds else 0) +
                (1 if "subTitle" in kinds else 0) if title else
                (3 if "body" in kinds or "obj" in kinds else 0) + (1 if "title" in kinds else 0))
    return max(names, key=lambda name: (score(name), -names.index(name)))


def build_deck(baseline, output, records):
    with zipfile.ZipFile(baseline) as archive:
        parts = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    presentation = ET.fromstring(parts["ppt/presentation.xml"])
    size = presentation.find("p:sldSz", NS)
    slide_size = (int(size.get("cx")), int(size.get("cy"))) if size is not None else (12192000, 6858000)
    width, height = slide_size
    rels = ET.fromstring(parts["ppt/_rels/presentation.xml.rels"])
    for rel in list(rels):
        if rel.get("Type") == REL_SLIDE:
            rels.remove(rel)
    slide_list = presentation.find("p:sldIdLst", NS)
    if slide_list is None:
        slide_list = ET.Element(qn("p", "sldIdLst"))
        presentation.insert(0, slide_list)
    for child in list(slide_list):
        slide_list.remove(child)
    for name in list(parts):
        if re.fullmatch(r"ppt/(?:slides|notesSlides)/[^/]+\.xml(?:\.rels)?", name) or re.fullmatch(r"ppt/(?:slides|notesSlides)/_rels/[^/]+\.xml\.rels", name):
            del parts[name]
    types = ET.fromstring(parts["[Content_Types].xml"])
    for node in list(types):
        if local(node.tag) == "Override" and re.fullmatch(r"/ppt/(?:slides|notesSlides)/[^/]+\.xml", node.get("PartName", "")):
            types.remove(node)
    existing_overrides = {node.get("PartName") for node in types if local(node.tag) == "Override"}
    defaults = {node.get("Extension", "").lower() for node in types if local(node.tag) == "Default"}
    for index, record in enumerate(records, 1):
        layout_name = _layout_choice(parts, title=(index == 1))
        layout = ET.fromstring(parts[layout_name])
        root = ET.Element(qn("p", "sld"))
        tree = _group_tree(root)
        title_shape = body_shape = None
        for shape in layout.findall("p:cSld/p:spTree/p:sp", NS):
            ph = placeholder(shape)
            if not ph:
                continue
            if ph["type"] in {"title", "ctrTitle"} and title_shape is None:
                title_shape = copy.deepcopy(shape)
            elif ph["type"] in {"body", "obj", "subTitle"} and body_shape is None:
                body_shape = copy.deepcopy(shape)
        bullets = [b["text"] for b in record["bullets"]]
        if title_shape is not None:
            _set_shape_text(title_shape, [record["title"]], 28)
            tree.append(title_shape)
        else:
            tree.append(_plain_textbox(2, "Title", (int(width*.06), int(height*.04), int(width*.88), int(height*.14)), [record["title"]], 28))
        visual = record.get("visual") if isinstance(record.get("visual"), dict) else None
        asset = _resolve_file(visual.get("asset"), Path.cwd()) if visual and visual.get("asset") else None
        if visual and visual.get("asset") and asset is None:
            raise ValueError("slide %d visual asset does not exist" % index)
        if body_shape is not None:
            if asset:
                xfrm = body_shape.find("p:spPr/a:xfrm", NS)
                if xfrm is not None:
                    ext = xfrm.find("a:ext", NS)
                    if ext is not None:
                        ext.set("cx", str(int(int(ext.get("cx")) * .52)))
            _set_shape_text(body_shape, bullets, 18, bullet=True)
            tree.append(body_shape)
        else:
            body_width = int(width * (.50 if asset else .86))
            tree.append(_plain_textbox(3, "Evidence text", (int(width*.07), int(height*.22), body_width, int(height*.63)), bullets, 18, True))
        source_line = _anchor_text(record.get("evidence", []))
        if source_line:
            tree.append(_plain_textbox(4, "Evidence anchors", (int(width*.07), int(height*.925), int(width*.86), int(height*.045)), [source_line], 10))
        image_rel = ""
        if asset:
            data = asset.read_bytes()
            dimensions = image_size(data)
            if dimensions is None:
                raise ValueError("slide %d visual must be PNG, JPEG or GIF with readable dimensions" % index)
            extension = asset.suffix.lower().lstrip(".")
            extension = "jpeg" if extension == "jpg" else extension
            media_name = "ppt/media/paper_%03d_%s.%s" % (index, sha256(data)[:12], extension)
            parts[media_name] = data
            if extension not in defaults:
                ET.SubElement(types, qn("ct", "Default"), {"Extension": extension, "ContentType": "image/" + extension})
                defaults.add(extension)
            box = (int(width*.60), int(height*.23), int(width*.33), int(height*.55))
            ratio = dimensions[0] / dimensions[1]
            if box[2] / box[3] > ratio:
                new_width = int(box[3] * ratio)
                box = (box[0] + (box[2]-new_width)//2, box[1], new_width, box[3])
            else:
                new_height = int(box[2] / ratio)
                box = (box[0], box[1] + (box[3]-new_height)//2, box[2], new_height)
            tree.append(_picture("rId3", box))
            image_rel = '<Relationship Id="rId3" Type="%s/image" Target="../media/%s"/>' % (NS["r"], posixpath.basename(media_name))
        slide_name, note_name = "ppt/slides/slide%d.xml" % index, "ppt/notesSlides/notesSlide%d.xml" % index
        parts[slide_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        parts[note_name] = _notes_xml(record["speaker_notes"])
        rid = "rIdPaperSlide%d" % index
        ET.SubElement(rels, qn("rel", "Relationship"), {"Id": rid, "Type": REL_SLIDE, "Target": "slides/slide%d.xml" % index})
        ET.SubElement(slide_list, qn("p", "sldId"), {"id": str(255 + index), RID: rid})
        parts[rels_name(slide_name)] = ("<Relationships xmlns=\"%s\">" % NS["rel"] +
            '<Relationship Id="rId1" Type="%s/slideLayout" Target="../slideLayouts/%s"/>' % (NS["r"], posixpath.basename(layout_name)) +
            '<Relationship Id="rId2" Type="%s/notesSlide" Target="../notesSlides/notesSlide%d.xml"/>' % (NS["r"], index) + image_rel + "</Relationships>").encode("utf-8")
        parts[rels_name(note_name)] = ("<Relationships xmlns=\"%s\">" % NS["rel"] +
            '<Relationship Id="rId1" Type="%s/slide" Target="../slides/slide%d.xml"/>' % (NS["r"], index) + "</Relationships>").encode("utf-8")
        additions = (("/" + slide_name, "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"),
                     ("/" + note_name, "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"))
        for part_name, content_type in additions:
            if part_name not in existing_overrides:
                ET.SubElement(types, qn("ct", "Override"), {"PartName": part_name, "ContentType": content_type})
                existing_overrides.add(part_name)
    ET.register_namespace("p", NS["p"]); ET.register_namespace("a", NS["a"]); ET.register_namespace("r", NS["r"])
    parts["ppt/presentation.xml"] = ET.tostring(presentation, encoding="utf-8", xml_declaration=True)
    ET.register_namespace("", NS["rel"])
    parts["ppt/_rels/presentation.xml.rels"] = ET.tostring(rels, encoding="utf-8", xml_declaration=True)
    ET.register_namespace("", NS["ct"])
    parts["[Content_Types].xml"] = ET.tostring(types, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(parts):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, parts[name])


def records_from_starting_deck(path, units):
    pkg = Package(path)
    records = []
    try:
        for index, slide in enumerate(pkg.slide_parts(), 1):
            root = pkg.xml(slide)
            shapes = root.findall("p:cSld/p:spTree/p:sp", NS)
            title = next((shape_text(s) for s in shapes if (placeholder(s) or {}).get("type") in {"title", "ctrTitle"} and shape_text(s)), "")
            texts = [shape_text(s) for s in shapes if shape_text(s)]
            bullets = [t for t in texts if t != title]
            notes_rels = pkg.rel_of_type(slide, "notesSlide")
            notes = speaker_notes_text(pkg.xml(notes_rels[0]["resolved"])) if len(notes_rels) == 1 and notes_rels[0]["resolved"] in pkg.names else ""
            evidence, mapped_bullets = [], []
            for bullet in bullets or [title]:
                words = set(re.findall(r"[\w]{3,}", bullet.lower()))
                ranked = sorted(units, key=lambda u: len(words & set(re.findall(r"[\w]{3,}", u["text"].lower()))), reverse=True)
                unit = ranked[0] if ranked else None
                overlap = len(words & set(re.findall(r"[\w]{3,}", unit["text"].lower()))) if unit else 0
                item_evidence = [_evidence_record(unit)] if unit and overlap >= 3 else []
                for entry in item_evidence:
                    if entry["evidence_id"] not in {e["evidence_id"] for e in evidence}:
                        evidence.append(entry)
                mapped_bullets.append({"text": bullet, "evidence": item_evidence,
                                       "evidence_class": unit["evidence_class"] if item_evidence else "unclassified"})
            record = {"slide": index, "role": "preserved_starting_deck", "title": title or "Slide %d" % index,
                      "purpose": "Byte-preserved starting deck; evidence mapped by lexical correspondence only",
                      "bullets": mapped_bullets, "evidence": evidence, "speaker_notes": {"existing": notes}}
            record["numeric_checks"] = _numeric_checks("\n".join(texts), evidence)
            records.append(record)
    finally:
        pkg.close()
    return {"planning_mode": "preserved_starting_deck_byte_identical", "slide_count": len(records),
            "contributions": [], "slides": records}


def curated_starting_deck_plan(raw, units, fixed, preserved):
    """Resolve only explicitly supplied slides; unlisted starting slides stay untouched."""
    if not isinstance(raw, dict) or not isinstance(raw.get("slides"), list):
        raise ValueError("starting-deck adaptation must be an object with a slides array")
    entries = raw["slides"]
    selected, targets, seen = [], [], set()
    for position, item in enumerate(entries, 1):
        if not isinstance(item, dict):
            raise ValueError("starting-deck slide %d must be an object" % position)
        target = item.get("slide", position)
        if not isinstance(target, int) or isinstance(target, bool) or not 1 <= target <= preserved["slide_count"]:
            raise ValueError("starting-deck adaptation has invalid target slide %r" % target)
        if item.get("authorized") is False or item.get("preserve") is True:
            continue
        if target in seen:
            raise ValueError("starting-deck adaptation targets slide %d more than once" % target)
        seen.add(target)
        targets.append(target)
        selected.append(item)
    if not selected:
        result = copy.deepcopy(preserved)
        result["authorized_edit_slides"] = []
        return result
    # A sparse adaptation is authorized by explicit 1-based slide numbers. A normal
    # full curated plan retains its exact task slide-count check.
    if len(entries) != fixed["slide_count"] and any("slide" not in item for item in entries):
        raise ValueError("sparse starting-deck adaptations require an explicit slide number on every entry")
    local_fixed = dict(fixed, slide_count=len(selected))
    edited = curated_plan({"slides": selected, "contributions": raw.get("contributions", [])}, units, local_fixed)
    result = copy.deepcopy(preserved)
    for target, record in zip(targets, edited["slides"]):
        record["slide"] = target
        result["slides"][target - 1] = record
    result.update({"planning_mode": "agent_curated_evidence_bound",
                   "adaptation_mode": "authorized_opc_slide_edits",
                   "authorized_edit_slides": targets,
                   "contributions": edited["contributions"], "audience": edited["audience"],
                   "time_minutes": edited["time_minutes"], "slide_count": preserved["slide_count"]})
    return result


def _part_relationships(parts, source):
    name = rels_name(source)
    if name not in parts:
        return ET.Element(qn("rel", "Relationships"))
    return ET.fromstring(parts[name])


def _relationship_id(root):
    used = {node.get("Id") for node in root if local(node.tag) == "Relationship"}
    index = 1
    while "rIdAdapt%d" % index in used:
        index += 1
    return "rIdAdapt%d" % index


def _next_shape_id(root):
    ids = []
    for node in root.findall(".//p:cNvPr", NS):
        try:
            ids.append(int(node.get("id", "0")))
        except ValueError:
            pass
    return max(ids or [1]) + 1


def _related_note(parts, slide):
    rels = _part_relationships(parts, slide)
    notes = [node for node in rels if local(node.tag) == "Relationship" and node.get("Type", "").endswith("/notesSlide")
             and node.get("TargetMode", "Internal").lower() != "external"]
    if len(notes) == 1:
        target = resolve_target(slide, notes[0].get("Target", ""))
        return target if target in parts else None
    return None


def _slide_snapshot(parts, slide):
    root = ET.fromstring(parts[slide])
    texts = [shape_text(shape) for shape in root.findall("p:cSld/p:spTree/p:sp", NS) if shape_text(shape)]
    note = _related_note(parts, slide)
    notes = speaker_notes_text(ET.fromstring(parts[note])) if note else ""
    return {"text": "\n".join(texts), "notes": notes,
            "slide_sha256": sha256(parts[slide]), "notes_part": note,
            "notes_sha256": sha256(parts[note]) if note else None}


def _note_lines(notes):
    if isinstance(notes, str):
        return [notes]
    return ["%s: %s" % (label, notes.get(key, "")) for key, label in
            (("emphasis", "Emphasis"), ("transition", "Transition"), ("caveat", "Caveat"), ("backup", "Backup"))
            if notes.get(key)] or ["Scientific review required."]


def _set_existing_notes(root, notes):
    shapes = root.findall(".//p:sp", NS)
    body = next((shape for shape in shapes if (placeholder(shape) or {}).get("type") == "body"), None)
    if body is None:
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is None:
            raise ValueError("target notes slide has no shape tree")
        body = ET.SubElement(tree, qn("p", "sp"))
        nv = ET.SubElement(body, qn("p", "nvSpPr"))
        ET.SubElement(nv, qn("p", "cNvPr"), {"id": str(_next_shape_id(root)), "name": "Scientific speaker notes"})
        ET.SubElement(nv, qn("p", "cNvSpPr"))
        nvpr = ET.SubElement(nv, qn("p", "nvPr"))
        ET.SubElement(nvpr, qn("p", "ph"), {"type": "body", "idx": "1"})
        ET.SubElement(body, qn("p", "spPr"))
        tx = ET.SubElement(body, qn("p", "txBody"))
        ET.SubElement(tx, qn("a", "bodyPr")); ET.SubElement(tx, qn("a", "lstStyle"))
    _set_shape_text(body, _note_lines(notes), 12)


def adapt_starting_deck(baseline, output, records, authorized):
    """Copy an OPC package and modify only authorized slide/notes parts."""
    authorized = sorted(set(authorized))
    if not authorized:
        shutil.copyfile(baseline, output)
        return {"status": "no_authorized_edit", "authorized_slides": [], "changed_slides": [],
                "slides": [], "changed_parts": [], "non_target_slides_preserved": True,
                "non_target_notes_preserved": True, "layout_master_theme_preserved": True}
    with zipfile.ZipFile(baseline) as archive:
        parts = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    original = dict(parts)
    pkg = Package(baseline)
    try:
        slides = pkg.slide_parts()
        size = pkg.slide_size()
    finally:
        pkg.close()
    record_by_slide = {record["slide"]: record for record in records}
    before = {target: _slide_snapshot(original, slides[target - 1]) for target in authorized}
    note_owners = {}
    for index, slide in enumerate(slides, 1):
        note = _related_note(original, slide)
        if note:
            note_owners.setdefault(note, set()).add(index)
    width, height = size
    types = ET.fromstring(parts["[Content_Types].xml"])
    defaults = {node.get("Extension", "").lower() for node in types if local(node.tag) == "Default"}
    overrides = {node.get("PartName") for node in types if local(node.tag) == "Override"}
    for target in authorized:
        record = record_by_slide[target]
        slide = slides[target - 1]
        root = ET.fromstring(parts[slide])
        tree = root.find("p:cSld/p:spTree", NS)
        if tree is None:
            raise ValueError("target slide %d has no shape tree" % target)
        shapes = root.findall("p:cSld/p:spTree/p:sp", NS)
        title_shape = next((s for s in shapes if (placeholder(s) or {}).get("type") in {"title", "ctrTitle"}), None)
        body_shape = next((s for s in shapes if (placeholder(s) or {}).get("type") in {"body", "obj", "subTitle"}), None)
        if title_shape is None:
            title_shape = _plain_textbox(_next_shape_id(root), "Adapted title",
                                         (int(width*.06), int(height*.04), int(width*.88), int(height*.14)), [record["title"]], 28)
            tree.append(title_shape)
        else:
            _set_shape_text(title_shape, [record["title"]], 28)
        bullets = [bullet["text"] for bullet in record["bullets"]]
        if body_shape is None:
            body_shape = _plain_textbox(_next_shape_id(root), "Adapted evidence text",
                                        (int(width*.07), int(height*.22), int(width*.86), int(height*.63)), bullets, 18, True)
            tree.append(body_shape)
        else:
            _set_shape_text(body_shape, bullets, 18, bullet=True)
        source_line = _anchor_text(record.get("evidence", []))
        if source_line:
            tree.append(_plain_textbox(_next_shape_id(root), "Adapted evidence anchors",
                                       (int(width*.07), int(height*.925), int(width*.86), int(height*.045)), [source_line], 10))
        slide_rels = _part_relationships(parts, slide)
        visual = record.get("visual") if isinstance(record.get("visual"), dict) else None
        asset = _resolve_file(visual.get("asset"), Path.cwd()) if visual and visual.get("asset") else None
        if visual and visual.get("asset") and asset is None:
            raise ValueError("slide %d visual asset does not exist" % target)
        if asset:
            data = asset.read_bytes()
            dimensions = image_size(data)
            if dimensions is None:
                raise ValueError("slide %d visual must be PNG, JPEG or GIF with readable dimensions" % target)
            extension = asset.suffix.lower().lstrip(".")
            extension = "jpeg" if extension == "jpg" else extension
            media_name = "ppt/media/adapted_%03d_%s.%s" % (target, sha256(data)[:12], extension)
            parts[media_name] = data
            if extension not in defaults:
                ET.SubElement(types, qn("ct", "Default"), {"Extension": extension, "ContentType": "image/" + extension})
                defaults.add(extension)
            if body_shape is not None:
                ext = body_shape.find("p:spPr/a:xfrm/a:ext", NS)
                if ext is not None:
                    ext.set("cx", str(int(int(ext.get("cx")) * .52)))
            box = (int(width*.60), int(height*.23), int(width*.33), int(height*.55))
            ratio = dimensions[0] / dimensions[1]
            if box[2] / box[3] > ratio:
                new_width = int(box[3] * ratio)
                box = (box[0] + (box[2]-new_width)//2, box[1], new_width, box[3])
            else:
                new_height = int(box[2] / ratio)
                box = (box[0], box[1] + (box[3]-new_height)//2, box[2], new_height)
            rid = _relationship_id(slide_rels)
            ET.SubElement(slide_rels, qn("rel", "Relationship"),
                          {"Id": rid, "Type": NS["r"] + "/image", "Target": "../media/" + posixpath.basename(media_name)})
            picture = _picture(rid, box)
            picture.find("p:nvPicPr/p:cNvPr", NS).set("id", str(_next_shape_id(root)))
            tree.append(picture)
        note = _related_note(parts, slide)
        if note and note_owners.get(note, set()) - {target}:
            # Nonstandard but valid OPC packages can share a notes part.  Clone it
            # for the authorized slide so editing notes cannot alter a non-target.
            shared_note = note
            index = target
            note = "ppt/notesSlides/notesSlideAdapt%d.xml" % index
            while note in parts:
                index += 1
                note = "ppt/notesSlides/notesSlideAdapt%d.xml" % index
            parts[note] = original[shared_note]
            shared_rels_name = rels_name(shared_note)
            if shared_rels_name in original:
                note_rels = ET.fromstring(original[shared_rels_name])
            else:
                note_rels = ET.Element(qn("rel", "Relationships"))
            slide_links = [rel for rel in note_rels
                           if local(rel.tag) == "Relationship" and rel.get("Type", "").endswith("/slide")]
            if not slide_links:
                slide_links = [ET.SubElement(note_rels, qn("rel", "Relationship"),
                                             {"Id": "rId1", "Type": NS["r"] + "/slide"})]
            for rel in slide_links:
                rel.set("Target", "../slides/" + posixpath.basename(slide))
            ET.register_namespace("", NS["rel"])
            parts[rels_name(note)] = ET.tostring(note_rels, encoding="utf-8", xml_declaration=True)
            for rel in slide_rels:
                if local(rel.tag) == "Relationship" and rel.get("Type", "").endswith("/notesSlide"):
                    rel.set("Target", "../notesSlides/" + posixpath.basename(note))
            if "/" + note not in overrides:
                ET.SubElement(types, qn("ct", "Override"),
                              {"PartName": "/" + note, "ContentType": "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"})
                overrides.add("/" + note)
        if note:
            notes_root = ET.fromstring(parts[note])
            _set_existing_notes(notes_root, record["speaker_notes"])
            parts[note] = ET.tostring(notes_root, encoding="utf-8", xml_declaration=True)
        else:
            index = target
            note = "ppt/notesSlides/notesSlideAdapt%d.xml" % index
            while note in parts:
                index += 1
                note = "ppt/notesSlides/notesSlideAdapt%d.xml" % index
            parts[note] = _notes_xml(record["speaker_notes"])
            rid = _relationship_id(slide_rels)
            ET.SubElement(slide_rels, qn("rel", "Relationship"),
                          {"Id": rid, "Type": NS["r"] + "/notesSlide", "Target": "../notesSlides/" + posixpath.basename(note)})
            parts[rels_name(note)] = ("<Relationships xmlns=\"%s\">%s</Relationships>" %
                                      (NS["rel"], _relationship("rId1", "slide", "../slides/" + posixpath.basename(slide)))).encode("utf-8")
            if "/" + note not in overrides:
                ET.SubElement(types, qn("ct", "Override"),
                              {"PartName": "/" + note, "ContentType": "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"})
                overrides.add("/" + note)
        ET.register_namespace("p", NS["p"]); ET.register_namespace("a", NS["a"]); ET.register_namespace("r", NS["r"])
        parts[slide] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        ET.register_namespace("", NS["rel"])
        parts[rels_name(slide)] = ET.tostring(slide_rels, encoding="utf-8", xml_declaration=True)
    ET.register_namespace("", NS["ct"])
    parts["[Content_Types].xml"] = ET.tostring(types, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(parts):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, parts[name])
    changed_parts = sorted(name for name in set(parts) | set(original) if original.get(name) != parts.get(name))
    details, changed = [], []
    for target in authorized:
        after = _slide_snapshot(parts, slides[target - 1])
        old = before[target]
        if old["text"] != after["text"] or old["notes"] != after["notes"]:
            changed.append(target)
        details.append({"slide": target, "part": slides[target - 1], "before": old, "after": after,
                        "text_diff": list(unified_diff(old["text"].splitlines(), after["text"].splitlines(),
                                                      fromfile="before-slide-%d" % target, tofile="after-slide-%d" % target, lineterm="")),
                        "notes_diff": list(unified_diff(old["notes"].splitlines(), after["notes"].splitlines(),
                                                       fromfile="before-notes-%d" % target, tofile="after-notes-%d" % target, lineterm=""))})
    # Protect complete non-target OPC parts, including relationships. A notes part
    # shared with a non-target slide is *not* excluded from the assertion: the
    # adapter must clone it for the authorized slide and leave the original intact.
    non_target_slides = all(original.get(name) == parts.get(name)
                            for index, slide in enumerate(slides, 1) if index not in authorized
                            for name in (slide, rels_name(slide)))
    authorized_set = set(authorized)
    protected_notes = {before[index]["notes_part"] for index in before
                       if before[index]["notes_part"] and
                       note_owners.get(before[index]["notes_part"], set()) <= authorized_set}
    all_notes = {name for name in original if re.fullmatch(r"ppt/notesSlides/[^/]+\.xml", name)}
    checked_notes = all_notes - protected_notes
    non_target_notes = all(original.get(name) == parts.get(name)
                           for note in checked_notes for name in (note, rels_name(note)))
    inherited = all(original.get(name) == parts.get(name) for name in original
                    if name.startswith(("ppt/slideLayouts/", "ppt/slideMasters/", "ppt/theme/")))
    return {"status": "edited" if changed else "no_effective_edit", "authorized_slides": authorized,
            "changed_slides": changed, "slides": details, "changed_parts": changed_parts,
            "non_target_slides_preserved": non_target_slides, "non_target_notes_preserved": non_target_notes,
            "layout_master_theme_preserved": inherited}


# -------------------------- rendering, result contract, orchestration --------------------------

GENERATED_OUTPUT_FILES = ("presentation.pptx", "presentation.pdf", "result.json", "audit.json", "run_log.json",
                          "evidence_map.json", "narrative_plan.json", "source_ledger.json", "uncertainty_ledger.json",
                          "adaptation_diff.json")


def clear_generated_outputs(output):
    """Prevent prior-run artifacts from satisfying the current output contract."""
    for name in GENERATED_OUTPUT_FILES:
        try:
            (output / name).unlink()
        except FileNotFoundError:
            pass
    png_dir = output / "png"
    if png_dir.is_dir():
        for pattern in ("slide-*.png", "raw-*.png"):
            for path in png_dir.glob(pattern):
                path.unlink()


def clear_render_outputs(output, work):
    for path in (output / "presentation.pdf", work / "render" / "presentation.pdf"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    png_dir = output / "png"
    if png_dir.is_dir():
        for pattern in ("slide-*.png", "raw-*.png"):
            for path in png_dir.glob(pattern):
                path.unlink()


def current_output_files(output):
    return {str(path.relative_to(output)) for path in output.rglob("*") if path.is_file()}


def render_deck(presentation, output, work, expected_slides, no_render=False):
    clear_render_outputs(output, work)
    log = {"pdf": None, "pdf_page_count": None, "png": [], "commands": [], "status": "not_attempted" if no_render else "pending"}
    if no_render:
        return log
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        log["status"] = "unavailable"
        log["message"] = "LibreOffice unavailable; no PDF/PNG claimed"
        return log
    render_dir = work / "render"
    render_dir.mkdir(parents=True, exist_ok=True)
    profile = work / "lo_profile"
    command = [office, "--headless", "-env:UserInstallation=" + profile.resolve().as_uri(),
               "--convert-to", "pdf", "--outdir", str(render_dir), str(presentation)]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=150)
        log["commands"].append({"argv": command, "returncode": completed.returncode, "stderr": completed.stderr[-1000:]})
        produced = render_dir / "presentation.pdf"
        if completed.returncode != 0 or not produced.is_file() or produced.stat().st_size == 0:
            log["status"] = "failed"
            return log
        shutil.copyfile(produced, output / "presentation.pdf")
        log["pdf"] = "presentation.pdf"
        log["status"] = "pdf_created"
    except (OSError, subprocess.TimeoutExpired) as exc:
        log["status"] = "failed"
        log["message"] = str(exc)
        return log
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        completed = subprocess.run([pdfinfo, str(output / "presentation.pdf")], capture_output=True, text=True, timeout=30)
        match = re.search(r"^Pages:\s+(\d+)", completed.stdout, re.M)
        if completed.returncode == 0 and match:
            log["pdf_page_count"] = int(match.group(1))
    renderer = shutil.which("pdftoppm")
    if not renderer:
        log["message"] = "pdftoppm unavailable; PDF created but per-slide PNG not created"
        return log
    png_dir = output / "png"
    png_dir.mkdir(exist_ok=True)
    for old in png_dir.glob("slide-*.png"):
        old.unlink()
    command = [renderer, "-png", "-r", "144", str(output / "presentation.pdf"), str(png_dir / "raw")]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=150)
        log["commands"].append({"argv": command, "returncode": completed.returncode, "stderr": completed.stderr[-1000:]})
        if completed.returncode == 0:
            for path in sorted(png_dir.glob("raw-*.png")):
                match = re.search(r"(\d+)$", path.stem)
                if match:
                    path.rename(png_dir / ("slide-%03d.png" % int(match.group(1))))
            log["png"] = sorted(str(p.relative_to(output)) for p in png_dir.glob("slide-*.png"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        log["message"] = str(exc)
    log["status"] = "PASS" if (log["pdf_page_count"] == expected_slides and len(log["png"]) == expected_slides) else "failed"
    if log["status"] != "PASS":
        # Never leave partial or stale previews that a later result could cite.
        for pattern in ("slide-*.png", "raw-*.png"):
            for path in png_dir.glob(pattern):
                path.unlink()
        log["png"] = []
        if log["status"] == "failed":
            # A PDF from a failed/inconsistent render is diagnostic, not a
            # declarable current-run deliverable.  Remove it together with PNGs.
            try:
                (output / "presentation.pdf").unlink()
            except FileNotFoundError:
                pass
            log["pdf"] = None
    return log


def _dereference_schema(spec, root, depth=0):
    if not isinstance(spec, dict) or "$ref" not in spec or depth > 40:
        return spec
    ref = spec.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return spec
    target = root
    for raw in ref[2:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(target, dict) and key in target:
            target = target[key]
        elif isinstance(target, list) and re.fullmatch(r"0|[1-9]\d*", key):
            index = int(key)
            if index >= len(target):
                return spec
            target = target[index]
        else:
            return spec
    if not isinstance(target, dict):
        return spec
    merged = copy.deepcopy(target)
    merged.update({key: value for key, value in spec.items() if key != "$ref"})
    return _dereference_schema(merged, root, depth + 1)


def _schema_properties(spec, root=None):
    root = root or spec
    spec = _dereference_schema(spec, root)
    properties = dict(spec.get("properties", {})) if isinstance(spec, dict) else {}
    if isinstance(spec, dict):
        for child in spec.get("allOf", []):
            if isinstance(child, dict):
                properties.update(_schema_properties(child, root))
    return properties


def _schema_required(spec, root):
    spec = _dereference_schema(spec, root)
    required = list(spec.get("required", [])) if isinstance(spec, dict) else []
    if isinstance(spec, dict):
        for child in spec.get("allOf", []):
            if isinstance(child, dict):
                required.extend(_schema_required(child, root))
    return list(dict.fromkeys(key for key in required if isinstance(key, str)))


def _status_key(key):
    return bool(re.search(r"status|state$|(?:^|_)state(?:_|$)", key.lower()))


def build_result(case, status, context):
    schema, required_fields = __import__("verify_contract").normalize_contract(case.get("output_contract", {}))
    current_files = set(context.get("current_files", set()))
    output = context.get("output")
    def declared(name):
        if not name or not isinstance(name, str) or output is None or name not in current_files:
            return ""
        candidate = output / name
        return name if candidate.is_file() else ""
    def enum_value(key, spec):
        choices = spec.get("enum", [])
        if _status_key(key):
            groups = (["success", "completed", "complete", "pass", "ok"] if status == "success" else
                      ["failed", "failure", "error"] if status == "failed" else ["partial", "incomplete"])
            if "const" in spec:
                # Actual failure/partial state outranks an incompatible success const.
                return spec["const"] if spec["const"] in groups else status
            for candidate in groups:
                if candidate in choices:
                    return candidate
            return status if choices else None
        if "const" in spec:
            return spec["const"]
        return choices[0] if choices else None
    def gate_nested_value(key, value, spec, container):
        """Recursively gate paths in caller-supplied artifact objects, not just top level."""
        spec = _dereference_schema(spec, schema)
        container = container.lower()
        if _status_key(key):
            return fill(key, spec)
        if isinstance(value, str):
            lower = key.lower()
            if re.search(r"path|file|uri|source|name|artifact", lower):
                if re.search(r"artifact|file|deliverable|png|preview|image", container):
                    return declared(value)
                if "source" in container:
                    return value if Path(value).is_file() else ""
            return value
        if isinstance(value, dict):
            properties = _schema_properties(spec, schema) if isinstance(spec, dict) else {}
            return {child_key: gate_nested_value(child_key, child_value,
                                                 properties.get(child_key, {}), container)
                    for child_key, child_value in value.items()}
        if isinstance(value, list):
            item_spec = spec.get("items", {}) if isinstance(spec, dict) else {}
            return [gate_nested_value(key, child, item_spec, container) for child in value]
        return value

    def fill(key, spec, depth=0):
        if depth > 40 or not isinstance(spec, dict):
            return None
        spec = _dereference_schema(spec, schema)
        special = enum_value(key, spec)
        if special is not None:
            return special
        kind = spec.get("type")
        if isinstance(kind, list):
            kind = next((item for item in kind if item != "null"), kind[0] if kind else None)
        lower = key.lower()
        if "case_id" in lower:
            return case.get("case_id")
        if _status_key(key):
            return status
        properties = _schema_properties(spec, schema)
        if kind == "object" or properties:
            result = {child_key: fill(child_key, child_spec, depth + 1) for child_key, child_spec in properties.items()}
            for child_key in _schema_required(spec, schema):
                if child_key not in result:
                    result[child_key] = fill(child_key, {}, depth + 1)
            return result
        if kind == "array":
            if "uncertain" in lower or "limit" in lower or "warning" in lower:
                values = list(context["uncertainties"])
            elif "error" in lower:
                values = list(context["errors"])
            elif "png" in lower or "preview" in lower or "image" in lower:
                values = [declared(value) for value in context["png"]]
                values = [value for value in values if value]
            elif "source" in lower:
                values = [value for value in context["sources"] if Path(value).is_file()]
            elif "artifact" in lower or "file" in lower or "deliverable" in lower:
                values = [declared(value) if isinstance(value, str) else value for value in context["artifacts"]]
                values = [value for value in values if value]
            else:
                values = []
            item_spec = _dereference_schema(spec.get("items", {}), schema)
            item_properties = _schema_properties(item_spec, schema)
            item_kind = item_spec.get("type")
            if item_kind == "object" or item_properties:
                result = []
                for value in values:
                    item = fill(key, item_spec, depth + 1)
                    if not isinstance(item, dict):
                        item = {}
                    if isinstance(value, dict):
                        gated = gate_nested_value(key, value, item_spec, lower)
                        item.update(gated)
                        for child_key in item:
                            if _status_key(child_key):
                                item[child_key] = fill(child_key, item_properties.get(child_key, {}), depth + 1)
                    elif isinstance(value, str):
                        for child_key in item_properties:
                            child_lower = child_key.lower()
                            is_location = re.search(r"path|file|uri|source|name|artifact", child_lower)
                            is_message = re.search(r"message|text|description|reason", child_lower)
                            mapped = value
                            if is_location and re.search(r"artifact|file|deliverable|png|preview|image", lower):
                                mapped = declared(value)
                            if ((is_location and not re.search(r"uncertain|limit|warning|error", lower))
                                    or (is_message and not re.search(r"source|artifact|file", lower))
                                    or not item.get(child_key)):
                                item[child_key] = mapped
                    result.append(item)
            else:
                result = list(values)
            while len(result) < spec.get("minItems", 0):
                # This remains an object for $ref-to-object items, never a string.
                result.append(fill(key, item_spec, depth + 1))
            return result
        if kind == "boolean":
            if "visual" in lower:
                return context["visual_checked"]
            if "render" in lower:
                return context["render_status"] == "PASS"
            if "edit" in lower:
                return declared("presentation.pptx") != "" and context["audit_status"] == "PASS"
            return False
        if kind in {"integer", "number"}:
            if re.search(r"slide.*count|page.*count|页数", lower):
                return context["slide_count"]
            return 0
        if "ppt" in lower or "presentation" in lower or "deck" in lower:
            return declared("presentation.pptx")
        if "pdf" in lower:
            return declared(context.get("pdf"))
        if "evidence" in lower:
            return declared("evidence_map.json")
        if "narrative" in lower or "plan" in lower:
            return declared("narrative_plan.json")
        if "source" in lower:
            return declared("source_ledger.json")
        if "uncertain" in lower or "limit" in lower or "warning" in lower or "reason" in lower:
            return "; ".join(context["uncertainties"])
        if "adapt" in lower or "diff" in lower:
            return declared("adaptation_diff.json")
        if "audit" in lower or "report" in lower:
            return declared("audit.json")
        if "log" in lower or "record" in lower or "change" in lower:
            return declared("run_log.json")
        if "png" in lower or "preview" in lower:
            return declared(context["png"][0]) if context["png"] else ""
        return ""
    properties = _schema_properties(schema, schema)
    if properties:
        result = {key: fill(key, spec) for key, spec in properties.items()}
    else:
        result = {key: fill(key, {}) for key in required_fields}
    if isinstance(schema, dict):
        for key in _schema_required(schema, schema):
            if key not in result:
                result[key] = fill(key, properties.get(key, {}))
    result["case_id"] = case.get("case_id")
    if not (_dereference_schema(schema, schema).get("additionalProperties") is False):
        defaults = {"status": status, "presentation": declared("presentation.pptx"), "pdf": declared(context.get("pdf")),
                    "evidence_map": declared("evidence_map.json"), "narrative_plan": declared("narrative_plan.json"),
                    "source_ledger": declared("source_ledger.json"), "uncertainty_ledger": declared("uncertainty_ledger.json"),
                    "audit": declared("audit.json"), "run_log": declared("run_log.json"),
                    "uncertainties": context["uncertainties"]}
        if declared("adaptation_diff.json"):
            defaults["adaptation_diff"] = "adaptation_diff.json"
        for key, value in defaults.items():
            result.setdefault(key, value)
    return result


def run_auto(args):
    started = time.time()
    output, work = Path(args.output).resolve(), Path(args.work).resolve()
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    clear_generated_outputs(output)
    case_path, task_path = Path(args.case).resolve(), Path(args.task).resolve()
    case = json.loads(case_path.read_text(encoding="utf-8-sig"))
    task_text = task_path.read_text(encoding="utf-8-sig")
    inventory = discover_inputs(case, case_path, task_path, work, output)
    fixed = constraints(case, task_text)
    ledger, units = extract_sources(inventory["sources"], work)
    source_payload = {"case_id": case.get("case_id"), "sources": ledger, "excluded": inventory["excluded"],
                      "explicit_case_sources_take_precedence": inventory["explicit_source_precedence"],
                      "hierarchy": "Actual primary PDF first, then declared supplements; task text and generated artifacts are not scientific evidence."}
    dump_json(output / "source_ledger.json", source_payload)
    if args.extract_only:
        print("EXTRACTED %d evidence units from %d sources: %s" % (len(units), len(ledger), work / "extracted_sources.json"))
        return 0
    uncertainties = []
    def uncertain(code, message, slide=None):
        item = {"code": code, "message": message}
        if slide is not None:
            item["slide"] = slide
        if item not in uncertainties:
            uncertainties.append(item)
    if fixed["slide_count_inferred"]:
        uncertain("slide_count_inferred", "No exact slide count was found; fallback 8 was used and requires confirmation.")
    if fixed["time_minutes"] is None:
        uncertain("time_unspecified", "Presentation duration was not found; slide density and timing require confirmation.")
    if fixed["audience"] == "unspecified research audience":
        uncertain("audience_unspecified", "Target audience was not found; technical depth requires confirmation.")
    for source in ledger:
        if source["extraction_status"] != "success":
            uncertain("source_extraction", "%s: %s" % (source["file_name"], source.get("error", source.get("warning", source["extraction_status"]))))
    if inventory["baseline"] is None:
        raise ValueError("no actual PPTX template or starting deck found")
    baseline = inventory["baseline"]["path"]
    presentation = output / "presentation.pptx"
    preserve = inventory["preserve_starting_deck"]
    adaptation = None
    if preserve:
        preserved = records_from_starting_deck(baseline, units)
        if args.plan:
            raw = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
            plan = curated_starting_deck_plan(raw, units, fixed, preserved)
        else:
            plan = preserved
        plan["audience"], plan["time_minutes"] = fixed["audience"], fixed["time_minutes"]
        authorized = plan.get("authorized_edit_slides", [])
        adaptation = adapt_starting_deck(baseline, presentation, plan["slides"], authorized)
        dump_json(output / "adaptation_diff.json", adaptation)
        if not authorized:
            uncertain("starting_deck_no_authorized_edit", "No starting-deck slide was authorized for editing; the byte-identical copy is an honest partial, not task completion.")
        elif not adaptation["changed_slides"]:
            uncertain("starting_deck_no_effective_edit", "Authorized edits produced no before/after content or notes change; the result remains partial.")
        if not (adaptation["non_target_slides_preserved"] and adaptation["non_target_notes_preserved"] and adaptation["layout_master_theme_preserved"]):
            uncertain("starting_deck_preservation", "A non-target slide, notes part, layout, master or theme changed unexpectedly.")
        if plan["slide_count"] != fixed["slide_count"]:
            uncertain("starting_deck_count", "Starting deck has %d slides but task requires %d." % (plan["slide_count"], fixed["slide_count"]))
    else:
        if args.plan:
            raw = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
            plan = curated_plan(raw, units, fixed)
        else:
            plan = automatic_plan(units, fixed)
            uncertain("automatic_plan", "Automatic extractive fallback is not scientific approval; replace it with an Agent-curated contribution plan.")
        build_deck(baseline, presentation, plan["slides"])
    plan["case_id"] = case.get("case_id")
    plan["constraints"] = fixed
    dump_json(output / "narrative_plan.json", plan)
    if plan["planning_mode"] == "agent_curated_evidence_bound":
        if not plan.get("contributions"):
            uncertain("contributions_missing", "No evidence-bound contribution statement was curated.")
        for contribution in plan.get("contributions", []):
            if contribution["statement"] and not contribution["evidence"]:
                uncertain("unbound_contribution", "A contribution statement has no evidence_id binding.")
            for check in contribution["numeric_checks"]:
                if check["status"] != "matched":
                    uncertain("contribution_numeric_not_verified", "Contribution numeric/unit token %r was not found in bound evidence." % check["token"])
    for record in plan["slides"]:
        if not record["evidence"]:
            uncertain("missing_evidence", "No verified evidence anchor for this slide.", record["slide"])
        for bullet in record["bullets"]:
            if bullet["text"] and not bullet["evidence"]:
                uncertain("unbound_claim", "A bullet has no evidence_id binding; do not present it as a paper result.", record["slide"])
            source_classes = {e["evidence_class"] for e in bullet["evidence"]}
            if bullet["evidence_class"] == "unclassified" and bullet["text"]:
                uncertain("evidence_class_review", "A bullet is unclassified; distinguish own result, cited work, schematic, method, context and limitation.", record["slide"])
            if bullet["evidence_class"] == "own_result" and source_classes & {"cited_work", "schematic"}:
                uncertain("evidence_class_conflict", "An own-result claim is bound to cited-work or schematic evidence; correct the claim or evidence.", record["slide"])
        visual = record.get("visual")
        if visual and visual.get("evidence_class") == "own_result" and {e["evidence_class"] for e in visual.get("evidence", [])} & {"cited_work", "schematic"}:
            uncertain("visual_class_conflict", "A visual marked as own result is anchored to cited work or a schematic.", record["slide"])
        if plan["planning_mode"] == "agent_curated_evidence_bound" and not record.get("speaker_notes_provided", False):
            uncertain("notes_not_curated", "Speaker notes fell back to a template; write non-redundant emphasis, transition, caveat and backup.", record["slide"])
        for check in record["numeric_checks"]:
            if check["status"] != "matched":
                uncertain("numeric_not_verified", "Numeric/unit token %r was not found verbatim in bound evidence." % check["token"], record["slide"])
    if plan["planning_mode"] == "agent_curated_evidence_bound" and not any(
            r.get("role") == "limitation" or any(b.get("evidence_class") == "limitation" for b in r["bullets"])
            for r in plan["slides"]):
        uncertain("limitations_missing", "No explicit limitations page or limitation-class claim was curated.")
    evidence_map = {"case_id": case.get("case_id"), "source_hierarchy": source_payload["hierarchy"],
                    "anchor_policy": "Real extracted PDF page or original line range; explicit labels only; null/empty means unavailable.",
                    "slides": plan["slides"]}
    dump_json(output / "evidence_map.json", evidence_map)
    report = audit(presentation, baseline=baseline, expected_slides=fixed["slide_count"], require_notes=True)
    dump_json(output / "audit.json", report)
    for error in report["errors"]:
        uncertain("pptx_" + error["code"], error["message"], error.get("slide"))
    render_log = render_deck(presentation, output, work, fixed["slide_count"], args.no_render)
    if render_log["status"] != "PASS":
        uncertain("render_not_verified", "Real PDF + exact per-slide PNG rendering did not pass: %s" % render_log["status"])
    visual_checked = bool(args.visual_checked and render_log["status"] == "PASS")
    if not visual_checked:
        uncertain("visual_review_required", "Every rendered PNG still requires human/Agent visual inspection; technical generation is not visual certification.")
    curated = plan["planning_mode"] == "agent_curated_evidence_bound"
    edit_complete = not preserve or bool(adaptation and adaptation["changed_slides"])
    status = "success" if (curated and edit_complete and visual_checked and report["status"] == "PASS" and not uncertainties) else "partial"
    run_log = {"case_id": case.get("case_id"), "tool_version": VERSION, "python": sys.version.split()[0],
               "status": status, "baseline": str(baseline), "baseline_sha256": sha256(baseline.read_bytes()),
               "starting_deck_mode": preserve, "starting_deck_adaptation": adaptation,
               "presentation_sha256": sha256(presentation.read_bytes()),
               "expected_slides": fixed["slide_count"], "actual_slides": report["slide_count"],
               "render": render_log, "visual_checked": visual_checked,
               "contract_errors_initial": [], "contract_errors": [], "uncertainties": uncertainties,
               "elapsed_seconds": round(time.time() - started, 3),
               "changes": ["Read actual case-selected sources",
                           "Applied authorized starting-deck OPC edits and emitted before/after diff" if preserve and adaptation["changed_slides"]
                           else "Copied starting deck without authorized edits; partial only" if preserve
                           else "Built contribution-driven evidence plan",
                           "Used unmodified baseline layout/master/theme parts", "Exported real PDF/PNG when tools succeeded"]}
    # Create ledgers before collecting paths, then gate every declared path on this run.
    dump_json(output / "uncertainty_ledger.json", {"case_id": case.get("case_id"), "status": status, "uncertainties": uncertainties})
    dump_json(output / "run_log.json", run_log)
    files = current_output_files(output)
    artifact_names = ("presentation.pptx", "presentation.pdf", "narrative_plan.json", "evidence_map.json",
                      "source_ledger.json", "uncertainty_ledger.json", "audit.json", "run_log.json", "adaptation_diff.json")
    artifacts = [name for name in artifact_names if name in files]
    context = {"uncertainties": [u["message"] for u in uncertainties], "errors": [e["message"] for e in report["errors"]],
               "png": [name for name in render_log["png"] if name in files], "sources": [s["path"] for s in ledger],
               "artifacts": artifacts, "visual_checked": visual_checked, "render_status": render_log["status"],
               "pptx_exists": "presentation.pptx" in files, "audit_status": report["status"],
               "slide_count": report["slide_count"], "pdf": render_log["pdf"] if render_log["pdf"] in files else None,
               "current_files": files, "output": output}
    result = build_result(case, status, context)
    initial_errors = __import__("verify_contract").verify(case, result)
    if initial_errors:
        status = "partial"
        uncertain("output_contract", "Initial result validation failed; status forced to partial: " + "; ".join(initial_errors))
        context["uncertainties"] = [u["message"] for u in uncertainties]
        run_log["status"] = status
        dump_json(output / "uncertainty_ledger.json", {"case_id": case.get("case_id"), "status": status, "uncertainties": uncertainties})
        dump_json(output / "run_log.json", run_log)
        # Rebuild with the forced status and then validate the actual final JSON again.
        result = build_result(case, status, context)
    dump_json(output / "result.json", result)
    contract_errors = __import__("verify_contract").verify(case, result)
    run_log.update({"status": status, "contract_errors_initial": initial_errors, "contract_errors": contract_errors,
                    "uncertainties": uncertainties, "elapsed_seconds": round(time.time() - started, 3)})
    dump_json(output / "uncertainty_ledger.json", {"case_id": case.get("case_id"), "status": status, "uncertainties": uncertainties})
    dump_json(output / "run_log.json", run_log)
    print("PAPER SLIDES %s | slides=%d | audit=%s | render=%s | contract=%s | %s" %
          (status.upper(), report["slide_count"], report["status"], render_log["status"],
           "PASS" if not contract_errors else "FAIL", output / "result.json"))
    return 1 if contract_errors else 0


def emergency_failure(args, exc):
    try:
        output, work = Path(args.output).resolve(), Path(args.work).resolve()
        output.mkdir(parents=True, exist_ok=True); work.mkdir(parents=True, exist_ok=True)
        clear_generated_outputs(output)
        case = json.loads(Path(args.case).read_text(encoding="utf-8-sig"))
        message = "%s: %s" % (type(exc).__name__, str(exc))
        uncertainties = [{"code": "fatal", "message": message}]
        dump_json(output / "uncertainty_ledger.json", {"case_id": case.get("case_id"), "status": "failed", "uncertainties": uncertainties})
        dump_json(output / "run_log.json", {"case_id": case.get("case_id"), "status": "failed", "error": message, "visual_checked": False})
        files = current_output_files(output)
        context = {"uncertainties": [message], "errors": [message], "png": [], "sources": [],
                   "artifacts": [name for name in ("uncertainty_ledger.json", "run_log.json") if name in files],
                   "visual_checked": False, "render_status": "not_attempted", "pptx_exists": False,
                   "audit_status": "FAIL", "slide_count": 0, "pdf": None, "current_files": files, "output": output}
        result = build_result(case, "failed", context)
        initial_errors = __import__("verify_contract").verify(case, result)
        if initial_errors:
            # Fatal failure remains failed (and outranks const success); expose the contract failure.
            uncertainties.append({"code": "output_contract", "message": "; ".join(initial_errors)})
            context["uncertainties"] = [item["message"] for item in uncertainties]
            result = build_result(case, "failed", context)
        dump_json(output / "result.json", result)
        final_errors = __import__("verify_contract").verify(case, result)
        dump_json(output / "uncertainty_ledger.json", {"case_id": case.get("case_id"), "status": "failed", "uncertainties": uncertainties})
        dump_json(output / "run_log.json", {"case_id": case.get("case_id"), "status": "failed", "error": message,
                                           "visual_checked": False, "contract_errors_initial": initial_errors,
                                           "contract_errors": final_errors})
        print("PAPER SLIDES FAILED HONESTLY: " + message, file=sys.stderr)
    except Exception as nested:
        print("PAPER SLIDES FATAL: %s; failure reporting also failed: %s" % (exc, nested), file=sys.stderr)


# -------------------------- dependency-free positive/negative self-tests --------------------------

def _relationship(rid, kind, target):
    return '<Relationship Id="%s" Type="%s/%s" Target="%s"/>' % (rid, NS["r"], kind, target)


def make_fixture(path, bad=False):
    """Small real OPC template fixture, created only in a temporary test directory."""
    slide_xml = """<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:cSld><p:spTree><p:nvGrpSpPr/><p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="500000" y="300000"/><a:ext cx="11000000" cy="700000"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="2800"/><a:t>Fixture starting slide</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"""
    if bad:
        slide_xml = slide_xml.replace('sz="2800"', 'sz="0600"').replace('x="500000" y="300000"', 'x="13000000" y="300000"')
    layout_xml = """<p:sldLayout xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" type="titleAndBody"><p:cSld name="Evidence layout"><p:spTree><p:nvGrpSpPr/><p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="500000" y="300000"/><a:ext cx="11000000" cy="800000"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="2800"/><a:t>Title</a:t></a:r></a:p></p:txBody></p:sp><p:sp><p:nvSpPr><p:cNvPr id="3" name="Body"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="2"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="700000" y="1400000"/><a:ext cx="10800000" cy="4300000"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr marL="228600" indent="-228600"><a:buChar char="•"/></a:pPr><a:r><a:rPr sz="1800"/><a:t>Body</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld><p:clrMapOvr><a:override/></p:clrMapOvr></p:sldLayout>"""
    layout_xml = layout_xml.replace("<a:override/>", "<a:masterClrMapping/>")
    master_xml = """<p:sldMaster xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:cSld><p:spTree><p:nvGrpSpPr/><p:grpSpPr/></p:spTree></p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="1" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles></p:sldMaster>"""
    theme_xml = """<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="fixture"><a:themeElements><a:clrScheme name="fixture"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1><a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="1F1F1F"/></a:dk2><a:lt2><a:srgbClr val="EEEEEE"/></a:lt2><a:accent1><a:srgbClr val="4472C4"/></a:accent1><a:accent2><a:srgbClr val="70AD47"/></a:accent2><a:accent3><a:srgbClr val="FFC000"/></a:accent3><a:accent4><a:srgbClr val="5B9BD5"/></a:accent4><a:accent5><a:srgbClr val="A5A5A5"/></a:accent5><a:accent6><a:srgbClr val="ED7D31"/></a:accent6><a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme><a:fontScheme name="fixture"><a:majorFont><a:latin typeface="DejaVu Sans"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="DejaVu Sans"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme><a:fmtScheme name="fixture"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w="6350"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"""
    notes_xml = """<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id="2" name="Notes"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>Transition: introduce the research need; do not read the title.</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>"""
    presentation = '<p:presentation xmlns:p="%s" xmlns:r="%s"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rIdMaster"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>' % (NS["p"], NS["r"])
    parts = {
        "_rels/.rels": '<Relationships xmlns="%s">%s</Relationships>' % (NS["rel"], _relationship("rId1", "officeDocument", "ppt/presentation.xml")),
        "ppt/presentation.xml": presentation,
        "ppt/_rels/presentation.xml.rels": '<Relationships xmlns="%s">%s%s</Relationships>' % (NS["rel"], _relationship("rIdMaster", "slideMaster", "slideMasters/slideMaster1.xml"), _relationship("rId1", "slide", "slides/slide1.xml")),
        "ppt/slides/slide1.xml": slide_xml,
        "ppt/slides/_rels/slide1.xml.rels": '<Relationships xmlns="%s">%s%s</Relationships>' % (NS["rel"], _relationship("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"), _relationship("rId2", "notesSlide", "../notesSlides/notesSlide1.xml")),
        "ppt/notesSlides/notesSlide1.xml": notes_xml,
        "ppt/notesSlides/_rels/notesSlide1.xml.rels": '<Relationships xmlns="%s">%s</Relationships>' % (NS["rel"], _relationship("rId1", "slide", "../slides/slide1.xml")),
        "ppt/slideLayouts/slideLayout1.xml": layout_xml,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": '<Relationships xmlns="%s">%s</Relationships>' % (NS["rel"], _relationship("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")),
        "ppt/slideMasters/slideMaster1.xml": master_xml,
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": '<Relationships xmlns="%s">%s</Relationships>' % (NS["rel"], _relationship("rId1", "theme", "../theme/theme1.xml")),
        "ppt/theme/theme1.xml": theme_xml,
    }
    overrides = [("ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
                 ("ppt/slides/slide1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"),
                 ("ppt/notesSlides/notesSlide1.xml", "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"),
                 ("ppt/slideLayouts/slideLayout1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"),
                 ("ppt/slideMasters/slideMaster1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"),
                 ("ppt/theme/theme1.xml", "application/vnd.openxmlformats-officedocument.theme+xml")]
    content_types = '<Types xmlns="%s"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>%s</Types>' % (NS["ct"], "".join('<Override PartName="/%s" ContentType="%s"/>' % item for item in overrides))
    parts["[Content_Types].xml"] = content_types
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in parts.items():
            archive.writestr(name, value.encode("utf-8"))


def _namespace(case, task, work, output, plan=None, no_render=True, visual=False):
    return argparse.Namespace(case=str(case), task=str(task), work=str(work), output=str(output),
                              plan=str(plan) if plan else None, extract_only=False, no_render=no_render,
                              visual_checked=visual)


def self_test():
    good_report = None
    with tempfile.TemporaryDirectory(prefix="paper-slides-self-test-") as tmp:
        root = Path(tmp)
        template = root / "template.pptx"
        make_fixture(template)
        positive = audit(template, baseline=template, expected_slides=1, require_notes=True)
        assert positive["status"] == "PASS", positive["errors"]
        assert positive["slides"][0]["baseline_match"] == {"layout": True, "master": True, "theme": True}
        bad = root / "bad.pptx"
        make_fixture(bad, bad=True)
        negative = audit(bad, baseline=template, expected_slides=2, require_notes=True)
        codes = {e["code"] for e in negative["errors"]}
        assert negative["status"] == "FAIL" and {"slide_count", "out_of_bounds", "font_too_small"} <= codes
        paper = root / "actual_paper.txt"
        paper.write_text("A calibrated method for transient signals.\n"
                         "We propose a calibrated two-stage method for transient signals.\n"
                         "Our measured response increased from 1.0 to 2.5 mV under the stated condition (Fig. 2).\n"
                         "The result is limited to three tested samples and requires further validation.\n", encoding="utf-8")
        decoy = root / "unselected_discovered.txt"
        decoy.write_text("DECOY_DISCOVERED_MATERIAL must not enter explicit-source evidence.", encoding="utf-8")
        generated = root / "result.json"
        generated.write_text("GENERATED_OUTPUT_MUST_NOT_BE_EVIDENCE", encoding="utf-8")
        case = {"case_id": "self-test", "paper": str(paper), "template": str(template),
                "slide_count": 4, "audience": "test researchers", "time_minutes": 5,
                "output_contract": {"type": "object", "required": ["case_id", "presentation", "status", "slide_count", "png"],
                                    "properties": {"case_id": {"type": "string"}, "presentation": {"type": "string"},
                                                   "status": {"enum": ["success", "partial", "failed"]},
                                                   "slide_count": {"type": "integer", "minimum": 4},
                                                   "png": {"type": "array", "items": {"type": "string"}}},
                                    "additionalProperties": False}}
        case_path = root / "case.json"
        case_path.write_text(json.dumps(case), encoding="utf-8")
        task_path = root / "task.md"
        task_path.write_text("TASK_ONLY_NEVER_EVIDENCE. Create exactly 4 slides for test researchers in 5 minutes.", encoding="utf-8")
        output, work = root / "output", root / "work"
        assert run_auto(_namespace(case_path, task_path, work, output, no_render=False)) == 0
        good_report = json.loads((output / "audit.json").read_text(encoding="utf-8"))
        assert good_report["status"] == "PASS", good_report["errors"]
        assert good_report["slide_count"] == 4
        assert all(s["notes"]["present"] for s in good_report["slides"])
        assert all(s["baseline_match"] == {"layout": True, "master": True, "theme": True} for s in good_report["slides"])
        evidence_text = (output / "evidence_map.json").read_text(encoding="utf-8")
        assert "2.5 mV" in evidence_text and "Fig. 2" in evidence_text
        assert "DECOY_DISCOVERED_MATERIAL" not in evidence_text
        assert "TASK_ONLY_NEVER_EVIDENCE" not in evidence_text
        assert "GENERATED_OUTPUT_MUST_NOT_BE_EVIDENCE" not in evidence_text
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        assert result["case_id"] == "self-test" and result["slide_count"] == 4
        assert not __import__("verify_contract").verify(case, result)
        assert __import__("verify_contract").verify(case, dict(result, case_id="wrong"))
        render_log = json.loads((output / "run_log.json").read_text(encoding="utf-8"))["render"]
        if shutil.which("soffice") or shutil.which("libreoffice"):
            assert (output / "presentation.pdf").is_file(), render_log
            assert render_log["pdf_page_count"] == 4, render_log
            if shutil.which("pdftoppm"):
                assert len(render_log["png"]) == 4, render_log
        else:
            assert not (output / "presentation.pdf").exists()
        # A fully curated, evidence-bound plan can pass after actual visual attestation.
        extracted = json.loads((work / "extracted_sources.json").read_text(encoding="utf-8"))["units"]
        ids = [unit["id"] for unit in extracted[:4]]
        notes = {"emphasis": "Explain the evidence link.", "transition": "Continue the argument.",
                 "caveat": "Do not extrapolate.", "backup": "Open the bound source anchor."}
        curated = {"contributions": [{"statement": "A calibrated two-stage method is the contribution.", "evidence_ids": [ids[1]]}],
                   "slides": [
                       {"role": "title", "title": "A calibrated method for transient signals", "evidence_ids": [ids[0]], "bullets": [], "speaker_notes": notes},
                       {"role": "method", "title": "A two-stage calibrated method", "evidence_ids": [ids[1]],
                        "bullets": [{"text": "The authors propose two calibrated stages.", "evidence_ids": [ids[1]], "evidence_class": "own_method"}], "speaker_notes": notes},
                       {"role": "result", "title": "Measured response reaches 2.5 mV", "evidence_ids": [ids[2]],
                        "bullets": [{"text": "The measured response is 2.5 mV under the stated condition (Fig. 2).", "evidence_ids": [ids[2]], "evidence_class": "own_result"}], "speaker_notes": notes},
                       {"role": "limitation", "title": "Only three samples were tested", "evidence_ids": [ids[3]],
                        "bullets": [{"text": "Validation is limited to three tested samples.", "evidence_ids": [ids[3]], "evidence_class": "limitation"}], "speaker_notes": notes}]}
        curated_path = root / "curated_plan.json"
        curated_path.write_text(json.dumps(curated), encoding="utf-8")
        curated_out, curated_work = root / "curated_output", root / "curated_work"
        assert run_auto(_namespace(case_path, task_path, curated_work, curated_out, plan=curated_path,
                                   no_render=False, visual=True)) == 0
        curated_result = json.loads((curated_out / "result.json").read_text(encoding="utf-8"))
        if shutil.which("soffice") or shutil.which("libreoffice"):
            assert curated_result["status"] == "success", (curated_out / "uncertainty_ledger.json").read_text()
        # Starting decks remain byte-identical; mapping is only a proposal.
        preserved_out, preserved_work = root / "preserved_output", root / "preserved_work"
        preserved_case = dict(case, template=None, starting_deck=str(template), slide_count=1)
        preserved_case.pop("template")
        preserved_case["output_contract"] = copy.deepcopy(case["output_contract"])
        preserved_case["output_contract"]["properties"]["slide_count"]["minimum"] = 1
        preserved_path = root / "preserved_case.json"
        preserved_path.write_text(json.dumps(preserved_case), encoding="utf-8")
        preserved_task = root / "preserved_task.md"
        preserved_task.write_text("Edit the actual starting deck; exactly 1 slide.", encoding="utf-8")
        assert run_auto(_namespace(preserved_path, preserved_task, preserved_work, preserved_out, no_render=True)) == 0
        assert (preserved_out / "presentation.pptx").read_bytes() == template.read_bytes()
        preserved_result = json.loads((preserved_out / "result.json").read_text(encoding="utf-8"))
        preserved_diff = json.loads((preserved_out / "adaptation_diff.json").read_text(encoding="utf-8"))
        assert preserved_result["status"] == "partial" and preserved_diff["status"] == "no_authorized_edit"
        # Supplying --plan is not itself authorization: an empty/all-preserved plan
        # must remain a byte-identical partial rather than masquerading as an edit.
        empty_plan = root / "empty_starting_plan.json"
        empty_plan.write_text(json.dumps({"contributions": [], "slides": []}), encoding="utf-8")
        empty_out, empty_work = root / "empty_plan_output", root / "empty_plan_work"
        assert run_auto(_namespace(preserved_path, preserved_task, empty_work, empty_out,
                                   plan=empty_plan, no_render=True)) == 0
        assert (empty_out / "presentation.pptx").read_bytes() == template.read_bytes()
        empty_result = json.loads((empty_out / "result.json").read_text(encoding="utf-8"))
        empty_diff = json.loads((empty_out / "adaptation_diff.json").read_text(encoding="utf-8"))
        assert empty_result["status"] == "partial" and empty_diff["authorized_slides"] == []
        assert empty_diff["status"] == "no_authorized_edit"

        # Sparse --plan adapts slide 2 only; slide 1, its notes and inheritance are byte-preserved.
        starting = root / "starting.pptx"
        seed_records = [
            {"title": "Original slide one", "bullets": [{"text": "Original body one"}], "evidence": [],
             "visual": None, "speaker_notes": notes},
            {"title": "Original slide two", "bullets": [{"text": "Original body two"}], "evidence": [],
             "visual": None, "speaker_notes": notes}]
        build_deck(template, starting, seed_records)
        # An authorized body placeholder may omit its optional empty txBody.  The
        # adapter must create it and apply the curated bullets, not silently skip.
        with zipfile.ZipFile(starting) as archive:
            starting_parts = {name: archive.read(name) for name in archive.namelist()}
        starting_slide2 = ET.fromstring(starting_parts["ppt/slides/slide2.xml"])
        starting_body = next(shape for shape in starting_slide2.findall("p:cSld/p:spTree/p:sp", NS)
                             if (placeholder(shape) or {}).get("type") in {"body", "obj", "subTitle"})
        starting_body.remove(starting_body.find("p:txBody", NS))
        starting_parts["ppt/slides/slide2.xml"] = ET.tostring(starting_slide2, encoding="utf-8", xml_declaration=True)
        with zipfile.ZipFile(starting, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in starting_parts.items():
                archive.writestr(name, data)
        adapted_case = dict(preserved_case, starting_deck=str(starting), slide_count=2)
        adapted_case["output_contract"] = copy.deepcopy(preserved_case["output_contract"])
        adapted_case["output_contract"]["properties"]["slide_count"]["minimum"] = 2
        adapted_case_path = root / "adapted_case.json"
        adapted_case_path.write_text(json.dumps(adapted_case), encoding="utf-8")
        adapted_task = root / "adapted_task.md"
        adapted_task.write_text("Edit only the authorized slide; exactly 2 slides.", encoding="utf-8")
        adaptation_plan = root / "adaptation_plan.json"
        adaptation_plan.write_text(json.dumps({
            "contributions": [{"statement": "A calibrated two-stage method is the contribution.", "evidence_ids": [ids[1]]}],
            "slides": [{"slide": 2, "role": "limitation", "title": "Adapted evidence boundary",
                        "evidence_ids": [ids[3]],
                        "bullets": [{"text": "Validation is limited to the tested samples.", "evidence_ids": [ids[3]],
                                     "evidence_class": "limitation"}],
                        "speaker_notes": dict(notes, emphasis="Explain the adapted evidence boundary without extrapolation.")}]}), encoding="utf-8")
        adapted_out, adapted_work = root / "adapted_output", root / "adapted_work"
        assert run_auto(_namespace(adapted_case_path, adapted_task, adapted_work, adapted_out,
                                   plan=adaptation_plan, no_render=False)) == 0
        with zipfile.ZipFile(starting) as archive:
            before_parts = {name: archive.read(name) for name in archive.namelist()}
        with zipfile.ZipFile(adapted_out / "presentation.pptx") as archive:
            after_parts = {name: archive.read(name) for name in archive.namelist()}
        assert before_parts["ppt/slides/slide1.xml"] == after_parts["ppt/slides/slide1.xml"]
        assert before_parts["ppt/notesSlides/notesSlide1.xml"] == after_parts["ppt/notesSlides/notesSlide1.xml"]
        assert before_parts["ppt/slides/slide2.xml"] != after_parts["ppt/slides/slide2.xml"]
        assert b"Adapted evidence boundary" in after_parts["ppt/slides/slide2.xml"]
        assert b"Validation is limited to the tested samples." in after_parts["ppt/slides/slide2.xml"]
        adapted_notes = speaker_notes_text(ET.fromstring(after_parts["ppt/notesSlides/notesSlide2.xml"]))
        assert "Explain the adapted evidence boundary without extrapolation." in adapted_notes
        assert before_parts["ppt/notesSlides/notesSlide2.xml"] != after_parts["ppt/notesSlides/notesSlide2.xml"]
        for name in ("ppt/slideLayouts/slideLayout1.xml", "ppt/slideMasters/slideMaster1.xml", "ppt/theme/theme1.xml"):
            assert before_parts[name] == after_parts[name]
        adaptation_diff = json.loads((adapted_out / "adaptation_diff.json").read_text(encoding="utf-8"))
        assert adaptation_diff["authorized_slides"] == [2] and adaptation_diff["changed_slides"] == [2]
        assert adaptation_diff["slides"][0]["before"]["text"] != adaptation_diff["slides"][0]["after"]["text"]
        assert adaptation_diff["slides"][0]["text_diff"] and adaptation_diff["slides"][0]["notes_diff"]
        assert adaptation_diff["non_target_slides_preserved"] and adaptation_diff["non_target_notes_preserved"]
        assert adaptation_diff["layout_master_theme_preserved"]
        # Shared notes require a clone for the authorized slide; the original
        # shared notes and its relationships must remain byte-identical for slide 1.
        shared = root / "shared_notes_starting.pptx"
        shared_parts = dict(before_parts)
        shared_rels = ET.fromstring(shared_parts["ppt/slides/_rels/slide2.xml.rels"])
        for rel in shared_rels:
            if rel.get("Type", "").endswith("/notesSlide"):
                rel.set("Target", "../notesSlides/notesSlide1.xml")
        shared_parts["ppt/slides/_rels/slide2.xml.rels"] = ET.tostring(shared_rels, encoding="utf-8", xml_declaration=True)
        shared_parts.pop("ppt/notesSlides/notesSlide2.xml")
        shared_parts.pop("ppt/notesSlides/_rels/notesSlide2.xml.rels")
        with zipfile.ZipFile(shared, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in shared_parts.items():
                archive.writestr(name, data)
        shared_records = records_from_starting_deck(shared, [])
        shared_records["slides"][1].update({"title": "Shared-note authorized edit", "bullets": [],
                                             "speaker_notes": dict(notes, emphasis="Only slide two receives cloned notes.")})
        shared_adapted = root / "shared_notes_adapted.pptx"
        shared_diff = adapt_starting_deck(shared, shared_adapted, shared_records["slides"], [2])
        with zipfile.ZipFile(shared_adapted) as archive:
            shared_after = {name: archive.read(name) for name in archive.namelist()}
        assert shared_after["ppt/notesSlides/notesSlide1.xml"] == shared_parts["ppt/notesSlides/notesSlide1.xml"]
        assert shared_after["ppt/notesSlides/_rels/notesSlide1.xml.rels"] == shared_parts["ppt/notesSlides/_rels/notesSlide1.xml.rels"]
        assert shared_after["ppt/slides/slide1.xml"] == shared_parts["ppt/slides/slide1.xml"]
        cloned_note = _related_note(shared_after, "ppt/slides/slide2.xml")
        assert cloned_note and cloned_note != "ppt/notesSlides/notesSlide1.xml"
        assert "Only slide two receives cloned notes." in speaker_notes_text(ET.fromstring(shared_after[cloned_note]))
        assert shared_diff["changed_slides"] == [2] and shared_diff["non_target_notes_preserved"]
        assert shared_diff["non_target_slides_preserved"] and shared_diff["layout_master_theme_preserved"]
        adapted_render = json.loads((adapted_out / "run_log.json").read_text(encoding="utf-8"))["render"]
        if (shutil.which("soffice") or shutil.which("libreoffice")) and shutil.which("pdfinfo") and shutil.which("pdftoppm"):
            assert adapted_render["status"] == "PASS" and adapted_render["pdf_page_count"] == 2, adapted_render
            assert len(adapted_render["png"]) == 2 and all((adapted_out / name).is_file() for name in adapted_render["png"])

        # An incompatible status const cannot hide actual partial status; final JSON is revalidated.
        const_case = dict(case)
        const_case["output_contract"] = copy.deepcopy(case["output_contract"])
        const_case["output_contract"]["properties"]["status"] = {"const": "success"}
        const_root = root / "const_case_dir"
        const_root.mkdir()
        const_case_path = const_root / "case.json"
        const_case_path.write_text(json.dumps(const_case), encoding="utf-8")
        const_task = const_root / "task.md"
        const_task.write_text("Create exactly 4 slides for test researchers in 5 minutes.", encoding="utf-8")
        const_out, const_work = root / "const_output", root / "const_work"
        assert run_auto(_namespace(const_case_path, const_task, const_work, const_out, no_render=True)) == 1
        const_result = json.loads((const_out / "result.json").read_text(encoding="utf-8"))
        const_log = json.loads((const_out / "run_log.json").read_text(encoding="utf-8"))
        const_uncertainty = json.loads((const_out / "uncertainty_ledger.json").read_text(encoding="utf-8"))
        assert const_result["status"] == "partial" and const_uncertainty["status"] == "partial"
        assert const_log["contract_errors_initial"] and const_log["contract_errors"]
        assert __import__("verify_contract").verify(const_case, const_result)

        # Local $ref array items are generated as objects; nonexistent current-run paths stay empty.
        ref_out = root / "ref_output"
        ref_out.mkdir()
        (ref_out / "presentation.pptx").write_bytes(b"current-run-placeholder")
        ref_case = {"case_id": "ref-test", "output_contract": {
            "type": "object", "required": ["case_id", "status", "artifacts", "meta", "audit", "pdf"],
            "properties": {"case_id": {"type": "string"}, "status": {"enum": ["success", "partial", "failed"]},
                           "artifacts": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/artifact"}},
                           "meta": {"$ref": "#/$defs/meta"}, "audit": {"type": "string"}, "pdf": {"type": "string"}},
            "additionalProperties": False,
            "$defs": {"artifact": {"allOf": [{"$ref": "#/$defs/artifact_base"}]},
                      "artifact_base": {"type": "object", "required": ["path"],
                                   "properties": {"path": {"type": "string"},
                                                  "preview": {"type": "object", "properties": {"path": {"type": "string"}}}},
                                   "additionalProperties": False},
                      "meta": {"type": "object", "required": ["state"],
                               "properties": {"state": {"enum": ["success", "partial", "failed"]}}}}}}
        ref_context = {"uncertainties": [], "errors": [], "png": [], "sources": [],
                       "artifacts": ["presentation.pptx", "missing.pdf"], "visual_checked": False,
                       "render_status": "not_attempted", "pptx_exists": True, "audit_status": "PASS",
                       "slide_count": 1, "pdf": "missing.pdf", "current_files": {"presentation.pptx"}, "output": ref_out}
        ref_result = build_result(ref_case, "partial", ref_context)
        assert ref_result["artifacts"] == [{"path": "presentation.pptx", "preview": {"path": ""}}], ref_result
        assert all(isinstance(item, dict) for item in ref_result["artifacts"])
        assert ref_result["meta"]["state"] == "partial" and ref_result["audit"] == "" and ref_result["pdf"] == ""
        assert not __import__("verify_contract").verify(ref_case, ref_result), ref_result
        const_failed = build_result(const_case, "failed", ref_context)
        assert const_failed["status"] == "failed"
        assert any("expected const 'success'" in error
                   for error in __import__("verify_contract").verify(const_case, const_failed))
        nested_context = copy.deepcopy(ref_context)
        nested_context["artifacts"] = [
            {"path": "presentation.pptx", "preview": {"path": "missing.png"}},
            {"path": "missing.pptx", "preview": {"path": "presentation.pptx"}}]
        nested_result = build_result(ref_case, "partial", nested_context)
        assert nested_result["artifacts"] == [
            {"path": "presentation.pptx", "preview": {"path": ""}},
            {"path": "", "preview": {"path": "presentation.pptx"}}], nested_result
        assert all(isinstance(item, dict) for item in nested_result["artifacts"])
        assert not __import__("verify_contract").verify(ref_case, nested_result), nested_result
        padded_context = copy.deepcopy(ref_context)
        padded_context["artifacts"] = ["missing.pdf"]
        padded_result = build_result(ref_case, "partial", padded_context)
        assert len(padded_result["artifacts"]) == 1 and isinstance(padded_result["artifacts"][0], dict)
        assert not isinstance(padded_result["artifacts"][0], str)

        # Emergency and no-render paths remove stale artifacts and never cite absent ledgers/audits.
        emergency_out, emergency_work = root / "emergency_output", root / "emergency_work"
        emergency_out.mkdir(); emergency_work.mkdir()
        (emergency_out / "presentation.pdf").write_bytes(b"stale")
        (emergency_out / "audit.json").write_text("stale", encoding="utf-8")
        (emergency_out / "png").mkdir(); (emergency_out / "png" / "slide-001.png").write_bytes(b"stale")
        emergency_case = dict(case)
        emergency_case["output_contract"] = copy.deepcopy(case["output_contract"])
        emergency_case["output_contract"]["properties"].update({"evidence_map": {"type": "string"},
                                                                "audit": {"type": "string"}, "run_log": {"type": "string"}})
        emergency_case["output_contract"]["required"].extend(["evidence_map", "audit", "run_log"])
        emergency_case_path = root / "emergency_case.json"
        emergency_case_path.write_text(json.dumps(emergency_case), encoding="utf-8")
        emergency_args = _namespace(emergency_case_path, task_path, emergency_work, emergency_out)
        emergency_failure(emergency_args, ValueError("adversarial failure"))
        emergency_result = json.loads((emergency_out / "result.json").read_text(encoding="utf-8"))
        assert emergency_result["status"] == "failed"
        assert emergency_result["presentation"] == "" and emergency_result.get("pdf", "") == ""
        assert emergency_result["evidence_map"] == "" and emergency_result["audit"] == ""
        assert emergency_result["run_log"] == "run_log.json" and (emergency_out / "run_log.json").is_file()
        assert not (emergency_out / "presentation.pdf").exists() and not (emergency_out / "png" / "slide-001.png").exists()
        (emergency_out / "presentation.pdf").write_bytes(b"stale")
        (emergency_out / "png").mkdir(exist_ok=True); (emergency_out / "png" / "slide-001.png").write_bytes(b"stale")
        render_deck(emergency_out / "missing.pptx", emergency_out, emergency_work, 4, no_render=True)
        assert not (emergency_out / "presentation.pdf").exists() and not (emergency_out / "png" / "slide-001.png").exists()
        # A real attempted render that fails must also remove stale PDF/PNG and
        # return no declarable render paths, even when the converter exits 0/1 incorrectly.
        fake_bin = root / "fake_render_bin"
        fake_bin.mkdir()
        fake_office = fake_bin / "soffice"
        fake_office.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_office.chmod(0o755)
        (emergency_out / "presentation.pdf").write_bytes(b"stale")
        (emergency_out / "png" / "slide-001.png").write_bytes(b"stale")
        old_path = os.environ.get("PATH", "")
        try:
            os.environ["PATH"] = str(fake_bin) + os.pathsep + old_path
            failed_render = render_deck(emergency_out / "missing.pptx", emergency_out, emergency_work, 4)
        finally:
            os.environ["PATH"] = old_path
        assert failed_render["status"] == "failed" and failed_render["pdf"] is None
        assert failed_render["png"] == []
        assert not (emergency_out / "presentation.pdf").exists()
        assert not (emergency_out / "png" / "slide-001.png").exists()
        fake_office.write_text("#!/bin/sh\nwhile [ \"$#\" -gt 0 ]; do\n  if [ \"$1\" = \"--outdir\" ]; then shift; out=\"$1\"; fi\n  shift\ndone\nprintf fake-pdf > \"$out/presentation.pdf\"\n", encoding="utf-8")
        fake_png = fake_bin / "pdftoppm"
        fake_png.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_png.chmod(0o755)
        try:
            os.environ["PATH"] = str(fake_bin) + os.pathsep + old_path
            failed_png_render = render_deck(emergency_out / "missing.pptx", emergency_out, emergency_work, 4)
        finally:
            os.environ["PATH"] = old_path
        assert failed_png_render["status"] == "failed" and failed_png_render["pdf"] is None
        assert failed_png_render["png"] == []
        assert not (emergency_out / "presentation.pdf").exists()
        assert not list((emergency_out / "png").glob("slide-*.png"))
        print("paper_slides auto/adaptation/status/ref/path-gating/exclusion/inheritance/render/contract: PASS")
    print("paper_slides self-test: PASS (positive and negative fixtures)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="Actual input case.json")
    parser.add_argument("--task", help="Actual input task.md (constraints, never evidence)")
    parser.add_argument("--work", help="Writable working directory")
    parser.add_argument("--output", help="Final output directory")
    parser.add_argument("--plan", help="Optional Agent-curated narrative plan JSON using extracted evidence_ids")
    parser.add_argument("--extract-only", action="store_true", help="Only discover and extract actual sources into work")
    parser.add_argument("--no-render", action="store_true", help="Diagnostic only: skip real PDF/PNG rendering")
    parser.add_argument("--visual-checked", action="store_true", help="Attest that every final PNG was actually inspected")
    parser.add_argument("--self-test", action="store_true", help="Run temporary positive and negative tests")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if not all((args.case, args.task, args.work, args.output)):
        parser.error("auto mode requires --case, --task, --work and --output")
    try:
        return run_auto(args)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        emergency_failure(args, exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
