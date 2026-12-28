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


def _rules(page):
    # Word and some typesetters emit a separate segment for each cell.
    rows = {}
    for drawing in page.get_drawings():
        r = drawing["rect"] * page.rotation_matrix
        if r.height <= 3 and r.width >= 8:
            rows.setdefault(round(r.y0), []).append(r)
    for _, row in sorted(rows.items()):
        merged = None
        for r in sorted(row, key=lambda b: b.x0):
            if merged is None or r.x0 > merged.x1 + 4:
                if merged is not None:
                    yield merged
                merged = Rect(r)
            else:
                merged.x1 = max(merged.x1, r.x1)
                merged.y1 = max(merged.y1, r.y1)
        yield merged


def _table_box(page, title, captions, art, rules):
    y = title.y1
    stop = min((b.y0 for _, _, b, _ in captions if b.y0 > y+2 and
                b.x0 < title.x1 and b.x1 > title.x0), default=page.rect.height)
    # A grid (or a rasterized table) often gives us the complete boundary.
    blocks = [r for r in art if r.width >= 80 and r.height >= 30
              and r.y0 <= y+54 and y+30 <= r.y1 <= stop+3
              and r.y0 >= title.y0-60 and r.x0 < title.x1 and r.x1 > title.x0]
    if blocks:
        area = Rect(max(blocks, key=lambda r: r.get_area()))
        area.y0 = max(area.y0, y+1)
    else:
        # Three-line tables have no vertical borders. Pair the first rule
        # below the caption with the last matching rule before the next title.
        start = next((r for r in rules if y-1 <= r.y0 <= y+52 and r.width >= 80 and
                      r.x0 < title.x1 and r.x1 > title.x0), None)
        if start is None:
            return None
        ends = [r for r in rules if start.y0+24 < r.y0 < min(stop, page.rect.height*.94)
                and abs(r.x0-start.x0) < 6 and abs(r.x1-start.x1) < 6]
        if not ends:
            return None
        area = Rect(start.x0, start.y0, start.x1, ends[-1].y1)
    return tuple((area + (-3, -2, 3, 2)) & page.rect & Rect(0, y, page.rect.width, stop))


def extract(pdf: Path) -> tuple[list[dict], list[dict]]:
    results, tables = {}, {}
    with pymupdf.open(pdf) as doc:
        for page in doc:
            lines = sorted(_lines(page), key=lambda ln: ln.box.y0)
            captions = list(_captions(lines))
            if not captions:
                continue
            art = _art(page)
            rules = list(_rules(page)) if any(c[0] is TABLE for c in captions) else []
            siblings = [box for kind, _, box, _ in captions if kind is FIGURE]
            for kind, label, box, text in captions:
                if kind is TABLE:
                    rect = _table_box(page, box, captions, art, rules)
                    if rect:
                        table = tables.setdefault(label.casefold(), dict(label=label, legend=text, parts=[]))
                        parts = table["parts"]
                        if not parts or (page.number == parts[-1]["page"] + 1 and
                                         re.search(r"continued|cont[.’']?d|续", text, re.I)):
                            parts.append(dict(page=page.number, rect=rect))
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
    return sorted(results.values(), key=order), list(tables.values())


def find(pdf: Path) -> list[dict]:
    return extract(pdf)[0]


def draft_rows(pdf, part):
    """A single PDF segment only. Multiple pages may have different inferred columns."""
    with pymupdf.open(pdf) as doc:
        page = doc[part["page"]]
        region = Rect(part["rect"]) * page.derotation_matrix
        found = page.find_tables(clip=region)
        candidates = []
        for table in found.tables:
            bbox = Rect(table.bbox)
            overlap = (region & bbox).get_area()
            if (table.row_count >= 2 and table.col_count >= 2
                    and table.row_count * table.col_count <= 50000
                    and overlap > .4 * region.get_area() and overlap > .8 * bbox.get_area()):
                candidates.append(table)
        if len(candidates) != 1:
            return []
        rows = [[(s or "").strip() for s in row] for row in candidates[0].extract()]
        # Detectors can turn a blank gutter into an entire extra column.
        keep = [i for i, col in enumerate(zip(*rows)) if any(col)]
        return [[row[i] for i in keep] for row in rows] if len(keep) >= 2 else []
