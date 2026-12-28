"""Durable, verified PubMed windows for new-literature tracking."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

SEARCH_LIMIT = 9999
BATCHES_PER_PASS = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS track_pubmed_windows (
    watch_id INTEGER PRIMARY KEY REFERENCES track_watches(id) ON DELETE CASCADE,
    query TEXT NOT NULL, since TEXT NOT NULL, through TEXT NOT NULL, ids TEXT, total INTEGER,
    fetched INTEGER NOT NULL DEFAULT 0, filtered INTEGER NOT NULL DEFAULT 0,
    duplicates INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL DEFAULT 0,
    finished INTEGER NOT NULL DEFAULT 0
);
"""


def complete_ids(source, query, since, through):
    """Only accept complete shards. Count drift or unexpected duplicates require another check."""
    def collect(first, last, bounds=None):
        term = f'({query}) AND ("{first:%Y/%m/%d}"[EDAT] : "{last:%Y/%m/%d}"[EDAT])'
        if bounds:
            term += f" AND {bounds[0]}:{bounds[1]}[uid]"
        result = source._esearch(term, SEARCH_LIMIT)
        if not str(result.get("count", "")).isdigit():
            raise RuntimeError("PubMed: invalid hit count")
        total, ids = int(result["count"]), result["idlist"]
        if total > SEARCH_LIMIT:
            if first < last:
                mid = first + (last - first) // 2
                ids = collect(first, mid) + collect(mid + timedelta(days=1), last)
            else:
                # A single indexing day may itself exceed the ESearch ceiling.
                # NCBI can silently collapse out-of-range UID bounds to a single ID.
                low, high = bounds or (1, 2**31 - 1)
                if low >= high or not ids:
                    raise RuntimeError("PubMed: incomplete day")
                sample = sorted(map(int, ids))
                pivot = sample[(len(sample) - 1) // 2]
                if not low <= pivot < high:
                    raise RuntimeError("PubMed: invalid PMID range")
                ids = collect(first, last, (low, pivot)) + collect(first, last, (pivot + 1, high))
        if len(ids) != total or len(set(ids)) != total:
            raise RuntimeError("PubMed: incomplete search")
        return ids

    return collect(since, through)


def harvest(source, registry, watch, since, today, size, store):
    """Freeze IDs before fetching articles. Never keep a database transaction across a request."""
    wid, query = watch["id"], watch["query"].strip()
    row = registry.one("SELECT * FROM track_pubmed_windows WHERE watch_id=? AND query=? AND finished=0",
                       (wid, query))
    if row is None:
        registry.execute("INSERT OR REPLACE INTO track_pubmed_windows(watch_id,query,since,through) VALUES(?,?,?,?)",
                         (wid, query, since.isoformat(), today.isoformat()))
    else:
        since, today = date.fromisoformat(row["since"]), date.fromisoformat(row["through"])
    if row and row["ids"] is not None:
        ids = json.loads(row["ids"])
        offset, added = row["fetched"], row["added"]
        if len(ids) != row["total"] or not 0 <= offset <= len(ids):
            raise RuntimeError("PubMed: invalid checkpoint")
    else:
        ids = complete_ids(source, query, since, today)
        offset = added = 0
        registry.execute("UPDATE track_pubmed_windows SET total=?,ids=? WHERE watch_id=?",
                         (len(ids), json.dumps(ids), wid))

    size = max(1, min(size, 100))
    for _ in range(BATCHES_PER_PASS):
        if offset == len(ids):
            break
        batch = ids[offset:offset + size]
        records = source.articles(batch)
        with registry.transaction() as db:
            if not db.execute("SELECT 1 FROM track_watches WHERE id=? AND query=?", (wid, watch["query"])).fetchone():
                raise RuntimeError("PubMed: watch changed")
            new = store(records)
            offset += len(batch)
            added += new
            db.execute("UPDATE track_pubmed_windows SET fetched=?,filtered=filtered+?,duplicates=duplicates+?,"
                       "added=? WHERE watch_id=?", (offset, len(batch) - len(records), len(records) - new, added, wid))
    if offset < len(ids):
        raise RuntimeError("pending_batches")
    return today, added


def compare(registry, source, request):
    """Measure coverage only on explicitly chosen reference sets. No paper content leaves the app."""
    def parse(value):
        if not isinstance(value, str) or len(value) > 10000:
            raise ValueError("请输入有效的 PMID。")
        values = set(filter(None, re.split(r"[\s,;，；]+", value)))
        if any(not re.fullmatch(r"[1-9][0-9]{0,11}", v) for v in values):
            raise ValueError("请输入有效的 PMID。")
        return values

    include = parse(request.get("include", ""))
    exclude = parse(request.get("exclude", ""))
    titles, unavailable = {}, 0
    wid = request.get("watch")
    saved = None
    if wid is not None:
        if type(wid) is not int or not 0 < wid < 2**63:
            raise ValueError("这个订阅不存在。")
        saved = registry.one("SELECT query FROM track_watches WHERE id=? AND kind='pubmed'", (wid,))
        if not saved:
            raise ValueError("这个订阅不存在。")
        if request.get("history") is True:
            for row in registry.query(
                    "SELECT DISTINCT c.id,c.title,c.pmid,c.status FROM track_candidates c "
                    "JOIN track_hits h ON h.candidate_id=c.id WHERE h.watch_id=? "
                    "AND c.status IN ('imported','dismissed')", (wid,)):
                pmid = row["pmid"]
                if not re.fullmatch(r"[1-9][0-9]{0,11}", pmid or ""):
                    unavailable += 1
                    continue
                titles[pmid] = row["title"]
                (include if row["status"] == "imported" else exclude).add(pmid)
    if include & exclude:
        raise ValueError("同一个 PMID 不能同时纳入和排除。")
    ids = sorted(include | exclude, key=int)
    if not 1 <= len(ids) <= 500:
        raise ValueError("请选择或输入 1 至 500 个用于对照的 PMID。")

    def check(query):
        preview = source.preview(query, recent=request.get("recent") is True)
        matched = []
        for start in range(0, len(ids), 40):
            batch = ids[start:start + 40]
            group = " OR ".join(f"{i}[uid]" for i in batch)
            response = source._esearch(f"({preview['term']}) AND ({group})", len(batch))
            hits = response["idlist"]
            if (str(response.get("count")) != str(len(hits)) or len(set(hits)) != len(hits)
                    or not set(hits).issubset(batch) or response.get("warninglist", {}).get("phrasesignored")):
                raise RuntimeError("PubMed: incomplete comparison")
            matched.extend(hits)
        if len(matched) > preview["count"]:
            raise RuntimeError("PubMed: inconsistent comparison")
        return {"count": preview["count"], "matched": sorted(matched, key=int), "term": preview["term"]}

    current = check(request.get("query"))
    old = None
    if saved:
        old = current if saved["query"] == request.get("query") else check(saved["query"])
    return {"current": current, "saved": old, "titles": titles, "unavailable": unavailable,
            "include": sorted(include, key=int), "exclude": sorted(exclude, key=int)}
