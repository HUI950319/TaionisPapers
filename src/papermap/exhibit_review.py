"""Local-only exhibit previews and revision-scoped PDF crop corrections."""
from __future__ import annotations

import hashlib
import json
import re

import pymupdf

from . import pdf_exhibits as exhibits
from .evidence import validate_rects

SCHEMA = """
CREATE TABLE IF NOT EXISTS exhibit_overrides (
 paper_id INTEGER NOT NULL, revision TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL,
 item TEXT NOT NULL, PRIMARY KEY(paper_id, revision, kind, label)
);
"""


def existing(db, pid, rev):
    rows = db.execute("SELECT f.* FROM figures f JOIN figures_state s USING(paper_id) "
                      "WHERE paper_id=? AND signature=? ORDER BY id", (pid, rev))
    figs = [dict(label=r["label"], legend=r["legend"] or "", page=r["page"],
                 rect=[r[k] for k in ("x0", "y0", "x1", "y1")]) for r in rows]
    record = db.execute("SELECT tables_json FROM paper_exhibits WHERE paper_id=? AND revision=?",
                        (pid, rev)).fetchone()
    return figs, json.loads(record[0]) if record else []


def digest(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


def merge(db, pid, rev, detected, old):
    """Preview and publication use the same rule for personal work."""
    figs, tables = ({item["label"]: dict(item) for item in group} for group in detected)
    marked = {(row["kind"], row["label"]) for row in db.execute(
        "SELECT kind,label FROM gallery_marks WHERE paper_id=? AND revision=?", (pid, rev))}
    keep = {r[0] for r in db.execute(
        "SELECT f.label FROM figures f JOIN figures_state s USING(paper_id) "
        "WHERE f.paper_id=? AND s.signature=? AND (f.explanation IS NOT NULL "
        "OR EXISTS(SELECT 1 FROM figure_refs r WHERE r.paper_id=f.paper_id AND r.label=f.label) "
        "OR EXISTS(SELECT 1 FROM medical_figure_readings m WHERE m.paper_id=f.paper_id AND m.figure_id=f.id))",
        (pid, rev))}
    crops = {r["label"]: r for r in db.execute("SELECT * FROM figure_crops WHERE paper_id=? AND revision=?",
                                              (pid, rev))}
    for f in old[0]:
        label = f["label"]
        if label in keep or label in crops or ("f", label) in marked:
            figs.setdefault(label, dict(f))
    for t in old[1]:
        if ("t", t["label"]) in marked:
            tables.setdefault(t["label"], t)
    for row in db.execute("SELECT * FROM exhibit_overrides WHERE paper_id=? AND revision=?", (pid, rev)):
        (figs if row["kind"] == "f" else tables)[row["label"]] = json.loads(row["item"])
    for label, crop in crops.items():
        if label in figs:
            figs[label].update(page=crop["page"], rect=[crop[k] for k in ("x0", "y0", "x1", "y1")])
    return list(figs.values()), list(tables.values())


def override(db, pid, rev, kind, item):
    db.execute("INSERT OR REPLACE INTO exhibit_overrides VALUES(?,?,?,?,?)",
               (pid, rev, kind, item["label"], json.dumps(item, ensure_ascii=False)))
    if kind == "f":
        db.execute("INSERT OR REPLACE INTO figure_crops VALUES(?,?,?,?,?,?,?,?)",
                   (pid, rev, item["label"], item["page"], *item["rect"]))


def preview(path, engine, language):
    warnings = []
    return exhibits.extract(path, engine=engine, language=language, warnings=warnings), warnings


def _number(label):
    return re.sub(r"(?:fig(?:ure)?\.?|table|图|表)|\s", "", label, flags=re.I).casefold()


def correction(path, current, body):
    """Existing labels are immutable. New additions require a numbered label."""
    page, kind, label = body.get("page"), body.get("kind"), body.get("label")
    segment = body.get("segment", 0)
    if (type(page) is not int or type(segment) is not int or segment < 0 or kind not in ("f", "t")
            or not isinstance(label, str) or len(label) > 64):
        raise ValueError("请检查图表编号与页码。")
    with pymupdf.open(path) as doc:
        if not 0 <= page < len(doc):
            raise ValueError("页码无效。")
        bounds = doc[page].rect
        rect = validate_rects([body.get("rect")], bounds.width, bounds.height)[0]
        if min(rect[2]-rect[0], rect[3]-rect[1]) < 8:
            raise ValueError("请重新框选图表区域。")
        scanned = not doc[page].get_text("words", clip=pymupdf.Rect(rect) * doc[page].derotation_matrix)
    items = current[0 if kind == "f" else 1]
    target = next((item for item in items if item["label"] == label), None)
    if body.get("add") is True:
        pattern = exhibits.FIGURE if kind == "f" else exhibits.TABLE
        if not pattern.fullmatch(label):
            raise ValueError("请检查图表编号与页码。")
        if any(_number(x["label"]) == _number(label) for x in items):
            raise ValueError("图表编号已存在，请选中原图表后重新框选。")
        legend = body.get("legend", "")
        if (not isinstance(legend, str) or len(legend) > 3000
                or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", legend)):
            raise ValueError("请检查图注或表题。")
        target = dict(label=label, legend=(label+" "+legend.strip()).strip())
        if kind == "t":
            target["parts"] = []
    elif not target:
        raise ValueError("图表已更新，请刷新页面后重新打开。")
    item = dict(target)
    if kind == "f":
        if segment:
            raise ValueError("请检查图表编号与页码。")
        item.update(page=page, rect=rect)
    else:
        parts = item["parts"].copy()
        if segment > len(parts) or (segment == len(parts) and parts and not body.get("append")):
            raise ValueError("请检查图表编号与页码。")
        part = dict(page=page, rect=rect, ocr=scanned)
        if segment < len(parts) and parts[segment].get("rotate"):
            part["rotate"] = parts[segment]["rotate"]
        parts[segment:segment+1] = [part]
        if any(a["page"] >= b["page"] for a, b in zip(parts, parts[1:])):
            raise ValueError("续表页码必须按顺序排列。")
        item["parts"] = parts
    return kind, item
