"""Explicit PubMed identity checks for tracking candidates. Never merge records or rerun a score."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from uuid import uuid4
from xml.etree import ElementTree as ET

from . import doi, tracking
from .i18n import L
from .medical_research import _title_key
from .registry import now_iso

CHECK_SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_identity_checks (
    candidate_id INTEGER PRIMARY KEY REFERENCES track_candidates(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL, checked_at TEXT NOT NULL, status TEXT NOT NULL,
    primary_doi TEXT NOT NULL, primary_pmc TEXT NOT NULL, proposed TEXT NOT NULL, unsafe INTEGER NOT NULL
);
"""
SCHEMA = CHECK_SCHEMA + """
CREATE TABLE IF NOT EXISTS medical_identity_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, backup TEXT NOT NULL,
    changes TEXT NOT NULL, undone TEXT NOT NULL DEFAULT ''
);
"""
STATES = ("unchecked", "no_pmid", "matched", "repairable", "conflict", "unavailable", "stale")
FIELDS = ("doi", "landing", "oa_urls_json")
COLUMNS = "id,title,pmid,doi,landing,oa_urls_json,status,paper_id"
CHANGED = L("题录或核验记录已变更，请重新核验。")
BACKUP_ERROR = L("未能创建并验证题录备份，未修改候选。")


class IdentityError(ValueError):
    pass


def ensure_schema(registry):
    tracking.ensure_schema(registry)
    registry.ensure_schema(SCHEMA)


def _hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _fingerprint(r):
    return _hash([r[key] for key in ("id", "pmid", "title", *FIELDS)])


def _attached(r):
    return bool(r["paper_id"] or r["status"] in ("wanted", "imported"))


def _version(r):
    return _fingerprint(r), _attached(r)


def _pmc(url):
    match = re.fullmatch(r"pmc:(PMC\d+)", url)
    return match[1] if match else ""


def _urls(row):
    return json.loads(row["oa_urls_json"])


def _rows(registry):
    if not registry.one("SELECT 1 FROM sqlite_master WHERE name='track_candidates'"):
        return []
    return [dict(r) for r in registry.query(f"SELECT {COLUMNS} FROM track_candidates ORDER BY id")]


def _checks(registry):
    if not registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_identity_checks'"):
        return {}
    return {r["candidate_id"]: dict(r) for r in registry.query("SELECT * FROM medical_identity_checks")}


def _state(r, check):
    if not r["pmid"]:
        return "no_pmid"
    if not check:
        return "unchecked"
    if _fingerprint(r) != check["fingerprint"]:
        return "stale"
    return "conflict" if check["status"] == "repairable" and _attached(r) else check["status"]


def unsafe_ids(registry, ids):
    if not ids or not registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_identity_checks'"):
        return set()
    rows = registry.query(f"""SELECT {', '.join('c.'+f for f in COLUMNS.split(','))}, v.fingerprint, v.unsafe
        FROM track_candidates c JOIN medical_identity_checks v ON c.id=v.candidate_id
        WHERE c.id IN (SELECT value FROM json_each(?))""", (json.dumps(list(ids)),))
    return {r["id"] for r in rows if r["unsafe"] or r["fingerprint"] != _fingerprint(r)}


def blocked(registry, cid):
    return cid in unsafe_ids(registry, [cid])


def flag_conflict(db, cid):
    # Called inside the existing harvest transaction. An executescript here would commit the cursor.
    db.execute(CHECK_SCHEMA)
    row = db.execute(f"SELECT {COLUMNS} FROM track_candidates WHERE id=?", (cid,)).fetchone()
    db.execute("""INSERT OR REPLACE INTO medical_identity_checks
                  VALUES(?,?,?,'conflict','','','{}',1)""", (cid, _fingerprint(row), now_iso()))


def identity_rows(registry, pmids):
    if not pmids or not registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_identity_checks'"):
        return []
    matches = registry.query(f"""SELECT {', '.join('c.'+f for f in COLUMNS.split(','))},
        v.fingerprint, v.primary_doi, v.status AS verification FROM track_candidates c
        LEFT JOIN medical_identity_checks v ON c.id=v.candidate_id
        WHERE c.pmid IN (SELECT value FROM json_each(?))""", (json.dumps(list(pmids)),))
    return [dict(pmid=r["pmid"], doi=r["doi"] or "", primary_doi=r["primary_doi"] or "",
                 status=_state(r, r["verification"] and dict(status=r["verification"], fingerprint=r["fingerprint"])))
            for r in matches]


def _preview(registry):
    candidates, checks = _rows(registry), _checks(registry)
    plan = []
    for r in candidates:
        v = checks.get(r["id"])
        if _state(r, v) == "repairable":
            plan.append(dict(id=r["id"], before={k: r[k] for k in FIELDS},
                             after=json.loads(v["proposed"]), check=v))
    # Bind the confirmation to all current owners of identifiers, including newly discovered records.
    return candidates, checks, plan, _hash([plan, [_version(r) for r in candidates]])


def overview(registry):
    candidates, checks, _, token = _preview(registry)
    rows, counts = [], dict.fromkeys(STATES, 0)
    for r in candidates:
        v = checks.get(r["id"], {})
        state = _state(r, v)
        counts[state] += 1
        rows.append(dict(id=r["id"], pmid=r["pmid"] or "", title=r["title"], doi=r["doi"] or "",
                         pmc=", ".join(filter(None, map(_pmc, _urls(r)))), status=state,
                         **{k: v.get(k, "") for k in ("checked_at", "primary_doi", "primary_pmc")}))
    batch = 0
    if registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_identity_batches'"):
        batch = registry.one("SELECT max(id) FROM medical_identity_batches WHERE undone=''")[0]
    return dict(rows=rows, counts=counts, batch=batch or 0, token=token)


def _fetch(metadata, ids):
    src = tracking.PubMedSource(metadata)
    xml = src._get("efetch.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}).content
    articles = src.parse(xml, expected=ids)
    nodes = ET.fromstring(xml).findall("PubmedArticle")
    by_pmid = {a.findtext("MedlineCitation/PMID"): a for a in nodes}
    if len(nodes) != len(by_pmid):
        raise ValueError("Duplicated PubMed record")
    result = {}
    for article in articles:
        key = article["pmid"]
        node = by_pmid[key]
        primary = node.findall("PubmedData/ArticleIdList/ArticleId")
        if any(len({i.text for i in primary if i.get("IdType") == kind}) > 1 for kind in ("doi", "pmc")):
            continue
        cited = node.findall("PubmedData/ReferenceList//ArticleId")
        result[key] = dict(doi=article["doi"] or "", title=article["title"],
                           pmc=next(iter(map(_pmc, article["oa_urls"])), ""),
                           cited_doi={doi.normalize(i.text) for i in cited if i.get("IdType") == "doi"},
                           cited_pmc={i.text for i in cited if i.get("IdType") == "pmc"})
    return result


def _plan(row, article, ambiguous):
    old = row["doi"] or ""
    primary, pmc = article["doi"], article["pmc"]
    urls = _urls(row)
    prior = {v for u in urls if (v := _pmc(u))}
    if (ambiguous or not _title_key(row) or _title_key(row) != _title_key(article)
            or (old and old != primary and (not primary or old not in article["cited_doi"]))
            or (prior and not pmc) or prior - {pmc} - article["cited_pmc"]):
        return "conflict", {}
    # Preserve unrelated URLs, their order, and the original JSON bytes when already correct.
    new = [u for u in urls if not _pmc(u)]
    if pmc:
        new.insert(next((i for i, u in enumerate(urls) if _pmc(u)), len(new)), "pmc:" + pmc)
    landing = row["landing"]
    if old != primary:
        if landing and landing not in (f"https://doi.org/{old}", f"https://pubmed.ncbi.nlm.nih.gov/{row['pmid']}/"):
            return "conflict", {}
        landing = f"https://doi.org/{primary}"
    if primary == old and new == urls:
        return "matched", {}
    if _attached(row):
        return "conflict", {}
    return "repairable", dict(doi=primary or None, landing=landing,
                               oa_urls_json=json.dumps(new) if urls != new else row["oa_urls_json"])


def verify(registry, metadata):
    """Send only validated PMIDs. A failed fetch can never authorize a correction."""
    ensure_schema(registry)
    rows = _rows(registry)
    ids = Counter(r["pmid"] for r in rows if re.fullmatch("[1-9][0-9]{0,15}", r["pmid"] or ""))
    found = {}
    order = list(ids)
    for start in range(0, len(order), 46):
        try:
            found.update(_fetch(metadata, order[start:start+46]))
        except Exception:  # A transport error or incomplete XML leaves this batch unresolved.
            continue
    owners = {(r["doi"] or "").casefold(): r["id"] for r in rows if r["doi"]}
    repeated = {k: Counter(a[k] for a in found.values() if a[k]) for k in ("doi", "pmc")}
    stamp, checked, failed = now_iso(), 0, 0
    with registry.transaction() as db:
        if [_version(r) for r in rows] != [_version(r) for r in _rows(registry)]:
            raise IdentityError(CHANGED)
        previous = _checks(registry)
        for r in rows:
            if not r["pmid"]:
                continue
            article = found.get(r["pmid"])
            old = previous.get(r["id"], {})
            if article:
                checked += 1
                primary, pmc = article["doi"], article["pmc"]
                ambiguous = (ids[r["pmid"]] > 1 or owners.get(primary, r["id"]) != r["id"]
                             or any(repeated[k][article[k]] > 1 for k in repeated))
                state, target = _plan(r, article, ambiguous)
                unsafe = state != "matched"
            else:
                failed += 1
                primary, pmc = old.get("primary_doi", ""), old.get("primary_pmc", "")
                state, target = "unavailable", {}
                unsafe = bool(old.get("unsafe") or _state(r, old) == "stale")
            db.execute("INSERT OR REPLACE INTO medical_identity_checks VALUES(?,?,?,?,?,?,?,?)",
                       (r["id"], _fingerprint(r), stamp, state, primary, pmc, json.dumps(target), unsafe))
    return dict(checked=checked, failed=failed)


def _backup(registry):
    """A separate read connection sees the pre-write snapshot under the caller's IMMEDIATE lock."""
    folder = registry.db_path.parent / "identity-backups"
    path = folder / (uuid4().hex + ".db")
    try:
        folder.mkdir(exist_ok=True)
        uri = registry.db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(path)) as dest:
            src.backup(dest)
            if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or dest.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise IdentityError(BACKUP_ERROR)
        return path.name
    except (OSError, sqlite3.Error):
        raise IdentityError(BACKUP_ERROR) from None


def _write(db, cid, fields):
    try:
        db.execute("UPDATE track_candidates SET doi=?,landing=?,oa_urls_json=? WHERE id=?",
                   (*(fields[k] for k in FIELDS), cid))
    except sqlite3.IntegrityError:
        raise IdentityError(CHANGED) from None


def apply(registry, token):
    ensure_schema(registry)
    with registry.transaction() as db:
        rows, _, plan, current = _preview(registry)
        if token != current or not plan:
            raise IdentityError(CHANGED)
        backup = _backup(registry)
        by_id = {r["id"]: r for r in rows}
        for entry in plan:
            cid = entry["id"]
            _write(db, cid, entry["after"])
            entry["fingerprint"] = _fingerprint({**by_id[cid], **entry["after"]})
            db.execute("""UPDATE medical_identity_checks SET fingerprint=?, status='matched', proposed='{}',
                       unsafe=0 WHERE candidate_id=?""", (entry["fingerprint"], cid))
        batch = db.execute("INSERT INTO medical_identity_batches(created_at,backup,changes) VALUES(?,?,?)",
                           (now_iso(), backup, json.dumps(plan))).lastrowid
    return dict(updated=len(plan), batch=batch)


def rollback(registry, batch):
    ensure_schema(registry)
    with registry.transaction() as db:
        latest = db.execute("SELECT id,changes FROM medical_identity_batches WHERE undone='' ORDER BY id DESC LIMIT 1").fetchone()
        if type(batch) is not int or not latest or latest["id"] != batch:
            raise IdentityError(CHANGED)
        plan = json.loads(latest["changes"])
        rows = {r["id"]: r for r in _rows(registry)}
        if any(e["id"] not in rows or _attached(rows[e["id"]]) or
               _fingerprint(rows[e["id"]]) != e["fingerprint"] for e in plan):
            raise IdentityError(CHANGED)
        for entry in plan:
            _write(db, entry["id"], entry["before"])
            # Undo returns to a blocked state; require a fresh check instead of reviving stale approval.
            db.execute("""UPDATE medical_identity_checks SET unsafe=1,status='stale',proposed='{}'
                          WHERE candidate_id=?""", (entry["id"],))
        db.execute("UPDATE medical_identity_batches SET undone=? WHERE id=?", (now_iso(), batch))
    return dict(updated=len(plan))
