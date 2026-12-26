#!/usr/bin/env python3
"""Evidence-led PPTX generation, local OPC editing, rendering and auditing.

The auto entry preserves a real starting deck or uses a real template. It never
uses a default presentation. Only Python's standard library is required; Pillow
is an optional image-size fallback. Automatic drafts remain partial until an
agent checks the science and every rendered page.
"""
import argparse
import hashlib
import json
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

VERSION = "2.1.1"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
SLIDE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
TEXT_SUFFIXES = {".pdf", ".txt", ".md", ".csv", ".tsv", ".tex", ".html", ".htm", ".xml", ".docx"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg"}
GENERATED_STEMS = {"result", "audit", "run_log", "change_log", "version_log", "evidence_map",
                   "evidence_ledger", "slide_plan", "contract_check", "deck_snapshot"}
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
RID = "{%s}id" % NS["r"]
EMBED = "{%s}embed" % NS["r"]
LINK = "{%s}link" % NS["r"]


def local(tag):
    return tag.rsplit("}", 1)[-1]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def xml_fingerprint(data):
    """Hash expanded XML structure, ignoring prefixes, declarations and indentation."""
    root = ET.fromstring(data)
    def normalize(node):
        text = node.text or ""
        tail = node.tail or ""
        return (node.tag, tuple(sorted(node.attrib.items())),
                text if text.strip() else "", tail if tail.strip() else "",
                tuple(normalize(child) for child in node))
    encoded = json.dumps(normalize(root), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return sha256(encoded)


def rels_name(part):
    if not part:
        return "_rels/.rels"
    return posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")


def resolve_target(source_part, target):
    """Resolve an internal OPC relationship target to a normalized part name."""
    target = unquote(urlsplit(target).path)
    if target.startswith("/"):
        resolved = posixpath.normpath(target.lstrip("/"))
    else:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))
    if resolved in ("", ".", "..") or resolved.startswith("../"):
        raise ValueError("relationship escapes package: " + target)
    return resolved


def png_size(data):
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    return None


def gif_size(data):
    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    return None


def bmp_size(data):
    if len(data) >= 26 and data[:2] == b"BM":
        width, height = struct.unpack("<ii", data[18:26])
        return abs(width), abs(height)
    return None


def jpeg_size(data):
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    pos = 2
    sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while pos + 3 < len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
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


def svg_size(data):
    if b"<svg" not in data[:1024]:
        return None
    try:
        root = ET.fromstring(data)
        if local(root.tag) != "svg":
            return None
        view = root.get("viewBox", "").replace(",", " ").split()
        if len(view) == 4 and float(view[2]) > 0 and float(view[3]) > 0:
            return float(view[2]), float(view[3])
        number = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)")
        wm, hm = number.match(root.get("width", "")), number.match(root.get("height", ""))
        if wm and hm and float(wm.group(1)) > 0 and float(hm.group(1)) > 0:
            return float(wm.group(1)), float(hm.group(1))
    except (ET.ParseError, ValueError):
        return None
    return None


def image_size(data):
    """Return (width, height), or None when dimensions cannot be established."""
    for parser in (png_size, jpeg_size, gif_size, bmp_size, svg_size):
        size = parser(data)
        if size and size[0] > 0 and size[1] > 0:
            return size
    try:
        from PIL import Image  # type: ignore
        from io import BytesIO
        with Image.open(BytesIO(data)) as image:
            return image.width, image.height
    except Exception:
        return None


class Package:
    def __init__(self, path):
        self.path = Path(path)
        self.errors = []
        self.warnings = []
        self._xml = {}
        self._rels = {}
        self.zip = zipfile.ZipFile(self.path)
        names = [info.filename for info in self.zip.infolist() if not info.is_dir()]
        self.names = set(names)
        duplicates = sorted({name for name in names if names.count(name) > 1})
        for name in duplicates:
            self.error("duplicate_part", "ZIP contains duplicate part: " + name)
        for name in self.names:
            pure = PurePosixPath(name)
            if name.startswith("/") or ".." in pure.parts:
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
        if part in self._xml:
            return self._xml[part]
        if part not in self.names:
            raise KeyError("missing XML part: " + part)
        try:
            root = ET.fromstring(self.read(part))
        except ET.ParseError as exc:
            raise ValueError("malformed XML %s: %s" % (part, exc)) from exc
        self._xml[part] = root
        return root

    def relationships(self, part):
        if part in self._rels:
            return self._rels[part]
        name = rels_name(part)
        result = []
        if name not in self.names:
            self._rels[part] = result
            return result
        root = self.xml(name)
        for node in root.findall("rel:Relationship", NS):
            rid, kind = node.get("Id"), node.get("Type", "")
            target, mode = node.get("Target", ""), node.get("TargetMode", "Internal")
            record = {"id": rid, "type": kind, "target": target, "mode": mode, "resolved": None}
            if mode.lower() != "external":
                try:
                    record["resolved"] = resolve_target(part, target)
                except ValueError as exc:
                    self.error("bad_relationship", "%s %s: %s" % (name, rid, exc))
            result.append(record)
        self._rels[part] = result
        return result

    def rel_of_type(self, part, suffix):
        return [r for r in self.relationships(part) if r["type"].endswith("/" + suffix)]

    def check_relationships(self):
        checked = 0
        external = 0
        for name in sorted(n for n in self.names if n.endswith(".rels")):
            # Convert a relationship part back to its source part.
            if name == "_rels/.rels":
                source = ""
            else:
                directory, filename = posixpath.split(name)
                if posixpath.basename(directory) != "_rels" or not filename.endswith(".rels"):
                    continue
                source = posixpath.join(posixpath.dirname(directory), filename[:-5])
            for rel in self.relationships(source):
                checked += 1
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
            rid = node.get(RID)
            rel = rels.get(rid)
            if rel is None or not rel["type"].endswith("/slide") or not rel["resolved"]:
                self.error("slide_relationship", "Slide %d has no valid slide relationship" % index, index)
            else:
                result.append(rel["resolved"])
        return result

    def slide_size(self):
        root = self.xml("ppt/presentation.xml")
        size = root.find("p:sldSz", NS)
        if size is None:
            raise ValueError("presentation.xml has no p:sldSz")
        return int(size.get("cx")), int(size.get("cy"))

    def chain(self, slide, index):
        result = {"layout": None, "master": None, "theme": None}
        current = slide
        for key, kind in (("layout", "slideLayout"), ("master", "slideMaster"), ("theme", "theme")):
            rels = self.rel_of_type(current, kind)
            if len(rels) != 1 or not rels[0]["resolved"]:
                self.error("broken_inheritance", "Slide %d: %s requires exactly one internal %s relationship" % (index, current, kind), index)
                break
            current = rels[0]["resolved"]
            result[key] = current
            if current not in self.names:
                break
        return result


def direct_transform(shape):
    tag = local(shape.tag)
    if tag == "graphicFrame":
        return shape.find("p:xfrm", NS)
    if tag == "grpSp":
        return shape.find("p:grpSpPr/a:xfrm", NS)
    return shape.find("p:spPr/a:xfrm", NS)


def geometry(shape):
    xfrm = direct_transform(shape)
    if xfrm is None:
        return None
    off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        return tuple(int(v) for v in (off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy")))
    except (TypeError, ValueError):
        return None


def placeholder(shape):
    node = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
    if node is None:
        node = shape.find("p:nvPicPr/p:nvPr/p:ph", NS)
    if node is None:
        return None
    return {"type": node.get("type", "body"), "idx": node.get("idx")}


def same_placeholder(left, right):
    if left is None or right is None:
        return False
    if left["idx"] is not None or right["idx"] is not None:
        return left["idx"] == right["idx"]
    return left["type"] == right["type"] or {left["type"], right["type"]} <= {"title", "ctrTitle"}


def crop_fractions(pic):
    node = pic.find("p:blipFill/a:srcRect", NS)
    if node is None:
        return 0.0, 0.0, 0.0, 0.0
    vals = []
    for key in ("l", "t", "r", "b"):
        try:
            vals.append(int(node.get(key, "0")) / 100000.0)
        except ValueError:
            vals.append(0.0)
    return tuple(vals)


def speaker_notes_text(root):
    """Read the notes body, excluding page number/date/header/footer placeholders."""
    shapes = root.findall(".//p:sp", NS)
    body = [shape for shape in shapes if (placeholder(shape) or {}).get("type") == "body"]
    selected = body or [shape for shape in shapes
                        if (placeholder(shape) or {}).get("type") not in {"sldNum", "dt", "hdr", "ftr"}]
    return "".join(t.text or "" for shape in selected for t in shape.findall(".//a:t", NS)).strip()


def inspect_slide(pkg, slide, index, slide_size, min_font_pt, aspect_tolerance, require_notes):
    width, height = slide_size
    root = pkg.xml(slide)
    chain = pkg.chain(slide, index)
    record = {
        "index": index, "part": slide, **chain,
        "hashes": {}, "fingerprints": {}, "placeholders": [], "out_of_bounds": [],
        "font_sizes_pt": [], "images": [], "notes": {"present": False, "text_characters": 0},
        "text_characters": 0, "paragraphs": 0,
    }
    slide_text = [t.text or "" for t in root.findall(".//a:t", NS)]
    record["text_characters"] = len("".join(slide_text).strip())
    record["paragraphs"] = len(root.findall(".//a:p", NS))
    if record["text_characters"] > 700 or record["paragraphs"] > 12:
        pkg.warn("dense_slide", "Slide %d has %d characters and %d paragraphs; inspect readability" %
                 (index, record["text_characters"], record["paragraphs"]), index)
    for key in ("layout", "master", "theme"):
        if chain[key] in pkg.names:
            data = pkg.read(chain[key])
            record["hashes"][key + "_sha256"] = sha256(data)
            record["fingerprints"][key] = xml_fingerprint(data)

    layout_placeholders = []
    if chain["layout"] in pkg.names:
        layout_root = pkg.xml(chain["layout"])
        layout_placeholders = [placeholder(s) for s in layout_root.findall("p:cSld/p:spTree/*", NS)]
        layout_placeholders = [p for p in layout_placeholders if p]
    tree = root.find("p:cSld/p:spTree", NS)
    shapes = list(tree) if tree is not None else []
    slide_placeholders = []
    for shape_index, shape in enumerate(shapes, 1):
        ph = placeholder(shape)
        if ph:
            slide_placeholders.append(ph)
            record["placeholders"].append(dict(ph))
            if not any(same_placeholder(ph, candidate) for candidate in layout_placeholders):
                pkg.error("orphan_placeholder", "Slide %d placeholder %r is absent from its layout" % (index, ph), index)
        box = geometry(shape)
        if box is None:
            continue
        x, y, cx, cy = box
        tolerance = 12700  # one point, for harmless rounding at an edge
        if cx <= 0 or cy <= 0:
            issue = {"shape": shape_index, "box_emu": box, "reason": "non-positive extent"}
            record["out_of_bounds"].append(issue)
            pkg.error("invalid_geometry", "Slide %d shape %d has non-positive extent" % (index, shape_index), index)
        elif x < -tolerance or y < -tolerance or x + cx > width + tolerance or y + cy > height + tolerance:
            issue = {"shape": shape_index, "box_emu": box, "reason": "outside slide"}
            record["out_of_bounds"].append(issue)
            pkg.error("out_of_bounds", "Slide %d shape %d exceeds slide bounds" % (index, shape_index), index)
    if layout_placeholders and not slide_placeholders:
        pkg.warn("no_slide_placeholders", "Slide %d uses a populated layout but has no inherited placeholders" % index, index)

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
            pkg.error("missing_image_reference", "Slide %d picture %d has no a:blip" % (index, pic_index), index)
            continue
        rid = blip.get(EMBED)
        if not rid:
            if blip.get(LINK):
                item["status"] = "external_link"
                pkg.warn("external_image", "Slide %d picture %d is externally linked" % (index, pic_index), index)
            else:
                pkg.error("missing_image_reference", "Slide %d picture %d has neither embed nor link" % (index, pic_index), index)
            continue
        rel = slide_rels.get(rid)
        if rel is None or not rel["resolved"]:
            pkg.error("missing_image_relationship", "Slide %d picture %d references unknown %s" % (index, pic_index, rid), index)
            continue
        item["resource"] = rel["resolved"]
        if rel["resolved"] not in pkg.names:
            item["status"] = "missing"
            continue  # global relationship audit already reports the missing part
        data = pkg.read(rel["resolved"])
        item["bytes"] = len(data)
        item["sha256"] = sha256(data)
        size = image_size(data)
        if size is None:
            item["status"] = "dimensions_unsupported"
            pkg.warn("image_dimension_skipped", "Slide %d picture %d dimensions unsupported; inspect rendering" % (index, pic_index), index)
            continue
        box = geometry(pic)
        if box is None or box[2] <= 0 or box[3] <= 0:
            item["status"] = "no_explicit_geometry"
            continue
        px_w, px_h = size
        left, top, right, bottom = crop_fractions(pic)
        visible_w, visible_h = 1.0 - left - right, 1.0 - top - bottom
        if min(px_w, px_h, visible_w, visible_h) <= 0:
            pkg.error("invalid_crop", "Slide %d picture %d has invalid native size or crop" % (index, pic_index), index)
            continue
        expected = (float(px_w) * visible_w) / (float(px_h) * visible_h)
        actual = box[2] / box[3]
        deviation = abs(actual / expected - 1.0)
        item.update({"native_size": [px_w, px_h], "crop": [left, top, right, bottom],
                     "expected_aspect": expected, "actual_aspect": actual,
                     "relative_deviation": deviation, "status": "checked"})
        if deviation > aspect_tolerance:
            pkg.error("aspect_ratio", "Slide %d picture %d aspect deviation %.3f exceeds %.3f" % (index, pic_index, deviation, aspect_tolerance), index)

    notes_rels = pkg.rel_of_type(slide, "notesSlide")
    if len(notes_rels) == 1 and notes_rels[0]["resolved"] in pkg.names:
        notes_part = notes_rels[0]["resolved"]
        text = speaker_notes_text(pkg.xml(notes_part))
        record["notes"] = {"present": True, "part": notes_part, "text_characters": len(text),
                           "text_preview": text[:240]}
        if require_notes and not text:
            pkg.error("notes_empty", "Slide %d notes contain no text" % index, index)
    elif require_notes:
        pkg.error("notes_missing", "Slide %d has no resolvable notes slide" % index, index)
    return record


def baseline_parts(pkg):
    result = {"layout": set(), "master": set(), "theme": set()}
    patterns = {
        "layout": re.compile(r"^ppt/slideLayouts/[^/]+\.xml$"),
        "master": re.compile(r"^ppt/slideMasters/[^/]+\.xml$"),
        "theme": re.compile(r"^ppt/theme/[^/]+\.xml$"),
    }
    for kind, pattern in patterns.items():
        for name in pkg.names:
            if pattern.match(name) and not name.endswith(".rels"):
                result[kind].add(xml_fingerprint(pkg.read(name)))
    return result


def audit(path, baseline=None, expected_slides=None, min_font_pt=12.0,
          aspect_tolerance=0.02, require_notes=False):
    pkg = Package(path)
    base = None
    try:
        if not {"ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"} <= pkg.names:
            raise ValueError("not a PowerPoint package: presentation part or relationships missing")
        relationship_summary = pkg.check_relationships()
        slide_size = pkg.slide_size()
        slides = pkg.slide_parts()
        if expected_slides is not None and len(slides) != expected_slides:
            pkg.error("slide_count", "Expected %d slides, found %d" % (expected_slides, len(slides)))
        base_hashes = None
        base_size = None
        if baseline:
            base = Package(baseline)
            base.check_relationships()
            base_hashes = baseline_parts(base)
            base_size = base.slide_size()
            pkg.errors.extend({"code": "baseline_" + e["code"], "message": e["message"]} for e in base.errors)
            if base_size != slide_size:
                pkg.error("slide_size_mismatch", "Slide size differs from baseline: %r != %r" % (slide_size, base_size))
        records = []
        for index, slide in enumerate(slides, 1):
            record = inspect_slide(pkg, slide, index, slide_size, min_font_pt, aspect_tolerance, require_notes)
            if base_hashes is not None:
                matches = {}
                for kind in ("layout", "master", "theme"):
                    digest = record["fingerprints"].get(kind)
                    matches[kind] = bool(digest and digest in base_hashes[kind])
                    if not matches[kind]:
                        pkg.error("baseline_mismatch", "Slide %d %s XML is not semantically identical to a baseline %s" % (index, kind, kind), index)
                record["baseline_match"] = matches
            records.append(record)
        return {
            "tool": "presentation_pipeline", "version": VERSION, "pptx": str(path),
            "baseline": str(baseline) if baseline else None,
            "status": "PASS" if not pkg.errors else "FAIL",
            "slide_count": len(records),
            "slide_size_emu": {"cx": slide_size[0], "cy": slide_size[1]},
            "checks": {"relationships": relationship_summary, "min_font_pt": min_font_pt,
                       "aspect_tolerance": aspect_tolerance, "notes_required": require_notes,
                       "baseline_comparison": bool(base_hashes)},
            "slides": records, "errors": pkg.errors, "warnings": pkg.warnings,
            "summary": {"errors": len(pkg.errors), "warnings": len(pkg.warnings)},
        }
    finally:
        if base is not None:
            base.close()
        pkg.close()


def relationship(rid, kind, target, mode=None):
    extra = ' TargetMode="External"' if mode == "External" else ""
    return '<Relationship Id="%s" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/%s" Target="%s"%s/>' % (rid, kind, target, extra)


def test_deck(path, bad=False):
    """Build tiny OPC fixtures in a temporary directory; no PowerPoint library needed."""
    slide_xml = """<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:cSld><p:spTree><p:nvGrpSpPr/><p:grpSpPr/>
<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1000000" cy="500000"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr sz="2400"/><a:t>Evidence</a:t></a:r></a:p></p:txBody></p:sp>
<p:pic><p:nvPicPr><p:cNvPr id="3" name="Figure"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rId2"/><a:stretch/></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="600000"/><a:ext cx="2000000" cy="1000000"/></a:xfrm></p:spPr></p:pic>
</p:spTree></p:cSld></p:sld>"""
    layout_xml = """<p:sldLayout xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:nvGrpSpPr/><p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp></p:spTree></p:cSld></p:sldLayout>"""
    if bad:
        slide_xml = slide_xml.replace('sz="2400"', 'sz="0800"').replace('idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"', 'idx="9"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="0" y="0"', 1)
        slide_xml = slide_xml.replace('cx="2000000" cy="1000000"', 'cx="1000000" cy="1000000"').replace('x="0" y="600000"', 'x="13000000" y="600000"')
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 100, 50) + b"\x08\x06\x00\x00\x00" + b"\x00" * 16
    slide_rels = relationship("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml") + relationship("rId2", "image", "../media/image1.png")
    if not bad:
        slide_rels += relationship("rId3", "notesSlide", "../notesSlides/notesSlide1.xml")
    else:
        slide_rels += relationship("rId9", "image", "../media/missing.png")
    parts = {
        "[Content_Types].xml": "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"/>",
        "_rels/.rels": "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" + relationship("rId1", "officeDocument", "ppt/presentation.xml") + "</Relationships>",
        "ppt/presentation.xml": "<p:presentation xmlns:p=\"http://schemas.openxmlformats.org/presentationml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"><p:sldIdLst><p:sldId id=\"256\" r:id=\"rId1\"/></p:sldIdLst><p:sldSz cx=\"12192000\" cy=\"6858000\"/></p:presentation>",
        "ppt/_rels/presentation.xml.rels": "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" + relationship("rId1", "slide", "slides/slide1.xml") + "</Relationships>",
        "ppt/slides/slide1.xml": slide_xml,
        "ppt/slides/_rels/slide1.xml.rels": "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" + slide_rels + "</Relationships>",
        "ppt/slideLayouts/slideLayout1.xml": layout_xml,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" + relationship("rId1", "slideMaster", "../slideMasters/slideMaster1.xml") + "</Relationships>",
        "ppt/slideMasters/slideMaster1.xml": "<p:sldMaster xmlns:p=\"http://schemas.openxmlformats.org/presentationml/2006/main\"/>",
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" + relationship("rId1", "theme", "../theme/theme1.xml") + "</Relationships>",
        "ppt/theme/theme1.xml": "<a:theme xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\" name=\"%s\"/>" % ("bad-fixture" if bad else "fixture"),
        "ppt/media/image1.png": png,
    }
    if not bad:
        parts["ppt/notesSlides/notesSlide1.xml"] = "<p:notes xmlns:p=\"http://schemas.openxmlformats.org/presentationml/2006/main\" xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\"><p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id=\"2\" name=\"Notes\"/><p:cNvSpPr/><p:nvPr><p:ph type=\"body\" idx=\"1\"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>Evidence: fixture page 1</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>"
        parts["ppt/notesSlides/_rels/notesSlide1.xml.rels"] = "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" + relationship("rId1", "slide", "../slides/slide1.xml") + "</Relationships>"
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in parts.items():
            archive.writestr(name, value.encode("utf-8") if isinstance(value, str) else value)


def _qn(prefix, tag):
    return "{%s}%s" % (NS[prefix], tag)


def _set_shape_text(shape, lines, size):
    tx = shape.find("p:txBody", NS)
    if tx is None:
        return
    for paragraph in list(tx.findall("a:p", NS)):
        tx.remove(paragraph)
    for line in lines or [""]:
        paragraph = ET.SubElement(tx, _qn("a", "p"))
        run = ET.SubElement(paragraph, _qn("a", "r"))
        props = ET.SubElement(run, _qn("a", "rPr"))
        props.set("lang", "en-US")
        props.set("sz", str(int(size * 100)))
        text = ET.SubElement(run, _qn("a", "t"))
        text.text = line


def _plain_textbox(shape_id, name, title, lines, slide_size):
    width, height = slide_size
    sp = ET.Element(_qn("p", "sp"))
    nv = ET.SubElement(sp, _qn("p", "nvSpPr"))
    ET.SubElement(nv, _qn("p", "cNvPr"), {"id": str(shape_id), "name": name})
    ET.SubElement(nv, _qn("p", "cNvSpPr"))
    ET.SubElement(nv, _qn("p", "nvPr"))
    sppr = ET.SubElement(sp, _qn("p", "spPr"))
    xfrm = ET.SubElement(sppr, _qn("a", "xfrm"))
    if title:
        box = (int(width*.06), int(height*.05), int(width*.88), int(height*.14))
    else:
        box = (int(width*.07), int(height*.25), int(width*.86), int(height*.62))
    ET.SubElement(xfrm, _qn("a", "off"), {"x": str(box[0]), "y": str(box[1])})
    ET.SubElement(xfrm, _qn("a", "ext"), {"cx": str(box[2]), "cy": str(box[3])})
    tx = ET.SubElement(sp, _qn("p", "txBody"))
    ET.SubElement(tx, _qn("a", "bodyPr"), {"wrap": "square"})
    ET.SubElement(tx, _qn("a", "lstStyle"))
    _set_shape_text(sp, lines, 28 if title else 18)
    return sp


def _slide_xml(layout_xml, title, bullets, slide_size):
    ET.register_namespace("p", NS["p"])
    ET.register_namespace("a", NS["a"])
    ET.register_namespace("r", NS["r"])
    layout = ET.fromstring(layout_xml)
    layout_tree = layout.find("p:cSld/p:spTree", NS)
    root = ET.Element(_qn("p", "sld"))
    cSld = ET.SubElement(root, _qn("p", "cSld"))
    tree = ET.SubElement(cSld, _qn("p", "spTree"))
    ET.SubElement(tree, _qn("p", "nvGrpSpPr"))
    group = ET.SubElement(tree, _qn("p", "grpSpPr"))
    xfrm = ET.SubElement(group, _qn("a", "xfrm"))
    for tag in ("off", "ext", "chOff", "chExt"):
        ET.SubElement(xfrm, _qn("a", tag), {"x": "0", "y": "0"} if tag in {"off", "chOff"} else {"cx": "0", "cy": "0"})
    title_shape = body_shape = None
    if layout_tree is not None:
        for shape in layout_tree.findall("p:sp", NS):
            ph = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is None:
                continue
            kind = ph.get("type", "body")
            if kind in {"title", "ctrTitle"} and title_shape is None:
                title_shape = ET.fromstring(ET.tostring(shape))
            elif kind in {"body", "obj", "subTitle"} and body_shape is None:
                body_shape = ET.fromstring(ET.tostring(shape))
    if title_shape is not None:
        _set_shape_text(title_shape, [title], 28)
        tree.append(title_shape)
    else:
        tree.append(_plain_textbox(2, "Title", True, [title], slide_size))
    if body_shape is not None:
        _set_shape_text(body_shape, bullets, 18)
        tree.append(body_shape)
    else:
        tree.append(_plain_textbox(3, "Evidence text", False, bullets, slide_size))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _notes_xml(text):
    ET.register_namespace("p", NS["p"])
    ET.register_namespace("a", NS["a"])
    ET.register_namespace("r", NS["r"])
    root = ET.Element(_qn("p", "notes"))
    cSld = ET.SubElement(root, _qn("p", "cSld"))
    tree = ET.SubElement(cSld, _qn("p", "spTree"))
    sp = ET.SubElement(tree, _qn("p", "sp"))
    nv = ET.SubElement(sp, _qn("p", "nvSpPr"))
    ET.SubElement(nv, _qn("p", "cNvPr"), {"id": "2", "name": "Evidence notes"})
    ET.SubElement(nv, _qn("p", "cNvSpPr"))
    nvpr = ET.SubElement(nv, _qn("p", "nvPr"))
    ET.SubElement(nvpr, _qn("p", "ph"), {"type": "body", "idx": "1"})
    ET.SubElement(sp, _qn("p", "spPr"))
    tx = ET.SubElement(sp, _qn("p", "txBody"))
    ET.SubElement(tx, _qn("a", "bodyPr"))
    ET.SubElement(tx, _qn("a", "lstStyle"))
    _set_shape_text(sp, text.splitlines(), 12)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _read_json(path):
    def reject(value):
        raise ValueError("non-finite JSON number: " + value)
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), parse_constant=reject)


def _is_within(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _file_sha(path):
    return sha256(Path(path).read_bytes())


def _source_text(path):
    """Extract actual source text; never infer content from a filename or label."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        tool = shutil.which("pdftotext")
        if not tool:
            return ""
        try:
            result = subprocess.run([tool, "-layout", str(path), "-"], capture_output=True,
                                    text=True, timeout=60)
            return result.stdout if result.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(path) as archive:
                root = ET.fromstring(archive.read("word/document.xml"))
            w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            return "\n".join("".join(t.text or "" for t in p.iter(w + "t"))
                             for p in root.iter(w + "p"))
        except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError):
            return ""
    if suffix in {".html", ".htm"}:
        try:
            from html.parser import HTMLParser
            class TextHTML(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.parts = []
                    self.hidden = 0
                def handle_starttag(self, tag, attrs):
                    if tag in {"script", "style"}:
                        self.hidden += 1
                    if tag in {"p", "div", "section", "h1", "h2", "h3", "tr", "br"}:
                        self.parts.append("\n")
                def handle_endtag(self, tag):
                    if tag in {"script", "style"} and self.hidden:
                        self.hidden -= 1
                    if tag in {"p", "div", "section", "h1", "h2", "h3", "tr"}:
                        self.parts.append("\n")
                def handle_data(self, data):
                    if not self.hidden:
                        self.parts.append(data)
            parser = TextHTML()
            parser.feed(path.read_text(encoding="utf-8-sig"))
            return "".join(parser.parts)
        except (OSError, UnicodeError):
            return ""
    if suffix in TEXT_SUFFIXES:
        try:
            return path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            return ""
    return ""


def _walk_explicit(value, key="", output=None):
    """Collect existing file strings in case order, retaining their semantic key."""
    if output is None:
        output = []
    if isinstance(value, dict):
        for child_key, child in value.items():
            _walk_explicit(child, str(child_key), output)
    elif isinstance(value, list):
        for child in value:
            _walk_explicit(child, key, output)
    elif isinstance(value, str):
        suffix = Path(value).suffix.lower()
        if suffix in TEXT_SUFFIXES | IMAGE_SUFFIXES | {".pptx"}:
            output.append((key, value))
    return output


def _resolve_file(raw, roots):
    path = Path(raw).expanduser()
    attempts = [path] if path.is_absolute() else [Path(root) / path for root in roots]
    for candidate in attempts:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            pass
    return None


def _task_file_references(task_text):
    """Paths explicitly named by task text are lower priority than case paths."""
    pattern = r"(?<![\w.-])((?:/|\./|\.\./)?[\w.@()\-./\u0080-\uffff]+\.(?:pptx|pdf|docx|txt|md|csv|tsv|tex|html?|xml|png|jpe?g|gif|bmp|svg))"
    found = []
    for match in re.finditer(pattern, task_text, re.I):
        found.append(match.group(1).rstrip(".,;，。；"))
    return found


def _excluded_source(path, case_path, task_path, work, out, generated_only=False):
    path = Path(path).resolve()
    if path in {Path(case_path).resolve(), Path(task_path).resolve()}:
        return True
    if _is_within(path, work) or _is_within(path, out):
        return True
    name = path.name.lower()
    if name in {"case.json", "task.md", "resources.yaml", "resources.yml"}:
        return True
    if path.suffix.lower() in {".pptx"} | IMAGE_SUFFIXES:
        return True
    if path.stem.lower() in GENERATED_STEMS:
        return True
    if generated_only and (path.parent.name.lower() in {"output", "outputs", "work", "versions", "png"}):
        return True
    return False


def discover_inputs(case, case_path, task_path, task_text, work, out):
    """Return an ordered, auditable discovery record and selected real baseline."""
    case_path, task_path = Path(case_path).resolve(), Path(task_path).resolve()
    roots = list(dict.fromkeys([case_path.parent, task_path.parent, Path("/input")]))
    records = []
    for key, raw in _walk_explicit(case):
        resolved = _resolve_file(raw, roots)
        records.append({"origin": "case", "key": key, "raw": raw,
                        "path": str(resolved) if resolved else None,
                        "status": "found" if resolved else "missing"})
    for raw in _task_file_references(task_text):
        resolved = _resolve_file(raw, roots)
        records.append({"origin": "task", "key": "task_reference", "raw": raw,
                        "path": str(resolved) if resolved else None,
                        "status": "found" if resolved else "missing"})
    found = []
    for item in records:
        if item["path"] and item["path"] not in {x["path"] for x in found}:
            found.append(item)
    scan = []
    scan_roots = list(dict.fromkeys([case_path.parent, Path("/input")]))
    for root in scan_roots:
        if not root.is_dir() or _is_within(root, out) or _is_within(root, work):
            continue
        try:
            iterator = root.rglob("*")
            for path in iterator:
                try:
                    if not path.is_file():
                        continue
                    resolved = path.resolve()
                    if _is_within(resolved, work) or _is_within(resolved, out):
                        continue
                    if path.suffix.lower() in TEXT_SUFFIXES | IMAGE_SUFFIXES | {".pptx"}:
                        scan.append(resolved)
                except OSError:
                    continue
        except OSError:
            continue
    scan = sorted(set(scan), key=str)
    all_pptx = [Path(x["path"]) for x in found if x["path"] and x["path"].endswith(".pptx")]
    all_pptx += [p for p in scan if p.suffix.lower() == ".pptx" and p not in all_pptx]
    start_keys = re.compile(r"starting|start_.*deck|existing.*deck|input.*deck|deck.*edit|source.*deck|起始|原稿", re.I)
    template_keys = re.compile(r"template|模板|母版", re.I)
    starts = [Path(x["path"]) for x in found if x["path"] and x["path"].endswith(".pptx") and start_keys.search(x["key"])]
    templates = [Path(x["path"]) for x in found if x["path"] and x["path"].endswith(".pptx") and template_keys.search(x["key"])]
    starting_mode = bool(starts) or bool(re.search(
        r"starting\s+deck|existing\s+deck|(?:edit|adapt|revise)\s+(?:this|the|existing|provided)\s+(?:deck|presentation)|起始\s*(?:deck|演示)|原\s*(?:deck|演示)|局部(?:修复|编辑)|(?:编辑|修改|修订|适配|修复)(?:此|该|现有|给定|提供|原|的){0,3}\s*(?:PPT|演示文稿|幻灯片|deck)|在.{0,12}(?:PPT|deck|演示文稿).{0,8}(?:上|中|内).{0,4}(?:修改|编辑)",
        task_text, re.I))
    baseline = None
    if starting_mode:
        if starts:
            baseline = starts[0]
        else:
            named = [p for p in all_pptx if re.search(r"start|existing|origin|起始|原稿", p.name, re.I)]
            if named:
                baseline = named[0]
            elif len(all_pptx) == 1:
                baseline = all_pptx[0]
    else:
        if templates:
            baseline = templates[0]
        else:
            named = [p for p in all_pptx if re.search(r"template|模板", p.name, re.I)]
            baseline = (named or all_pptx or [None])[0]
    if baseline is not None:
        baseline = baseline.resolve()
    # Case references always precede task references; directory scans are only a fallback.
    explicit_source_items = [x for x in found if x["path"] and Path(x["path"]).suffix.lower() in TEXT_SUFFIXES]
    source_paths = []
    for item in explicit_source_items:
        path = Path(item["path"])
        if not _excluded_source(path, case_path, task_path, work, out) and path not in source_paths:
            source_paths.append(path)
    if not source_paths:
        for path in scan:
            if (path.suffix.lower() in TEXT_SUFFIXES and
                    not _excluded_source(path, case_path, task_path, work, out, generated_only=True)):
                source_paths.append(path)
    image_paths = []
    for item in found:
        if item["path"] and Path(item["path"]).suffix.lower() in IMAGE_SUFFIXES:
            path = Path(item["path"])
            if not _is_within(path, work) and not _is_within(path, out) and path not in image_paths:
                image_paths.append(path)
    discovery = {"baseline": str(baseline) if baseline else None,
                 "mode": "local_edit" if starting_mode else "template_generation",
                 "references": records,
                 "source_paths_in_priority_order": [str(p) for p in source_paths],
                 "image_paths": [str(p) for p in image_paths],
                 "scan_candidates": [str(p) for p in scan],
                 "exclusions": ["case.json", "task.md", "work/", "output/", "known generated artifacts"]}
    return baseline, starting_mode, source_paths, image_paths, discovery


def _case_number(case, names):
    if isinstance(case, dict):
        for key, value in case.items():
            if str(key).lower() in names and isinstance(value, (int, float)) and not isinstance(value, bool):
                return value
        for value in case.values():
            found = _case_number(value, names)
            if found is not None:
                return found
    elif isinstance(case, list):
        for value in case:
            found = _case_number(value, names)
            if found is not None:
                return found
    return None


def _structural_task_authorization(task_text):
    """Parse affirmative slide-specific add/delete commands and exact targets only."""
    delete, add_after = set(), set()
    append = False

    def authorized(match):
        """Reject a command negated anywhere in its immediately preceding clause."""
        prefix = task_text[:match.start()]
        clause = re.split(r"[.!?。！？;；]", prefix)[-1]
        return not re.search(
            r"\b(?:do\s+not|don't|never|must\s+not|should\s+not|shall\s+not|cannot|can't|avoid)\b[^.!?;；]*$|"
            r"(?:不要|不得|禁止|请勿|不能|不可)[^。！？;；]*$", clause, re.I)

    delete_patterns = [
        # The object "slide(s)/page(s)" is mandatory: "remove 2 from analysis"
        # is not authorization to delete presentation slide 2.
        r"\b(?:delete|remove|drop)\s+(?:the\s+)?(?:slides?|pages?)\s*(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?",
        r"(?:删除|移除|删掉)\s*第?\s*(\d{1,2})\s*页",
    ]
    for pattern in delete_patterns:
        for match in re.finditer(pattern, task_text, re.I):
            if not authorized(match):
                continue
            first = int(match.group(1))
            last = int(match.group(2)) if match.lastindex and match.lastindex >= 2 and match.group(2) else first
            if 1 <= first <= last <= 60:
                delete.update(range(first, last + 1))
    for match in re.finditer(
            r"\b(?:delete|remove|drop)\s+(?:slides?|pages?)\s+((?:\d{1,2}\s*(?:,|and|&|or|和|、)?\s*)+)",
            task_text, re.I):
        if authorized(match):
            delete.update(int(x) for x in re.findall(r"\d{1,2}", match.group(1)))
    add_patterns = [
        r"\b(?:add|insert)\s+(?:(?:a|one|new)\s+)*(?:slide|page)\s+(?:after|following)\s+(?:slide|page)?\s*(\d{1,2})",
        r"(?:在)?第\s*(\d{1,2})\s*页后(?:新增|添加|插入)",
        r"第\s*(\d{1,2})\s*页之后(?:新增|添加|插入)",
    ]
    for pattern in add_patterns:
        for match in re.finditer(pattern, task_text, re.I):
            if not authorized(match):
                continue
            value = int(match.group(1))
            if 0 <= value <= 60:
                add_after.add(value)
    for match in re.finditer(
            r"\bappend\s+(?:(?:a|one|new)\s+)*(?:slide|page)\b|"
            r"\b(?:add|insert)\s+(?:(?:a|one|new)\s+)*(?:slide|page)\s+(?:at|to)\s+the\s+end\b|"
            r"(?:末尾|最后)(?:新增|添加|插入)(?:一|1)?页", task_text, re.I):
        if authorized(match):
            append = True
    return {"delete_slides": sorted(delete), "add_after_slides": sorted(add_after),
            "append_slide": append,
            "rule": "Only affirmative, slide-specific add/delete verbs and separately parsed exact targets authorize structural edits; negated or ambiguous commands are ignored."}


def _authorize_structural_edits(edits, task_info):
    """Drop unauthorized/ambiguous structural operations while retaining safe local replacements."""
    authorization = task_info.get("structural_authorization", {})
    safe, rejected = [], []
    for edit in edits:
        op = edit.get("op", "replace")
        if op == "replace":
            safe.append(edit)
            continue
        allowed = False
        target = None
        if op == "delete":
            target = edit.get("slide")
            allowed = isinstance(target, int) and not isinstance(target, bool) and target in authorization.get("delete_slides", [])
        elif op == "add_after":
            raw = edit.get("after", edit.get("slide"))
            try:
                target = int(raw)
                allowed = str(target) == str(raw).strip() and target in authorization.get("add_after_slides", [])
            except (TypeError, ValueError):
                allowed = False
        elif op == "add":
            # Append is unambiguous only when the edit itself supplies no competing position.
            allowed = authorization.get("append_slide", False) and "after" not in edit and "slide" not in edit
        if allowed:
            safe.append(edit)
        else:
            rejected.append({"op": op, "slide": edit.get("slide"), "after": edit.get("after"),
                             "reason": "No separate explicit task authorization for this structural operation/target; operation skipped."})
    return safe, rejected


def infer_task(case, task_text, starting_count=None):
    uncertainties = []
    count = _case_number(case, {"slide_count", "num_slides", "page_count", "slides_count", "exact_slides"})
    patterns = [
        r"(?:exactly|exact|total\s+of|strictly)\s*[:：]?\s*(\d{1,2})\s*(?:slides?|pages?)",
        r"(\d{1,2})\s*(?:slides?|pages?)\s*(?:total|exactly|only)?",
        r"(\d{1,2})\s*[-–]\s*(?:slide|page)\s+(?:presentation|deck)",
        r"(?:slide[_ ]count|number\s+of\s+slides)\s*[:：=]?\s*(\d{1,2})",
        r"(?:共|严格|恰好|页数(?:为|是)?|总页数)\s*[:：]?\s*(\d{1,2})\s*页",
        r"(\d{1,2})\s*页(?:的)?(?:学术|科研|演示|幻灯片|PPT|总|，|。|$|[（(])",
    ]
    task_counts = []
    for pattern in patterns:
        for match in re.finditer(pattern, task_text, re.I | re.M):
            value = int(match.group(1))
            if value not in task_counts:
                task_counts.append(value)
    if count is None and task_counts:
        count = task_counts[0]
    if len(task_counts) > 1:
        uncertainties.append("Multiple slide counts occur in task text; case value or first explicit count was used: %r" % task_counts)
    if count is None and starting_count:
        count = starting_count
        uncertainties.append("No new slide count was stated; preserved starting-deck count %d" % count)
    if count is None:
        count = 8
        uncertainties.append("Slide count was not stated; provisional eight-slide draft requires confirmation")
    if isinstance(count, float) and not count.is_integer():
        raise ValueError("slide count must be an integer, got %r" % count)
    count = int(count)
    if not 1 <= count <= 60:
        raise ValueError("required slide count %d is outside supported 1-60" % count)
    minutes = _case_number(case, {"minutes", "duration_minutes", "time_minutes", "presentation_minutes"})
    if minutes is None:
        match = re.search(r"(\d{1,3}(?:\.\d+)?)\s*(?:minutes?|mins?|分钟)(?!\s*(?:per|每))", task_text, re.I)
        minutes = float(match.group(1)) if match else None
    minutes = float(minutes) if minutes else 10.0
    if not minutes > 0:
        raise ValueError("presentation duration must be positive")
    qa = 0.0
    qa_match = re.search(r"(?:Q\s*&\s*A|questions?|问答|提问)\D{0,12}(\d{1,2}(?:\.\d+)?)\s*(?:minutes?|mins?|分钟)", task_text, re.I)
    if qa_match:
        qa = min(float(qa_match.group(1)), minutes)
    audience = None
    for key in ("audience", "target_audience", "受众"):
        if isinstance(case.get(key), str):
            audience = case[key]
            break
    if not audience:
        match = re.search(r"(?:audience|面向|受众)\s*[:：为是]?\s*([^\n.;。；]{2,100})", task_text, re.I)
        audience = match.group(1).strip() if match else "unspecified; inspect task"
    targets = set()
    for match in re.finditer(r"(?:slides?|pages?|第)\s*(\d{1,2})(?:\s*[-–—~至到]\s*(\d{1,2}))?", task_text, re.I):
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        if 1 <= first <= 60 and 1 <= last <= 60 and first <= last:
            targets.update(range(first, last + 1))
    for match in re.finditer(r"第\s*(\d{1,2})\s*页", task_text):
        targets.add(int(match.group(1)))
    for match in re.finditer(r"(?:slides?|pages?)\s+((?:\d{1,2}\s*(?:,|and|&|or|和|、)?\s*)+)", task_text, re.I):
        targets.update(int(x) for x in re.findall(r"\d{1,2}", match.group(1)))
    for match in re.finditer(r"(?:first\s+(\d{1,2})\s+slides?|前\s*(\d{1,2})\s*页)", task_text, re.I):
        targets.update(range(1, int(match.group(1) or match.group(2)) + 1))
    targets = {x for x in targets if 1 <= x <= 60}
    return {"slide_count": count, "duration_minutes": minutes, "qa_minutes": qa,
            "audience": audience, "target_slides": sorted(targets),
            "structural_authorization": _structural_task_authorization(task_text),
            "uncertainties": uncertainties}


def _kind(text):
    if re.search(r"\b(limit|limited|limitation|caveat|future work|however|cannot|uncertain)\b|限制|局限|不确定|未来工作|未能", text, re.I):
        return "limitation"
    if re.search(r"\b(method|approach|protocol|experiment|model|dataset|procedure|we use|we propose)\b|方法|实验|模型|数据集|步骤|本文提出", text, re.I):
        return "method"
    if re.search(r"\b(result|increase|decrease|improve|significant|accuracy|observed|measured|show(?:s|ed)?)\b|结果|提高|降低|显著|测得|表明|观察到", text, re.I):
        return "result"
    if re.search(r"\b(question|gap|challenge|aim|objective|hypothesis|problem)\b|问题|缺口|挑战|目标|假设|动机", text, re.I):
        return "question"
    if re.search(r"\b(conclusion|conclude|in summary|overall|therefore)\b|结论|综上|总之", text, re.I):
        return "conclusion"
    return "background"


def _evidence_units(sources):
    units = []
    for source, text in sources:
        for page_number, page in enumerate(text.split("\f"), 1):
            page = page.strip()
            if not page:
                continue
            section = ""
            blocks = []
            for line in page.splitlines():
                clean = re.sub(r"\s+", " ", line).strip()
                if not clean:
                    continue
                if len(clean) < 120 and (re.match(r"^(?:#{1,6}\s+|\d+(?:\.\d+)*\s+\D|[A-Z][A-Z ]{3,}$)", clean) or
                                         re.match(r"^(?:摘要|引言|背景|方法|结果|讨论|结论|限制)\s*$", clean)):
                    section = clean.lstrip("# ").strip()
                blocks.append(clean)
            joined = "\n".join(blocks)
            # Newlines and sentence punctuation both work for Chinese and English.
            pieces = re.split(r"(?<!\bFig\.)(?<!\bFigs\.)(?<!\bTable\.)(?<=[.!?。！？])\s+|\n+|(?<=[。！？])(?=\S)",
                              joined, flags=re.I)
            for piece in pieces:
                sentence = re.sub(r"\s+", " ", piece).strip()
                if not 12 <= len(sentence) <= 1200:
                    continue
                units.append({"evidence_id": "E%04d" % (len(units) + 1),
                              "source_file": str(source), "source_sha256": _file_sha(source),
                              "pdf_page": page_number if str(source).lower().endswith(".pdf") else None,
                              "source_page_sequence": page_number, "section": section or None,
                              "verbatim_excerpt": sentence, "kind": _kind(sentence),
                              "confidence": "extracted_text", "uncertainty": "Layout, figure identity and context require review."})
    return units


def _role_sequence(count):
    if count == 1:
        return ["takeaway"]
    if count == 2:
        return ["opening", "takeaway"]
    if count == 3:
        return ["question", "evidence", "takeaway"]
    if count == 4:
        return ["opening", "method", "evidence", "takeaway"]
    if count == 5:
        return ["opening", "question", "method", "evidence", "takeaway"]
    roles = ["opening", "question"]
    roles += ["method"] if count >= 5 else []
    roles += ["evidence"] * max(1, count - len(roles) - 2)
    roles += ["limitations", "takeaway"]
    return roles[:count]


def _short_title(text, limit=52):
    """Make a modest extractive title; the untouched sentence stays in the ledger."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    # Prefer a complete leading clause when it is substantial enough to stand alone.
    clause = re.split(r"\s*(?:;|；|。|\?\s|\!\s|！|！)\s*", text, maxsplit=1)[0].strip()
    if limit // 2 <= len(clause) <= limit:
        return clause.rstrip(" ,;，；.。")
    clipped = text[:limit]
    boundaries = [clipped.rfind(mark) for mark in ("; ", "；", "，", ", ", " — ", " – ", " ")]
    cut = max(boundaries)
    if cut >= limit // 2:
        clipped = clipped[:cut]
    clipped = clipped.rstrip(" ,;，；")
    # Do not leave a dangling function word merely because it crossed the byte limit.
    clipped = re.sub(r"\s+(?:and|or|the|a|an|with|of|to|for|in|on|by)$", "", clipped, flags=re.I)
    return clipped + "…"


def _slide_bullet(text, limit=220):
    """Bound extractive density without altering the full evidence excerpt."""
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) <= limit:
        return text
    clipped = text[:limit]
    boundaries = [clipped.rfind(mark) for mark in (". ", "; ", "；", "，", ", ", " ")]
    cut = max(boundaries)
    if cut >= int(limit * 0.55):
        clipped = clipped[:cut]
    return clipped.rstrip(" ,;，；") + "…"


def _seconds(count, minutes):
    total = int(round(minutes * 60))
    base, extra = divmod(total, count)
    return [base + (1 if i < extra else 0) for i in range(count)]


def _figure_refs(text):
    refs = re.findall(r"\b(?:Fig(?:ure)?\.?|Table)\s*[S]?\d+(?:[A-Za-z]|[.-]\d+)?|图\s*[S]?\d+(?:[-–]\d+)?|表\s*[S]?\d+(?:[-–]\d+)?", text, re.I)
    return list(dict.fromkeys(refs))


def _refresh_completion_gates(record):
    """A scientific final needs curated claims and identified visuals, not merely a rendered file."""
    record.setdefault("claim_curation_required", True)
    record.setdefault("claim_curated", False)
    figures = [f for f in record.get("figures", []) if isinstance(f, dict) and
               f.get("path") and str(f.get("label", "")).strip() and str(f.get("source", "")).strip()]
    required = bool(record.get("source_figure_table"))
    record["figure_required"] = required
    record["identified_visual_inserted"] = bool(figures)
    record["figure_completion_status"] = (
        "identified_visual_inserted_pending_scientific_visual_review" if figures else
        "incomplete_missing_identified_visual" if required else "no_figure_required"
    )
    # This flag is intentionally never set by automatic planning or a text edit alone.
    record["scientific_final_ready"] = False
    return record


def _completion_gate(records):
    pending_claims = [r.get("slide") for r in records if not r.get("claim_curated", False)]
    missing_visuals = [r.get("slide") for r in records
                       if r.get("figure_required") and not r.get("identified_visual_inserted")]
    return {"ready": False, "claim_level_curated_edits_required": True,
            "pending_claim_curation_slides": pending_claims,
            "figure_required_incomplete_slides": missing_visuals,
            "agent_scientific_and_rendered_page_review_required": True}


def _claim_candidate(candidates, role):
    """Prefer a concise, checkable primary sentence over a dense multi-clause paragraph."""
    def rank(unit):
        text = unit.get("verbatim_excerpt", "")
        density = 0 if 30 <= len(text) <= 180 else 1
        quantitative = bool(re.search(r"\d", text))
        figure = bool(_figure_refs(text))
        evidence_bonus = -1 if role == "evidence" and (quantitative or figure) else 0
        return density, evidence_bonus, abs(len(text) - 110), unit["evidence_id"]
    return min(candidates, key=rank) if candidates else None


def _evidence_locator(unit):
    location = "page-sequence %s" % unit["source_page_sequence"]
    if unit["pdf_page"] is not None:
        location = "PDF page %s" % unit["pdf_page"]
    if unit.get("section"):
        location += ", section " + unit["section"]
    return {"evidence_id": unit["evidence_id"], "source_file": unit["source_file"],
            "source_sha256": unit["source_sha256"], "location": location,
            "verbatim_excerpt": unit["verbatim_excerpt"]}


def plan_from_sources(units, count, task_info):
    roles = _role_sequence(count)
    timing = _seconds(count, max(0.0, task_info["duration_minutes"] - task_info["qa_minutes"]))
    used = set()
    cursor = 0
    records = []
    desired = {"opening": {"background", "question"}, "question": {"question", "background"},
               "method": {"method"}, "evidence": {"result", "method"},
               "limitations": {"limitation"}, "takeaway": {"conclusion", "result", "limitation"}}
    for index, role in enumerate(roles):
        chosen = None
        if role == "takeaway" and "evidence" not in roles:
            chosen = _claim_candidate([u for u in units if u["evidence_id"] not in used and
                                       u["kind"] in {"conclusion", "result"}], role)
        elif role == "takeaway" and "limitations" not in roles:
            chosen = _claim_candidate([u for u in units if u["evidence_id"] not in used and
                                       u["kind"] == "limitation"], role)
        if chosen is None:
            chosen = _claim_candidate([u for u in units if u["evidence_id"] not in used and
                                       u["kind"] in desired.get(role, set())], role)
        if chosen is None:
            while cursor < len(units) and units[cursor]["evidence_id"] in used:
                cursor += 1
            if cursor < len(units):
                chosen = units[cursor]
        if chosen is None and units:
            # Short sources still yield useful pages: reuse a clearly identified excerpt rather than emit an empty page.
            chosen = next((u for u in units if u["kind"] in desired.get(role, set())), units[index % len(units)])
        selected = []
        if chosen is not None:
            selected.append(chosen)
            used.add(chosen["evidence_id"])
            start = units.index(chosen)
            remaining_roles = count - index - 1
            available_support = max(0, len(units) - len(used) - remaining_roles)
            support_limit = min(3, available_support)
            if role == "takeaway" and "limitations" not in roles:
                support_limit = max(1, support_limit)  # preserve the evidence boundary in compressed decks
            opening_support = {"background"}
            if "question" not in roles:
                opening_support.add("question")
            if "method" not in roles:
                opening_support.add("method")
            allowed_support = {"opening": opening_support, "question": {"question", "background"},
                               "method": {"method"}, "evidence": {"result", "method"},
                               "limitations": {"limitation"}, "takeaway": {"conclusion", "result", "limitation"}}
            for candidate in units[start + 1:]:
                if len(selected) > support_limit:
                    break
                if candidate["evidence_id"] in used or candidate["source_file"] != chosen["source_file"]:
                    continue
                if candidate["kind"] not in allowed_support.get(role, set()):
                    continue
                if candidate["kind"] == "limitation" and role not in {"limitations", "takeaway"}:
                    continue
                selected.append(candidate)
                used.add(candidate["evidence_id"])
        if selected:
            claim = selected[0]["verbatim_excerpt"]
            bullets = [_slide_bullet(u["verbatim_excerpt"]) for u in selected[1:]]
            evidence = [_evidence_locator(u) for u in selected]
            figure_refs = _figure_refs(" ".join([claim] + bullets))
            uncertainty = "Extractive draft; verify claim scope, numbers, figure identity and context against the source."
        else:
            claim = "Source material unavailable"
            bullets = ["No readable scientific source was extracted; this page cannot be scientifically completed."]
            evidence, figure_refs = [], []
            uncertainty = "Missing or unreadable source text; no scientific claim is asserted."
        next_role = roles[index + 1] if index + 1 < count else "discussion or questions"
        notes = ("Purpose: %s for %s.\nTransition: Move from this page's claim to %s; do not read the slide verbatim.\n"
                 "Evidence: %s. See evidence_map.json for exact excerpts and locators.\n"
                 "Uncertainty: %s\nSuggested time: %d seconds.") % (
                     role, task_info["audience"], next_role,
                     ", ".join(x["evidence_id"] for x in evidence) or "unmapped",
                     uncertainty, timing[index])
        record = {"slide": index + 1, "slide_id": "S%02d" % (index + 1),
                  "narrative_role": role, "audience_purpose": task_info["audience"],
                  "one_sentence_claim": claim, "title": _short_title(claim),
                  "on_slide_text": bullets, "seconds": timing[index], "evidence_ids": [u["evidence_id"] for u in selected],
                  "evidence": evidence, "source_figure_table": figure_refs,
                  "speaker_notes": notes, "speaker_intent": "Explain the claim and its boundary, then make the recorded transition.",
                  "uncertainty": uncertainty + " Automatic abbreviated title requires claim-level curation before a scientific final.",
                  "acceptance_check": "One curated claim; exact source wording/numbers; all cited evidence and identified required figures inserted and verified; rendered page readable."}
        records.append(_refresh_completion_gates(record))
    return records


def _load_parts(path):
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}


def _save_parts(path, parts):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(parts):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, parts[name])


def _rels_root(parts, part):
    name = rels_name(part)
    if name in parts:
        return ET.fromstring(parts[name])
    return ET.Element("{%s}Relationships" % REL_NS)


def _store_rels(parts, part, root):
    ET.register_namespace("", REL_NS)
    parts[rels_name(part)] = ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _new_rid(root, prefix="rId"):
    used = {node.get("Id") for node in root}
    number = 1
    while prefix + str(number) in used:
        number += 1
    return prefix + str(number)


def _add_rel(root, rid, kind, target):
    ET.SubElement(root, "{%s}Relationship" % REL_NS,
                  {"Id": rid, "Type": kind, "Target": target})


def _content_types(parts):
    root = ET.fromstring(parts["[Content_Types].xml"])
    return root


def _add_override(types, part, content_type):
    name = "/" + part.lstrip("/")
    if not any(node.get("PartName") == name for node in types):
        ET.SubElement(types, "{%s}Override" % CT_NS, {"PartName": name, "ContentType": content_type})


def _add_default(types, extension, content_type):
    if not any(local(node.tag) == "Default" and node.get("Extension", "").lower() == extension.lower() for node in types):
        ET.SubElement(types, "{%s}Default" % CT_NS, {"Extension": extension, "ContentType": content_type})


def _store_types(parts, types):
    ET.register_namespace("", CT_NS)
    parts["[Content_Types].xml"] = ET.tostring(types, encoding="utf-8", xml_declaration=True)


def _slide_size(parts):
    root = ET.fromstring(parts["ppt/presentation.xml"])
    size = root.find("p:sldSz", NS)
    if size is None:
        raise ValueError("baseline presentation has no slide size")
    return int(size.get("cx")), int(size.get("cy"))


def _presentation_slides(parts):
    root = ET.fromstring(parts["ppt/presentation.xml"])
    rels = _rels_root(parts, "ppt/presentation.xml")
    relmap = {r.get("Id"): r for r in rels}
    slides = []
    for node in root.findall("p:sldIdLst/p:sldId", NS):
        rel = relmap.get(node.get(RID))
        if rel is not None:
            slides.append(resolve_target("ppt/presentation.xml", rel.get("Target", "")))
    return slides


def _layout_candidates(parts):
    layouts = []
    for name in sorted(parts):
        if not re.fullmatch(r"ppt/slideLayouts/[^/]+\.xml", name):
            continue
        root = ET.fromstring(parts[name])
        placeholders = [placeholder(shape) for shape in root.findall("p:cSld/p:spTree/p:sp", NS)]
        placeholders = [p for p in placeholders if p]
        layouts.append((name, root, placeholders))
    if not layouts:
        raise ValueError("real baseline has no slide layout")
    return layouts


def _choose_layout(parts, role, index):
    candidates = _layout_candidates(parts)
    def score(item):
        name, root, phs = item
        types = {p["type"] for p in phs}
        kind = root.get("type", "")
        value = 0
        if role == "opening":
            value += 8 if types & {"ctrTitle", "title"} else 0
            value += 4 if "subTitle" in types else 0
            value += 3 if kind in {"title", "ctrTitle"} else 0
            value -= 2 if "body" in types else 0
        else:
            value += 6 if types & {"body", "obj", "subTitle"} else 0
            value += 3 if types & {"title", "ctrTitle"} else 0
            value += 2 if kind in {"titleAndBody", "twoObj", "obj", "pic"} else 0
        # Stable rotation avoids forcing every content page into one unsuitable layout.
        return value, -((index + candidates.index(item)) % max(1, len(candidates)))
    return max(candidates, key=score)[0]


def _clone(element):
    return ET.fromstring(ET.tostring(element))


def _set_shape_text(shape, lines, size=None):
    """Replace only text paragraphs, retaining shape geometry and text inheritance."""
    tx = shape.find("p:txBody", NS)
    if tx is None:
        return
    old_paragraphs = list(tx.findall("a:p", NS))
    ppr = old_paragraphs[0].find("a:pPr", NS) if old_paragraphs else None
    rpr = old_paragraphs[0].find("a:r/a:rPr", NS) if old_paragraphs else None
    for paragraph in old_paragraphs:
        tx.remove(paragraph)
    for line in lines or [""]:
        paragraph = ET.SubElement(tx, _qn("a", "p"))
        if ppr is not None:
            paragraph.append(_clone(ppr))
        run = ET.SubElement(paragraph, _qn("a", "r"))
        props = _clone(rpr) if rpr is not None else ET.Element(_qn("a", "rPr"))
        if size is not None:
            props.set("sz", str(int(size * 100)))
        if not props.attrib and len(props) == 0 and rpr is None:
            # No direct run formatting: font/size/color come from layout/master/theme.
            pass
        run.append(props)
        text = ET.SubElement(run, _qn("a", "t"))
        text.text = str(line)


def _plain_textbox(shape_id, name, title, lines, slide_size):
    width, height = slide_size
    sp = ET.Element(_qn("p", "sp"))
    nv = ET.SubElement(sp, _qn("p", "nvSpPr"))
    ET.SubElement(nv, _qn("p", "cNvPr"), {"id": str(shape_id), "name": name})
    ET.SubElement(nv, _qn("p", "cNvSpPr"))
    ET.SubElement(nv, _qn("p", "nvPr"))
    sppr = ET.SubElement(sp, _qn("p", "spPr"))
    xfrm = ET.SubElement(sppr, _qn("a", "xfrm"))
    box = ((int(width*.06), int(height*.05), int(width*.88), int(height*.14)) if title else
           (int(width*.07), int(height*.25), int(width*.86), int(height*.58)))
    ET.SubElement(xfrm, _qn("a", "off"), {"x": str(box[0]), "y": str(box[1])})
    ET.SubElement(xfrm, _qn("a", "ext"), {"cx": str(box[2]), "cy": str(box[3])})
    tx = ET.SubElement(sp, _qn("p", "txBody"))
    ET.SubElement(tx, _qn("a", "bodyPr"), {"wrap": "square"})
    ET.SubElement(tx, _qn("a", "lstStyle"))
    _set_shape_text(sp, lines, 28 if title else 18)
    return sp


def _slide_xml(layout_xml, title, bullets, slide_size, role="evidence"):
    ET.register_namespace("p", NS["p"])
    ET.register_namespace("a", NS["a"])
    ET.register_namespace("r", NS["r"])
    layout = ET.fromstring(layout_xml)
    layout_tree = layout.find("p:cSld/p:spTree", NS)
    root = ET.Element(_qn("p", "sld"))
    cSld = ET.SubElement(root, _qn("p", "cSld"))
    tree = ET.SubElement(cSld, _qn("p", "spTree"))
    ET.SubElement(tree, _qn("p", "nvGrpSpPr"))
    group = ET.SubElement(tree, _qn("p", "grpSpPr"))
    xfrm = ET.SubElement(group, _qn("a", "xfrm"))
    for tag in ("off", "ext", "chOff", "chExt"):
        ET.SubElement(xfrm, _qn("a", tag), {"x": "0", "y": "0"} if tag in {"off", "chOff"} else {"cx": "0", "cy": "0"})
    title_shape = body_shape = None
    if layout_tree is not None:
        for shape in layout_tree.findall("p:sp", NS):
            ph = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
            if ph is None:
                continue
            kind = ph.get("type", "body")
            if kind in {"title", "ctrTitle"} and title_shape is None:
                title_shape = _clone(shape)
            elif kind in {"body", "obj", "subTitle"} and body_shape is None:
                body_shape = _clone(shape)
    if title_shape is not None:
        _set_shape_text(title_shape, [title])
        tree.append(title_shape)
    else:
        tree.append(_plain_textbox(2, "Title fallback", True, [title], slide_size))
    if body_shape is not None:
        _set_shape_text(body_shape, bullets)
        tree.append(body_shape)
    else:
        tree.append(_plain_textbox(3, "Evidence text fallback", False, bullets, slide_size))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _notes_xml(text):
    ET.register_namespace("p", NS["p"])
    ET.register_namespace("a", NS["a"])
    root = ET.Element(_qn("p", "notes"))
    cSld = ET.SubElement(root, _qn("p", "cSld"))
    tree = ET.SubElement(cSld, _qn("p", "spTree"))
    ET.SubElement(tree, _qn("p", "nvGrpSpPr"))
    ET.SubElement(tree, _qn("p", "grpSpPr"))
    sp = ET.SubElement(tree, _qn("p", "sp"))
    nv = ET.SubElement(sp, _qn("p", "nvSpPr"))
    ET.SubElement(nv, _qn("p", "cNvPr"), {"id": "2", "name": "Evidence and transition notes"})
    ET.SubElement(nv, _qn("p", "cNvSpPr"))
    nvpr = ET.SubElement(nv, _qn("p", "nvPr"))
    ET.SubElement(nvpr, _qn("p", "ph"), {"type": "body", "idx": "1"})
    ET.SubElement(sp, _qn("p", "spPr"))
    tx = ET.SubElement(sp, _qn("p", "txBody"))
    ET.SubElement(tx, _qn("a", "bodyPr"))
    ET.SubElement(tx, _qn("a", "lstStyle"))
    _set_shape_text(sp, text.splitlines(), 12)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _notes_master_target(parts):
    for name in sorted(parts):
        if re.fullmatch(r"ppt/notesMasters/[^/]+\.xml", name):
            return name
    return None


def _ensure_notes(parts, slide_name, text):
    rels = _rels_root(parts, slide_name)
    notes_rels = [r for r in rels if r.get("Type", "").endswith("/notesSlide")]
    if notes_rels:
        note_name = resolve_target(slide_name, notes_rels[0].get("Target", ""))
        root = ET.fromstring(parts[note_name])
        bodies = [s for s in root.findall(".//p:sp", NS) if (placeholder(s) or {}).get("type") == "body"]
        if bodies:
            _set_shape_text(bodies[0], text.splitlines())
        else:
            # Replace malformed/body-less notes with a minimal editable notes body.
            parts[note_name] = _notes_xml(text)
            _store_rels(parts, slide_name, rels)
            return note_name
        parts[note_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        _store_rels(parts, slide_name, rels)
        return note_name
    existing = {int(re.search(r"notesSlide(\d+)\.xml$", n).group(1)) for n in parts
                if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)}
    number = max(existing or {0}) + 1
    note_name = "ppt/notesSlides/notesSlide%d.xml" % number
    parts[note_name] = _notes_xml(text)
    rid = _new_rid(rels)
    _add_rel(rels, rid, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide",
             "../notesSlides/notesSlide%d.xml" % number)
    _store_rels(parts, slide_name, rels)
    note_rels = ET.Element("{%s}Relationships" % REL_NS)
    _add_rel(note_rels, "rId1", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide",
             "../slides/" + Path(slide_name).name)
    master = _notes_master_target(parts)
    if master:
        _add_rel(note_rels, "rId2", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster",
                 "../notesMasters/" + Path(master).name)
    _store_rels(parts, note_name, note_rels)
    types = _content_types(parts)
    _add_override(types, note_name, "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml")
    _store_types(parts, types)
    return note_name


def _remove_existing_slides(parts):
    presentation_name = "ppt/presentation.xml"
    root = ET.fromstring(parts[presentation_name])
    rels = _rels_root(parts, presentation_name)
    old_slides = _presentation_slides(parts)
    relmap = {r.get("Id"): r for r in rels}
    slide_list = root.find("p:sldIdLst", NS)
    if slide_list is not None:
        for node in list(slide_list):
            rel = relmap.get(node.get(RID))
            if rel is not None:
                rels.remove(rel)
            slide_list.remove(node)
    for rel in list(rels):
        if rel.get("Type") == SLIDE_REL:
            rels.remove(rel)
    for slide in old_slides:
        notes = [r for r in _rels_root(parts, slide) if r.get("Type", "").endswith("/notesSlide")]
        for rel in notes:
            note = resolve_target(slide, rel.get("Target", ""))
            parts.pop(note, None)
            parts.pop(rels_name(note), None)
        parts.pop(slide, None)
        parts.pop(rels_name(slide), None)
    types = _content_types(parts)
    for node in list(types):
        if local(node.tag) == "Override" and re.match(r"^/ppt/(?:slides|notesSlides)/", node.get("PartName", "")):
            types.remove(node)
    _store_types(parts, types)
    ET.register_namespace("p", NS["p"])
    ET.register_namespace("r", NS["r"])
    parts[presentation_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    _store_rels(parts, presentation_name, rels)


def _next_part_number(parts, pattern):
    numbers = []
    for name in parts:
        match = re.fullmatch(pattern, name)
        if match:
            numbers.append(int(match.group(1)))
    return max(numbers or [0]) + 1


def _append_generated_slide(parts, record, position=None):
    presentation_name = "ppt/presentation.xml"
    root = ET.fromstring(parts[presentation_name])
    rels = _rels_root(parts, presentation_name)
    slide_list = root.find("p:sldIdLst", NS)
    if slide_list is None:
        slide_list = ET.Element(_qn("p", "sldIdLst"))
        root.insert(0, slide_list)
    number = _next_part_number(parts, r"ppt/slides/slide(\d+)\.xml")
    slide_name = "ppt/slides/slide%d.xml" % number
    layout = _choose_layout(parts, record.get("narrative_role", "evidence"), number)
    parts[slide_name] = _slide_xml(parts[layout], record["title"], record.get("on_slide_text", []),
                                   _slide_size(parts), record.get("narrative_role", "evidence"))
    rid = _new_rid(rels)
    _add_rel(rels, rid, SLIDE_REL, "slides/slide%d.xml" % number)
    used_ids = {int(node.get("id")) for node in slide_list if (node.get("id") or "").isdigit()}
    slide_id = max(256, max(used_ids or {255}) + 1)
    node = ET.Element(_qn("p", "sldId"), {"id": str(slide_id), RID: rid})
    if position is None or position >= len(slide_list):
        slide_list.append(node)
    else:
        slide_list.insert(max(0, position), node)
    slide_rels = ET.Element("{%s}Relationships" % REL_NS)
    _add_rel(slide_rels, "rId1", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout",
             "../slideLayouts/" + Path(layout).name)
    _store_rels(parts, slide_name, slide_rels)
    types = _content_types(parts)
    _add_override(types, slide_name, "application/vnd.openxmlformats-officedocument.presentationml.slide+xml")
    _store_types(parts, types)
    _ensure_notes(parts, slide_name, record["speaker_notes"])
    ET.register_namespace("p", NS["p"])
    ET.register_namespace("r", NS["r"])
    parts[presentation_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    _store_rels(parts, presentation_name, rels)
    record["layout_part"] = layout
    return slide_name


def _build_deck(baseline, output, records, work):
    """Create slides only from the actual template package and its real layouts."""
    parts = _load_parts(baseline)
    _remove_existing_slides(parts)
    for record in records:
        _append_generated_slide(parts, record)
    _save_parts(output, parts)


def _shape_by_role(root, roles):
    for shape in root.findall("p:cSld/p:spTree/p:sp", NS):
        ph = placeholder(shape)
        if ph and ph["type"] in roles:
            return shape
    return None


def _next_shape_id(root):
    ids = []
    for node in root.findall(".//p:cNvPr", NS):
        try:
            ids.append(int(node.get("id")))
        except (TypeError, ValueError):
            pass
    return max(ids or [1]) + 1


def _format_edit_notes(edit, record):
    notes = edit.get("notes", edit.get("speaker_notes"))
    if isinstance(notes, str) and notes.strip():
        return notes.strip()
    if isinstance(notes, dict):
        transition = notes.get("transition", "Connect this page to the next claim without reading bullets verbatim.")
        evidence = notes.get("evidence_ids", edit.get("evidence_ids", record.get("evidence_ids", [])))
        uncertainty = notes.get("uncertainty", edit.get("uncertainty", record.get("uncertainty", "Review required.")))
        seconds = notes.get("seconds", edit.get("seconds", record.get("seconds", 0)))
        return ("Transition: %s\nEvidence: %s\nUncertainty: %s\nSuggested time: %s seconds." %
                (transition, ", ".join(str(x) for x in evidence) or "unmapped", uncertainty, seconds))
    return record.get("speaker_notes", "Transition: connect to the next page.\nEvidence: unmapped.\nUncertainty: review required.")


def _insert_figure(parts, slide_name, figure, slide_size):
    """Embed an explicitly mapped original figure with contain scaling, never invent data."""
    raw = figure.get("path") if isinstance(figure, dict) else None
    if not raw:
        raise ValueError("figure edit requires a path")
    if not str(figure.get("label", "")).strip() or not str(figure.get("source", "")).strip():
        raise ValueError("figure edit requires non-empty label and source to establish visual identity")
    path = Path(raw).resolve()
    if not path.is_file():
        raise ValueError("figure not found: " + str(path))
    data = path.read_bytes()
    native = image_size(data)
    if not native:
        raise ValueError("figure dimensions unsupported; inspect manually: " + str(path))
    extension = path.suffix.lower().lstrip(".")
    mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
            "bmp": "image/bmp", "svg": "image/svg+xml"}.get(extension)
    if not mime:
        raise ValueError("unsupported figure extension: " + extension)
    number = _next_part_number(parts, r"ppt/media/autoFigure(\d+)\.[^.]+")
    media_name = "ppt/media/autoFigure%d.%s" % (number, extension)
    parts[media_name] = data
    rels = _rels_root(parts, slide_name)
    rid = _new_rid(rels)
    _add_rel(rels, rid, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
             "../media/" + Path(media_name).name)
    _store_rels(parts, slide_name, rels)
    types = _content_types(parts)
    _add_default(types, extension, mime)
    _store_types(parts, types)
    root = ET.fromstring(parts[slide_name])
    tree = root.find("p:cSld/p:spTree", NS)
    width, height = slide_size
    box = (int(width*.54), int(height*.25), int(width*.40), int(height*.55))
    if isinstance(figure, dict) and isinstance(figure.get("box_emu"), list) and len(figure["box_emu"]) == 4:
        box = tuple(int(x) for x in figure["box_emu"])
    x, y, w, h = box
    if min(w, h) <= 0:
        raise ValueError("figure box must have positive extents")
    # Keep a text column clear when using the default side-by-side figure box.
    body = _shape_by_role(root, {"body", "obj", "subTitle"})
    if body is not None:
        body_box = geometry(body)
        if body_box is None or body_box[0] + body_box[2] > box[0]:
            sppr = body.find("p:spPr", NS)
            if sppr is None:
                sppr = ET.SubElement(body, _qn("p", "spPr"))
            xfrm = body.find("p:spPr/a:xfrm", NS)
            if xfrm is None:
                xfrm = ET.SubElement(sppr, _qn("a", "xfrm"))
            off, ext = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
            if off is None:
                off = ET.SubElement(xfrm, _qn("a", "off"))
            if ext is None:
                ext = ET.SubElement(xfrm, _qn("a", "ext"))
            old = body_box or (int(width*.07), int(height*.25), int(width*.86), int(height*.55))
            off.set("x", str(old[0])); off.set("y", str(old[1]))
            ext.set("cx", str(min(old[2], int(width*.43)))); ext.set("cy", str(old[3]))
    scale = min(w / native[0], h / native[1])
    actual_w, actual_h = int(native[0] * scale), int(native[1] * scale)
    x += (w - actual_w) // 2
    y += (h - actual_h) // 2
    pic = ET.Element(_qn("p", "pic"))
    nv = ET.SubElement(pic, _qn("p", "nvPicPr"))
    ET.SubElement(nv, _qn("p", "cNvPr"), {"id": str(_next_shape_id(root)),
                  "name": figure.get("label", "Source figure"), "descr": figure.get("source", str(path))})
    ET.SubElement(nv, _qn("p", "cNvPicPr"))
    ET.SubElement(nv, _qn("p", "nvPr"))
    fill = ET.SubElement(pic, _qn("p", "blipFill"))
    ET.SubElement(fill, _qn("a", "blip"), {EMBED: rid})
    stretch = ET.SubElement(fill, _qn("a", "stretch"))
    ET.SubElement(stretch, _qn("a", "fillRect"))
    sppr = ET.SubElement(pic, _qn("p", "spPr"))
    xfrm = ET.SubElement(sppr, _qn("a", "xfrm"))
    ET.SubElement(xfrm, _qn("a", "off"), {"x": str(x), "y": str(y)})
    ET.SubElement(xfrm, _qn("a", "ext"), {"cx": str(actual_w), "cy": str(actual_h)})
    tree.append(pic)
    caption_text = " | ".join(str(figure.get(k)) for k in ("label", "source") if figure.get(k))
    if caption_text:
        caption = _plain_textbox(_next_shape_id(root), "Figure identity and source", False,
                                 [caption_text], slide_size)
        _set_shape_text(caption, [caption_text], 12)
        cap_xfrm = caption.find("p:spPr/a:xfrm", NS)
        cap_off, cap_ext = cap_xfrm.find("a:off", NS), cap_xfrm.find("a:ext", NS)
        cap_y = min(box[1] + box[3], int(height*.90))
        cap_off.set("x", str(box[0])); cap_off.set("y", str(cap_y))
        cap_ext.set("cx", str(box[2])); cap_ext.set("cy", str(max(1, height - cap_y - int(height*.02))))
        tree.append(caption)
    parts[slide_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return {"path": str(path), "sha256": sha256(data), "media_part": media_name,
            "native_size": list(native), "box_emu": [x, y, actual_w, actual_h],
            "label": figure.get("label"), "source": figure.get("source")}


def _normalize_edits(case, edits_path):
    edits = []
    for key in ("slide_edits", "edits", "revisions", "changes"):
        value = case.get(key)
        if isinstance(value, list):
            edits.extend(x for x in value if isinstance(x, dict))
        elif isinstance(value, dict) and isinstance(value.get("slides"), list):
            edits.extend(x for x in value["slides"] if isinstance(x, dict))
    if edits_path:
        value = _read_json(edits_path)
        if isinstance(value, dict):
            value = value.get("slides", value.get("edits", []))
        if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
            raise ValueError("edit JSON must be a list or an object with a slides list")
        edits.extend(value)
    normalized = []
    for edit in edits:
        item = dict(edit)
        raw = item.get("slide", item.get("page", item.get("index")))
        if item.get("op", "replace") not in {"add", "add_after"}:
            if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
                raise ValueError("each local edit requires a positive integer slide")
            item["slide"] = raw
        normalized.append(item)
    return normalized


def _delete_slide(parts, number):
    slides = _presentation_slides(parts)
    if number > len(slides):
        raise ValueError("delete target outside deck: %d" % number)
    slide = slides[number - 1]
    root = ET.fromstring(parts["ppt/presentation.xml"])
    rels = _rels_root(parts, "ppt/presentation.xml")
    slide_list = root.find("p:sldIdLst", NS)
    node = list(slide_list)[number - 1]
    rid = node.get(RID)
    slide_list.remove(node)
    for rel in list(rels):
        if rel.get("Id") == rid:
            rels.remove(rel)
    # Remove only the targeted slide and its notes; all non-target parts stay byte-identical.
    for rel in _rels_root(parts, slide):
        if rel.get("Type", "").endswith("/notesSlide"):
            note = resolve_target(slide, rel.get("Target", ""))
            parts.pop(note, None)
            parts.pop(rels_name(note), None)
    parts.pop(slide, None)
    parts.pop(rels_name(slide), None)
    parts["ppt/presentation.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    _store_rels(parts, "ppt/presentation.xml", rels)


def _apply_local_edits(before, output, records, edits, allowed_targets=None):
    """Edit a copy of the actual starting/current deck, never recreate its package."""
    parts = _load_parts(before)
    original_slides = _presentation_slides(parts)
    targeted = []
    inserted_figures = []
    replacements = [e for e in edits if e.get("op", "replace") == "replace"]
    for edit in replacements:
        number = edit["slide"]
        if allowed_targets and number not in allowed_targets:
            raise ValueError("edit targets slide %d outside task-authorized targets %r" % (number, sorted(allowed_targets)))
        slides = _presentation_slides(parts)
        if number > len(slides):
            raise ValueError("edit target %d exceeds %d slides" % (number, len(slides)))
        slide_name = slides[number - 1]
        root = ET.fromstring(parts[slide_name])
        tree = root.find("p:cSld/p:spTree", NS)
        title = edit.get("title")
        body = edit.get("bullets", edit.get("on_slide_text", edit.get("body")))
        if isinstance(body, str):
            body = [body]
        if title is not None:
            shape = _shape_by_role(root, {"title", "ctrTitle"})
            if shape is None:
                shape = _plain_textbox(_next_shape_id(root), "Title fallback", True, [str(title)], _slide_size(parts))
                tree.append(shape)
            else:
                _set_shape_text(shape, [str(title)])
            records[number - 1]["title"] = str(title)
        if body is not None:
            if not isinstance(body, list) or not all(isinstance(x, (str, int, float)) for x in body):
                raise ValueError("slide body must be a string or a list of text/numbers")
            body = [str(x) for x in body]
            shape = _shape_by_role(root, {"body", "obj", "subTitle"})
            if shape is None:
                shape = _plain_textbox(_next_shape_id(root), "Body fallback", False, body, _slide_size(parts))
                tree.append(shape)
            else:
                _set_shape_text(shape, body)
            records[number - 1]["on_slide_text"] = body
        curated_claim = edit.get("one_sentence_claim", edit.get("claim"))
        if title is not None:
            records[number - 1]["one_sentence_claim"] = str(title)
        if curated_claim is not None and str(curated_claim).strip():
            records[number - 1]["one_sentence_claim"] = str(curated_claim).strip()
        if title is not None or curated_claim is not None and str(curated_claim).strip():
            records[number - 1]["claim_curated"] = True
        parts[slide_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        if "evidence_ids" in edit:
            if not isinstance(edit["evidence_ids"], list):
                raise ValueError("evidence_ids must be a list")
            records[number - 1]["evidence_ids"] = [str(x) for x in edit["evidence_ids"]]
        if "uncertainty" in edit:
            records[number - 1]["uncertainty"] = str(edit["uncertainty"])
        if "seconds" in edit:
            records[number - 1]["seconds"] = int(edit["seconds"])
        if any(k in edit for k in ("notes", "speaker_notes", "title", "bullets", "body", "on_slide_text")):
            note_text = _format_edit_notes(edit, records[number - 1])
            _ensure_notes(parts, slide_name, note_text)
            records[number - 1]["speaker_notes"] = note_text
        for figure in edit.get("figures", []):
            inserted = _insert_figure(parts, slide_name, figure, _slide_size(parts))
            inserted["slide"] = number
            inserted_figures.append(inserted)
            records[number - 1].setdefault("figures", []).append(inserted)
            if inserted.get("label"):
                refs = records[number - 1].setdefault("source_figure_table", [])
                if inserted["label"] not in refs:
                    refs.append(inserted["label"])
        targeted.append(number)
    # Deletions use original/current indices and are applied descending to prevent index drift.
    deletions = sorted((e["slide"] for e in edits if e.get("op") == "delete"), reverse=True)
    for number in deletions:
        if allowed_targets and number not in allowed_targets:
            raise ValueError("delete target outside task-authorized slides")
        _delete_slide(parts, number)
        records.pop(number - 1)
        targeted.append(number)
    additions = [e for e in edits if e.get("op") in {"add", "add_after"}]
    for edit in additions:
        after = int(edit.get("after", edit.get("slide", len(_presentation_slides(parts)))))
        position = max(0, min(after, len(_presentation_slides(parts))))
        added_body = edit.get("bullets", [])
        if isinstance(added_body, str):
            added_body = [added_body]
        base = {"narrative_role": edit.get("narrative_role", "evidence"),
                "title": str(edit.get("title", "Untitled source-grounded claim")),
                "on_slide_text": added_body,
                "speaker_notes": _format_edit_notes(edit, {})}
        _append_generated_slide(parts, base, position)
        records.insert(position, base)
        targeted.append(position + 1)
    for index, record in enumerate(records, 1):
        record["slide"] = index
        record["slide_id"] = "S%02d" % index
        _refresh_completion_gates(record)
    _save_parts(output, parts)
    return sorted(set(targeted)), inserted_figures


def _slide_text(parts, slide):
    root = ET.fromstring(parts[slide])
    texts = [t.text or "" for t in root.findall(".//a:t", NS)]
    title_shape = _shape_by_role(root, {"title", "ctrTitle"})
    title = "".join(t.text or "" for t in title_shape.findall(".//a:t", NS)).strip() if title_shape is not None else (texts[0] if texts else "Untitled")
    all_title = "".join(t.text or "" for t in title_shape.findall(".//a:t", NS)) if title_shape is not None else title
    body_text = "".join(texts)
    if all_title and body_text.startswith(all_title):
        body_text = body_text[len(all_title):]
    return title, body_text


def local_plan(path, count, task_info):
    """Describe existing pages without pretending that arbitrary sources prove them."""
    parts = _load_parts(path)
    slides = _presentation_slides(parts)
    timing = _seconds(count, max(0.0, task_info["duration_minutes"] - task_info["qa_minutes"]))
    records = []
    for index in range(count):
        if index < len(slides):
            title, body = _slide_text(parts, slides[index])
            bullet_list = [body] if body else []
            uncertainty = "Existing starting-deck content is not automatically source-verified; map each factual claim before completion."
        else:
            title, bullet_list = "Planned additional slide", []
            uncertainty = "Planned page has no starting-deck content."
        notes = ("Transition: explain why this page follows the previous claim and preview the next; do not read bullets verbatim.\n"
                 "Evidence: unmapped until linked to evidence IDs.\nUncertainty: %s\nSuggested time: %d seconds.") % (uncertainty, timing[index])
        if index < len(slides):
            for rel in _rels_root(parts, slides[index]):
                if rel.get("Type", "").endswith("/notesSlide"):
                    note_part = resolve_target(slides[index], rel.get("Target", ""))
                    if note_part in parts:
                        actual_notes = speaker_notes_text(ET.fromstring(parts[note_part]))
                        if actual_notes:
                            notes = actual_notes
        record = {"slide": index + 1, "slide_id": "S%02d" % (index + 1),
                  "narrative_role": "existing_page_review", "audience_purpose": task_info["audience"],
                  "one_sentence_claim": title, "title": title, "on_slide_text": bullet_list,
                  "seconds": timing[index], "evidence_ids": [], "evidence": [],
                  "source_figure_table": _figure_refs(title + " " + " ".join(bullet_list)),
                  "speaker_notes": notes, "speaker_intent": "Verify, revise and connect this existing page.",
                  "uncertainty": uncertainty + " Claim-level curation and any referenced visual identity remain completion gates.",
                  "acceptance_check": "Only authorized pages changed; curated claims mapped; required identified visuals present; notes add transitions; rendering reviewed."}
        records.append(_refresh_completion_gates(record))
    return records


def _refresh_record_evidence(records, units):
    by_id = {u["evidence_id"]: u for u in units}
    for record in records:
        ids = record.get("evidence_ids", [])
        record["evidence"] = [_evidence_locator(by_id[x]) for x in ids if x in by_id]
        missing = [x for x in ids if x not in by_id]
        if missing:
            record["uncertainty"] = (record.get("uncertainty", "") + " Unknown evidence IDs: " + ", ".join(missing)).strip()


def snapshot(path):
    parts = _load_parts(path)
    slides = _presentation_slides(parts)
    records = []
    watched = set(slides) | {rels_name(s) for s in slides}
    watched |= {n for n in parts if re.match(r"ppt/(?:slideLayouts|slideMasters|theme)/", n)}
    for index, slide in enumerate(slides, 1):
        title, body = _slide_text(parts, slide)
        note_part, note_hash, note_text = None, None, ""
        for rel in _rels_root(parts, slide):
            if rel.get("Type", "").endswith("/notesSlide"):
                note_part = resolve_target(slide, rel.get("Target", ""))
                watched.add(note_part)
                watched.add(rels_name(note_part))
                if note_part in parts:
                    note_hash = sha256(parts[note_part])
                    note_text = speaker_notes_text(ET.fromstring(parts[note_part]))
        records.append({"index": index, "part": slide, "slide_sha256": sha256(parts[slide]),
                        "slide_xml_fingerprint": xml_fingerprint(parts[slide]),
                        "slide_relationships_sha256": sha256(parts.get(rels_name(slide), b"")),
                        "title": title, "body_text": body, "notes_part": note_part,
                        "notes_sha256": note_hash, "notes_text": note_text})
    return {"path": str(path), "file_sha256": _file_sha(path),
            "slides": records, "watched_part_sha256": {name: sha256(parts[name]) for name in sorted(watched) if name in parts}}


def diff_snapshots(before, after, targeted, mode):
    before_parts = {x["part"]: x for x in before["slides"]}
    after_parts = {x["part"]: x for x in after["slides"]}
    targeted_parts = {x["part"] for x in before["slides"] if x["index"] in set(targeted)}
    changed, unchanged = [], []
    for part, old in before_parts.items():
        new = after_parts.get(part)
        item = {"part": part, "before_slide": old["index"], "after_slide": new["index"] if new else None,
                "before_sha256": old["slide_sha256"], "after_sha256": new["slide_sha256"] if new else None,
                "before_title": old["title"], "after_title": new["title"] if new else None,
                "before_notes_sha256": old["notes_sha256"], "after_notes_sha256": new["notes_sha256"] if new else None}
        if new and old["slide_sha256"] == new["slide_sha256"] and old["slide_relationships_sha256"] == new["slide_relationships_sha256"] and old["notes_sha256"] == new["notes_sha256"]:
            unchanged.append(item)
        else:
            changed.append(item)
    violations = [x["part"] for x in changed if x["part"] not in targeted_parts and mode in {"local_edit", "iterative_edit"}]
    for name, digest in before["watched_part_sha256"].items():
        if re.match(r"ppt/(?:slideLayouts|slideMasters|theme)/", name) and after["watched_part_sha256"].get(name) != digest:
            violations.append(name)
    added = [{"part": part, "after_slide": item["index"]} for part, item in after_parts.items() if part not in before_parts]
    return {"changed_slides": changed, "unchanged_slides": unchanged, "added_slides": added,
            "targeted_slide_numbers": targeted, "non_target_or_template_violations": sorted(set(violations)),
            "local_preservation_pass": not violations}


def _run_logged(command, log, label, timeout=120, cwd=None):
    import time
    started = time.monotonic()
    entry = {"label": label, "command": list(command), "cwd": str(cwd) if cwd else None,
             "started_at": _utc_now()}
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        entry.update({"returncode": completed.returncode, "stdout_tail": completed.stdout[-2000:],
                      "stderr_tail": completed.stderr[-2000:]})
    except (OSError, subprocess.TimeoutExpired) as exc:
        entry.update({"returncode": None, "error": type(exc).__name__ + ": " + str(exc)})
    entry["seconds"] = round(time.monotonic() - started, 3)
    log.append(entry)
    return entry


def _pdf_pages(path, log):
    tool = shutil.which("pdfinfo")
    if tool:
        entry = _run_logged([tool, str(path)], log, "PDF page count", timeout=30)
        if entry.get("returncode") == 0:
            match = re.search(r"^Pages:\s+(\d+)", entry.get("stdout_tail", ""), re.M)
            if match:
                return int(match.group(1))
    try:
        data = Path(path).read_bytes()
        count = len(re.findall(rb"/Type\s*/Page(?!s)\b", data))
        return count or None
    except OSError:
        return None


def _remove_stale_render_outputs(out):
    """Unlink only known render products in output; never carry them into a new run."""
    removed = []
    pdf = out / "presentation.pdf"
    if pdf.is_file() or pdf.is_symlink():
        pdf.unlink()
        removed.append("presentation.pdf")
    png_dir = out / "png"
    if png_dir.is_dir() and _is_within(png_dir, out):
        for old in sorted(png_dir.glob("*.png")):
            if old.parent.resolve() == png_dir.resolve() and (old.is_file() or old.is_symlink()):
                old.unlink()
                removed.append(str(old.relative_to(out)))
    return removed


def render_deck(presentation, out, work, expected, no_render=False):
    log, uncertainties = [], []
    result = {"pdf": None, "png": [], "pdf_pages": None, "visual_checked": False,
              "unchecked_pages": list(range(1, expected + 1)), "render_log": log,
              "stale_outputs_removed": _remove_stale_render_outputs(out)}
    if no_render:
        uncertainties.append("Rendering was skipped by explicit test/invocation option; PDF/PNG and visual review remain incomplete")
        result["uncertainties"] = uncertainties
        return result
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        uncertainties.append("LibreOffice/soffice unavailable; editable PPTX retained but PDF/PNG were not generated")
        result["uncertainties"] = uncertainties
        return result
    render_dir = work / "render_current"
    if render_dir.exists():
        shutil.rmtree(render_dir)
    (render_dir / "png").mkdir(parents=True)
    profile = work / "lo_profile"
    entry = _run_logged([office, "--headless", "-env:UserInstallation=file://" + str(profile),
                         "--convert-to", "pdf", "--outdir", str(render_dir), str(presentation)],
                        log, "LibreOffice PDF export", timeout=150)
    produced = render_dir / "presentation.pdf"
    if entry.get("returncode") != 0 or not produced.is_file() or produced.stat().st_size == 0:
        uncertainties.append("LibreOffice did not produce a usable PDF; see render_log")
        result["uncertainties"] = uncertainties
        return result
    pdf = out / "presentation.pdf"
    shutil.copyfile(produced, pdf)
    result["pdf"] = str(pdf)
    result["pdf_pages"] = _pdf_pages(pdf, log)
    if result["pdf_pages"] != expected:
        uncertainties.append("PDF page count %r differs from expected %d" % (result["pdf_pages"], expected))
    renderer = shutil.which("pdftoppm")
    if not renderer:
        uncertainties.append("PDF exists but pdftoppm is unavailable; per-slide PNG not generated")
        result["uncertainties"] = uncertainties
        return result
    entry = _run_logged([renderer, "-png", "-r", "150", str(pdf), str(render_dir / "png" / "page")],
                        log, "Poppler per-slide PNG rendering", timeout=150)
    rendered = sorted((render_dir / "png").glob("page-*.png"))
    if entry.get("returncode") != 0 or not rendered:
        uncertainties.append("pdftoppm did not produce per-slide PNG files")
        result["uncertainties"] = uncertainties
        return result
    png_dir = out / "png"
    png_dir.mkdir(exist_ok=True)
    for old in png_dir.glob("slide-*.png"):
        if _is_within(old, png_dir):
            old.unlink()
    for index, source in enumerate(rendered, 1):
        target = png_dir / ("slide-%03d.png" % index)
        shutil.copyfile(source, target)
        result["png"].append(str(target))
    if len(rendered) != expected:
        uncertainties.append("PNG count %d differs from expected %d" % (len(rendered), expected))
    uncertainties.append("Rendered files were generated, but no automatic file check substitutes for agent visual inspection")
    result["uncertainties"] = uncertainties
    return result


def _unwrap_contract(case):
    contract = case.get("output_contract", {})
    if isinstance(contract, dict):
        for key in ("json_schema", "schema"):
            if isinstance(contract.get(key), dict):
                return contract[key]
    return contract


def _resolve_contract_schema(spec, root):
    """Resolve local refs before any type-directed result construction."""
    if not isinstance(spec, dict) or "$ref" not in spec:
        return spec
    seen = set()
    def resolve(current):
        if not isinstance(current, dict) or "$ref" not in current:
            return current
        reference = current["$ref"]
        if not isinstance(reference, str) or reference != "#" and not reference.startswith("#/"):
            raise ValueError("only local contract $ref values are supported: %r" % (reference,))
        if reference in seen:
            raise ValueError("circular contract $ref chain: " + reference)
        seen.add(reference)
        target = root
        if reference != "#":
            for raw in unquote(reference[1:]).lstrip("/").split("/"):
                token = raw.replace("~1", "/").replace("~0", "~")
                try:
                    target = target[int(token)] if isinstance(target, list) else target[token]
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    raise ValueError("unresolvable contract $ref: " + reference) from exc
        if not isinstance(target, dict):
            raise ValueError("contract $ref does not identify an object schema: " + reference)
        resolved = dict(resolve(target))
        siblings = {k: v for k, v in current.items() if k != "$ref"}
        # Siblings remain constraints alongside the target; allOf preserves both.
        return {"allOf": [resolved, siblings]} if siblings else resolved
    return resolve(spec)


def _effective_contract_schema(spec, root, depth=0):
    """Resolve local refs and flatten allOf for type-directed construction."""
    if not isinstance(spec, dict):
        return spec
    if depth > 32:
        raise ValueError("contract allOf nesting is circular or too deep")
    resolved = _resolve_contract_schema(spec, root)
    children = resolved.get("allOf")
    if not children:
        return resolved
    if not isinstance(children, list):
        raise ValueError("contract allOf must be an array")
    merged = {key: value for key, value in resolved.items() if key != "allOf"}
    for child in children:
        child = _effective_contract_schema(child, root, depth + 1)
        if not isinstance(child, dict):
            continue
        for key, value in child.items():
            if key == "properties" and isinstance(value, dict):
                properties = dict(merged.get("properties", {}))
                properties.update(value)
                merged["properties"] = properties
            elif key == "required" and isinstance(value, list):
                merged["required"] = list(dict.fromkeys(list(merged.get("required", [])) + value))
            else:
                merged[key] = value
    return merged


def _schema_type(spec):
    kind = spec.get("type") if isinstance(spec, dict) else spec if isinstance(spec, str) else None
    if isinstance(kind, list):
        kind = next((x for x in kind if x != "null"), kind[0] if kind else None)
    return kind


def _contract_result(case, status, uncertainties, out, slide_count, task_info,
                     changes_path="change_log.json", render=None):
    """Populate declared fields from current artifacts; impossible contracts fail honestly."""
    contract = _unwrap_contract(case)
    contract_root = contract
    try:
        contract = _effective_contract_schema(contract, contract_root)
    except ValueError:
        contract = {}
    def current_render_file(raw):
        if not isinstance(raw, str) or not raw:
            return None
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = out / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(out.resolve())
        except (OSError, ValueError):
            return None
        return str(resolved.relative_to(out.resolve())) if resolved.is_file() else None
    render = render if isinstance(render, dict) else {}
    current_pdf = current_render_file(render.get("pdf"))
    current_png = []
    for raw in render.get("png", []) if isinstance(render.get("png", []), list) else []:
        relative = current_render_file(raw)
        if relative and relative not in current_png:
            current_png.append(relative)
    existing = {
        "pptx": "presentation.pptx" if (out / "presentation.pptx").is_file() else None,
        "pdf": current_pdf,
        "evidence": "evidence_map.json" if (out / "evidence_map.json").is_file() else None,
        "ledger": "evidence_ledger.json" if (out / "evidence_ledger.json").is_file() else None,
        "plan": "slide_plan.json" if (out / "slide_plan.json").is_file() else None,
        "audit": "audit.json" if (out / "audit.json").is_file() else None,
        "log": "run_log.json" if (out / "run_log.json").is_file() else None,
        "changes": changes_path if (out / changes_path).is_file() else None,
        "diff": "deck_diff.json" if (out / "deck_diff.json").is_file() else None,
    }
    png = current_png
    artifacts = [x for x in [existing["pptx"], existing["pdf"], existing["evidence"], existing["ledger"],
                             existing["plan"], existing["audit"], existing["log"], existing["changes"], existing["diff"]] if x] + png
    def build(key="", spec=None, parent_key="", artifact_hint=None):
        spec = spec if isinstance(spec, dict) else ({"type": spec} if isinstance(spec, str) else {})
        try:
            spec = _effective_contract_schema(spec, contract_root)
        except ValueError:
            return None  # unresolved types must fail validation, not degrade to strings
        lower = key.lower()
        if "case_id" in lower or lower == "caseid":
            return case.get("case_id")
        if "status" in lower or lower == "state":
            if "const" in spec:
                # An impossible const must fail validation, not fabricate completion.
                return status
            if "enum" in spec and spec["enum"]:
                choices = spec["enum"]
                candidates = [status, "partial" if status == "partial" else "failed",
                              "failure" if status != "partial" else "in_progress", "pending", "draft"]
                for candidate in candidates:
                    if candidate in choices:
                        return candidate
                return status  # honest contract failure when no truthful state is allowed
            return status
        if "const" in spec:
            return spec["const"]
        if "enum" in spec and spec["enum"]:
            return spec["enum"][0]
        for keyword in ("anyOf", "oneOf"):
            if spec.get(keyword):
                branches = spec[keyword]
                chosen = branches[0]
                # Prefer a usable non-null branch, while leaving branch validation independent.
                for branch in branches:
                    try:
                        if _schema_type(_effective_contract_schema(branch, contract_root)) != "null":
                            chosen = branch
                            break
                    except ValueError:
                        continue
                return build(key, chosen, parent_key, artifact_hint)
        kind = _schema_type(spec)
        nullable = not kind or kind == "null" or (isinstance(spec.get("type"), list) and "null" in spec["type"])

        def text_or_empty(value):
            if value is not None:
                return str(value)
            return "" if kind == "string" or not nullable else None

        def artifact_for_key(name):
            name = name.lower()
            if "png" in name or re.search(r"preview|render", name):
                return png[0] if png else None
            if "pdf" in name:
                return existing["pdf"]
            if re.search(r"pptx?|presentation|deck|演示", name):
                return existing["pptx"]
            if "ledger" in name:
                return existing["ledger"]
            if "change" in name or "version" in name or "revision" in name:
                return existing["changes"]
            if "diff" in name or "snapshot" in name:
                return existing["diff"]
            if "plan" in name or "outline" in name:
                return existing["plan"]
            if "audit" in name or "report" in name:
                return existing["audit"]
            if "evidence" in name or "citation" in name or "source" in name:
                return existing["evidence"]
            if "log" in name or "record" in name:
                return existing["log"]
            if re.search(r"artifact|deliver|output|result", name):
                # A generic single-artifact object denotes the primary current
                # PPTX; unresolved paths still stay empty rather than invented.
                return existing["pptx"]
            return None

        def values_for_array(name):
            """Actual values only; unknown/minItems arrays deliberately remain empty."""
            name = name.lower()
            if re.search(r"uncertain|limit|warning|reason|限制|不确定", name):
                return uncertainties
            if re.search(r"change|version|revision|修改|版本", name):
                return [existing["changes"]] if existing["changes"] else []
            if "diff" in name or "snapshot" in name:
                return [existing["diff"]] if existing["diff"] else []
            if "png" in name or re.search(r"preview|render", name):
                return png
            if "pdf" in name:
                return [existing["pdf"]] if existing["pdf"] else []
            if re.search(r"pptx?|presentation|deck|演示", name):
                return [existing["pptx"]] if existing["pptx"] else []
            if "ledger" in name:
                return [existing["ledger"]] if existing["ledger"] else []
            if "notes" in name or "speaker" in name or "备注" in name:
                return [existing["evidence"]] if existing["evidence"] else []
            if "evidence" in name or "citation" in name or "source" in name or "证据" in name or "来源" in name:
                return [existing["evidence"]] if existing["evidence"] else []
            if "plan" in name or "outline" in name or "页纲" in name:
                return [existing["plan"]] if existing["plan"] else []
            if "audit" in name or "report" in name:
                return [existing["audit"]] if existing["audit"] else []
            if "log" in name or "record" in name:
                return [existing["log"]] if existing["log"] else []
            if "artifact" in name or "files" in name or "outputs" in name:
                return artifacts
            return None

        if lower in {"path", "file", "file_path", "artifact_path"} and parent_key:
            return text_or_empty(artifact_hint if artifact_hint is not None else artifact_for_key(parent_key))
        if kind == "object" and (isinstance(spec.get("properties"), dict) or spec.get("required")):
            value = {}
            for child_key, child_spec in spec.get("properties", {}).items():
                value[child_key] = build(child_key, child_spec, key, artifact_hint)
            for child_key in spec.get("required", []):
                if child_key not in value:
                    value[child_key] = build(child_key, {}, key, artifact_hint)
            return value
        if kind == "array" and isinstance(spec.get("items"), dict):
            try:
                item_spec = _effective_contract_schema(spec["items"], contract_root)
            except ValueError:
                return []
            values = values_for_array(lower)
            if values is None:
                # No fabricated object/scalar records merely to meet minItems.
                return []
            item_kind = _schema_type(item_spec)
            if item_kind == "object" or isinstance(item_spec.get("properties"), dict):
                return [build(key, item_spec, key, value) for value in values]
            if item_kind in {None, "string", "null"}:
                return [value for value in values if value is not None]
            # Known values whose item schema has an incompatible type must fail validation,
            # not be coerced into apparently valid dummy values.
            return values
        if re.search(r"slide.*count|page.*count|页数", lower) and kind in {"integer", "number"}:
            return slide_count
        if "audience" in lower or "受众" in lower:
            return text_or_empty(task_info.get("audience"))
        if "duration" in lower or "minutes" in lower:
            return task_info.get("duration_minutes") if kind in {"number", "integer"} else str(task_info.get("duration_minutes"))
        if re.search(r"uncertain|limit|warning|reason|限制|不确定", lower):
            if kind == "object":
                if isinstance(spec.get("properties"), dict):
                    return {k: build(k, v, key, artifact_hint) for k, v in spec["properties"].items()}
                return {"items": uncertainties}
            return "; ".join(uncertainties)
        if re.search(r"change|version|revision|修改|版本", lower):
            return text_or_empty(existing["changes"])
        if "diff" in lower or "snapshot" in lower:
            return text_or_empty(existing["diff"])
        if "plan" in lower or "outline" in lower or "页纲" in lower:
            return text_or_empty(existing["plan"])
        if "ledger" in lower:
            return text_or_empty(existing["ledger"])
        if "notes" in lower or "speaker" in lower or "备注" in lower:
            return text_or_empty(existing["evidence"])
        if "evidence" in lower or "citation" in lower or "source" in lower or "证据" in lower or "来源" in lower:
            if kind == "object":
                if isinstance(spec.get("properties"), dict):
                    return {k: build(k, v, key, artifact_hint) for k, v in spec["properties"].items()}
                return {"evidence_map": existing["evidence"], "evidence_ledger": existing["ledger"]}
            return text_or_empty(existing["evidence"])
        if "png" in lower or re.search(r"preview|render", lower):
            return text_or_empty(png[0] if png else None)
        if "pdf" in lower:
            return text_or_empty(existing["pdf"])
        if re.search(r"pptx?|presentation|deck|演示", lower):
            return text_or_empty(existing["pptx"])
        if "audit" in lower or "report" in lower:
            return text_or_empty(existing["audit"])
        if "log" in lower or "record" in lower:
            return text_or_empty(existing["log"])
        if "artifact" in lower or "files" in lower or "outputs" in lower:
            if kind == "object":
                if isinstance(spec.get("properties"), dict):
                    return {k: build(k, v, key, artifact_hint) for k, v in spec["properties"].items()}
                return {k: v for k, v in existing.items() if v}
        if "success" in lower and kind == "boolean":
            return False
        if kind == "object" or (not kind and isinstance(spec.get("properties"), dict)):
            value = {}
            for child_key, child_spec in spec.get("properties", {}).items():
                value[child_key] = build(child_key, child_spec, key, artifact_hint)
            for child_key in spec.get("required", []):
                if child_key not in value:
                    value[child_key] = build(child_key, {}, key, artifact_hint)
            return value
        if kind == "array":
            # Unknown arrays stay empty; minItems is a validation requirement, not data.
            return []
        if kind == "boolean":
            return False
        if kind in {"integer", "number"}:
            # Never invent a measurement/count just to satisfy a schema minimum.
            return None
        if kind == "null":
            return None
        # Empty unknown text fails minLength honestly; never pad with "unknown".
        return ""
    result = {"case_id": case.get("case_id")}
    properties = contract.get("properties", {}) if isinstance(contract, dict) else {}
    fields = properties
    if not fields and isinstance(contract, dict):
        fields = contract.get("fields", contract.get("required_fields", {}))
        if isinstance(fields, dict):
            # A field map may use required:false, which is a property hint rather than JSON Schema.
            fields = {k: v for k, v in fields.items() if k not in {"type", "required", "$schema", "additionalProperties"}}
    if isinstance(fields, dict):
        for key, spec in fields.items():
            result[key] = build(key, spec)
        if isinstance(contract, dict):
            for key in contract.get("required", []):
                if key not in result:
                    result[key] = build(key, {})
    elif isinstance(fields, list):
        for key in fields:
            if isinstance(key, str):
                result[key] = build(key, {})
    if not (isinstance(contract, dict) and contract.get("additionalProperties") is False):
        defaults = {"status": status, "presentation": existing["pptx"] or "",
                    "pdf": existing["pdf"] or "", "evidence_map": existing["evidence"] or "",
                    "evidence_ledger": existing["ledger"] or "", "slide_plan": existing["plan"] or "",
                    "audit": existing["audit"] or "", "run_log": existing["log"] or "",
                    "change_log": existing["changes"] or "", "uncertainties": uncertainties}
        for key, value in defaults.items():
            result.setdefault(key, value)
    return result


def _contract_check(case_path, result_path, out):
    tool = Path(__file__).resolve().with_name("verify_contract.py")
    log = []
    entry = _run_logged([sys.executable, "-B", str(tool), "--case", str(case_path), "--result", str(result_path)],
                        log, "output contract verification", timeout=30)
    report = {"command": entry["command"], "returncode": entry.get("returncode"),
              "passed": entry.get("returncode") == 0, "stdout": entry.get("stdout_tail", ""),
              "stderr": entry.get("stderr_tail", ""), "error": entry.get("error")}
    _write_json(out / "contract_check.json", report)
    return report


def _load_previous_version(out, case_id, baseline):
    path = out / "change_log.json"
    presentation = out / "presentation.pptx"
    if not path.is_file() or not presentation.is_file():
        return None
    try:
        log = _read_json(path)
        if log.get("case_id") != case_id or log.get("baseline_sha256") != _file_sha(baseline):
            return None
        if log.get("versions") and log["versions"][-1].get("after_sha256") != _file_sha(presentation):
            return None
        return log
    except (OSError, ValueError, KeyError):
        return None


def run_auto(args):
    out, work = Path(args.output).resolve(), Path(args.work).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    case_path, task_path = Path(args.case).resolve(), Path(args.task).resolve()
    case = _read_json(case_path)
    if not isinstance(case, dict):
        raise ValueError("case.json must contain an object")
    task_text = task_path.read_text(encoding="utf-8-sig") if task_path.is_file() else ""
    task_info = {"slide_count": 0, "duration_minutes": 10.0, "qa_minutes": 0.0,
                 "audience": "unknown", "target_slides": [],
                 "structural_authorization": _structural_task_authorization("")}
    uncertainties = ["Automatic output is a draft/partial until scientific and rendered-page review is complete."]
    started = _utc_now()
    # Save an honest, typed partial skeleton before expensive extraction/rendering.
    skeleton = _contract_result(case, "partial", uncertainties, out, 0, task_info)
    _write_json(out / "result.json", skeleton)
    try:
        baseline, starting_mode, source_paths, image_paths, discovery = discover_inputs(
            case, case_path, task_path, task_text, work, out)
        if baseline is None:
            raise ValueError("no real starting deck or template PPTX was found; searched paths are in discovery.json")
        if not baseline.is_file():
            raise ValueError("selected baseline is missing: " + str(baseline))
        starting_count = len(_presentation_slides(_load_parts(baseline))) if starting_mode else None
        task_info = infer_task(case, task_text, starting_count)
        uncertainties.extend(task_info["uncertainties"])
        sources = []
        source_records = []
        for path in source_paths:
            text = _source_text(path)
            source_records.append({"path": str(path), "sha256": _file_sha(path),
                                   "characters_extracted": len(text), "readable": bool(text.strip())})
            if text.strip():
                sources.append((path, text))
            else:
                uncertainties.append("No text extracted from declared source: " + str(path))
        if not sources:
            uncertainties.append("No readable scientific text source; generated pages cannot be treated as scientific completion")
        units = _evidence_units(sources)
        previous = _load_previous_version(out, case.get("case_id"), baseline) if getattr(args, "edits", None) else None
        edit_path = Path(args.edits).resolve() if getattr(args, "edits", None) else None
        edits = _normalize_edits(case, edit_path)
        edits, rejected_structural = _authorize_structural_edits(edits, task_info)
        for rejected in rejected_structural:
            uncertainties.append("Skipped unauthorized structural edit %r; %s" %
                                 (rejected, rejected["reason"]))
        if starting_mode:
            before = out / "presentation.pptx" if previous else baseline
            records = local_plan(before, len(_presentation_slides(_load_parts(before))), task_info)
            mode = "local_edit"
        elif previous:
            before = out / "presentation.pptx"
            actual_count = len(_presentation_slides(_load_parts(before)))
            try:
                records = _read_json(out / "slide_plan.json")["slides"]
                if len(records) != actual_count:
                    raise ValueError("previous plan count differs from current deck")
            except (OSError, ValueError, KeyError, TypeError):
                records = local_plan(before, actual_count, task_info)
            mode = "iterative_edit"
        else:
            before = baseline
            records = plan_from_sources(units, task_info["slide_count"], task_info)
            mode = "template_generation"
        _refresh_record_evidence(records, units)
        version_number = (previous.get("versions", [])[-1]["version_number"] + 1) if previous else 1
        version_id = "v%03d" % version_number
        versions_dir = out / "versions"
        versions_dir.mkdir(exist_ok=True)
        before_snapshot = versions_dir / (version_id + "_before.pptx")
        after_snapshot = versions_dir / (version_id + "_after.pptx")
        shutil.copyfile(before, before_snapshot)
        presentation = out / "presentation.pptx"
        inserted_figures = []
        if mode == "template_generation":
            # Build once from the real template, then apply any structured refinements to that draft.
            _build_deck(baseline, presentation, records, work)
            targeted = list(range(1, len(records) + 1))
            if edits:
                edited_targets, inserted_figures = _apply_local_edits(presentation, presentation, records, edits)
                targeted = sorted(set(targeted) | set(edited_targets))
        else:
            allowed = set(task_info["target_slides"]) if starting_mode and task_info["target_slides"] else None
            targeted, inserted_figures = _apply_local_edits(before, presentation, records, edits, allowed)
            if not edits:
                uncertainties.append("Starting deck was preserved byte-for-byte because no safe structured slide edit was supplied; agent editing remains required")
        if not (mode == "local_edit" and not edits):
            # Re-apply explicitly mapped figures to newly generated records as structured edits only.
            pass
        _refresh_record_evidence(records, units)
        # Plans and ledger are written before audits and exports, and always describe final page order.
        ledger = {"case_id": case.get("case_id"), "method": "Actual source text extraction before prose; IDs are stable for this run.",
                  "sources": source_records, "evidence": units,
                  "unmapped_or_missing": "Existing deck claims remain unmapped until explicitly assigned evidence IDs." if starting_mode else None}
        _write_json(out / "evidence_ledger.json", ledger)
        allocated_seconds = sum(int(r.get("seconds", 0)) for r in records)
        expected_seconds = int(round((task_info["duration_minutes"] - task_info["qa_minutes"]) * 60))
        time_check = {"allocated_seconds": allocated_seconds, "expected_seconds": expected_seconds,
                      "passed": allocated_seconds == expected_seconds}
        if not time_check["passed"]:
            uncertainties.append("Slide timing sums to %d seconds, expected %d; revise allocations" % (allocated_seconds, expected_seconds))
        for record in records:
            _refresh_completion_gates(record)
        scientific_gate = _completion_gate(records)
        if scientific_gate["pending_claim_curation_slides"]:
            uncertainties.append("Scientific final requires claim-level curated edits on slides %r" %
                                 scientific_gate["pending_claim_curation_slides"])
        if scientific_gate["figure_required_incomplete_slides"]:
            uncertainties.append("Figure-required pages remain incomplete until identified visuals are inserted on slides %r" %
                                 scientific_gate["figure_required_incomplete_slides"])
        plan = {"case_id": case.get("case_id"), "version": version_id, "mode": mode,
                "audience": task_info["audience"], "duration_minutes": task_info["duration_minutes"],
                "qa_minutes": task_info["qa_minutes"], "requested_slide_count": task_info["slide_count"],
                "planned_slide_count": len(records), "storyline": "problem → method → evidence → limitations → takeaway",
                "time_check": time_check, "scientific_final_gate": scientific_gate,
                "slides": records, "inserted_figures": inserted_figures}
        _write_json(out / "slide_plan.json", plan)
        evidence_map = {"case_id": case.get("case_id"), "version": version_id, "mode": mode,
                        "scientific_review_required": True, "slides": records,
                        "sources": source_records,
                        "excluded_from_sources": discovery["exclusions"]}
        _write_json(out / "evidence_map.json", evidence_map)
        before_data, after_data = snapshot(before_snapshot), snapshot(presentation)
        diff = diff_snapshots(before_data, after_data, targeted, "local_edit" if starting_mode else mode)
        diff.update({"case_id": case.get("case_id"), "version": version_id,
                     "before": str(before_snapshot), "after": str(after_snapshot)})
        _write_json(out / "deck_diff.json", diff)
        shutil.copyfile(presentation, after_snapshot)
        if starting_mode and not diff["local_preservation_pass"]:
            uncertainties.append("A non-target slide or template part changed; inspect deck_diff.json before delivery")
        report = audit(presentation, baseline=baseline, expected_slides=task_info["slide_count"], require_notes=True)
        _write_json(out / "audit.json", report)
        if report["status"] != "PASS":
            uncertainties.append("PPTX technical audit failed or exact count/notes requirement is unmet; inspect audit.json")
        render = render_deck(presentation, out, work, task_info["slide_count"], getattr(args, "no_render", False))
        uncertainties.extend(render["uncertainties"])
        version = {"version_id": version_id, "version_number": version_number, "created_at": _utc_now(),
                   "mode": mode, "reason": "Structured local/iterative edits" if edits else "Initial extractive draft or preserved starting deck",
                   "before": str(before_snapshot.relative_to(out)), "after": str(after_snapshot.relative_to(out)),
                   "before_sha256": before_data["file_sha256"], "after_sha256": _file_sha(presentation),
                   "targeted_slides": targeted, "edit_count": len(edits),
                   "edit_spec_sha256": _file_sha(edit_path) if edit_path else None,
                   "changed_slide_count": len(diff["changed_slides"]),
                   "local_preservation_pass": diff["local_preservation_pass"],
                   "rollback": "Copy the listed before snapshot to presentation.pptx, then re-render and re-audit; do not edit snapshots in place."}
        change_log = previous or {"case_id": case.get("case_id"), "baseline": str(baseline),
                                  "baseline_sha256": _file_sha(baseline), "created_at": started, "versions": []}
        change_log["updated_at"] = _utc_now()
        change_log["versions"].append(version)
        change_log["delivery_version"] = version_id
        _write_json(out / "change_log.json", change_log)
        run_log = {"tool": "presentation_pipeline", "version": VERSION, "case_id": case.get("case_id"),
                   "started_at": started, "finished_at": _utc_now(), "mode": mode,
                   "baseline": str(baseline), "baseline_sha256": _file_sha(baseline),
                   "task": task_info, "discovery": discovery, "sources": source_records,
                   "rejected_structural_edits": rejected_structural,
                   "audit_status": report["status"], "render": render, "visual_checked": False,
                   "scientific_final_gate": scientific_gate,
                   "visual_review_note": "Agent must inspect every PNG and record page-specific findings; file existence is not visual review.",
                   "uncertainties": list(dict.fromkeys(uncertainties)),
                   "delivery_version": version_id}
        _write_json(out / "run_log.json", run_log)
        _write_json(out / "discovery.json", discovery)
        status = "partial"
        result = _contract_result(case, status, run_log["uncertainties"], out, task_info["slide_count"],
                                  task_info, render=render)
        _write_json(out / "result.json", result)
        contract = _contract_check(case_path, out / "result.json", out)
        print("PRESENTATION PIPELINE PARTIAL | version=%s slides=%d audit=%s contract=%s | %s" %
              (version_id, len(records), report["status"], "PASS" if contract["passed"] else "FAIL", out / "result.json"))
        return 0 if contract["passed"] else 1
    except (OSError, ValueError, KeyError, IndexError, zipfile.BadZipFile, ET.ParseError, subprocess.TimeoutExpired) as exc:
        uncertainties.append(type(exc).__name__ + ": " + str(exc))
        failure = {"tool": "presentation_pipeline", "version": VERSION, "case_id": case.get("case_id"),
                   "started_at": started, "finished_at": _utc_now(), "status": "failed",
                   "error": type(exc).__name__ + ": " + str(exc), "visual_checked": False,
                   "uncertainties": uncertainties}
        _write_json(out / "run_log.json", failure)
        result = _contract_result(case, "failed", uncertainties, out, 0, task_info)
        _write_json(out / "result.json", result)
        contract = _contract_check(case_path, out / "result.json", out)
        print("PRESENTATION PIPELINE FAILED: %s | %s" % (exc, out / "result.json"), file=sys.stderr)
        return 2 if contract["passed"] else 1


def _office_template(path):
    """Create a small valid test template; runtime generation still requires a supplied baseline."""
    test_deck(path)
    parts = _load_parts(path)
    layout = """<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="titleAndBody" preserve="1"><p:cSld name="Title and Content"><p:spTree><p:nvGrpSpPr/><p:grpSpPr/><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="685800" y="365760"/><a:ext cx="10972800" cy="914400"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp><p:sp><p:nvSpPr><p:cNvPr id="3" name="Content"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="685800" y="1828800"/><a:ext cx="10972800" cy="4114800"/></a:xfrm></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp></p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"""
    master = """<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:spTree><p:nvGrpSpPr/><p:grpSpPr/></p:spTree></p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="1" r:id="rId1"/></p:sldLayoutIdLst><p:txStyles><p:titleStyle><a:lvl1pPr><a:defRPr sz="2800"/></a:lvl1pPr></p:titleStyle><p:bodyStyle><a:lvl1pPr marL="342900" indent="-285750"><a:buChar char="•"/><a:defRPr sz="1800"/></a:lvl1pPr></p:bodyStyle><p:otherStyle><a:defRPr lang="en-US"/></p:otherStyle></p:txStyles></p:sldMaster>"""
    theme = """<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="fixture"><a:themeElements><a:clrScheme name="fixture"><a:dk1><a:srgbClr val="000000"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="1F497D"/></a:dk2><a:lt2><a:srgbClr val="EEECE1"/></a:lt2><a:accent1><a:srgbClr val="4F81BD"/></a:accent1><a:accent2><a:srgbClr val="C0504D"/></a:accent2><a:accent3><a:srgbClr val="9BBB59"/></a:accent3><a:accent4><a:srgbClr val="8064A2"/></a:accent4><a:accent5><a:srgbClr val="4BACC6"/></a:accent5><a:accent6><a:srgbClr val="F79646"/></a:accent6><a:hlink><a:srgbClr val="0000FF"/></a:hlink><a:folHlink><a:srgbClr val="800080"/></a:folHlink></a:clrScheme><a:fontScheme name="fixture"><a:majorFont><a:latin typeface="Liberation Sans"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Liberation Sans"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont></a:fontScheme><a:fmtScheme name="fixture"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="38100"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"""
    presentation = """<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rIdMaster"/></p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000" type="screen16x9"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>"""
    rels = '<Relationships xmlns="%s">%s%s</Relationships>' % (REL_NS,
           relationship("rIdMaster", "slideMaster", "slideMasters/slideMaster1.xml"), relationship("rId1", "slide", "slides/slide1.xml"))
    types = '<Types xmlns="%s"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>' % CT_NS
    overrides = {
        "ppt/presentation.xml": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
        "ppt/slides/slide1.xml": "application/vnd.openxmlformats-officedocument.presentationml.slide+xml",
        "ppt/slideLayouts/slideLayout1.xml": "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml",
        "ppt/slideMasters/slideMaster1.xml": "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml",
        "ppt/theme/theme1.xml": "application/vnd.openxmlformats-officedocument.theme+xml",
        "ppt/notesSlides/notesSlide1.xml": "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"}
    for part, content in overrides.items():
        types += '<Override PartName="/%s" ContentType="%s"/>' % (part, content)
    types += "</Types>"
    parts["[Content_Types].xml"] = types.encode()
    parts["ppt/presentation.xml"] = presentation.encode()
    parts["ppt/_rels/presentation.xml.rels"] = rels.encode()
    parts["ppt/slideLayouts/slideLayout1.xml"] = layout.encode()
    parts["ppt/slideMasters/slideMaster1.xml"] = master.encode()
    parts["ppt/theme/theme1.xml"] = theme.encode()
    _save_parts(path, parts)


def _auto_args(case, task, work, output, edits=None, no_render=True):
    return argparse.Namespace(case=str(case), task=str(task), work=str(work), output=str(output),
                              edits=str(edits) if edits else None, no_render=no_render)


def _test_png(path, width=100, height=50):
    import zlib
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\x4f\x81\xbd" * width for _ in range(height))
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    Path(path).write_bytes(data)


def self_test():
    parsed = infer_task({}, "面向评审，制作10页学术PPT；只修改 slides 2 and 4，总时长12分钟。", None)
    assert parsed["slide_count"] == 10 and parsed["target_slides"] == [2, 4], parsed
    fractional = infer_task({"slide_count": 3, "duration_minutes": 2.5}, "", None)
    assert fractional["duration_minutes"] == 2.5 and sum(_seconds(3, 2.5)) == 150
    broad = infer_task({}, "Edit this deck. Change only slide 2. Keep exactly 2 slides.", 2)
    assert broad["target_slides"] == [2]
    assert broad["structural_authorization"]["delete_slides"] == []
    unauthorized, rejected = _authorize_structural_edits(
        [{"op": "delete", "slide": 2}, {"op": "add_after", "after": 1, "title": "x"}], broad)
    assert unauthorized == [] and len(rejected) == 2, (unauthorized, rejected)
    # Negated commands and object-less numeric removal are not structural consent.
    for prohibited in ("Do not delete slide 2. Never add a slide after slide 1.",
                       "不要删除第2页。不得在第1页后新增一页。",
                       "Remove 2 from the statistical analysis; do not remove page 2."):
        denied = infer_task({}, prohibited, 2)["structural_authorization"]
        assert denied["delete_slides"] == [] and denied["add_after_slides"] == [], (prohibited, denied)
    explicit = infer_task({}, "Delete slide 2. Add a slide after slide 1. Keep exactly 2 slides.", 2)
    authorized, rejected = _authorize_structural_edits(
        [{"op": "delete", "slide": 2}, {"op": "delete", "slide": 1},
         {"op": "add_after", "after": 1, "title": "x"},
         {"op": "add_after", "after": 2, "title": "y"}], explicit)
    assert [(x["op"], x.get("slide", x.get("after"))) for x in authorized] == [("delete", 2), ("add_after", 1)]
    assert len(rejected) == 2
    for count in range(1, 11):
        assert len(_role_sequence(count)) == count, (count, _role_sequence(count))
    with tempfile.TemporaryDirectory(prefix="presentation-pipeline-audit-") as tmp:
        good, bad = Path(tmp, "good.pptx"), Path(tmp, "bad.pptx")
        test_deck(good)
        positive = audit(good, baseline=good, expected_slides=1, require_notes=True)
        assert positive["status"] == "PASS", json.dumps(positive["errors"], ensure_ascii=False)
        assert positive["slides"][0]["baseline_match"] == {"layout": True, "master": True, "theme": True}
        assert positive["slides"][0]["notes"]["text_characters"] > 0
        semantic = Path(tmp, "semantic.pptx")
        with zipfile.ZipFile(good) as source, zipfile.ZipFile(semantic, "w") as target:
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename == "ppt/theme/theme1.xml":
                    data = b'<t:theme xmlns:t="http://schemas.openxmlformats.org/drawingml/2006/main" name="fixture"></t:theme>'
                target.writestr(info, data)
        semantic_result = audit(semantic, baseline=good, expected_slides=1, require_notes=True)
        assert semantic_result["status"] == "PASS", semantic_result["errors"]
        assert semantic_result["slides"][0]["hashes"]["theme_sha256"] != positive["slides"][0]["hashes"]["theme_sha256"]
        test_deck(bad, bad=True)
        negative = audit(bad, baseline=good, expected_slides=2, require_notes=True)
        codes = {item["code"] for item in negative["errors"]}
        expected = {"slide_count", "out_of_bounds", "font_too_small", "orphan_placeholder",
                    "aspect_ratio", "notes_missing", "missing_part", "baseline_mismatch"}
        assert expected <= codes, (expected - codes, negative["errors"])
        assert negative["status"] == "FAIL"
    page_number_only = ET.fromstring("""<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id="2" name="Number"/><p:cNvSpPr/><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>1</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>""")
    assert speaker_notes_text(page_number_only) == ""
    with tempfile.TemporaryDirectory(prefix="presentation-pipeline-auto-") as tmp:
        root = Path(tmp)
        baseline = root / "template.pptx"
        _office_template(baseline)
        paper = root / "paper.txt"
        paper.write_text("A measured study title for a calibrated system.\nThe method uses two calibrated groups with three replicates. The measured response increased from 1.0 to 2.0 units under the stated condition. The authors report that the result is limited to the tested samples.", encoding="utf-8")
        # These sentinels must never enter scientific evidence.
        (root / "result.md").write_text("DO_NOT_USE_GENERATED_OUTPUT as scientific evidence.", encoding="utf-8")
        case = {"case_id": "auto-ppt", "template": str(baseline), "sources": [str(paper)],
                "output_contract": {"type": "object", "required": ["case_id", "presentation", "status"],
                "properties": {"case_id": {"type": "string"}, "presentation": {"type": "string"}, "status": {"type": "string"}}}}
        case_path = root / "case.json"
        case_path.write_text(json.dumps(case), encoding="utf-8")
        task_path = root / "task.md"
        task_path.write_text("Audience: calibrated measurement group. Create exactly 2 slides in 4 minutes from the paper using template.pptx. DO_NOT_USE_TASK_PROSE_AS_EVIDENCE.", encoding="utf-8")
        output = root / "output"
        assert run_auto(_auto_args(case_path, task_path, root / "work", output)) == 0
        auto_report = _read_json(output / "audit.json")
        assert auto_report["slide_count"] == 2 and auto_report["status"] == "PASS", auto_report["errors"]
        assert all(slide["notes"]["present"] for slide in auto_report["slides"])
        evidence = _read_json(output / "evidence_map.json")
        evidence_blob = json.dumps(evidence)
        assert "calibrated groups" in evidence_blob
        assert "Source material unavailable" not in evidence_blob, "readable source produced an empty scientific page"
        assert all(slide["evidence_ids"] for slide in evidence["slides"])
        assert "DO_NOT_USE" not in evidence_blob, "task/generated output leaked into evidence"
        result = _read_json(output / "result.json")
        import verify_contract
        errors = verify_contract.verify(case, result)
        assert not errors, errors
        assert verify_contract.verify(case, {"case_id": "wrong", "presentation": "x", "status": "partial"}), "negative contract test did not fail"
        strict_case = dict(case)
        strict_case["output_contract"] = {"type": "object", "additionalProperties": False,
            "required": ["case_id", "status", "artifacts"],
            "properties": {"case_id": {"type": "string"}, "status": {"type": "string"},
            "artifacts": {"type": "object", "additionalProperties": False, "required": ["pptx", "pdf", "png"],
            "properties": {"pptx": {"type": "string"}, "pdf": {"type": "string"}, "png": {"type": "array", "items": {"type": "string"}}}}}}
        strict_result = _contract_result(strict_case, "partial", ["visual review pending"], output, 2, _read_json(output / "run_log.json")["task"])
        assert not verify_contract.verify(strict_case, strict_result), verify_contract.verify(strict_case, strict_result)
        impossible = dict(case)
        impossible["output_contract"] = {"type": "object", "properties": {"case_id": {"type": "string"}, "status": {"const": "complete"}}}
        impossible_result = _contract_result(impossible, "partial", [], output, 2, _read_json(output / "run_log.json")["task"])
        assert verify_contract.verify(impossible, impossible_result), "impossible const must fail rather than fabricate complete"
        assert _read_json(output / "contract_check.json")["passed"] is True
        assert _read_json(output / "slide_plan.json")["planned_slide_count"] == 2
        assert _read_json(output / "slide_plan.json")["time_check"] == {"allocated_seconds": 240, "expected_seconds": 240, "passed": True}
        initial_plan = _read_json(output / "slide_plan.json")
        assert all(len(slide["title"]) <= 52 for slide in initial_plan["slides"])
        assert initial_plan["scientific_final_gate"]["pending_claim_curation_slides"] == [1, 2]
        assert not initial_plan["scientific_final_gate"]["ready"]
        # Recursive refs construct an object artifact from the actual PPTX, while
        # minItems/minimum/minLength never manufacture plausible dummy content.
        ref_case = {"case_id": "auto-ppt", "output_contract": {
            "type": "object", "additionalProperties": False,
            "required": ["case_id", "artifacts", "unknown_items", "unknown_objects", "unknown_number", "unknown_text"],
            "$defs": {"Artifact": {"type": "object", "required": ["path", "kind"],
                                    "properties": {"path": {"type": "string"}, "kind": {"const": "current"}}},
                      "ArtifactAlias": {"$ref": "#/$defs/Artifact"}},
            "properties": {"case_id": {"type": "string"},
                           "artifacts": {"type": "object", "required": ["pptx"],
                                         "properties": {"pptx": {"$ref": "#/$defs/ArtifactAlias"}}},
                           "unknown_items": {"type": "array", "minItems": 2, "items": {"type": "string"}},
                           "unknown_objects": {"type": "array", "minItems": 1,
                                               "items": {"type": "object", "required": ["value"],
                                                         "properties": {"value": {"type": "string", "minLength": 1}}}},
                           "unknown_number": {"type": "integer", "minimum": 7},
                           "unknown_text": {"type": "string", "minLength": 8}}}}
        ref_result = _contract_result(ref_case, "partial", [], output, 2, initial_plan)
        assert isinstance(ref_result["artifacts"]["pptx"], dict), ref_result
        assert ref_result["artifacts"]["pptx"] == {"path": "presentation.pptx", "kind": "current"}
        assert ref_result["unknown_items"] == [] and ref_result["unknown_objects"] == []
        assert ref_result["unknown_number"] is None
        assert ref_result["unknown_text"] == ""
        ref_errors = verify_contract.verify(ref_case, ref_result, output)
        assert not any("presentation.pptx" in error and "artifact" in error for error in ref_errors), ref_errors
        assert any("minItems" in error for error in ref_errors)
        assert any("expected type integer" in error for error in ref_errors)
        assert any("minLength" in error for error in ref_errors)
        # Actual render records populate arrays of referenced object artifacts; root and
        # nested allOf are resolved without turning required objects into strings.
        nested_a, nested_b = output / "nested-a.png", output / "nested-b.png"
        nested_a.write_bytes(b"current-a")
        nested_b.write_bytes(b"current-b")
        object_array_case = {"case_id": "auto-ppt", "output_contract": {
            "$defs": {
                "Artifact": {"type": "object", "additionalProperties": False,
                             "required": ["path", "kind"],
                             "properties": {"path": {"type": "string"}, "kind": {"const": "current"}}},
                "ArtifactAlias": {"$ref": "#/$defs/Artifact"},
                "ResultFields": {"type": "object", "additionalProperties": False,
                                 "required": ["case_id", "delivery"],
                                 "properties": {
                                     "case_id": {"type": "string"},
                                     "delivery": {"type": "object", "additionalProperties": False,
                                                  "required": ["pptx", "png"],
                                                  "properties": {
                                                      "pptx": {"allOf": [{"$ref": "#/$defs/ArtifactAlias"}]},
                                                      "png": {"type": "array", "minItems": 2,
                                                              "items": {"$ref": "#/$defs/ArtifactAlias"}}}}}}
            },
            "allOf": [{"$ref": "#/$defs/ResultFields"}]
        }}
        object_array_result = _contract_result(
            object_array_case, "partial", [], output, 2, initial_plan,
            render={"pdf": None, "png": [str(nested_a), str(nested_b)]})
        assert object_array_result["delivery"]["pptx"] == {"path": "presentation.pptx", "kind": "current"}
        assert object_array_result["delivery"]["png"] == [
            {"path": "nested-a.png", "kind": "current"},
            {"path": "nested-b.png", "kind": "current"}], object_array_result
        object_array_errors = verify_contract.verify(object_array_case, object_array_result, output)
        assert not object_array_errors, object_array_errors
        # Generation and independent validation both accept a root-only $ref;
        # required object artifacts remain objects, never path strings.
        root_ref_case = {"case_id": "auto-ppt", "output_contract": {
            "$defs": {"Root": {"type": "object", "additionalProperties": False,
                                "required": ["case_id", "delivery"],
                                "properties": {"case_id": {"type": "string"},
                                               "delivery": {"$ref": "#/$defs/ArtifactAlias"}}},
                      "ArtifactAlias": object_array_case["output_contract"]["$defs"]["ArtifactAlias"],
                      "Artifact": object_array_case["output_contract"]["$defs"]["Artifact"]},
            "$ref": "#/$defs/Root"}}
        root_ref_result = _contract_result(root_ref_case, "partial", [], output, 2, initial_plan)
        assert root_ref_result == {"case_id": "auto-ppt", "delivery": {
            "path": "presentation.pptx", "kind": "current"}}, root_ref_result
        assert not verify_contract.verify(root_ref_case, root_ref_result, output)
        missing_object_path = json.loads(json.dumps(object_array_result))
        missing_object_path["delivery"]["png"][1]["path"] = "deleted-stale.png"
        assert any("artifact" in error for error in
                   verify_contract.verify(object_array_case, missing_object_path, output))
        # Figure-required extractive pages stay incomplete until a labelled/sourced
        # visual exists; a text-only title edit cannot mark scientific completion.
        figure_paper = root / "figure_paper.txt"
        long_claim = ("The measured response increased from 1.0 to 2.0 units under the stated condition "
                      "with a much longer multi-clause explanation that must not become a dense raw slide title "
                      "and the corresponding source visual is Fig. 3b.")
        long_limitation = ("The authors report that the result is limited to the tested samples and that this "
                           "boundary requires further verification under other conditions, with the complete "
                           "qualification retained in the evidence ledger rather than crowding the slide with "
                           "an unbroken extractive paragraph that would be difficult to present and inspect.")
        figure_text = long_claim + " " + long_limitation
        figure_paper.write_text(figure_text, encoding="utf-8")
        figure_units = _evidence_units([(figure_paper, figure_text)])
        figure_record = plan_from_sources(figure_units, 1, initial_plan)[0]
        assert len(figure_record["title"]) <= 52 and figure_record["title"] != long_claim
        assert figure_record["on_slide_text"] and len(figure_record["on_slide_text"][0]) <= 220
        assert any(len(unit["verbatim_excerpt"]) > 220 for unit in figure_units), "full ledger excerpt was clipped"
        assert figure_record["figure_required"] and not figure_record["identified_visual_inserted"]
        assert figure_record["figure_completion_status"] == "incomplete_missing_identified_visual"
        figure_record["claim_curated"] = True
        figure_record["figures"] = [{"path": "figure.png", "label": "Fig. 3b", "source": "figure_paper.txt, page 1"}]
        _refresh_completion_gates(figure_record)
        assert figure_record["identified_visual_inserted"] and not figure_record["scientific_final_ready"]
        # Local structured edit: slide 1 and every template part must remain byte-identical.
        starting = root / "starting.pptx"
        shutil.copyfile(output / "presentation.pptx", starting)
        before = snapshot(starting)
        edit_path = root / "edit.json"
        figure_path = root / "figure.png"
        _test_png(figure_path)
        identity_parts = _load_parts(starting)
        try:
            _insert_figure(identity_parts, _presentation_slides(identity_parts)[0],
                           {"path": str(figure_path)}, _slide_size(identity_parts))
            raise AssertionError("figure without label/source must not satisfy visual identity")
        except ValueError as exc:
            assert "label and source" in str(exc)
        edit_path.write_text(json.dumps({"slides": [{"slide": 2, "title": "Local edit only", "bullets": ["1.0 to 2.0 units"],
                         "evidence_ids": [evidence["slides"][0]["evidence_ids"][0]],
                         "figures": [{"path": str(figure_path), "label": "Fig. 2b", "source": "paper.txt, page-sequence 1"}],
                         "notes": {"transition": "Contrast this result with the limitation.", "uncertainty": "Tested samples only."}}]}), encoding="utf-8")
        edit_case = dict(case)
        edit_case.pop("template")
        edit_case["starting_deck"] = str(starting)
        edit_case_path = root / "edit_case.json"
        edit_case_path.write_text(json.dumps(edit_case), encoding="utf-8")
        edit_task = root / "edit_task.md"
        edit_task.write_text("Edit this starting deck. Change only slide 2. Keep exactly 2 slides for a 4 minute audience review.", encoding="utf-8")
        edit_out = root / "edit_output"
        assert run_auto(_auto_args(edit_case_path, edit_task, root / "edit_work", edit_out, edit_path)) == 0
        after = snapshot(edit_out / "presentation.pptx")
        assert before["slides"][0]["slide_sha256"] == after["slides"][0]["slide_sha256"]
        assert before["slides"][0]["notes_sha256"] == after["slides"][0]["notes_sha256"]
        assert before["slides"][1]["slide_sha256"] != after["slides"][1]["slide_sha256"]
        diff = _read_json(edit_out / "deck_diff.json")
        assert diff["local_preservation_pass"] and not diff["non_target_or_template_violations"]
        assert diff["targeted_slide_numbers"] == [2]
        edit_audit = _read_json(edit_out / "audit.json")
        assert edit_audit["status"] == "PASS", edit_audit["errors"]
        assert edit_audit["slides"][1]["images"][0]["status"] == "checked"
        assert _read_json(edit_out / "slide_plan.json")["inserted_figures"][0]["label"] == "Fig. 2b"
        assert _read_json(edit_out / "change_log.json")["versions"][-1]["rollback"]
        edited_plan = _read_json(edit_out / "slide_plan.json")
        assert edited_plan["slides"][1]["claim_curated"] is True
        assert edited_plan["slides"][1]["identified_visual_inserted"] is True
        assert edited_plan["scientific_final_gate"]["ready"] is False
        # Broad slide mentions do not authorize deletion: all original slide and
        # notes hashes survive, and the skipped operation is explicitly logged.
        delete_path = root / "unauthorized_delete.json"
        delete_path.write_text(json.dumps({"slides": [{"op": "delete", "slide": 1}]}), encoding="utf-8")
        unauthorized_out = root / "unauthorized_delete_output"
        assert run_auto(_auto_args(edit_case_path, edit_task, root / "unauthorized_delete_work",
                                   unauthorized_out, delete_path)) == 0
        unauthorized_after = snapshot(unauthorized_out / "presentation.pptx")
        assert len(unauthorized_after["slides"]) == 2
        for old, new in zip(before["slides"], unauthorized_after["slides"]):
            assert old["slide_sha256"] == new["slide_sha256"]
            assert old["notes_sha256"] == new["notes_sha256"]
        unauthorized_log = _read_json(unauthorized_out / "run_log.json")
        assert unauthorized_log["rejected_structural_edits"][0]["op"] == "delete"
        assert "Skipped unauthorized structural edit" in " ".join(unauthorized_log["uncertainties"])
        # The same operation is honored only with a separately parsed delete verb/target.
        delete_task = root / "authorized_delete_task.md"
        delete_task.write_text("Edit this starting deck. Delete slide 2. Keep exactly 1 slide for a 4 minute review.", encoding="utf-8")
        authorized_out = root / "authorized_delete_output"
        delete2_path = root / "authorized_delete.json"
        delete2_path.write_text(json.dumps({"slides": [{"op": "delete", "slide": 2}]}), encoding="utf-8")
        assert run_auto(_auto_args(edit_case_path, delete_task, root / "authorized_delete_work",
                                   authorized_out, delete2_path)) == 0
        authorized_after = snapshot(authorized_out / "presentation.pptx")
        assert len(authorized_after["slides"]) == 1
        assert authorized_after["slides"][0]["slide_sha256"] == before["slides"][0]["slide_sha256"]
        # An explicit add verb/target permits only that insertion point and preserves
        # both original slide parts; broad page mentions above did not permit it.
        add_task = root / "authorized_add_task.md"
        add_task.write_text("Edit this starting deck. Add a slide after slide 1. Keep exactly 3 slides for a 4 minute review.", encoding="utf-8")
        add_path = root / "authorized_add.json"
        add_path.write_text(json.dumps({"slides": [{
            "op": "add_after", "after": 1, "title": "Source review required",
            "bullets": ["No new scientific fact is asserted by this structural fixture."],
            "notes": {"transition": "Review the inserted page before use.", "uncertainty": "Curate against evidence.", "seconds": 80}
        }]}), encoding="utf-8")
        add_out = root / "authorized_add_output"
        assert run_auto(_auto_args(edit_case_path, add_task, root / "authorized_add_work",
                                   add_out, add_path)) == 0
        added_after = snapshot(add_out / "presentation.pptx")
        assert len(added_after["slides"]) == 3
        assert added_after["slides"][0]["slide_sha256"] == before["slides"][0]["slide_sha256"]
        assert added_after["slides"][2]["slide_sha256"] == before["slides"][1]["slide_sha256"]
        assert _read_json(add_out / "deck_diff.json")["local_preservation_pass"] is True
        assert not _read_json(add_out / "run_log.json")["rejected_structural_edits"]
        # A second edit to the same output is a versioned iteration, not a template rebuild.
        assert run_auto(_auto_args(case_path, task_path, root / "work", output, edit_path)) == 0
        iterated_log = _read_json(output / "change_log.json")
        assert iterated_log["delivery_version"] == "v002" and len(iterated_log["versions"]) == 2
        assert _read_json(output / "deck_diff.json")["local_preservation_pass"] is True
        # Structured edits also work during initial template generation.
        generated_edit_out = root / "generated_edit_output"
        assert run_auto(_auto_args(case_path, task_path, root / "generated_edit_work", generated_edit_out, edit_path)) == 0
        assert _read_json(generated_edit_out / "audit.json")["status"] == "PASS"
        assert "Local edit only" in json.dumps(_read_json(generated_edit_out / "slide_plan.json"))
        # Stale products are removed at render start, including explicit skip and
        # renderer failure. Contract paths come only from this invocation's records.
        png_dir = output / "png"
        png_dir.mkdir(exist_ok=True)
        (output / "presentation.pdf").write_bytes(b"stale")
        (png_dir / "slide-999.png").write_bytes(b"stale")
        skipped = render_deck(output / "presentation.pptx", output, root / "stale_skip_work", 2, no_render=True)
        assert skipped["pdf"] is None and skipped["png"] == []
        assert not (output / "presentation.pdf").exists() and not (png_dir / "slide-999.png").exists()
        (output / "presentation.pdf").write_bytes(b"stale")
        (png_dir / "slide-999.png").write_bytes(b"stale")
        original_which = shutil.which
        try:
            shutil.which = lambda name: "/definitely/missing/office" if name in {"soffice", "libreoffice"} else original_which(name)
            failed_render = render_deck(output / "presentation.pptx", output, root / "stale_fail_work", 2)
        finally:
            shutil.which = original_which
        assert failed_render["pdf"] is None and failed_render["png"] == []
        assert not (output / "presentation.pdf").exists() and not (png_dir / "slide-999.png").exists()
        failed_contract = _contract_result(strict_case, "partial", [], output, 2, initial_plan, render=failed_render)
        assert failed_contract["artifacts"]["pdf"] == "" and failed_contract["artifacts"]["png"] == []
        (output / "current.pdf").write_bytes(b"current")
        (output / "current.png").write_bytes(b"current")
        (png_dir / "unrecorded-stale.png").write_bytes(b"stale")
        current_contract = _contract_result(
            strict_case, "partial", [], output, 2, initial_plan,
            render={"pdf": str(output / "current.pdf"), "png": [str(output / "current.png")]})
        assert current_contract["artifacts"]["pdf"] == "current.pdf"
        assert current_contract["artifacts"]["png"] == ["current.png"]
        assert "png/unrecorded-stale.png" not in json.dumps(current_contract)
        # Feasible real-render smoke test using only the valid temporary template.
        if (shutil.which("soffice") or shutil.which("libreoffice")) and shutil.which("pdftoppm"):
            render_out = root / "render_output"
            assert run_auto(_auto_args(case_path, task_path, root / "render_work", render_out, no_render=False)) == 0
            render_log = _read_json(render_out / "run_log.json")
            assert (render_out / "presentation.pdf").is_file(), render_log["render"]["render_log"]
            assert render_log["render"]["pdf_pages"] == 2, render_log["render"]
            assert len(list((render_out / "png").glob("slide-*.png"))) == 2
            rendered_contract = _contract_result(strict_case, "partial", [], render_out, 2,
                                                 render_log["task"], render=render_log["render"])
            rendered_errors = verify_contract.verify(strict_case, rendered_contract, render_out)
            assert not rendered_errors, rendered_errors
            assert rendered_contract["artifacts"]["pdf"] == "presentation.pdf"
            assert rendered_contract["artifacts"]["png"] == ["png/slide-001.png", "png/slide-002.png"]
            print("presentation_pipeline real LibreOffice/PDF/PNG smoke test: PASS")
        else:
            print("presentation_pipeline real render smoke test: SKIP (renderer unavailable)")
    print("presentation_pipeline self-test: PASS (inheritance, notes, exact count, source exclusion, local preservation, contract pass/fail)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pptx", nargs="?", help="PPTX file to audit")
    parser.add_argument("--baseline", help="Original template or required starting deck; lineage parts must match it")
    parser.add_argument("--report", help="Write the complete JSON audit report here")
    parser.add_argument("--expected-slides", type=int, help="Required exact slide count")
    parser.add_argument("--min-font-pt", type=float, default=12.0, help="Minimum explicit slide font size (default: 12)")
    parser.add_argument("--aspect-tolerance", type=float, default=0.02, help="Maximum relative picture aspect deviation (default: 0.02)")
    parser.add_argument("--require-notes", action="store_true", help="Require non-empty notes on every slide")
    parser.add_argument("--case", help="Auto mode: case.json; requires --task, --work and --output")
    parser.add_argument("--task", help="Auto mode: task.md used for exact slide count and source discovery")
    parser.add_argument("--work", help="Auto mode: writable working directory")
    parser.add_argument("--output", help="Auto mode: final output directory")
    parser.add_argument("--edits", help="Optional UTF-8 JSON slide edit list for local/iterative editing")
    parser.add_argument("--no-render", action="store_true", help="Test/partial mode: explicitly skip PDF/PNG export")
    parser.add_argument("--self-test", action="store_true", help="Run built-in positive, negative and available real-render tests")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.case:
        if not all((args.task, args.work, args.output)):
            parser.error("auto mode requires --case, --task, --work and --output")
        try:
            return run_auto(args)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError, subprocess.TimeoutExpired) as exc:
            print(f"AUTO PPT ERROR: {exc}", file=sys.stderr)
            return 2
    if not args.pptx:
        parser.error("pptx is required unless --self-test is used")
    if args.expected_slides is not None and args.expected_slides < 1:
        parser.error("--expected-slides must be positive")
    if args.min_font_pt <= 0 or not 0 <= args.aspect_tolerance < 1:
        parser.error("font size must be positive and aspect tolerance must be in [0, 1)")
    report = None
    try:
        report = audit(args.pptx, baseline=args.baseline, expected_slides=args.expected_slides,
                       min_font_pt=args.min_font_pt, aspect_tolerance=args.aspect_tolerance,
                       require_notes=args.require_notes)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ET.ParseError) as exc:
        print("AUDIT ERROR: %s" % exc, file=sys.stderr)
        return 2
    text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.report:
        try:
            Path(args.report).write_text(text, encoding="utf-8")
        except OSError as exc:
            print("AUDIT ERROR: cannot write report: %s" % exc, file=sys.stderr)
            return 2
        print("AUDIT %s | slides=%d errors=%d warnings=%d | %s" %
              (report["status"], report["slide_count"], len(report["errors"]), len(report["warnings"]), args.report))
    else:
        sys.stdout.write(text)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
