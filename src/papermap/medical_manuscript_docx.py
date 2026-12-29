"""Bounded DOCX exchange. Never evaluate fields, refresh Zotero or resolve document links."""
from __future__ import annotations

import io
import json
import re
from copy import deepcopy
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from docx.oxml.ns import qn
from lxml import etree as xml

from .workbench.office import _xml

SECTIONS = ("front", "introduction", "methods", "results", "discussion")
HEADINGS = {
    "introduction": ("introduction", "background", "引言", "前言", "背景", "einleitung"),
    "methods": ("method", "methode", "methods", "materials and methods", "patients and methods", "方法", "资料与方法",
                "材料与方法", "資料與方法", "methoden"),
    "results": ("results", "结果", "結果", "ergebnisse"),
    "discussion": ("discussion", "讨论", "討論", "diskussion"),
}
MAX_DOCX = 8 * 1024**2
UNSAFE = "请选择不含修订、复杂对象或非 Zotero 域的普通 DOCX 文稿。"
LOCKED = "请按原顺序保留各节中的 Zotero 引用标记。"
ZOTERO = re.compile(r"\[\[Z[1-9][0-9]*\]\]")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _require(ok):
    if not ok:
        raise ValueError(UNSAFE)


def _document(data):
    _require(len(data) <= MAX_DOCX)
    with ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        _require(len(names) <= 512 and len(set(n.lower() for n in names)) == len(names))
        _require(sum(e.file_size for e in z.infolist()) <= 32 * 1024**2)
        for name in names:
            n = name.lower()
            _require(not n.startswith(("/", "\\")) and "\\" not in n and ".." not in n.split("/"))
            _require(not n.endswith((".bin", ".exe", ".dll")) and not n.startswith(
                ("_xmlsignatures/", "word/embeddings/", "word/activex/")))
            if n.endswith((".xml", ".rels")):
                root = _xml(z, name)  # bounded parser, rejects DTDs
                for child in root:
                    if child.get("TargetMode") == "External":
                        _require(child.get("Type", "").endswith("/hyperlink")
                                 and child.get("Target", "").lower().startswith(("https://", "http://", "mailto:")))
                    _require("macroenabled" not in child.get("ContentType", "").lower())
                if n.startswith("word/") and n != "word/document.xml":
                    _require(not any(e.tag in (W+"instrText", W+"fldSimple", W+"fldChar") for e in root.iter()))
        root = xml.fromstring(z.read("word/document.xml"), xml.XMLParser(resolve_entities=False, no_network=True))
    _require(root.tag == W+"document" and root.find(W+"body") is not None)
    unsafe = {W+n for n in ("del", "ins", "moveFrom", "moveTo", "object", "drawing",
              "pict", "altChunk", "footnoteReference", "endnoteReference", "commentReference", "delInstrText",
              "rPrChange", "pPrChange", "sectPrChange")}
    _require(not any(e.tag in unsafe for e in root.iter()))
    return root


def _kind(code):
    code = code.strip()
    if code.startswith("ADDIN ZOTERO_BIBL "):
        return "bibliography"
    _require(code.startswith("ADDIN ZOTERO_ITEM CSL_CITATION "))
    payload = json.loads(code.split("CSL_CITATION", 1)[1])
    _require(isinstance(payload, dict) and isinstance(payload.get("citationItems"), list)
             and payload["citationItems"])
    return "citation"


def _field_check(root):
    # Zotero bibliographies often span several paragraphs. Keep that tail intact.
    code = None
    separated = False
    bib = False
    split = None
    count = 0
    for i, p in enumerate(root.find(W+"body")):
        for node in p.iter():
            if node.tag == W+"fldSimple":
                _require(code is None)
                if _kind(node.get(W+"instr", "")) == "bibliography":
                    split = i if split is None else split
                else:
                    count += 1
            if node.tag == W+"instrText":
                _require(code is not None and not separated)
                code.append(node.text or "")
            if node.tag != W+"fldChar":
                continue
            key = node.get(W+"fldCharType")
            if key == "begin":
                _require(code is None)
                code, start, separated = [], i, False
            elif key == "separate":
                _require(code is not None and not separated and start == i)
                separated = True
                bib = _kind("".join(code)) == "bibliography"
                if bib and split is None:
                    split = start
            else:
                _require(key == "end" and separated and (bib or start == i))
                count += int(not bib)
                separated, code = False, None
    _require(code is None)
    if split:
        previous = root.find(W+"body")[split-1]
        label = "".join(t.text or "" for t in previous.iter(W+"t")).strip().lower()
        if label in ("references", "bibliography", "literaturverzeichnis", "参考文献", "參考文獻"):
            split -= 1
    return split, count


def _line(p, fields):
    """Only whole field nodes can move, never their inner instruction or result runs."""
    text, group = [], []
    for node in p:
        if node.tag == W+"pPr":
            continue
        controls = list(node.iter(W+"fldChar"))
        _require(len(controls) <= 1)
        control = controls[0].get(W+"fldCharType") if controls else None
        if group or control == "begin" or node.tag == W+"fldSimple":
            group.append(node)
            if node.tag == W+"fldSimple" or control == "end":
                key = f"[[Z{len(fields)+1}]]"
                fields[key] = group
                text.append(key)
                group = []
            continue
        _require(node.tag in (W+"r", W+"proofErr", W+"bookmarkStart", W+"bookmarkEnd", W+"hyperlink"))
        for child in node.iter():
            if child.tag == W+"t":
                text.append(child.text or "")
            if child.tag == W+"tab":
                text.append("\t")
            if child.tag in (W+"br", W+"cr"):
                text.append("\v")
    _require(not group)
    return "".join(text).replace("\v", "\u2028")


def _parse(data):
    root = _document(data)
    split, total = _field_check(root)
    blocks = {s: [] for s in SECTIONS}
    fields, headings, tail = {}, {}, []
    which = "front"
    for idx, p in enumerate(root.find(W+"body")):
        if p.tag == W+"sdt" and p.find("./"+W+"sdtPr/"+W+"tag") is not None:
            _require(p.find("./"+W+"sdtPr/"+W+"tag").get(W+"val") == "Taionis.Evidence.v1")
            _require(not any(e.tag in (W+"fldChar", W+"fldSimple") for e in p.iter()))
            continue
        if (split is not None and idx >= split) or p.tag == W+"sectPr":
            tail.append(p)
            continue
        _require(p.tag == W+"p")
        line = _line(p, fields)
        label = re.sub(r"^\d+[\s.、)]+", "", line.strip().lower()).rstrip(":：")
        heading = next((s for s, names in HEADINGS.items() if label in names), "")
        style = p.find("./"+W+"pPr/"+W+"pStyle")
        if heading and (style is None or style.get(W+"val") != "Title"):
            _require(SECTIONS.index(heading) > SECTIONS.index(which))
            which = heading
            headings[which] = p
        else:
            blocks[which].append((line, p))
    _require(len(fields) == total)
    sections = {s: "\n".join(line for line, _ in lines) for s, lines in blocks.items()}
    _require([tag for text in sections.values() for tag in ZOTERO.findall(text)] == list(fields))
    labels = {key: "".join(t.text or "" for n in nodes for t in n.iter(W+"t"))[:160]
              for key, nodes in fields.items()}
    return root, sections, headings, blocks, fields, tail, labels, split is not None


def read(data):
    try:
        _, sections, _, _, _, _, fields, bib = _parse(data)
        return sections, fields, bib
    except Exception:
        raise ValueError(UNSAFE) from None


def check(sections, original):
    for s in SECTIONS:
        if ZOTERO.findall(sections[s]) != ZOTERO.findall(original.get(s, "")):
            raise ValueError(LOCKED)


def _paragraph(text, fields, old=None):
    p = xml.Element(W+"p")
    if old is not None:
        # Do not silently discard inline objects, hyperlinks or bookmarks on edit.
        _require(all(e.tag in (W+"r", W+"proofErr", W+"pPr", W+"fldSimple") for e in old))
        props = old.find(W+"pPr")
        if props is not None:
            p.append(deepcopy(props))
    for part in re.split(r"(\[\[Z[1-9][0-9]*\]\]|\t|\u2028)", text):
        if not part:
            continue
        if part in fields:
            p.extend(deepcopy(fields[part]))
        else:
            run = xml.SubElement(p, W+"r")
            if part in ("\t", "\u2028"):
                xml.SubElement(run, W+("tab" if part == "\t" else "br"))
            else:
                node = xml.SubElement(run, W+"t")
                node.set(qn("xml:space"), "preserve")
                node.text = part
    return p


def instructions(doc):
    return [(e.tag, e.text, e.get(W+"instr"), e.get(W+"fldCharType")) for e in doc.iter()
            if e.tag in (W+"instrText", W+"fldSimple", W+"fldChar")]


def write(data, title, sections, labels, notes):
    if data is None:
        document = Document()
        document.add_heading(title, 0)
        stream = io.BytesIO()
        document.save(stream)
        data = stream.getvalue()
        sections = {**sections, "front": title + ("\n" + sections["front"] if sections["front"] else "")}
    root, original, headings, blocks, fields, tail, _, _ = _parse(data)
    check(sections, original)
    before_codes = instructions(root)
    body = root.find(W+"body")
    body[:] = []
    for s in SECTIONS:
        if s in headings:
            body.append(headings[s])
        elif s != "front" and sections[s]:
            heading = _paragraph(labels[s], {})
            props = xml.Element(W+"pPr")
            xml.SubElement(props, W+"pStyle", {W+"val": "Heading1"})
            heading.insert(0, props)
            body.append(heading)
        old = blocks[s]
        if sections[s] == original[s]:
            body.extend(p for _, p in old)
            continue
        lines = sections[s].split("\n") if sections[s] else []
        if len(lines) < len(old):
            _require(not any(e.tag in (W+"bookmarkStart", W+"bookmarkEnd", W+"sectPr", W+"hyperlink")
                             for _, p in old[len(lines):] for e in p.iter()))
        for i, line in enumerate(lines):
            prior, p = old[i] if i < len(old) else (None, None)
            body.append(p if line == prior else _paragraph(line, fields, p))
    body.extend(p for p in tail if p.tag != W+"sectPr")
    if notes:
        evidence = xml.SubElement(body, W+"sdt")
        props = xml.SubElement(evidence, W+"sdtPr")
        xml.SubElement(props, W+"tag", {W+"val": "Taionis.Evidence.v1"})
        xml.SubElement(props, W+"lock", {W+"val": "sdtContentLocked"})
        content = xml.SubElement(evidence, W+"sdtContent")
        for line in notes:
            content.append(_paragraph(line, {}))
    body.extend(p for p in tail if p.tag == W+"sectPr")
    result = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as source, ZipFile(result, "w", ZIP_DEFLATED) as out:
        for name in source.namelist():
            out.writestr(name, xml.tostring(root, encoding="UTF-8", xml_declaration=True)
                         if name == "word/document.xml" else source.read(name))
    payload = result.getvalue()
    # Re-parse the exported package before releasing it. Every Zotero instruction
    # must still be present, in order, including split codes and bibliography.
    check_root, check_sections, *_ = _parse(payload)
    _require(instructions(check_root) == before_codes and check_sections == sections)
    return payload
