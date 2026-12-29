"""Locate numbered exhibits in displayed page coordinates, without a model call."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import NamedTuple

import pymupdf

from . import exhibit_layout, exhibit_settings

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


def _scan(page, language="eng", engine="layout", warnings=None):
    """Temporary OCR layer for image-only pages. No model downloads or PDF edits."""
    data = exhibit_settings.tessdata()
    if language == "off":
        return [], [], []
    if not all((data / (code+".traineddata")).is_file() for code in language.split("+")):
        if warnings is not None and "OCR" not in warnings:
            warnings.append("OCR")
        return [], [], []
    # Limit the size of the temporary pixmap even for poster-sized pages.
    dpi = min(175, int(72 * (5_000_000 / max(1, page.rect.get_area())) ** .5))
    if dpi < 60:
        return [], [], []
    try:
        pix = page.get_pixmap(dpi=dpi)
        buf = pix.pdfocr_tobytes(language=language, tessdata=str(data))
        with pymupdf.open(stream=buf, filetype="pdf") as temp:
            layer = temp[0]
            scale = layer.rect.torect(page.rect)
            areas = exhibit_layout.regions(layer, engine, warnings)
            for kind, boxes in areas.items():
                pad = 10 if kind == "picture" else 7
                areas[kind] = [(r * scale + (-pad, -pad, pad, pad)) & page.rect for r in boxes]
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
        if warnings is not None and "OCR" not in warnings:
            warnings.append("OCR")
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
        # Running journal logos close to a chart are not extra panels.
        if (r.y1 < .10*bounds.height and r.width < .20*bounds.width
                and r.y1 < area.y0-10 and r.height < 40):
            continue
        if r.y1 < area.y0-36 or r.x1 < area.x0-42 or r.x0 > area.x1+42:
            continue
        if r.x0 > caption.x1+32 and r.x0 > area.x1+10:
            continue
        area |= r
    if area.width < 48 or area.height < 30:
        return None
    # Include nearby panel labels, tick text and legends drawn as PDF text.
    # Tiny vector tick labels and panel letters may be outlines, not text.
    if len(candidates) >= 3 and area.width > bounds.width*.5:
        band = area + (-30, -13, 20, 10)
        for d in page.get_drawings():
            glyph = d["rect"] * page.rotation_matrix
            if (band.contains(glyph) and 1 < glyph.height < 12 and 1 < glyph.width < 15
                    and top < glyph.y0 and glyph.y1 < y and left <= glyph.x0 and glyph.x1 <= right):
                area |= glyph
    margin = area + (-36, -12, 26, 18)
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


def _side_table(page, title, grids):
    # Vertical text on an otherwise upright page. In this orientation the
    # matching horizontal rules are vertical. Exclude the adjacent prose column.
    bars = sorted((r for d in page.get_drawings() if (r := d["rect"] * page.rotation_matrix).width < 3
                   and r.height >= 100 and r.x0 >= title.x1-1), key=lambda r: r.x0)
    for start in bars:
        if start.x0 > title.x1+36 or start.y0 > title.y1 or start.y1 < title.y0:
            continue
        ends = [r for r in bars if r.x0 > start.x0+25 and abs(r.y0-start.y0) < 5
                and abs(r.y1-start.y1) < 5]
        if ends:
            return tuple(Rect(start.x0-2, start.y0-3, ends[-1].x1+2, start.y1+3) & page.rect)
    for r in grids:
        if abs(r.x0-title.x1) <= 32 and r.height > 100 and r.width > 30 and r.y0 < title.y1 and r.y1 > title.y0:
            return tuple((r + (-3,-3,3,3)) & page.rect)
    return None


def _alternate_figure(page, box, art, pictures, captions):
    # Side captions have a panel aligned to their top edge in the other column.
    for r in [*pictures, *art]:
        if (r.width >= 90 and r.height >= 55 and abs(r.y0-box.y0) <= 16
                and (0 <= box.x0-r.x1 <= 32 or 0 <= r.x0-box.x1 <= 32)
                and not any(b != box and 0 < b.y0-r.y1 < 36 and b.intersects(r+(-1,0,1,36))
                            for _, _, b, _ in captions)):
            return tuple((r+(-4,-4,4,4)) & page.rect)
    # Some publishers print the legend above a plot. Require a layout prediction.
    for r in pictures:
        if (r.width >= 90 and r.height >= 55 and 0 <= r.y0-box.y1 <= 42
                and r.x0 <= box.x1+24 and r.x1 >= box.x0
                and not any(k is FIGURE and 0 < b.y0-r.y1 < 36 and b.x0 < r.x1 and b.x1 > r.x0
                            for k, _, b, _ in captions)):
            return tuple((r+(-8,-7,8,7)) & page.rect & Rect(0, box.y1, page.rect.width, page.rect.height))
    return None


def _expand_panels(page, box, rect, art, lines, pictures):
    # A small bottom panel can belong to a tall composite separated by white gaps.
    area = Rect(rect)
    for r in pictures:
        if (r.y1 <= box.y0+2 and (area & r).get_area() > .6*area.get_area()
                and r.height > 1.5*area.height):
            return tuple((r+(-4,-4,4,4)) & page.rect & Rect(0, 0, page.rect.width, box.y0))
    panels = [r for r in art if r.y0 > .1*page.rect.height and r.y1 <= box.y0 and
              r.width >= 80 and r.height >= 36 and r.x0 >= box.x0-16 and r.x1 <= box.x1+16]
    if len(panels) < 4:
        return rect
    for r in sorted(panels, key=lambda a: -a.y1):
        if (area+(-55,-95,55,0)).intersects(r):
            area |= r
    if area.height < 2*Rect(rect).height:
        return rect
    margin = area + (-10, -35, 10, 4)
    for ln in lines:
        if margin.contains(ln.box):
            if len(ln.text) > 75 or FIGURE.match(ln.text) or TABLE.match(ln.text):
                return rect
            area |= ln.box
    return tuple((area + (-4,-4,4,4)) & page.rect)


def extract(pdf: Path, *, engine="layout", language="eng", warnings=None) -> tuple[list[dict], list[dict]]:
    from .ocr import scan_like

    results, tables = {}, {}
    with pymupdf.open(pdf) as doc:
        for page in doc:
            lines = sorted(_lines(page), key=lambda ln: ln.box.y0)
            scanned = (sum(len(line.text) for line in lines) < 100
                       and not any(FIGURE.match(line.text) or TABLE.match(line.text) for line in lines)
                       and scan_like(page))
            if scanned:
                if engine == "layout" and language == "eng" and warnings is None:
                    lines, pictures, grids = _scan(page)
                else:
                    lines, pictures, grids = _scan(page, language, engine, warnings)
            captions = list(_captions(lines, scanned=scanned))
            if not captions:
                continue
            art = pictures if scanned else _art(page)
            rules = list(_rules(page)) if any(c[0] is TABLE for c in captions) else []
            siblings = [box for kind, _, box, _ in captions if kind is FIGURE]
            if (scanned and not art and len(captions) == len(siblings) == 1
                    and siblings[0].y0 > 40 and not any(ln.box.y1 < siblings[0].y0 for ln in lines)):
                art = _isolated_plot(page, siblings[0])
            # Native pages use layout only for ambiguous candidates. Never run
            # OCR on these pages, and never create items without a numbered caption.
            regions = {"picture": pictures, "table": grids} if scanned else None

            def layout(key):
                nonlocal regions
                if regions is None:
                    regions = exhibit_layout.regions(page, engine, warnings)
                return regions[key]

            for kind, label, box, text in captions:
                if kind is TABLE:
                    sideways = box.height > max(65, box.width * 3)
                    if sideways:
                        rect = _side_table(page, box, layout("table"))
                    else:
                        rect = _table_box(page, box, captions, grids if scanned else art, rules)
                        if not rect and not scanned:
                            rect = _table_box(page, box, captions, layout("table"), [])
                    if rect:
                        table = tables.setdefault(label.casefold(), dict(label=label, legend=text, parts=[]))
                        parts = table["parts"]
                        if not parts or (page.number == parts[-1]["page"] + 1 and
                                         re.search(r"continued|cont[.’']?d|续", text, re.I)):
                            part = dict(page=page.number, rect=rect, ocr=scanned)
                            if sideways:
                                part["rotate"] = 90
                            parts.append(part)
                    continue
                if scanned:
                    label = re.sub(r"(FIGURE|Figure|Fig\.)(?=\d)", r"\1 ", label)
                label = label.replace("Figure", "Fig.").replace("Fig ", "Fig. ")
                if label in results:
                    continue
                num = page.number
                rect = _figure_box(page, box, siblings, lines, art)
                if not rect:
                    rect = _alternate_figure(page, box, art, layout("picture"), captions)
                    if not rect and not scanned:
                        rect = _figure_box(page, box, siblings, lines, layout("picture"))
                elif (len(captions) == 1 and box.width > page.rect.width*.6 and
                      Rect(rect).height < 80 and box.y0 > page.rect.height*.45):
                    rect = _expand_panels(page, box, rect, art, lines, layout("picture"))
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
