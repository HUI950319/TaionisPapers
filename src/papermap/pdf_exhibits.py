"""Locate numbered exhibits in displayed page coordinates, without a model call."""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

import pymupdf

Rect = pymupdf.Rect
_PREFIX = r"(?:(?:Extended Data|Supplementary|Supplemental)\s+|e)?"
_END = r"(?=$|[.．|:：、(（]|\s+(?!shows?\b|illustrates?\b|presents?\b|depicts?\b|summari[sz]es?\b))"
FIGURE = re.compile(r"^(" + _PREFIX + r"(?:Fig(?:ure)?\.?|图)\s*S?\d+[a-z]?)" + _END, re.I)
TABLE = re.compile(r"^(" + _PREFIX + r"(?:Table|表)\s*(?:S?\d+[a-z]?|[IVX]+))" + _END, re.I)


class Line(NamedTuple):
    box: Rect
    text: str
    size: float
    block: int


def _lines(page):
    # A PDF block can hold both columns. Keep the individual line positions.
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for i, block in enumerate(page.get_text("dict", flags=flags)["blocks"]):
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if text:
                yield Line(Rect(line["bbox"]) * page.rotation_matrix, " ".join(text.split()),
                           max(s["size"] for s in line["spans"]), i)


def _captions(lines):
    for i, line in enumerate(lines):
        match = FIGURE.match(line.text) or TABLE.match(line.text)
        if not match:
            continue
        label = match[1]
        box, text, last = Rect(line.box), line.text, line
        # Join wrapped captions, including publishers that isolate the number.
        for nxt in lines[i+1:]:
            gap = nxt.box.y0 - box.y1
            if gap > 15:
                break
            if gap < -3 or abs(nxt.box.x0 - line.box.x0) > 18:
                continue
            if FIGURE.match(nxt.text) or TABLE.match(nxt.text):
                break
            if text != label and nxt.block != last.block and (
                    gap > max(4, line.size * .8) or abs(nxt.size - line.size) > 1.2 or
                    (box.width > 100 and nxt.box.width < box.width * .4 and not text.endswith((",", "-")))):
                break
            text += " " + nxt.text
            last = nxt
            box |= nxt.box
            if len(text) >= 3000:
                break
        if text != label or match.re is TABLE:
            yield match.re, label, box, text[:3000]


def _art(page):
    # Some journals split one plot over many adjacent image tiles. Enclosing
    # borders around both figure and caption must not count as another panel.
    rot = page.rotation_matrix
    images = [Rect(obj["bbox"]) * rot for obj in page.get_image_info()]
    drawings = page.get_drawings()
    if hasattr(page, "cluster_drawings") and len(drawings) < 5000:
        paths = [r * rot for r in page.cluster_drawings()]
    else:
        paths = [d["rect"] * rot for d in drawings]
    return [r for r in images + paths if r.width >= 18 and r.height >= 12 and
            r.get_area() < .93 * page.rect.get_area()]


def _figure_box(page, caption, siblings, lines, art, *, previous=False):
    bounds = page.rect
    y = bounds.height if previous else caption.y0
    # Only divide a page when two independent figure numbers share a row.
    left, right, top = 0, bounds.width, 0
    for other in siblings:
        if other == caption:
            continue
        if abs(other.y0-y) < 14:
            if other.x0 > caption.x0:
                right = min(right, other.x0)
            else:
                left = max(left, other.x1)
        elif other.y1 < y and other.x0 < caption.x1 and other.x1 > caption.x0:
            top = max(top, other.y1)
    candidates = [r for r in art if r.y0 >= top-2 and r.y1 <= y + 3
                  and r.x0 >= left-4 and r.x1 <= right+4]
    anchors = [r for r in candidates if r.x1 >= caption.x0-12 and r.x0 <= caption.x1+12
               and y-r.y1 <= (bounds.height*.23 if previous else 72)]
    if not anchors:
        return None
    # Grow from the closest panel. A labelled two-column figure can include
    # adjacent panels, but a column of prose must not expand the selection.
    area = Rect(max(anchors, key=lambda r: (r.y1, r.get_area())))
    for r in sorted(candidates, key=lambda a: -a.y1):
        if r.y1 < area.y0-36 or r.x1 < area.x0-42 or r.x0 > area.x1+42:
            continue
        if r.x0 > caption.x1+32 and r.x0 > area.x1+10:
            continue
        area |= r
    if area.width < 48 or area.height < 30:
        return None
    # Include nearby panel labels, tick text and legends drawn as PDF text.
    margin = area + (-26, -12, 26, 18)
    for ln in lines:
        if (ln.box.y1 <= y+1 and ln.box.y0 >= top and left <= ln.box.x0 and ln.box.x1 <= right
                and margin.contains(ln.box) and len(ln.text) <= 60
                and not (FIGURE.match(ln.text) or TABLE.match(ln.text))):
            area |= ln.box
    return tuple((area + (-4, -4, 4, 4)) & bounds & Rect(left, top, right, max(y-1, area.y1)))


def find(pdf: Path) -> list[dict]:
    results = {}
    with pymupdf.open(pdf) as doc:
        for page in doc:
            lines = sorted(_lines(page), key=lambda ln: ln.box.y0)
            captions = list(_captions(lines))
            if not captions:
                continue
            art = _art(page)
            siblings = [box for kind, _, box, _ in captions if kind is FIGURE]
            for kind, label, box, text in captions:
                if kind is not FIGURE:
                    continue
                label = label.replace("Figure", "Fig.").replace("Fig ", "Fig. ")
                if label in results:
                    continue
                num = page.number
                rect = _figure_box(page, box, siblings, lines, art)
                if rect is None and num and box.y0 <= page.rect.height * .15:
                    num -= 1
                    prev = doc[num]
                    rect = _figure_box(prev, box, [], list(_lines(prev)), _art(prev), previous=True)
                if rect:
                    results[label] = dict(label=label, page=num, rect=rect, legend=text)
    def order(f):
        return (bool(re.match(r"(?:Extended|Supplement|eFig|Fig(?:ure)?\.?\s*S)", f["label"], re.I)),
                int(re.search(r"\d+", f["label"])[0]))
    return sorted(results.values(), key=order)
