"""Compare PubMed searches without importing records or moving a tracking cursor."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import medical_triage as triage, tracking
from .registry import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_compare_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lens_id INTEGER NOT NULL REFERENCES track_lenses(id) ON DELETE CASCADE,
    sig TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS medical_compare_history ON medical_compare_versions(lens_id,id);
CREATE TABLE IF NOT EXISTS medical_compare_drafts (
    version_id INTEGER NOT NULL REFERENCES medical_compare_versions(id) ON DELETE CASCADE,
    slot INTEGER NOT NULL,
    watch_id INTEGER NOT NULL UNIQUE REFERENCES track_watches(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(version_id,slot)
);
"""
SAMPLE_LIMIT = 500
REFERENCE_LIMIT = 500
REFERENCE_BATCH = 40


class Duplicate(Exception):
    """A compatible watch already has this query."""


def watches(registry, lens):
    """Prefer watches that actually found included papers in this lens."""
    registry.ensure_schema(triage.SCHEMA)
    return [dict(r) for r in registry.query("""
        SELECT w.id,w.label,w.query,w.enabled,count(DISTINCT d.candidate_id) AS included
        FROM track_watches w
        LEFT JOIN track_hits h ON h.watch_id=w.id AND h.source='pubmed'
        LEFT JOIN medical_triage_decisions d ON d.candidate_id=h.candidate_id
            AND d.lens_id=? AND d.decision='include'
        WHERE w.kind='pubmed' GROUP BY w.id
        ORDER BY included DESC,w.enabled DESC,w.id""", (lens["id"],))]


def suggestions(watch, insights):
    terms = [r["query"] for r in insights["proposals"]]
    base = watch["query"] if watch else (terms[0] if terms else "")
    terms = [t for t in terms if t.casefold() != base.casefold()]
    if not terms:
        return [base, "", ""]
    # Require at least one supporting term to narrow. For a new OR branch use
    # their intersection so a single generic word need not broaden the search.
    narrow = f"({base}) AND ({' OR '.join(terms)})"
    broad = f"({base}) OR ({' AND '.join(terms)})"
    return [q if len(q) <= 2000 else "" for q in (base, narrow, broad)]


def preview(queries, insights, watch):
    """Describe the exact public inputs, excluding local annotations and record text."""
    if not isinstance(queries, list) or not 2 <= len(queries) <= 3:
        raise ValueError
    rows, seen = [], set()
    for slot, text in enumerate(queries):
        if not isinstance(text, str):
            raise ValueError
        if slot and not text.strip():
            continue
        query = tracking._pubmed_query(text)
        if query.casefold() not in seen:
            seen.add(query.casefold())
            rows.append(dict(slot=slot, query=query))
    if len(rows) < 2:
        raise ValueError("请填写基准式和至少一个不同的备选式。")
    # Use the same balanced, deterministic reference subset for every query.
    include, exclude = insights["include"], insights["exclude"]
    positive = include[:max(REFERENCE_LIMIT // 2, REFERENCE_LIMIT - len(exclude))]
    negative = exclude[:REFERENCE_LIMIT - len(positive)]
    n = len(positive) + len(negative)
    today = date.today()
    since = today - timedelta(days=tracking.FIRST_LOOKBACK_DAYS)
    return dict(rows=rows, include=positive, exclude=negative, missing=insights["missing"],
                conflicts=len(insights["conflicts"]), skipped=len(include) + len(exclude) - n,
                watch=watch["label"] if watch else "", since=since.isoformat(), through=today.isoformat(),
                sample_limit=SAMPLE_LIMIT, requests=len(rows) * (1 + (n + REFERENCE_BATCH - 1) // REFERENCE_BATCH))


def _search(source, term, limit, check):
    check()
    result = source._esearch(term, limit)
    count = str(result.get("count", ""))
    ids = result.get("idlist")
    warnings = result.get("warninglist") or {}
    if (not re.fullmatch(r"[0-9]{1,12}", count) or not isinstance(ids, list)
            or not all(isinstance(s, str) and re.fullmatch(r"[1-9][0-9]{0,11}", s) for s in ids)
            or len(ids) != min(limit, int(count)) or len(set(ids)) != len(ids)
            or result.get("errorlist") or result.get("ERROR") or not isinstance(warnings, dict)
            or warnings.get("phrasesignored") or warnings.get("quotedphrasesnotfound")):
        raise RuntimeError("Incomplete PubMed comparison")
    return int(count), set(ids), result


def measure(source, plan, check):
    """Check all-time reference membership separately from the new-watch EDAT sample."""
    refs = sorted(plan["include"] + plan["exclude"], key=int)
    since, through = plan["since"].replace("-", "/"), plan["through"].replace("-", "/")
    for row in plan["rows"]:
        query = row["query"]
        term = f'({query}) AND ("{since}"[EDAT] : "{through}"[EDAT])'
        total, sample, result = _search(source, term, plan["sample_limit"], check)
        matched = set()
        for start in range(0, len(refs), REFERENCE_BATCH):
            group = refs[start:start + REFERENCE_BATCH]
            clause = " OR ".join(f"{pmid}[uid]" for pmid in group)
            count, hits, _ = _search(source, f"({query}) AND ({clause})", len(group), check)
            if count != len(hits) or not hits.issubset(group):
                raise RuntimeError("Unexpected PMID in reference group")
            matched.update(hits)
        if not (sample.intersection(refs) <= matched):
            raise RuntimeError("Inconsistent PubMed comparison")
        row.update(count=total, sampled=len(sample), truncated=total > len(sample), sample=sample,
                   translation=result.get("querytranslation") or "",
                   missed=sorted(set(plan["include"]) - matched, key=int),
                   false_hits=sorted(set(plan["exclude"]) & matched, key=int))


def save(registry, lens, plan):
    """Count each PMID only once. No estimate for a difference against an incomplete baseline."""
    first = plan["rows"][0]
    baseline = first["sample"]
    ids = json.dumps(list(set.union(*(r["sample"] for r in plan["rows"]))))
    known = {r[0] for r in registry.query("""
        WITH requested AS (SELECT value FROM json_each(?))
        SELECT pmid FROM track_candidates WHERE pmid IN requested
        UNION SELECT CAST(CASE WHEN json_valid(meta_json) THEN json_extract(meta_json,'$.pmid') END AS TEXT)
            AS pmid FROM papers WHERE status!='ignored' AND pmid IN requested""", (ids,))}
    for row in plan["rows"]:
        unseen = row.pop("sample") - known
        row.update(unseen=len(unseen), unseen_ids=sorted(unseen, key=int),
                   extra=None if first["truncated"] else len(unseen - baseline))
    return registry.execute("""INSERT INTO medical_compare_versions(lens_id,sig,created_at,payload)
        VALUES(?,?,?,?)""", (lens["id"], lens["sig"], now_iso(), json.dumps(plan))).lastrowid


def version(registry, lens, vid):
    row = registry.one("SELECT * FROM medical_compare_versions WHERE id=? AND lens_id=?", (vid, lens["id"]))
    if not row:
        raise triage.Changed
    drafts = {d["slot"]: dict(d) for d in registry.query("""
        SELECT d.slot,d.revision,w.id,w.label,w.query,w.enabled FROM medical_compare_drafts d
        JOIN track_watches w ON w.id=d.watch_id WHERE d.version_id=?""", (vid,))}
    return dict(id=vid, current=row["sig"] == lens["sig"], created_at=row["created_at"],
                drafts=drafts, **json.loads(row["payload"]))


def _unique(db, query, wid=0):
    for other in db.execute("SELECT id,kind,query,enabled FROM track_watches WHERE id<>?", (wid,)):
        if (tracking.PubMedSource.supports(other["kind"]) and (other["enabled"] or not wid)
                and " ".join(other["query"].split()).casefold() == query.casefold()):
            raise Duplicate


def change(registry, lens, body, *, create):
    """Add an inactive watch or toggle just that watch. Never replace or delete a search."""
    vid, slot = body["version"], body["slot"]
    if not triage.valid_id(vid) or type(slot) is not int or not 0 <= slot < 3:
        raise ValueError
    if create:
        label = " ".join(body["label"].split()) if isinstance(body["label"], str) else ""
        if not 1 <= len(label) <= 120:
            raise ValueError("请输入订阅名称，最多 120 个字符。")
    elif (not triage.valid_id(body["id"]) or type(body["enabled"]) is not bool
          or type(body["revision"]) is not int or body["revision"] < 0):
        raise ValueError
    with registry.transaction() as db:
        saved = version(registry, lens, vid)
        item = next((r for r in saved["rows"] if r["slot"] == slot), None)
        if not item or not saved["current"] and (create or body["enabled"]):
            raise triage.Changed
        query = tracking._pubmed_query(item["query"])
        draft = saved["drafts"].get(slot)
        if create:
            if draft:
                raise triage.Changed
            if db.execute("SELECT 1 FROM track_watches WHERE kind IN ('query','pubmed') AND ref=?",
                          (label.casefold(),)).fetchone():
                raise ValueError("已有同名的自定义订阅，请换一个名称。")
            _unique(db, query)
            wid = db.execute("""INSERT INTO track_watches
                (kind,ref,label,query,auto,query_edited,enabled,user_disabled,created_at)
                VALUES('pubmed',?,?,?,0,1,0,1,?)""", (label.casefold(), label, query, now_iso())).lastrowid
            db.execute("INSERT INTO medical_compare_drafts(version_id,slot,watch_id) VALUES(?,?,?)",
                       (vid, slot, wid))
        else:
            wid, enabled = body["id"], body["enabled"]
            if (not draft or draft["id"] != wid or draft["revision"] != body["revision"]
                    or draft["query"] != query or draft["enabled"] == enabled):
                raise triage.Changed
            if enabled:
                _unique(db, query, wid)
            db.execute("UPDATE track_watches SET enabled=?,user_disabled=? WHERE id=?", (enabled, not enabled, wid))
            db.execute("UPDATE medical_compare_drafts SET revision=revision+1 WHERE watch_id=?", (wid,))
    return wid
