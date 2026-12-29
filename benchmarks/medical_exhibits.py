"""Offline, page-level regression check for eight published articles.

Run with a local folder (or multiple PDF paths) and --engine layout|rules|yolo.
Pages count the PDF cover, if present. Only numbered main-text figures and
tables count. A continued table matches only with all of its pages.
"""
from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter
from pathlib import Path

import pymupdf

from papermap.exhibit_review import preview

# DOI, PDF page count, figure pages in number order, table pages in number order.
# The last PDF is the Leiden repository version with a cover sheet.
CASES = {
    "10.3389/fonc.2022.852347": (12, [6, 7, 7, 8, 9], [4, 5, 6]),
    "10.3389/fendo.2023.1167508": (9, [3, 5, 7], [4, (5, 6)]),
    "10.1186/s13054-021-03566-w": (9, [3, 4], [3, 3, 5, 6]),
    "10.1038/s41746-021-00447-y": (11, [4, 7, 8, 9, 9, 10], [2, 3, 5, 5, 6, 9]),
    "10.1016/j.patter.2021.100289": (14, [4, 5, 6, 7, 10, 11], [8, 9, 12]),
    "10.1093/brain/awab453": (10, [4, 5, 7, 8], [6]),
    "10.1093/burnst/tkac029": (11, [4, 6, 7], [4, 5, 7, 8]),
    "10.1001/jamanetworkopen.2021.31674": (15, [7, 8], [6, 9, 10]),
}


def evaluate(doi, figs, tables):
    _, fpages, tpages = CASES[doi]
    expected = Counter((kind, str(i), p if isinstance(p, tuple) else (p,))
                       for kind, pages in (("f", fpages), ("t", tpages))
                       for i, p in enumerate(pages, 1))
    seen = Counter()
    for kind, items in (("f", figs), ("t", tables)):
        for item in items:
            label = re.sub(r"^(?:figure|fig\.?|table)\s*", "", item["label"], flags=re.I)
            pages = tuple(p["page"]+1 for p in item.get("parts", [item]))
            seen[kind, label, pages] += 1
    # Structural alarms supplement, but do not replace, visual crop review.
    alarms = []
    for fig in figs:
        box = pymupdf.Rect(fig["rect"])
        if doi == "10.1016/j.patter.2021.100289" and fig["page"] == 3 and (box.width < 460 or box.height < 540):
            alarms.append("partial composite")
        if doi in ("10.1038/s41746-021-00447-y", "10.1016/j.patter.2021.100289"):
            if box.y0 < (46 if doi.startswith("10.1038") else 85):
                alarms.append("running header " + fig["label"])
    return dict(doi=doi, matched=(expected & seen).total(), expected=expected.total(),
                missed=list((expected-seen).elements()), extra=list((seen-expected).elements()), alarms=alarms)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--engine", choices=("layout", "rules", "yolo"), default="layout")
    args = parser.parse_args()
    pending = set(CASES)
    failed = False
    for root in args.paths:
        for path in root.rglob("*.pdf") if root.is_dir() else [root]:
            with pymupdf.open(path) as doc:
                if not doc.page_count or doc.needs_pass:
                    continue
                head = "".join(doc[0].get_text().lower().split())
                doi = next((d for d in pending if d in head and len(doc) == CASES[d][0]), None)
            if not doi:
                continue
            pending.remove(doi)
            start = time.perf_counter()
            detected, warnings = preview(path, args.engine, "eng")
            result = evaluate(doi, *detected)
            result.update(seconds=round(time.perf_counter()-start, 2), warnings=warnings)
            print(json.dumps(result), flush=True)
            failed |= any(result[key] for key in ("missed", "extra", "alarms", "warnings"))
    if pending:
        print(json.dumps(dict(missing_pdf_or_edition=sorted(pending))))
    raise SystemExit(int(failed or bool(pending)))


if __name__ == "__main__":
    main()
