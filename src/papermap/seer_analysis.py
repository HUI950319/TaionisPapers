"""Compare reported diagnosis windows and audit recorded interaction evidence.

This module works on result rows, never on individuals. A date intersection is not
a patient count. Human decisions belong to an exact pair of result revisions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from itertools import combinations

from . import medical_results as medical
from .i18n import L
from .registry import now_iso

PAIR_SIZE = 20
DECISIONS = {
    "possible": L("可能复用病例"), "unlikely": L("复用病例的可能性较低"), "uncertain": L("依据不足，暂无法判断"),
}
WINDOWS = {
    "same": L("诊断时段相同"), "shared": L("诊断年份有交集"), "disjoint": L("诊断年份无交集"),
    "unknown": L("诊断年份不完整或无效"),
}
TESTS = {
    "formal": L("原文标明交互检验 P 值"), "subgroup": L("仅录入亚组结果"),
    "check": L("需核对交互检验原文"), "missing": L("未录入交互或亚组结果"),
}
COMPARE = ("database", "registry_release", "registry_coverage", "cohort", "cancer_site", "histology", "stage",
           "eligibility", "time_zero", "subgroup")
AUDIT = ("exposure", "reference", "modifier", "time_zero", "model", "adjustments", "confounding",
         "effect_scale", "interaction_test")
_SEER = re.compile(r"(?<![a-z0-9])seer(?![a-z])|surveillance[,\s]+epidemiology[,\s]+(?:and|&)\s+end results", re.I)
_NEGATED = re.compile(r"\b(?:not|non|no|without|excluded?|background|citation|unknown|unclear)\b|"
                      r"非\s*SEER|未使用|仅提及|仅引用|不含|未确认|不确定|\?", re.I)
_UNKNOWN = {"", "—", "-", "?", "n/a", "na", "nr", "unknown", "not reported", "not stated", "未报告", "未知"}


def _key(text):
    value = " ".join(text.casefold().split())
    return "" if value in _UNKNOWN else value


def seer_source(row):
    # Only the reviewed database field can include a study. An abstract mention is insufficient.
    name = row["database"]
    return bool(_SEER.search(name) and not _NEGATED.search(name))


def window(a, b):
    spans = []
    for row in (a, b):
        start, end = row["start_year"], row["end_year"]
        if not all(re.fullmatch(r"[1-9][0-9]{3}", year) for year in (start, end)) or start > end:
            return {"kind": "unknown"}
        spans.append((int(start), int(end)))
    left, right = spans
    start, end = max(left[0], right[0]), min(left[1], right[1])
    if start > end:
        return {"kind": "disjoint", "years": 0}
    return {"kind": "same" if left == right else "shared", "start": start, "end": end, "years": end - start + 1}


def interaction(row):
    """Never infer a test from subgroup estimates, a model name, or a significance threshold."""
    values = medical.interaction_values(row["quote"])
    if (_key(row["modifier"]) and len(values) == 1 and
            medical._p_value(row["interaction_p"]) in values):
        return "formal"
    if values or _key(row["interaction_p"]) or _key(row.get("interaction_test", "")):
        return "check"
    if _key(row["subgroup_p"]) or _key(row["subgroup"]):
        return "subgroup"
    return "missing"


def _topic(row):
    """Pass only a short editable topic to research. Mark any truncated field explicitly."""
    def part(key, length):
        value = row[key] if _key(row[key]) else ""
        return value if len(value) <= length else value[:length - 1] + "…"

    if not all(_key(row[k]) for k in ("exposure", "modifier", "endpoint")):
        return ""
    contrast = part("exposure", 38)
    if _key(row["reference"]):
        contrast += " vs " + part("reference", 25)
    parts = (part("database", 18), part("cancer_site", 20), contrast + " × " + part("modifier", 30),
             part("endpoint", 40), part("effect_scale", 22))
    return " · ".join(p for p in parts if p)


def _gaps(rows):
    groups = {}
    for row in rows:
        # Group for navigation only. Preserve every model and its source in the detail.
        key = tuple(_key(row[k]) for k in ("database", "cancer_site", "exposure", "reference",
                                          "modifier", "endpoint", "effect_scale"))
        if key not in groups:
            groups[key] = {"first": row, "rows": [], "topic": _topic(row), "counts": Counter()}
        group = groups[key]
        status = interaction(row)
        group["counts"][status] += 1
        group["rows"].append({"row": row, "test": status, "missing": [k for k in AUDIT if not _key(row[k])]})
    return list(groups.values())


def _context(a, b):
    # Canonical order keeps a decision attached when the user reverses the selected papers.
    keys = ("paper_id", "id", "version", "revision", "page", "quote", *medical.FIELDS, *medical.EXTRA_FIELDS)
    snapshot = [[r[k] for k in keys] for r in sorted((a, b), key=lambda r: r["id"])]
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()


def _pair(a, b, previous):
    context = _context(a, b)
    reasons = {"match": [], "different": [], "missing": []}
    for key in COMPARE:
        left, right = _key(a[key]), _key(b[key])
        kind = "missing" if not (left and right) else "match" if left == right else "different"
        reasons[kind].append(key)
    return {"a": a, "b": b, "window": window(a, b), "reasons": reasons, "context": context,
            "previous": previous, "outdated": bool(previous and previous["context"] != context)}


def _pair_page(registry, papers, page):
    # Skip whole cross-paper blocks. Do not materialize all row combinations for a large selection.
    total = sum(len(a) * len(b) for a, b in combinations(papers, 2))
    pages = max(1, (total + PAIR_SIZE - 1) // PAIR_SIZE)
    page = min(max(1, page), pages)
    skip = (page - 1) * PAIR_SIZE
    selected = {}
    for left, right in combinations(papers, 2):
        count = len(left) * len(right)
        if skip >= count:
            skip -= count
            continue
        for offset in range(skip, min(count, skip + PAIR_SIZE - len(selected))):
            ai, bi = divmod(offset, len(right))
            a, b = left[ai], right[bi]
            selected[tuple(sorted((a["id"], b["id"])))] = (a, b)
        if len(selected) == PAIR_SIZE:
            break
        skip = 0
    reviews = {}
    if selected and registry.one("SELECT 1 FROM sqlite_master WHERE name='seer_overlap_reviews'"):
        placeholders = ",".join(["(?,?)"] * len(selected))
        for review in registry.query(
                f"SELECT * FROM seer_overlap_reviews WHERE (a,b) IN (VALUES {placeholders})",
                tuple(i for pair in selected for i in pair)):
            reviews[(review["a"], review["b"])] = dict(review)
    return {"pairs": [_pair(a, b, reviews.get(key)) for key, (a, b) in selected.items()],
            "total": total, "page": page, "pages": pages}


def analyze(registry, items, page=1):
    counts = Counter()
    confirmed, papers = [], []
    for index, item in enumerate(items, 1):
        rows = []
        for row in item["rows"]:
            counts[row["state"]] += 1
            if row["state"] == "confirmed":
                current = dict(row, number=index)
                confirmed.append(current)
                if seer_source(row):
                    rows.append(current)
        if rows:
            papers.append(rows)
    return {"counts": counts, "seer_papers": len(papers), "groups": _gaps(confirmed),
            **_pair_page(registry, papers, page)}


def adjudicate(registry, body, revision_for):
    ids = [body.get("a"), body.get("b")]
    version, decision, note = body.get("version"), body.get("decision"), body.get("note")
    if (not all(type(i) is int and 0 < i < 2**63 for i in ids) or ids[0] == ids[1]
            or type(version) is not int or not 0 <= version < 2**63 or not isinstance(body.get("context"), str)):
        raise ValueError("请选择两篇不同论文的已确认结果。")
    if not isinstance(decision, str) or decision not in DECISIONS:
        raise ValueError("请选择核对结论。")
    if not isinstance(note, str) or not note.strip() or len(note) > 2000 or "\x00" in note:
        raise ValueError("请填写判断依据，最多 2000 个字符。")
    ids = tuple(sorted(ids))
    conflict = medical.Conflict("结果、原文或核对记录已更新，请刷新后重新核对。")
    if not registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_results'"):
        raise conflict
    # PDF resolution can initialize reader tables or hash a large file. Keep that work outside
    # the write transaction, then check the exact evidence and both row versions together.
    papers = registry.query("""SELECT DISTINCT m.paper_id FROM medical_results m JOIN papers p ON p.id=m.paper_id
        WHERE m.id IN (?,?) AND m.confirmed=1 AND p.status!='ignored'""", ids)
    if len(papers) != 2:
        raise conflict
    revisions = {p["paper_id"]: revision_for(p["paper_id"]) for p in papers}
    with registry.transaction() as db:
        entries = db.execute("""SELECT m.* FROM medical_results m JOIN papers p ON p.id=m.paper_id
            WHERE m.id IN (?,?) AND m.confirmed=1 AND p.status!='ignored' ORDER BY m.id""", ids).fetchall()
        if len(entries) != 2 or entries[0]["paper_id"] == entries[1]["paper_id"]:
            raise conflict
        a, b = [medical.result_row(e, revisions.get(e["paper_id"])) for e in entries]
        if any(r["state"] != "confirmed" or not seer_source(r) for r in (a, b)):
            raise conflict
        context = _context(a, b)
        if context != body["context"]:
            raise conflict
        db.execute("""CREATE TABLE IF NOT EXISTS seer_overlap_reviews (
            a INTEGER NOT NULL REFERENCES medical_results(id) ON DELETE CASCADE,
            b INTEGER NOT NULL REFERENCES medical_results(id) ON DELETE CASCADE,
            context TEXT NOT NULL, decision TEXT NOT NULL, note TEXT NOT NULL, updated_at TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1, CHECK (a < b), PRIMARY KEY (a,b))""")
        existing = db.execute("SELECT version FROM seer_overlap_reviews WHERE a=? AND b=?", ids).fetchone()
        if version != (existing["version"] if existing else 0):
            raise conflict
        db.execute("""INSERT INTO seer_overlap_reviews (a,b,context,decision,note,updated_at,version)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(a,b) DO UPDATE SET context=excluded.context,
            decision=excluded.decision,note=excluded.note,updated_at=excluded.updated_at,version=excluded.version""",
                   (*ids, context, decision, note.strip(), now_iso(), version + 1))
    return version + 1
