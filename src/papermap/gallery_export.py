"""Offline export of selected PDF crops, optional notes and matching saved readings."""
from __future__ import annotations

import hashlib
import json
import re
from io import BytesIO

from . import gallery_marks, i18n, medical_gallery as med

MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
CHANGED = i18n.L("图表、批注或解读已变化，请重新打开导出窗口。")


def prepare(config, registry, pipeline, body):
    refs, reading = body.get("items"), body.get("reading", 0)
    if not isinstance(refs, list) or not 1 <= len(refs) <= 6 or type(reading) is not int:
        raise med.GalleryError(med.INVALID)
    view = med.comparison(registry, pipeline, refs, i18n.content_language(config), reading, minimum=1)
    if refs != view["refs"] or (body.get("source_key") and body["source_key"] != view["source_key"]):
        raise med.GalleryError(med.STALE)
    sources, saved = view["sources"], view["saved"]
    if sum(len(s["parts"]) for s in sources) > 12:
        raise med.GalleryError(med.TOO_LARGE)
    gallery_marks.attach(registry, sources)
    answer = view["answer"]
    for i, s in enumerate(sources):
        mark = s.pop("mark")
        s["note"] = mark["note"] if mark else ""
        s["finding"] = answer["findings"][i] if answer else ""
        s["model"] = saved["model"] if saved else ""
        # A legacy general explanation has no crop key. Only reuse verified medical readings.
        if not answer and s["kind"] == "f":
            row = registry.one("SELECT explanation,model FROM medical_figure_readings "
                               "WHERE paper_id=? AND figure_id=? AND source_key=?",
                               (s["pid"], s["parts"][0]["crop"]["id"], s["ref"].split(":")[-1]))
            if row:
                s["finding"], s["model"] = row["explanation"], row["model"] or ""
    stamp = [view["source_key"], list(saved) if saved else None,
             [[s["finding"], s["model"], s["note"]] for s in sources]]
    view["version"] = hashlib.sha256(json.dumps(stamp).encode()).hexdigest()
    return view


def export(config, registry, pipeline, body, fmt):
    view = prepare(config, registry, pipeline, body)
    if fmt == "preview":
        return dict(ok=True, version=view["version"], joint=bool(view["answer"]),
                    notes=sum(bool(s["note"]) for s in view["sources"]),
                    findings=sum(bool(s["finding"]) for s in view["sources"]),
                    names=[name(s) for s in view["sources"]])
    if body.get("version") != view["version"] or type(body.get("notes", False)) is not bool:
        raise med.GalleryError(CHANGED)
    images = iter(med.crop_images(config, view["sources"]))
    for s in view["sources"]:
        if not body.get("notes"):
            s["note"] = ""
        for part in s["parts"]:
            part["png"] = next(images)
    lang = i18n.config_language(config)

    def tr(text):
        return i18n.translate(lang, text)

    data = (word if fmt == "docx" else slides)(view, tr)
    if prepare(config, registry, pipeline, body)["version"] != view["version"]:
        raise med.GalleryError(CHANGED)
    return data


def clean(text):
    # Captions may contain PDF control characters that are invalid in Office XML.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", text or "")


def name(source):
    return " ".join(str(v) for v in (source["author"], source["year"], source["label"]) if v)


def origin(source, page):
    doi = source["doi"]
    return f"PDF p. {page}" + (f"    DOI {doi}" if doi else "")


def heading(view, tr):
    if view["cross"]:
        return tr("跨论文对比")
    return tr("联合解读") if view["answer"] else tr("文献图表")


def studies(sources):
    grouped = {}
    for i, s in enumerate(sources, 1):
        group = grouped.setdefault(s["pid"], (s, []))
        group[1].append(f"[{i}] {s['label']}")
    for s, labels in grouped.values():
        yield "  ".join([str(s["author"] or ""), str(s["year"] or ""), *labels]), s


def overview(view, tr):
    if view["answer"]:
        for key, label in (("synthesis", tr("可比性与差异") if view["cross"] else tr("联合发现")),
                           ("limits", tr("局限与核查"))):
            entry = view["answer"][key]
            yield label, clean(entry["text"]) + "  " + " ".join(f"[{i}]" for i in entry["sources"])


def attribution(view, tr):
    saved = view["saved"]
    return "    ".join([tr("AI 联合解读"), saved["model"], saved["created_at"][:10], tr("请对照原文核验")])


def save(document):
    out = BytesIO()
    document.save(out)
    return out.getvalue()


def fit(png, w, h):
    from PIL import Image
    with Image.open(BytesIO(png)) as image:
        ratio = image.width / image.height
    return min(w, h * ratio), min(h, w / ratio)


def word(view, tr):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()
    doc.core_properties.author = "Taionis Papers"
    doc.core_properties.title = heading(view, tr)
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Inches(1)
    for style, size in (("Normal", 12), ("Title", 18), ("Heading 1", 15), ("Heading 2", 13), ("Caption", 10)):
        obj = doc.styles[style]
        obj.font.name, obj.font.size = "Times New Roman", Pt(size)
        obj.font.italic = False
        obj.font.color.rgb = RGBColor.from_string("374552" if style == "Caption" else "000000")
        fonts = obj.element.rPr.rFonts
        for attr in list(fonts.attrib):
            if "theme" in attr.lower():
                del fonts.attrib[attr]
        fonts.set(qn("w:eastAsia"), "宋体")
        obj.paragraph_format.space_before = Pt(0)
        obj.paragraph_format.space_after = Pt(6)
        obj.paragraph_format.line_spacing = 1.1
    for border in doc.styles["Title"].element.xpath("./w:pPr/w:pBdr/*"):
        border.set(qn("w:val"), "nil")

    def para(text, style="Normal", *, new=False, keep=False):
        p = doc.add_paragraph(clean(text), style)
        p.paragraph_format.page_break_before = new
        p.paragraph_format.keep_with_next = keep
        p.paragraph_format.keep_together = False
        p.paragraph_format.widow_control = True
        return p

    def block(label, text):
        h = para(label, "Heading 2", keep=True)
        h.paragraph_format.space_before = Pt(8)
        para(text)

    if view["answer"]:
        para(heading(view, tr), "Title", keep=True)
        para(attribution(view, tr), "Caption")
        for label, text in overview(view, tr):
            block(label, text)
        for label, s in studies(view["sources"]):
            h = para(label, "Heading 2", keep=True)
            h.paragraph_format.space_before = Pt(9)
            para(s["title"])
            if s["doi"]:
                para("DOI " + s["doi"], "Caption")
    for i, s in enumerate(view["sources"], 1):
        for j, part in enumerate(s["parts"]):
            suffix = f"  ({j+1}/{len(s['parts'])})" if len(s["parts"]) > 1 else ""
            para(f"[{i}]  {name(s)}{suffix}", "Heading 1", new=bool(doc.paragraphs), keep=True)
            para(s["title"], keep=True)
            para(origin(s, part["page"]), "Caption", keep=True)
            width, height = fit(part["png"], 6.5, 5.05 if not j else 6.6)
            p = para("")
            p.alignment = 1
            p.add_run().add_picture(BytesIO(part["png"]), Inches(width), Inches(height))
            if not j:
                para(s["legend"], "Caption")
                if s["finding"]:
                    block(tr("AI 解读") + "    " + s["model"], s["finding"])
                if s["note"]:
                    block(tr("个人批注"), s["note"])
    return save(doc)



def _chunks(text, width, size, lines):
    """Keep text editable and paginate at word boundaries, including unspaced CJK."""
    import unicodedata

    capacity = int(width * 72 / size * .91)
    used, rows, start = 0, 1, 0
    for token in re.finditer(r"[A-Za-z0-9]{1,12}|.", text, re.S):
        word = token.group()
        n = sum(1 if unicodedata.east_asian_width(c) in "WF" else .64 for c in word)
        if word == "\n" or used + n > capacity:
            rows += 1
            used = 0
        if rows > lines:
            yield text[start:token.start()].strip(), lines
            start, rows = token.start(), 1
        if word != "\n":
            used += n
    if text[start:].strip():
        yield text[start:].strip(), rows


def slides(view, tr):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt
    from pptx.oxml.xmlchemy import OxmlElement

    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13+1/3), Inches(7.5)
    deck.core_properties.author = "Taionis Papers"
    deck.core_properties.title = heading(view, tr)
    ink, teal, muted = "142E3D", "116956", "435F70"

    def box(slide, text, x, y, w, h, size, color=ink, bold=False):
        shape = slide.shapes.add_textbox(*(Inches(v) for v in (x, y, w, h)))
        frame = shape.text_frame
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.text = clean(text)
        for p in frame.paragraphs:
            p.line_spacing = Pt(size * 1.32)
            p.space_before = p.space_after = Pt(0)
            p.font.name = "Calibri"
            east_asian = OxmlElement("a:ea")
            east_asian.set("typeface", "Microsoft YaHei")
            p.font._element.append(east_asian)
            p.font.size, p.font.bold = Pt(size), bold
            p.font.color.rgb = RGBColor.from_string(color)

    def page(title, footer):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        box(slide, title, .58, .28, 12.2, .64, 25, teal, True)
        box(slide, footer, .6, 6.91, 11.4, .44, 11, muted)
        box(slide, str(len(deck.slides)), 12.4, 6.91, .5, .36, 12, teal, True)
        return slide

    def sections(slide, title, footer, blocks, x=.6, w=12.1, size=18):
        y = 1.14
        # On a continuation slide the text can use the full width.
        for label, content in blocks:
            remaining = clean(content).strip()
            while remaining:
                chunk, rows = next(_chunks(remaining, w, size, 14))
                height = (rows + .3) * size * 1.32 / 72
                if y + height + .38 > 6.78 and (y > 1.14 or x > .6):
                    slide = page(title, footer)
                    x, y, w = .6, 1.14, 12.1
                    continue
                box(slide, label, x, y, w, .34, 14, teal, True)
                box(slide, chunk, x, y + .38, w, height, size)
                y += height + .59
                remaining = remaining[len(chunk):].strip()

    sources = view["sources"]
    if len(sources) > 1:
        title, footer = heading(view, tr), "Taionis Papers"
        records = [(label, s["title"] or s["doi"] or s["label"]) for label, s in studies(sources)]
        size = 25 if len(records) == 1 else 20
        fits = len(records) <= 2 and all(len(list(_chunks(clean(t), 11.55, size, 4))) == 1 for _, t in records)
        if fits:
            cover = deck.slides.add_slide(deck.slide_layouts[6])
            fill = cover.background.fill
            fill.solid()
            fill.fore_color.rgb = RGBColor.from_string("103E40")
            box(cover, title, .86, .79, 11.55, 1, 34, "FFFFFF", True)
            for n, (label, t) in enumerate(records):
                y = 2.54 if len(records) == 1 else 2.02 + n * 2.25
                box(cover, label, .9, y, 11.55, .38, 16, "8BE0C6", True)
                box(cover, t, .9, y + .48, 11.55, 2 if len(records) == 1 else 1.64, size, "FFFFFF")
            box(cover, footer, .9, 6.72, 6, .4, 13, "B0DAD2")
        else:
            sections(page(title, footer), title, footer, records, size=15)
    if view["answer"]:
        title, footer = tr("AI 联合解读"), attribution(view, tr)
        sections(page(title, footer), title, footer, overview(view, tr))

    for i, s in enumerate(sources, 1):
        for j, part in enumerate(s["parts"]):
            suffix = f"  ({j+1}/{len(s['parts'])})" if len(s["parts"]) > 1 else ""
            title, footer = f"[{i}]  {name(s)}{suffix}", origin(s, part["page"])
            slide = page(title, footer)
            slide.notes_slide.notes_text_frame.text = clean("\n".join([
                s["title"] or "", footer, s["legend"]]))
            blocks = []
            if not j:
                if len(sources) == 1:
                    blocks.append((tr("论文"), s["title"] or s["label"]))
                if s["finding"]:
                    blocks.append((tr("AI 解读") + "    " + s["model"], s["finding"]))
                else:
                    blocks.append((tr("原文图注与表题"), s["legend"]))
                if s["note"]:
                    blocks.append((tr("个人批注"), s["note"]))
            max_width = 7.22 if blocks else 12.1
            w, h = fit(part["png"], max_width, 5.65)
            slide.shapes.add_picture(BytesIO(part["png"]), Inches(.58+(max_width-w)/2),
                                     Inches(1.03+(5.65-h)/2), Inches(w), Inches(h))
            sections(slide, title, footer, blocks, x=8.08, w=4.7, size=16)
    return save(deck)
