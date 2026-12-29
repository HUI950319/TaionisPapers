"""Cross-lens shortlist. Project shortcuts never participate in model signatures."""
from __future__ import annotations

import json

from . import medical_screening as medical, medical_today, medical_triage as triage, projects, query, screening, skills_runtime
from .i18n import L

SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_project_lenses (
    lens_id INTEGER PRIMARY KEY REFERENCES track_lenses(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE
);
"""
MODES = {"all": L("全部"), "today": L("今日新增"), "high": L("高分文献"), "overlap": L("多个视角高分"),
         "pending": L("高分待判断"), "missing": L("高分待补依据"), "unread": L("有全文待精读")}


def context(registry, config):
    lenses = triage.lenses(registry, config)
    projects.ensure_schema(registry)
    registry.ensure_schema(SCHEMA)
    links = {r["lens_id"]: r["project_id"] for r in registry.query("SELECT * FROM medical_project_lenses")}
    for lens in lenses:
        lens["linked"] = lens["project_id"] if lens["kind"] == "project" else links.get(lens["id"], 0)
    names = {r["id"]: r["name"] for r in registry.query(
        "SELECT id,name FROM research_projects WHERE status='active' ORDER BY name")}
    return lenses, names


def bind(registry, config, lid, sig, old, project):
    if not triage.valid_id(lid) or any(type(i) is not int or not 0 <= i < 2**63 for i in (old, project)):
        raise ValueError
    lenses, _ = context(registry, config)
    lens = next((v for v in lenses if v["id"] == lid and v["kind"] == "custom"), None)
    if not lens or lens["sig"] != sig:
        raise triage.Changed
    with registry.transaction() as db:
        current = db.execute("""SELECT l.*,coalesce(m.project_id,0) AS linked FROM track_lenses l
            LEFT JOIN medical_project_lenses m ON m.lens_id=l.id WHERE l.id=?""", (lid,)).fetchone()
        if (not current or old != current["linked"] or any(current[k] != lens[k] for k in current.keys())
                or project and not db.execute("SELECT 1 FROM research_projects WHERE status='active' AND id=?",
                                              (project,)).fetchone()):
            raise triage.Changed
        db.execute("DELETE FROM medical_project_lenses WHERE lens_id=?", (lid,))
        if project:
            db.execute("INSERT INTO medical_project_lenses VALUES (?,?)", (lid, project))


def _needs_reading(registry, config, pid):
    row = registry.one("SELECT kb_path FROM papers WHERE id=?", (pid,))
    if not row or not query.pdf_for(config.knowledge_dir, registry, pid):
        return False
    return not (row["kb_path"] and skills_runtime.output_path(
        config.knowledge_dir / row["kb_path"], "medical-close-reading").is_file())


def board(registry, config, lenses, source, mode, selected, project, q, offset, journal_ids=None, ordered=False):
    if (source not in triage.SOURCES or mode not in MODES or len(q) > 200 or offset < 0
            or mode == "unread" and source != "library" or mode == "today" and source != "candidates"
            or not selected <= {v["id"] for v in lenses}):
        raise ValueError
    registry.ensure_schema(triage.SCHEMA)
    linked = {v["id"] for v in lenses if v["linked"] == project}
    by_id = {}
    # Reuse triage's exact identity rules, especially after import or a duplicate merge.
    for lens in lenses:
        sql = f"""SELECT r.id, r.score, r.decision, r.reason, r.note, r.created_at,
            (h.candidate_id IS NULL AND {medical.FILLABLE} AND trim(c.abstract)<>'') AS missing
            FROM ({triage._records(source)}) r
            LEFT JOIN track_candidates c ON c.id=r.candidate_id
            LEFT JOIN track_lens_scores s ON s.candidate_id=c.id AND s.lens_id=:lens AND s.sig=:sig
            LEFT JOIN track_medical_evidence e ON e.candidate_id=c.id AND e.lens_id=:lens AND e.sig=:sig
            LEFT JOIN track_medical_reviews h ON h.candidate_id=c.id AND h.lens_id=:lens
            WHERE (:q='' OR instr(lower(r.title),lower(:q)) OR instr(lower(r.journal),lower(:q))
                   OR instr(lower(r.doi),lower(:q)) OR instr(r.pmid,:q))"""
        if journal_ids is not None:
            sql += " AND r.id IN (SELECT value FROM json_each(:journals))"
        for row in registry.query(sql, dict(lens=lens["id"], sig=lens["sig"], q=q.strip(), journals=journal_ids)):
            by_id.setdefault(row["id"], {})[lens["id"]] = dict(row)
    today = {r["id"] for r in registry.query("SELECT id FROM track_candidates c WHERE " + medical_today.DAY_FILTER,
                                             medical_today.day_bounds())} if source == "candidates" else set()
    ids, counts = [], dict.fromkeys(MODES, 0)
    for pid, cells in by_id.items():
        high = {lid for lid, cell in cells.items() if (cell["score"] or 0) >= screening.SHORTLIST_MIN}
        if not selected <= high or project and not high & linked:
            continue
        focus = high & (selected | (linked if project else set()) or high)
        matches = dict(all=True, today=pid in today, high=bool(high), overlap=len(high) > 1,
                       pending=any(cells[i]["decision"] == "pending" for i in focus),
                       missing=any(cells[i]["missing"] for i in focus),
                       unread=mode == "unread" and _needs_reading(registry, config, pid))
        for key in matches:
            counts[key] += int(matches[key])
        if matches[mode]:
            ids.append(pid)
    if ordered and journal_ids:
        positions = {pid: i for i, pid in enumerate(json.loads(journal_ids))}
        ids.sort(key=positions.get)
    else:
        ids.sort(key=lambda pid: (max((v["score"] or 0) for v in by_id[pid].values()),
                                  next(iter(by_id[pid].values()))["created_at"], pid), reverse=True)
    size = triage.PAGE_SIZE
    offset = min(offset // size, max(0, (len(ids) - 1) // size)) * size
    page = ids[offset:offset + size]
    items = []
    if page:
        records = registry.query(f"""SELECT * FROM ({triage._records(source)}) r
            WHERE r.id IN (SELECT value FROM json_each(:ids))""",
            dict(lens=lenses[0]["id"], sig=lenses[0]["sig"], ids=json.dumps(page)))
        index = {r["id"]: dict(r, cells=by_id[r["id"]]) for r in records}
        items = [index[i] for i in page if i in index]
    return dict(items=items, counts=counts, offset=offset, size=size)
