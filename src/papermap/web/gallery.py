"""Read-only gallery over the existing PDF indexes. A continued table is one item."""
from __future__ import annotations

import json
import re
from collections import Counter

from fastapi import HTTPException

from .. import figures, gallery_marks, medical_gallery as medical, pmc_exhibits, projects, qa
from .table_routes import cached


def matches(row, legend, q, year):
    if year and str(row["year"]) != str(year):
        return False
    if not q:
        return True
    # Match figure/table numbers in the caption, not a year or a number in the title.
    numbered = re.fullmatch(r"(fig(?:ure)?\.?|table|图|表)\s*(\d+)", q.strip(), re.I)
    if numbered:
        prefix = r"(?:table|表)" if numbered[1].casefold() in ("table", "表") else r"(?:fig(?:ure)?\.?|图)"
        return bool(re.match(prefix + r"\s*" + numbered[2] + r"(?!\d)", legend or "", re.I))
    text = " ".join(value or "" for value in (row["title"], row["first_author"], legend)).casefold()
    return all(term in text for term in q.casefold().split())


def _tables(registry, paper, scope, q, year):
    sql = ("SELECT p.id AS paper_id, p.title, p.first_author, p.year, e.tables_json, e.revision "
           "FROM paper_exhibits e JOIN papers p ON p.id=e.paper_id "
           "JOIN figures_state s ON s.paper_id=p.id AND s.signature=e.revision "
           "WHERE p.status!='ignored' AND e.tables_json!='[]' AND e.version=?")
    params = [figures.INDEX_VERSION]
    if paper:
        sql += " AND p.id=?"
        params.append(paper)
    ids = qa.scope_paper_ids(registry, scope) if scope else None
    if ids is not None:
        sql += f" AND p.id IN ({','.join('?' * len(ids))})"
        params.extend(ids)
    for row in registry.query(sql, tuple(params)):
        # Export endpoints use the position in the original, unfiltered JSON array.
        for index, table in enumerate(json.loads(row["tables_json"])):
            if table["parts"] and matches(row, table["legend"], q, year):
                yield row, index, table


def gallery_context(config, registry, pipeline, gallery_rows, *, tab, paper, scope, q, year, kind, main, offset, view,
                    category=""):
    q = q.strip()
    if tab not in ("figures", "tables", "refs", "favorites", "annotated"):
        tab = "all"
    if tab not in ("figures", "refs"):
        kind, main = "", 0
    selected = None
    if paper is not None:
        selected = registry.get_paper(paper) if 0 < paper < 2**63 else None
        if not selected or selected["status"] == "ignored":
            raise HTTPException(404)
        pdf = pipeline.pdf_for(paper)
        if pdf is not None:
            figures.sync(registry, paper, pdf)

    typed, kept, _ = gallery_rows(paper, scope, q=q, search_papers=True, year=year)
    groups = {}
    counts = Counter()
    type_counts = Counter()
    categories = Counter()
    marks = gallery_marks.all_marks(registry)

    def personal(row, kind, label, tags, visible):
        mark = marks.get((row["paper_id"], row["revision"], kind, label))
        favorite = bool(mark and mark["favorite"])
        annotated = bool(mark and mark["note"])
        if tab == "favorites":
            visible = favorite
        elif tab == "annotated":
            visible = annotated
        if visible:
            categories.update(tags)
        if not category or category in tags:
            counts["favorites"] += favorite
            counts["annotated"] += annotated
        return visible, mark

    def add(row, item):
        pid = row["paper_id"]
        group = groups.setdefault(pid, dict(row=row, cards=[], figures=0, tables=0))
        group["cards"].append(item)
        group[item["category"]] += 1

    for row, types in typed:
        key = row["paper_id"], row["label"]
        tags = medical.categories(row["legend"], types)
        visible, mark = personal(row, "f", row["label"], tags,
                                 tab != "tables" and (tab != "refs" or key in kept))
        if category and category not in tags:
            continue
        counts["all"] += 1
        if main and row["label"].lower().startswith(("extended", "supplementary")):
            continue
        if tab != "refs" or key in kept:
            type_counts.update(types)
        if kind and kind not in types:
            continue
        counts["figures"] += 1
        counts["refs"] += int(key in kept)
        if not visible:
            continue
        data = dict(id=row["id"], revision=row["revision"], label=row["label"], page=row["page"],
                    legend=row["legend"], paper_id=row["paper_id"], is_ref=key in kept,
                    paper=f"{row['first_author'] or '?'} {row['year'] or ''}", ref_note=kept.get(key, ""),
                    types=types)
        add(row, dict(category="figures", figure=data, label=row["label"], legend=row["legend"] or "",
                      tags=tags, ref=medical.figure_ref(row), mark=mark,
                      position=(row["page"], row["y0"] or 0, row["x0"] or 0)))

    for row, index, table in _tables(registry, paper, scope, q, year):
        tags = medical.categories(table["legend"])
        visible, mark = personal(row, "t", table["label"], tags, tab in ("all", "tables"))
        if category and category not in tags:
            continue
        counts["tables"] += 1
        if visible:
            first = table["parts"][0]
            add(row, dict(category="tables", index=index, label=table["label"], legend=table["legend"],
                          tags=tags, ref=medical.table_ref(row, index, table), mark=mark,
                          parts=table["parts"], position=(first["page"], first["rect"][1], first["rect"][0])))

    counts["all"] += counts["tables"]
    # Page by paper so its heading and all of its exhibits stay together.
    limit = 20
    offset = max(0, offset)
    visible = [groups[pid] for pid in sorted(groups, reverse=True)[offset:offset+limit]]
    for group in visible:
        group["cards"].sort(key=lambda c: c["position"])
    years = [r["year"] for r in registry.query(
        "SELECT DISTINCT year FROM papers WHERE status!='ignored' AND year>0 AND "
        "(id IN (SELECT paper_id FROM figures) OR id IN (SELECT paper_id FROM paper_exhibits "
        "WHERE tables_json!='[]')) ORDER BY year DESC")]
    params = dict(tab=tab, paper=paper, scope=scope, q=q, year=year, kind=kind, main=main,
                  view="list" if view == "list" else "grid", category=category)
    return dict(params=params, counts=counts, sections=visible, paper_count=len(groups),
                category_labels=medical.LABELS, category_counts=categories, history=medical.recent(registry),
                selected=selected, projects=projects.all_projects(registry), years=years,
                source=cached(config, selected) if selected and selected["doi"] else None,
                bucket=pmc_exhibits.PMC_BUCKET, type_counts=type_counts,
                type_labels={k: label for k, label, _ in figures.FIGURE_TYPES},
                previous=max(0, offset-limit) if offset else None,
                following=offset+limit if offset+limit < len(groups) else None)
