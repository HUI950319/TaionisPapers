"""Offline comparison of reviewed results and open research gaps."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from . import gaps, medical_today, seer_analysis as seer

AXES = ("database", "cancer_site", "exposure", "reference", "endpoint", "modifier")
_METHODS = {
    "Cox": r"cox(?:\s+proportional hazards)?|比例风险模型",
    "PSM": r"psm|propensity[- ]score matching|倾向(?:性)?评分匹配",
    "IPTW": r"iptw|inverse probability of treatment weight(?:s|ing)?|逆概率(?:治疗)?加权",
    "Fine–Gray": r"fine(?:\s*(?:[-–]|and)\s*|\s+)gray",
    "RCS": r"rcs|restricted cubic splines?|限制性立方样条",
    "Logistic": r"logistic(?: regression)?|逻辑回归",
}


def methods(row):
    text = " ".join(row.get(k, "") for k in ("model", "interaction_test"))
    return [name for name, pattern in _METHODS.items()
            if re.search(r"(?<![a-z0-9])(?:" + pattern + r")(?![a-z0-9])", text, re.I)]


def compare(registry, items, anchor, overrides):
    """Use explicit fields, retaining unknowns. Compare samples only between different SEER papers."""
    options = [dict(row, title=item["paper"]["title"]) for item in items
               for row in item["rows"] if row["state"] == "confirmed"]
    base = next((r for r in options if r["id"] == anchor), None) if anchor else next(iter(options), None)
    if (anchor and not base or not overrides.keys() <= set(AXES)
            or any(len(s) > 200 or not s.strip() for s in overrides.values())):
        raise ValueError
    target = {k: overrides.get(k, (base or {}).get(k, "")) for k in AXES}
    reviews = {}
    if base and registry.one("SELECT 1 FROM sqlite_master WHERE name='seer_overlap_reviews'"):
        for pair in registry.query("SELECT * FROM seer_overlap_reviews WHERE a=? OR b=?", (base["id"], base["id"])):
            reviews[pair["b"] if pair["a"] == base["id"] else pair["a"]] = dict(pair)
    rows = []
    for row in options:
        detail = dict(same=[], different=[], unknown=[])
        for k in AXES:
            left, right = seer._key(target[k]), seer._key(row[k])
            kind = "unknown" if not (left and right) else "same" if left == right else "different"
            detail[kind].append(k)
        pair, sample = None, "unknown"
        if row["paper_id"] != base["paper_id"] and seer.seer_source(base) and seer.seer_source(row):
            pair = seer._pair(base, row, reviews.get(row["id"]))
            sizes = [seer._key(r["n"]) for r in (base, row)]
            if all(sizes):
                sample = "same" if sizes[0] == sizes[1] else "different"
        rows.append(dict(**detail, row=row, pair=pair, sample=sample, methods=methods(row),
                         test=seer.interaction(row), exact=len(detail["same"]) == len(AXES)))
    rows.sort(key=lambda r: (-len(r["same"]), -len(r["different"]), r["row"]["id"]))
    matched = [r for r in rows if r["exact"]]
    return dict(options=options, base=base, target=target, axes=AXES, rows=rows,
                papers=len({r["paper_id"] for r in options}), matches=len(matched),
                formal=sum(r["test"] == "formal" for r in matched),
                complete=all(seer._key(x) for x in target.values()),
                overlap=len({r["row"]["paper_id"] for r in rows if r["pair"] and
                             r["pair"]["window"]["kind"] in {"same", "shared"}}))


def signals(registry, gid, days, offset=0):
    """Re-evaluate one open gap against local candidates. Saved tracking matches can predate an edit."""
    if days not in (0, 7, 30, 90) or not 0 <= offset < 2**63:
        raise ValueError
    active = [dict(g) for g in registry.query("""SELECT g.id,g.question_id,g.text,g.terms_json,q.title
        FROM question_gaps g JOIN evidence_questions q ON q.id=g.question_id
        WHERE g.status='open' AND q.status='active' ORDER BY g.created_at DESC,g.id DESC""")]
    current = next((g for g in active if g["id"] == gid), None) if gid else next(iter(active), None)
    if gid and not current:
        raise ValueError
    terms = gaps.clean_terms(json.loads(current["terms_json"])) if current else []
    hits = []
    if terms:
        today = datetime.now().date()
        start = medical_today.day_bounds(today - timedelta(days=max(days - 1, 0)))[0]
        stop = medical_today.day_bounds(today)[1]
        for r in registry.query("""SELECT c.id,c.title,c.abstract,c.journal,c.year,c.created_at,c.pmid
            FROM track_candidates c WHERE c.status IN ('new','later') AND (?=0 OR ("""
            + medical_today.DAY_FILTER + ")) ORDER BY julianday(c.created_at) DESC,c.id DESC", (days, start, stop)):
            text = (r["title"] or "") + " " + (r["abstract"] or "")
            found = gaps.matched_terms(text, terms)
            if len(found) < min(2, len(terms)) or gaps.wrong_organ(terms, found, [text]):
                continue
            hits.append((r, found))
    size = 20
    offset = min(max(0, (len(hits)-1)//size), offset//size)*size
    shown = [dict(row, matched=found, snippet=gaps._best_snippet(row["abstract"] or "", found))
             for row, found in hits[offset:offset+size]]
    return dict(gaps=active, current=current, terms=terms, hits=shown, total=len(hits), days=days,
                size=size, offset=offset)
