"""Library queries shared by incremental browsing, reference exports and comparisons."""
from __future__ import annotations

import json

from .. import showjcr
from ..registry import Registry

PAGE_SIZE = 80
_COLUMNS = "id, title, first_author, year, journal, status, read_status, starred, trial, created_at"
RECENT_DAYS = 14


def recent_cutoff(days: int = RECENT_DAYS) -> str:
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _filter(registry: Registry, q: str = "", status: str = "", c: str = "", journal_ids=None):
    sql, params = ("FROM papers WHERE status = 'ignored'" if status == "ignored"
                   else "FROM papers WHERE status != 'ignored'"), []
    if c == "recent":  # 最近导入: everything that came in lately, wherever it went (library or trial area)
        sql += " AND created_at >= ?"
        params.append(recent_cutoff())
    elif status != "ignored":  # the trial area (试读区) is apart from the library
        sql += " AND trial=1" if c == "trial" else " AND trial=0"
    if c == "none":
        sql += " AND id NOT IN (SELECT paper_id FROM paper_collections)"
    elif c == "star":
        sql += " AND starred=1"
    elif c.startswith("u:"):  # a purpose tag
        sql += " AND id IN (SELECT paper_id FROM paper_purposes WHERE tag=?)"
        params.append(c[2:])
    elif c.isdigit():  # a group shows its own papers and those of its subgroups
        ids = registry.collection_descendants(int(c))
        sql += f" AND id IN (SELECT paper_id FROM paper_collections WHERE collection_id IN ({','.join('?' * len(ids))}))"
        params += ids
    if status == "starred":
        sql += " AND starred=1"
    elif status.startswith("r:"):
        sql += " AND read_status=?"
        params.append(status[2:])
    elif status and status != "ignored":
        sql += " AND status=?"
        params.append(status)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += (" AND (title LIKE ? OR authors_json LIKE ? OR journal LIKE ? OR doi LIKE ? OR first_author LIKE ?"
                " OR tags_json LIKE ?)")
        params += [like] * 6
    if journal_ids is not None:
        sql += " AND id IN (SELECT value FROM json_each(?))"
        params.append(journal_ids)
    return sql, params


def _facets(registry: Registry, q: str, status: str, c: str, journal_ids=None) -> dict:
    """Count each filter against the current search and collection, before paging."""
    if journal_ids is None and not q.strip() and c in ("", "trial"):
        counts_by_state = registry.library_counts()
        grouped = [r for r in counts_by_state if r["trial"] == (c == "trial") and r["status"] != "ignored"]
        ignored = sum(r["n"] for r in counts_by_state if r["status"] == "ignored")
    else:
        sql, params = _filter(registry, q, "", c, journal_ids)
        grouped = registry.query("SELECT status, read_status, count(*) AS n, sum(starred) AS starred "
                                 + sql + " GROUP BY status, read_status", tuple(params))
        deleted, params = _filter(registry, q, "ignored", c, journal_ids)
        ignored = registry.one("SELECT count(*) AS n " + deleted, tuple(params))["n"]
    counts, reading = {}, {"starred": 0}
    for row in grouped:
        state, progress = row["status"], row["read_status"]
        counts[state] = counts.get(state, 0) + row["n"]
        reading[progress] = reading.get(progress, 0) + row["n"]
        reading["starred"] += row["starred"] or 0
    total = sum(counts.values())
    # Deleted papers are accessible in a separate filter, outside the active library total.
    if ignored:
        counts["ignored"] = ignored
    if status == "starred" or status.startswith("r:"):
        matches = reading.get(status.removeprefix("r:"), 0)
    elif status:
        matches = counts.setdefault(status, 0)  # Keep a now-empty filter selected until cleared.
    else:
        matches = total
    return dict(counts=counts, rcounts=reading, scope_total=total, list_total=matches, status=status)


def completed_ids(registry: Registry, collection: str) -> list[int]:
    """Export the entire scope, independently of how far the user has scrolled."""
    sql, params = _filter(registry, status="done", c=collection)
    return [r["id"] for r in registry.query("SELECT id " + sql + " ORDER BY id DESC", tuple(params))]


def _ordered_ids(registry, sql, params, journal_ids):
    matches = {row["id"] for row in registry.query("SELECT id " + sql, tuple(params))}
    return [pid for pid in json.loads(journal_ids) if pid in matches]


def selected_range(registry: Registry, q: str, status: str, c: str, start: int, end: int, *, journal_ids=None) -> list[str]:
    """Shift-selection spans unmounted rows. Never select records outside this filter."""
    sql, params = _filter(registry, q, status, c)
    if journal_ids is not None:
        ordered = _ordered_ids(registry, sql, params, journal_ids)
        if start not in ordered or end not in ordered:
            return []
        first, last = sorted((ordered.index(start), ordered.index(end)))
        return [str(pid) for pid in ordered[first:last + 1]]
    lo, hi = sorted((start, end))
    rows = registry.query("SELECT id " + sql + " AND id BETWEEN ? AND ? ORDER BY id DESC", (*params, lo, hi))
    if not rows or rows[0][0] != hi or rows[-1][0] != lo:
        return []  # the anchor left the filter or was removed
    return [str(row[0]) for row in rows]


def library_page(registry: Registry, q: str, status: str, c: str, *, focus: int | None = None,
                 before: int | None = None, after: int | None = None, size: int = PAGE_SIZE,
                 start: int | None = None, journal_ids=None, catalog=None) -> dict:
    """Exclusive ID cursors stay stable when a new import arrives between two requests."""
    sql, params = _filter(registry, q, status, c)
    extending = before is not None or after is not None or start is not None
    list_start = 0
    facets = {} if extending else _facets(registry, q, status, c, journal_ids)
    columns = _COLUMNS + (", " + showjcr.PAPER_META if catalog else "")

    def fetch(bounds: str = "", *ids: int, ascending: bool = False):
        if q.strip() and facets.get("list_total") == 0:
            return []  # the aggregate already proved there are no matching rows
        order = "ASC" if ascending else "DESC"
        return registry.query(f"SELECT {columns} {sql} {bounds} ORDER BY id {order} LIMIT ?",
                              (*params, *ids, size + 1))

    if journal_ids is not None:
        ordered = _ordered_ids(registry, sql, params, journal_ids)
        # Cursors are still paper IDs, but the interval follows the displayed metric, not numeric IDs.
        left, right = start or 0, len(ordered)
        if before is not None:
            left = ordered.index(before) + 1 if before in ordered else right
        elif after is not None:
            right = ordered.index(after) if after in ordered else 0
            left = max(0, right - size)
        elif start is None and focus and focus in ordered:
            position = ordered.index(focus)
            if position >= size:
                left = position
        visible = ordered[left:min(right, left + size)]
        data = registry.query(f"SELECT {columns} FROM papers WHERE id IN (SELECT value FROM json_each(?))",
                              (json.dumps(visible),)) if visible else []
        by_id = {row["id"]: row for row in data}
        rows = [by_id[pid] for pid in visible if pid in by_id]
        list_start = left
        newer = before is None and left > 0 and bool(rows)
        older = after is None and left + size < right
    elif start is not None:
        # Only a distant scrollbar jump needs a position. Find its cursor
        # using ids alone. Ordinary scrolling continues by exclusive id.
        boundary = registry.one("SELECT id " + sql + " ORDER BY id DESC LIMIT 1 OFFSET ?",
                                (*params, start - 1)) if start else None
        batch = fetch("AND id < ?", boundary[0]) if boundary else ([] if start else fetch())
        rows = batch[:size]
        list_start, newer, older = start, bool(start and rows), len(batch) > size
    elif after is not None:
        batch = fetch("AND id > ?", after, ascending=True)
        rows = batch[:size][::-1]
        newer, older = len(batch) > size, False
    else:
        batch = fetch("AND id < ?", before) if before is not None else fetch()
        newer = False
        # A link from search, notes or a previous session can point beyond the initial batch.
        if focus and len(batch) > size and focus < batch[size - 1]["id"]:
            around = fetch("AND id <= ?", focus)
            if around and around[0]["id"] == focus:
                batch, newer = around, True
                list_start = registry.one("SELECT count(*) " + sql + " AND id>?", (*params, focus))[0]
        rows, older = batch[:size], len(batch) > size

    labels: dict[int, list] = {}
    for start in range(0, len(rows), 500):
        ids = tuple(r["id"] for r in rows[start:start + 500])
        for r in registry.query(
                "SELECT pf.paper_id, f.name_zh, f.name_en, f.axis FROM paper_fields pf JOIN fields f ON f.id=pf.field_id "
                f"WHERE pf.paper_id IN ({','.join('?' * len(ids))}) AND pf.status='accepted' "
                "ORDER BY pf.is_primary DESC, pf.confidence DESC", ids):
            values = labels.setdefault(r["paper_id"], [])
            if len(values) < 3:
                values.append(r)
    return dict(papers=rows, list_start=list_start, labels=labels, newer=newer, older=older, extending=extending, list_c=c, **facets)
