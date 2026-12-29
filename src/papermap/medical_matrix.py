"""Read-only comparison of saved results and the preferred PDFs' existing gallery indexes."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from . import figures, medical_gallery, seer_analysis


def _label(text):
    # Match a complete recorded label. Keep supplementary prefixes and panel suffixes.
    value = text.strip().casefold()
    match = re.fullmatch(r"(fig(?:ure)?\.?|图|table|表)\s*(s?\d+[a-z]?|[ivx]+)", value)
    if not match:
        return value
    return ("table" if match[1] in ("table", "表") else "fig") + match[2]


def _gallery(registry, sources):
    """No PDF extraction, schema migration or model calls on an evidence matrix visit."""
    found = defaultdict(list)
    if not sources:
        return found
    schema = {r["name"] for r in registry.query(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('figures_state','figures','paper_exhibits')")}
    if "figures_state" not in schema:
        return found
    marks = ",".join(["(?,?)"] * len(sources))
    where = f" WHERE (s.paper_id,s.signature) IN (VALUES {marks})"
    args = tuple(value for pair in sources.items() for value in pair)
    if "figures" in schema:
        for fig in registry.query(figures.FIGURE_ROWS + where + " ORDER BY f.page,f.id", args):
            parts = [(fig["page"] + 1, f"/api/figure/{fig['id']}.png?revision={fig['revision']}")]
            found[fig["paper_id"]].append(dict(label=fig["label"], legend=fig["legend"] or "",
                                               ref=medical_gallery.figure_ref(fig), parts=parts))
    if "paper_exhibits" in schema:
        sql = ("SELECT e.* FROM paper_exhibits e JOIN figures_state s ON s.paper_id=e.paper_id "
               "AND s.signature=e.revision AND e.version=?" + where)
        for record in registry.query(sql, (figures.INDEX_VERSION, *args)):
            pid = record["paper_id"]
            try:
                tables = json.loads(record["tables_json"])
            except ValueError:
                continue
            # A continued table has one gallery reference. Preserve unfiltered array indices.
            for index, table in enumerate(tables if isinstance(tables, list) else []):
                if not isinstance(table, dict) or not isinstance(table.get("label"), str) or not table["label"]:
                    continue
                segments = table.get("parts")
                if not isinstance(segments, list) or not segments or not all(
                        isinstance(p, dict) and type(p.get("page")) is int and p["page"] >= 0 for p in segments):
                    continue
                parts = [(part["page"] + 1, f"/api/tables/{pid}/{index}/{i}.png?revision={record['revision']}")
                         for i, part in enumerate(segments)]
                found[pid].append(dict(label=table["label"], legend=table.get("legend") or "",
                                       ref=medical_gallery.table_ref(record, index, table), parts=parts))
    return found


def _links(row, gallery):
    label = _label(row.get("exhibit", ""))
    matches = [g for g in gallery if label and _label(g["label"]) == label]
    named = matches[0] if len(matches) == 1 else None
    # Same-page candidates are not evidence that a particular figure supports the result.
    nearby = [g for g in gallery if g is not named and any(page == row["page"] for page, _ in g["parts"])]
    return named, nearby


def build(registry, items):
    sources = {i["paper"]["id"]: i["revision"] for i in items if i["revision"] and i["rows"]}
    gallery = _gallery(registry, sources)
    rows, papers = [], []
    counts, tests = Counter(), Counter()
    for number, item in enumerate(items, 1):
        paper, revision = item["paper"], item["revision"]
        # Equal PDF bytes identify copies only. Distinct PDFs can still reuse a study cohort.
        copies = [n for n, other in enumerate(items, 1)
                  if revision and n != number and other["revision"] == revision]
        states, types = Counter(), Counter()
        for row in item["rows"]:
            states[row["state"]] += 1
            test = ""
            if row["state"] == "confirmed":
                test = seer_analysis.interaction(row)
                types[test] += 1
            named, nearby = (None, []) if row["state"] == "stale" else _links(row, gallery[paper["id"]])
            rows.append(dict(row=row, number=number, paper=paper, test=test, named=named, nearby=nearby))
        papers.append(dict(paper=paper, number=number, revision=revision, copies=copies, counts=states, tests=types))
        counts.update(states)
        tests.update(types)
    return dict(papers=papers, rows=rows, counts=counts, tests=tests,
                confirmed_papers=sum(p["counts"]["confirmed"] > 0 for p in papers))
