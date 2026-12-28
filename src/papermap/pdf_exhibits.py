"""Locate numbered exhibits in displayed page coordinates, without a model call."""
from __future__ import annotations

import logging
import os
import re
import sys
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


def _scan(page):
    """Temporary OCR layer for image-only pages. No model downloads or PDF edits."""
    data = Path(os.environ.get("TESSDATA_PREFIX") or Path(sys.prefix) / "share" / "tessdata")
    if not (data / "eng.traineddata").is_file() or not hasattr(page, "get_layout"):
        return [], [], []
    # Limit the size of the temporary pixmap even for poster-sized pages.
    dpi = min(175, int(72 * (5_000_000 / max(1, page.rect.get_area())) ** .5))
    if dpi < 60:
        return [], [], []
    try:
        pix = page.get_pixmap(dpi=dpi)
        buf = pix.pdfocr_tobytes(language="eng", tessdata=str(data))
        with pymupdf.open(stream=buf, filetype="pdf") as temp:
            layer = temp[0]
            layer.get_layout()
            scale = layer.rect.torect(page.rect)
            areas = {"picture": [], "table": []}
            for *coords, kind in getattr(layer, "layout_information", None) or []:
                if kind in areas and len(coords) == 4:
                    pad = 10 if kind == "picture" else 7
                    region = (Rect(coords) * scale + (-pad, -pad, pad, pad)) & page.rect
                    areas[kind].append(region)
            # OCR splits a caption at word gaps, even between the label and title.
            lines = []
            for ln in sorted(_lines(layer), key=lambda a: (round(a.box.y0, 0), a.box.x0)):
                line = ln._replace(box=ln.box * scale)
                if (lines and abs(lines[-1].box.y0 - line.box.y0) < 2
                        and 0 <= line.box.x0 - lines[-1].box.x1 < 10):
                    last = lines.pop()
                    line = last._replace(box=last.box | line.box, text=last.text+" "+line.text)
                lines.append(line)
            return lines, areas["picture"], areas["table"]
    except (RuntimeError, ValueError, TypeError, OSError, ImportError) as exc:
        logging.getLogger(__name__).warning("OCR skipped on page %d: %s", page.number+1, exc)
        return [], [], []


def _captions(lines, *, scanned=False):
    for i, line in enumerate(lines):
        match = FIGURE.match(line.text) or TABLE.match(line.text)
        if not match:
            continue
        label = match[1]
        box, text, last = Rect(line.box), line.text, line
        # Join wrapped captions, including publishers that isolate the number.
        for nxt in lines[i+1:]:
            gap = nxt.box.y0 - box.y1
            if gap > 15 or (scanned and text != label and gap > 8):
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


def _isolated_plot(page, caption):
    # Sparse charts can be invisible to a text-based layout model. Only use
    # this when OCR finds no other text above the sole caption.
    scale = min(1, 1400/max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY,
                          clip=Rect(0, 0, page.rect.width, caption.y0-3))
    mask = pix.samples.translate(bytes(int(v < 180) for v in range(256)))
    area = Rect()
    for y in range(pix.height):
        line = mask[y*pix.stride:(y+1)*pix.stride]
        if line.count(b"\x01") >= 2:
            area |= Rect(line.find(b"\x01"), y, line.rfind(b"\x01")+1, y+1)
    return [area * pymupdf.Matrix(1/scale, 1/scale)] if not area.is_empty else []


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
    from .ocr import scan_like

    results, tables = {}, {}
    with pymupdf.open(pdf) as doc:
        for page in doc:
            lines = sorted(_lines(page), key=lambda ln: ln.box.y0)
            scanned = (sum(len(line.text) for line in lines) < 100
                       and not any(FIGURE.match(line.text) or TABLE.match(line.text) for line in lines)
                       and scan_like(page))
            if scanned:
                lines, pictures, grids = _scan(page)
            captions = list(_captions(lines, scanned=scanned))
            if not captions:
                continue
            art = pictures if scanned else _art(page)
            rules = list(_rules(page)) if any(c[0] is TABLE for c in captions) else []
            siblings = [box for kind, _, box, _ in captions if kind is FIGURE]
            if (scanned and not art and len(captions) == len(siblings) == 1
                    and siblings[0].y0 > 40 and not any(ln.box.y1 < siblings[0].y0 for ln in lines)):
                art = _isolated_plot(page, siblings[0])
            for kind, label, box, text in captions:
                if kind is TABLE:
                    rect = _table_box(page, box, captions, grids if scanned else art, rules)
                    if rect:
                        table = tables.setdefault(label.casefold(), dict(label=label, legend=text, parts=[]))
                        parts = table["parts"]
                        if not parts or (page.number == parts[-1]["page"] + 1 and
                                         re.search(r"continued|cont[.’']?d|续", text, re.I)):
                            parts.append(dict(page=page.number, rect=rect, ocr=scanned))
                    continue
                if scanned:
                    label = re.sub(r"(FIGURE|Figure|Fig\.)(?=\d)", r"\1 ", label)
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


def _grid_lines(rules):
    """Group collinear ruling fragments, retaining gaps for spanning cells."""
    edges = []
    for pos, start, end in sorted(rules):
        if not edges or pos - edges[-1][0] > 2:
            edges.append((pos, []))
        edges[-1][1].append((start, end))
    return edges


def _ruled_rows(page, region):
    # Where a grid is present, use the actual dividers instead of inferring
    # extra columns from whitespace inside confidence intervals.
    from bisect import bisect_right

    horizontal, vertical = [], []
    for drawing in page.get_drawings():
        r = drawing["rect"]
        if r.height <= 2 and r.width >= 8 and region.contains(r):
            horizontal.append((r.y0, r.x0, r.x1))
        # Outer rules sometimes extend through the title on a continued page.
        if (region.x0 <= r.x0 <= region.x1 and r.width <= 2
                and min(r.y1, region.y1) - max(r.y0, region.y0) >= 5):
            vertical.append((r.x0, r.y0, r.y1))
    cols, rows = _grid_lines(vertical), _grid_lines(horizontal)
    xs, ys = [a for a, _ in cols], [a for a, _ in rows]
    if not (3 <= len(xs) <= 129 and len(ys) >= 3 and len(xs)*len(ys) <= 50000
            and xs[-1]-xs[0] >= .7*region.width and ys[-1]-ys[0] >= .6*region.height):
        return []
    # A few borders on the last row alone do not establish a grid.
    if any(sum(end-start for start, end in segs) < .5*region.height for _, segs in cols):
        return []
    if any(b-a < 5 for axis in (xs, ys) for a, b in zip(axis, axis[1:])):
        return []
    # A missing internal divider joins the cell to its left or the row above.
    def begins(edges, index, midpoint):
        while index and not any(a-1 <= midpoint <= b+1 for a, b in edges[index][1]):
            index -= 1
        return index

    cells = [[[] for x in xs[1:]] for y in ys[1:]]
    for word in page.get_text("words", clip=region):
        x, y = (word[0]+word[2])/2, (word[1]+word[3])/2
        if not (xs[0] <= x < xs[-1] and ys[0] <= y < ys[-1]):
            if not re.fullmatch(r"\W*(?:continued|cont[.’']?d)\W*", word[4], re.I):
                return []  # This grid misses part of the printed table.
            continue
        i, j = bisect_right(ys, y)-1, bisect_right(xs, x)-1
        row = begins(rows, i, (xs[j]+xs[j+1])/2)
        col = begins(cols, j, (ys[i]+ys[i+1])/2)
        cells[row][col].append(word[4])
    if not any(sum(bool(c) for c in row) >= 2 for row in cells):
        return []
    return [[" ".join(c) for c in row] for row in cells]


def draft_rows(pdf, part):
    """A single PDF segment only. Multiple pages may have different inferred columns."""
    with pymupdf.open(pdf) as doc:
        page = doc[part["page"]]
        region = Rect(part["rect"]) * page.derotation_matrix
        ruled = _ruled_rows(page, region)
        if ruled:
            return ruled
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
