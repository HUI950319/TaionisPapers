"""Local, per-lens screening. Only the triage tables are writable here."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections import Counter

from . import i18n, medical_screening as medical, screening, showjcr
from .i18n import L
from .registry import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_triage_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lens_id INTEGER NOT NULL REFERENCES track_lenses(id) ON DELETE CASCADE,
    source TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL, undone_at TEXT
);
CREATE INDEX IF NOT EXISTS medical_triage_history ON medical_triage_batches(lens_id,id);
CREATE TABLE IF NOT EXISTS medical_triage_decisions (
    lens_id INTEGER NOT NULL REFERENCES track_lenses(id) ON DELETE CASCADE,
    candidate_id INTEGER REFERENCES track_candidates(id) ON DELETE CASCADE,
    paper_id INTEGER REFERENCES papers(id) ON DELETE CASCADE,
    decision TEXT NOT NULL, note TEXT NOT NULL, batch_id INTEGER NOT NULL REFERENCES medical_triage_batches(id),
    CHECK ((candidate_id IS NULL) != (paper_id IS NULL)),
    UNIQUE(lens_id, candidate_id), UNIQUE(lens_id, paper_id)
);
CREATE TABLE IF NOT EXISTS medical_triage_changes (
    batch_id INTEGER NOT NULL REFERENCES medical_triage_batches(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL, title TEXT NOT NULL,
    candidate_id INTEGER REFERENCES track_candidates(id) ON DELETE SET NULL,
    paper_id INTEGER REFERENCES papers(id) ON DELETE SET NULL,
    old_decision TEXT NOT NULL, old_note TEXT NOT NULL, decision TEXT NOT NULL, skipped INTEGER,
    PRIMARY KEY (batch_id, source_id)
);
"""
PAGE_SIZE = 40
HISTORY_SIZE = 10
SOURCES = {"candidates": L("新文献"), "library": L("文献库")}
VIEWS = {"table": L("表格"), "cards": L("卡片"), "titles": L("标题速筛")}
STATES = {"all": L("全部"), "pending": L("未判断"), "include": L("纳入"), "exclude": L("排除"),
          "undecided": L("待定")}
SORTS = {"new": L("最近添加"), "score": L("主题分从高到低"), "year": L("发表年份"), "title": L("标题")}
_ORDER = {"new": "created_at DESC", "score": "score DESC", "year": "year DESC", "title": "title COLLATE NOCASE"}


class Changed(Exception):
    """The lens, source or a decision changed since preview."""


def lenses(registry, config):
    # Passing a Chinese config to screening.signature can migrate legacy score signatures.
    language = i18n.content_language(config)
    return [x for x in screening.lenses(registry, None if language == "zh" else config, with_pending=False)
            if not x["broken"]]


def _records(source):
    """One row per visible source item. Only follow unambiguous, explicit import links."""
    if source == "candidates":
        origin = "track_candidates c"
        item, key, condition = "c", "c.id", "c.status IN ('new','later')"
        meta = "c.pmid, c.is_preprint, c.journal_issns, NULL AS meta_json, NULL AS read_status"
        target = "c.id AS candidate_id, NULL AS paper_id"
        decision = "d.candidate_id=c.id"
    elif source == "library":
        origin = """papers p LEFT JOIN track_candidates c ON c.id=(
            SELECT min(t.id) FROM track_candidates t WHERE t.paper_id=p.id AND t.status='imported'
            HAVING count(*)=1)
            LEFT JOIN medical_triage_decisions own ON own.lens_id=:lens AND own.paper_id=p.id"""
        item, key, condition = "p", "p.id", "p.trial=0 AND p.status!='ignored'"
        meta = f"""coalesce(CASE WHEN json_valid(meta_json) THEN json_extract(meta_json,'$.pmid') END,c.pmid)
                   AS pmid, 0 AS is_preprint, '' AS journal_issns, {showjcr.PAPER_META}, p.read_status"""
        # Preserve an existing library decision if a candidate is linked afterwards.
        target = """CASE WHEN own.paper_id IS NULL THEN c.id END AS candidate_id,
                    CASE WHEN c.id IS NULL OR own.paper_id IS NOT NULL THEN p.id END AS paper_id"""
        decision = """((own.paper_id IS NOT NULL AND d.paper_id=p.id)
            OR (own.paper_id IS NULL AND d.candidate_id=c.id))"""
    else:
        raise ValueError
    return f"""SELECT {key} AS id, {target}, coalesce({item}.title,'') AS title, {item}.year,
        {item}.doi, {item}.journal, {item}.abstract, {item}.status, {item}.created_at, {meta},
        s.score, s.reason, h.design, h.seer_use, h.note AS medical_note, h.reviewed_at,
        coalesce(d.decision,'pending') AS decision, coalesce(d.note,'') AS note,d.batch_id
        FROM {origin}
        LEFT JOIN track_lens_scores s ON s.lens_id=:lens AND s.candidate_id=c.id AND s.sig=:sig
        LEFT JOIN track_medical_reviews h ON h.lens_id=:lens AND h.candidate_id=c.id
        LEFT JOIN medical_triage_decisions d ON d.lens_id=:lens AND {decision}
        WHERE {condition}"""


def queue(registry, lens, source="candidates", state="all", sort="new", q="", minimum=0, offset=0,
          *, journal_ids=None, journal_order=False):
    """Page the filtered collection, preserving unknown scores and the ShowJCR order."""
    if state not in STATES or sort not in SORTS or not 0 <= minimum <= 10 or len(q) > 200:
        raise ValueError
    registry.ensure_schema(SCHEMA)
    params = dict(lens=lens["id"], sig=lens["sig"], minimum=minimum, q=q.strip())
    base = f" FROM ({_records(source)}) r"
    order = _ORDER[sort] + ", r.id DESC"
    if journal_ids is not None:
        base += " JOIN json_each(:journals) j ON j.value=r.id"
        params["journals"] = journal_ids
        if journal_order:
            order = "j.key, " + order
    base += " WHERE (:minimum=0 OR score>=:minimum)"
    if params["q"]:
        base += """ AND (instr(lower(title),lower(:q)) OR instr(lower(journal),lower(:q))
                       OR instr(lower(doi),lower(:q)) OR instr(pmid,:q))"""
    counts = dict.fromkeys(STATES, 0)
    for row in registry.query("SELECT decision,count(*) n" + base + " GROUP BY decision", params):
        counts[row["decision"]] = row["n"]
    counts["all"] = sum(counts.values())
    offset = max(0, min(offset // PAGE_SIZE, (counts[state] - 1) // PAGE_SIZE) * PAGE_SIZE)
    rows = registry.query("SELECT r.*" + base + f""" AND (:state='all' OR decision=:state)
        ORDER BY {order} LIMIT :limit OFFSET :offset""", dict(params, state=state, limit=PAGE_SIZE, offset=offset))
    return dict(items=[dict(r) for r in rows], counts=counts, offset=offset, page_size=PAGE_SIZE)


def review_offsets(registry, lens, ids):
    """Mirror the existing medical review's unfiltered order, including unscored records."""
    if not ids:
        return {}
    rows = registry.query("""SELECT * FROM (
        SELECT c.id, row_number() OVER (ORDER BY s.score DESC,c.created_at DESC,c.id DESC)-1 AS pos
        FROM track_candidates c LEFT JOIN track_lens_scores s
        ON s.candidate_id=c.id AND s.lens_id=? AND s.sig=?
        WHERE c.status IN ('new','later')) WHERE id IN (SELECT value FROM json_each(?))""",
        (lens["id"], lens["sig"], json.dumps(ids)))
    return {r["id"]: r["pos"] // medical.PAGE_SIZE * medical.PAGE_SIZE for r in rows}


def valid_id(n):
    return type(n) is int and 0 < n < 2**63


def decide(registry, lens, source, choices, note, *, token=None):
    """Preview unless the caller confirms exactly the rows, choices and prior revisions shown."""
    if (not isinstance(choices, list) or not 1 <= len(choices) <= PAGE_SIZE
            or not isinstance(note, str) or len(note) > 500 or source not in SOURCES):
        raise ValueError
    by_id = {}
    for entry in choices:
        if (not isinstance(entry, dict) or set(entry) != {"id", "decision"} or not valid_id(entry["id"])
                or entry["id"] in by_id or entry["decision"] not in ("include", "exclude", "undecided")):
            raise ValueError
        by_id[entry["id"]] = entry["decision"]
    note = note.strip()
    registry.ensure_schema(SCHEMA)
    with registry.transaction() as db:
        current = db.execute("SELECT * FROM track_lenses WHERE id=?", (lens["id"],)).fetchone()
        if not current or any(current[k] != lens[k] for k in current.keys()):
            raise Changed
        rows = db.execute(f"""SELECT * FROM ({_records(source)}) AS records
            WHERE records.id IN (SELECT value FROM json_each(:ids)) ORDER BY records.id""",
            dict(ids=json.dumps(list(by_id)), lens=lens["id"], sig=lens["sig"])).fetchall()
        if len(rows) != len(by_id):
            raise Changed
        snapshot = [lens["id"], lens["sig"], source, note, by_id, [dict(r) for r in rows]]
        expected = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        if token is None:
            return dict(token=expected, items=[dict(id=r["id"], title=r["title"], old=r["decision"],
                                                   old_note=r["note"], decision=by_id[r["id"]]) for r in rows])
        if not isinstance(token, str) or not secrets.compare_digest(expected.encode(), token.encode()):
            raise Changed
        batch = db.execute("""INSERT INTO medical_triage_batches(lens_id,source,note,created_at)
                            VALUES(?,?,?,?)""", (lens["id"], source, note, now_iso())).lastrowid
        for r in rows:
            decision = by_id[r["id"]]
            db.execute("""INSERT INTO medical_triage_changes
                (batch_id,source_id,title,candidate_id,paper_id,old_decision,old_note,decision)
                VALUES(?,?,?,?,?,?,?,?)""", (batch, r["id"], r["title"], r["candidate_id"], r["paper_id"],
                                             r["decision"], r["note"], decision))
            db.execute("""INSERT INTO medical_triage_decisions(lens_id,candidate_id,paper_id,decision,note,batch_id)
                    VALUES(?,?,?,?,?,?) ON CONFLICT DO UPDATE SET
                    decision=excluded.decision,note=excluded.note,batch_id=excluded.batch_id""",
                       (lens["id"], r["candidate_id"], r["paper_id"], decision, note, batch))
    return dict(batch=batch, updated=len(rows))


def undo(registry, lens, batch):
    """Only undo rows still owned by this precise batch, even after a later identical edit."""
    if not valid_id(batch):
        raise ValueError
    registry.ensure_schema(SCHEMA)
    with registry.transaction() as db:
        result = db.execute("""UPDATE medical_triage_batches SET undone_at=?
            WHERE id=? AND lens_id=? AND undone_at IS NULL""", (now_iso(), batch, lens["id"]))
        if not result.rowcount:
            raise Changed
        rows = db.execute("SELECT * FROM medical_triage_changes WHERE batch_id=?", (batch,)).fetchall()
        updated = 0
        for r in rows:
            # Keep the revision after undo. Older batches cannot overwrite an intervening decision.
            result = db.execute("""UPDATE medical_triage_decisions SET decision=?,note=?
                WHERE lens_id=? AND batch_id=? AND (candidate_id=? OR paper_id=?)""",
                (r["old_decision"], r["old_note"], lens["id"], batch, r["candidate_id"], r["paper_id"]))
            updated += result.rowcount
            db.execute("UPDATE medical_triage_changes SET skipped=? WHERE batch_id=? AND source_id=?",
                       (not result.rowcount, batch, r["source_id"]))
    return dict(updated=updated, skipped=len(rows) - updated)


def history(registry, lens, start=0):
    registry.ensure_schema(SCHEMA)
    rows = registry.query("""SELECT * FROM medical_triage_batches WHERE lens_id=?
        ORDER BY id DESC LIMIT ? OFFSET ?""", (lens["id"], HISTORY_SIZE + 1, start))
    batches = [dict(row, changes=[]) for row in rows[:HISTORY_SIZE]]
    index = {b["id"]: b for b in batches}
    for item in registry.query("""SELECT * FROM medical_triage_changes
            WHERE batch_id IN (SELECT value FROM json_each(?)) ORDER BY batch_id,source_id""",
            (json.dumps(list(index)),)):
        index[item["batch_id"]]["changes"].append(dict(item))
    return dict(batches=batches, more=len(rows) > HISTORY_SIZE, start=start, size=HISTORY_SIZE)


_WORD = re.compile(r"\b[a-z][a-z0-9-]{2,39}\b|[\u3400-\u9fff]{2,10}", re.I)
_STOP = set("""the and for from with without are that was were this patients patient outcomes study studies
            among analysis between using based after before have has our their its role impact effect
            effects into who can how years risk treatment results clinical not new retrospective
            prospective disease case cases over association comparison population related data""".split())


def insights(registry, lens):
    """Describe current decisions across both sources. Local token matches are not PubMed results."""
    registry.ensure_schema(SCHEMA)
    counts = Counter()
    missing, unscored = 0, 0
    pmids = {"include": set(), "exclude": set()}
    errors = {"include": set(), "exclude": set()}
    hits = {key: {"include": Counter(), "exclude": Counter()} for key in ("database", "design", "terms")}
    samples = []
    rows = registry.query("""SELECT d.decision, coalesce(c.title,p.title,'') AS title,
        coalesce(c.abstract,p.abstract,'') AS abstract,
        coalesce(c.pmid,CASE WHEN json_valid(p.meta_json) THEN json_extract(p.meta_json,'$.pmid') END) AS pmid,
        s.score,h.design
        FROM medical_triage_decisions d
        LEFT JOIN track_candidates c ON c.id=d.candidate_id
        LEFT JOIN papers p ON p.id=d.paper_id
        LEFT JOIN track_lens_scores s ON s.lens_id=d.lens_id AND s.candidate_id=c.id AND s.sig=?
        LEFT JOIN track_medical_reviews h ON h.lens_id=d.lens_id AND h.candidate_id=c.id
        WHERE d.lens_id=? AND d.decision IN ('include','exclude')""", (lens["sig"], lens["id"]))
    for row in rows:
        group = row["decision"]
        counts[group] += 1
        pmid = str(row["pmid"] or "")
        if not re.fullmatch(r"[1-9][0-9]{0,11}", pmid):
            missing += 1
            pmid = ""
        else:
            pmids[group].add(pmid)
        if row["score"] is None:
            unscored += 1
        elif pmid and (row["score"] >= screening.SHORTLIST_MIN) != (group == "include"):
            errors[group].add(pmid)
        for field in ("database", "design"):
            if field == "design" and row["design"]:
                hits[field][group].update([row["design"]])
            else:
                hits[field][group].update(k for k, p in medical.PATTERNS[field].items()
                                          if p.search(row["title"]) or p.search(row["abstract"]))
        words = set(_WORD.findall(row["title"].lower())) - _STOP
        hits["terms"][group].update(words)
        samples.append((group, pmid, row["title"], row["abstract"]))
    conflict = pmids["include"] & pmids["exclude"]
    for group in pmids:
        pmids[group] -= conflict
        errors[group] -= conflict
    enough = min(counts["include"], counts["exclude"]) >= 3
    differences = {}
    for field, groups in hits.items():
        pairs = []
        for key in sorted(groups["include"].keys() | groups["exclude"].keys()):
            a, b = groups["include"][key], groups["exclude"][key]
            delta = a / max(1, counts["include"]) - b / max(1, counts["exclude"])
            label = medical.OPTIONS.get(field, {}).get(key, medical.DESIGNS.get(key, key) if field == "design" else key)
            pairs.append(dict(label=label, a=a, b=b, delta=delta))
        differences[field] = sorted(pairs, key=lambda r: (-abs(r["delta"]), -r["a"] - r["b"]))[:10]
    proposals = []
    if enough:
        for term in differences["terms"]:
            if term["a"] < 2 or term["delta"] <= 0 or not re.fullmatch(r"[a-z][a-z0-9-]*", term["label"]):
                continue
            word = term["label"]
            match = re.compile(r"\b" + re.escape(word) + r"\b", re.I)
            matched = {pmid for _, pmid, title, abstract in samples if pmid and
                       (match.search(title) or match.search(abstract))}
            proposals.append(dict(query=f'"{word}"[tiab]', missed=sorted(pmids["include"] - matched, key=int),
                                  false_hits=sorted(pmids["exclude"] & matched, key=int)))
            if len(proposals) == 3:
                break
    return dict(included=counts["include"], excluded=counts["exclude"], missing=missing, unscored=unscored,
                include=sorted(pmids["include"], key=int), exclude=sorted(pmids["exclude"], key=int),
                conflicts=sorted(conflict, key=int), low=sorted(errors["include"], key=int),
                high=sorted(errors["exclude"], key=int), enough=enough,
                differences=differences, proposals=proposals, threshold=screening.SHORTLIST_MIN)
