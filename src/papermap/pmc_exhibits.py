"""Opt-in PMC Open Access lookup. Only a DOI and public PMC identifiers leave the machine."""
from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET

from .tracking import PMC_BUCKET

ID_API = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
MAX_CELLS = 50000


def csv_bytes(rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    for row in rows:
        writer.writerow(("'" + s if s.lstrip().startswith(("=", "+", "-", "@")) and
                         not re.fullmatch(r"[+-]\d+(?:\.\d+)?", s) else s) for s in row)
    return out.getvalue().encode("utf-8-sig")


def _text(node):
    if node is None:
        return ""
    return " ".join("".join(node.itertext()).split())


def _grid(table):
    """Repeat spanning headers, but never duplicate a numeric observation."""
    rows = []
    spans = {}
    width = 0
    headers = table.findall("./thead/tr")
    for tr in headers + table.findall("./tbody/tr") + table.findall("./tr"):
        i = len(rows)
        row = []
        for cell in tr:
            if cell.tag not in ("td", "th"):
                continue
            while (i, len(row)) in spans:
                row.append(spans.pop((i, len(row))))
            x = len(row)
            w, h = int(cell.get("colspan", "1")), int(cell.get("rowspan", "1"))
            if not (0 < w <= 128-x and 0 < h <= 512 and (i+h)*max(width, x+w) <= MAX_CELLS):
                raise ValueError("Invalid span")
            value = _text(cell)
            for y in range(i, i+h):
                for j in range(x, x+w):
                    if (y, j) in spans:
                        raise ValueError("Overlapping cells")
                    v = value if (y, j) == (i, x) or i < len(headers) else ""
                    if y == i:
                        row.append(v)
                    else:
                        spans[y, j] = v
        while (i, len(row)) in spans:
            row.append(spans.pop((i, len(row))))
        width = max(width, len(row))
        rows.append(row)
    if spans or width < 2 or any(len(row) != width for row in rows):
        raise ValueError("Inconsistent columns")
    return rows


def parse(xml, doi, version, files):
    if b"<!ENTITY" in xml.upper():
        raise ValueError("Invalid XML")
    root = ET.fromstring(xml)
    ids = {n.get("pub-id-type"): _text(n) for n in root.findall("front/article-meta/article-id")}
    if ids.get("doi", "").casefold() != doi.casefold() or ids.get("pmcid-ver") != version:
        raise ValueError("Article or version mismatch")
    for br in root.iter("break"):
        br.text = " "
    figures, tables = [], []
    for fig in root.findall("body//fig"):
        graphic = fig.find(".//graphic")
        ref = graphic.get("{http://www.w3.org/1999/xlink}href", "") if graphic is not None else ""
        name = next((f for f in (ref, ref+".jpg", ref+".png") if f in files and
                     re.fullmatch(r"[\w.-]+\.(?:jpg|jpeg|png|tif|tiff|gif)", f, re.I)), "")
        figures.append(dict(label=_text(fig.find("label")), caption=_text(fig.find("caption")), file=name))
    for wrapper in root.findall("body//table-wrap"):
        elements = wrapper.findall(".//table")
        try:
            rows = _grid(elements[0]) if len(elements) == 1 else []
        except ValueError:
            rows = []  # Keep the caption but never silently shift the remaining columns.
        tables.append(dict(label=_text(wrapper.find("label")), caption=_text(wrapper.find("caption")),
                           foot=_text(wrapper.find("table-wrap-foot")), rows=rows))
    return dict(version=version, doi=doi, figures=figures, tables=tables)


def _get(client, url, params=None):
    data = bytearray()
    with client.stream("GET", url, params=params) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if len(data)+len(chunk) > 12_000_000:
                raise ValueError("PMC object too large")
            data.extend(chunk)
    return bytes(data)


def fetch(doi, client):
    import json

    if not re.fullmatch(r"10\.\d{4,9}/[^\s,]{1,240}", doi):
        raise ValueError("Invalid DOI")
    result = json.loads(_get(client, ID_API, {"ids": doi, "format": "json", "tool": "TaionisPapers"}))
    pmcid = next((r.get("pmcid", "") for r in result.get("records", [])
                  if r.get("doi", "").casefold() == doi.casefold()), "")
    if not re.fullmatch(r"PMC\d+", pmcid):
        raise ValueError("No PMC ID")
    listing = _get(client, PMC_BUCKET + "/", {"list-type": "2", "prefix": pmcid + "."})
    keys = re.findall(r"<Key>([^<]+)</Key>", listing.decode("utf-8"))
    versions = [k.split("/")[0] for k in keys if re.fullmatch(rf"({pmcid}\.\d+)/\1\.xml", k)]
    if not versions:
        raise ValueError("No open version")
    version = max(versions, key=lambda v: int(v.split(".")[1]))
    files = {k.split("/", 1)[1] for k in keys if k.startswith(version+"/")}
    return parse(_get(client, f"{PMC_BUCKET}/{version}/{version}.xml"), doi, version, files)
