"""AI screening lenses (AI 筛选视角) for the new-literature page.

A lens describes what the researcher is working on: either one research project (its goal, research
questions with their current judgment, open evidence gaps and a few of its papers) or a description
plus keywords. The model reads titles and abstracts of candidates, up to 30 per call, and gives each a
0-10 score for this lens, one sentence why and, for a project, which research question it touches.
The researcher's recent decisions on the page (taken in / not interested) go along as examples.

A score only sorts and filters the page. Nothing is decided by it: no candidate is dismissed, and the
free score (citations, authors, gaps, fields) stays as it was. Each candidate is scored once per lens;
editing a lens changes its signature, and older scores are shown as out of date until scored again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass

from . import i18n, medical_budget, medical_screening
from .i18n import L
from .registry import Registry, now_iso

log = logging.getLogger(__name__)

PROMPT_VERSION = "screen_v2"
BATCH = 30
BATCH_CHARS = 24_000
SHORTLIST_SIZE = 5
SHORTLIST_MIN = 6
ACTIVE = ("new", "later")  # candidates waiting for a decision
TOKENS_PER_CALL = (12000, 1600)  # first estimate, before there are calls to average

SCHEMA = """
CREATE TABLE IF NOT EXISTS track_lenses (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- project / custom
    project_id INTEGER,
    description TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_screen_lens (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    lens_id INTEGER REFERENCES track_lenses(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS track_lens_scores (
    lens_id INTEGER NOT NULL,
    candidate_id INTEGER NOT NULL,
    score REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    matched TEXT NOT NULL DEFAULT '',
    sig TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    PRIMARY KEY (lens_id, candidate_id)
);
CREATE INDEX IF NOT EXISTS track_lens_scores_signature ON track_lens_scores(lens_id, sig);
CREATE INDEX IF NOT EXISTS track_lens_scores_cand ON track_lens_scores(candidate_id);
CREATE INDEX IF NOT EXISTS track_lens_top ON track_lens_scores(lens_id, sig, score DESC, candidate_id)
    WHERE score BETWEEN 6 AND 10 AND trim(reason)<>'';
CREATE TABLE IF NOT EXISTS track_screen_jobs (
    lens_id INTEGER PRIMARY KEY REFERENCES track_lenses(id) ON DELETE CASCADE,
    sig TEXT NOT NULL,
    ids TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    due REAL NOT NULL
);
"""


def ensure_schema(registry: Registry) -> None:
    from . import tracking

    tracking.ensure_schema(registry)
    registry.ensure_schema(SCHEMA + medical_screening.SCHEMA)


def settings(config) -> dict:
    s = (config.raw.get("tracking") or {}).get("screen") or {}
    return {"enabled": bool(s.get("enabled", False)), "auto": s.get("auto", True) is not False,
            "model": str(s.get("model") or "main")}


def save_settings(config, body: dict) -> dict:
    from . import chat

    model = str(body.get("model") or "main")
    if model != "main" and model not in {c["key"] for c in chat.model_choices(config)}:
        raise ValueError("请选择已经设置好的模型。")
    clean = {"enabled": bool(body.get("enabled")), "auto": bool(body.get("auto", True)), "model": model}
    t = dict(config.raw.get("tracking") or {})
    t["screen"] = clean
    config.raw["tracking"] = t
    config.save()
    return clean


# ------------------------------------------------------------------ lenses
def lenses(registry: Registry, config=None, *, with_pending=True) -> list[dict]:
    ensure_schema(registry)
    from . import projects

    out = []
    active = ",".join("?" * len(ACTIVE))
    for r in registry.query("SELECT * FROM track_lenses ORDER BY id"):
        d = dict(r)
        if d["kind"] == "project":
            p = projects.get(registry, d["project_id"]) if d["project_id"] else None
            d["source"] = p["name"] if p else ""
            d["broken"] = p is None
        else:
            d["source"], d["broken"] = "", False
        d["sig"] = signature(registry, d, config)
        if not with_pending:
            out.append(d)
            continue
        d["pending"] = registry.one(
            f"SELECT (SELECT count(*) FROM track_candidates WHERE status IN ({active})) - "
            f"(SELECT count(*) FROM track_lens_scores s JOIN track_candidates c ON c.id=s.candidate_id "
            f"WHERE s.lens_id=? AND s.sig=? AND c.status IN ({active})) AS n",
            (*ACTIVE, d["id"], d["sig"], *ACTIVE))["n"]
        out.append(d)
    return out


def get(registry: Registry, lens_id: int) -> dict | None:
    ensure_schema(registry)
    r = registry.one("SELECT * FROM track_lenses WHERE id=?", (lens_id,))
    return dict(r) if r else None


def save_lens(registry: Registry, body: dict, lens_id: int | None = None) -> int:
    from . import projects

    ensure_schema(registry)
    kind = body.get("kind")
    if kind not in ("project", "custom"):
        raise ValueError("请选择视角的来源：研究项目或自己描述。")
    name = " ".join(str(body.get("name") or "").split())[:80]
    project_id = None
    desc = str(body.get("description") or "").strip()[:3000]
    keywords = " ".join(str(body.get("keywords") or "").split())[:500]
    if kind == "project":
        try:
            project_id = int(body.get("project_id"))
        except (TypeError, ValueError):
            project_id = None
        p = projects.get(registry, project_id) if project_id else None
        if p is None:
            raise ValueError("请选择一个研究项目。")
        name = name or p["name"]
    elif not desc and not keywords:
        raise ValueError("请写几句课题描述或一些关键词。")
    if not name:
        raise ValueError("请给这个视角起个名字。")
    now = now_iso()
    if lens_id is None:
        return int(registry.execute(
            "INSERT INTO track_lenses(name, kind, project_id, description, keywords, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)", (name, kind, project_id, desc, keywords, now, now)).lastrowid)
    if get(registry, lens_id) is None:
        raise ValueError("这个视角不存在。")
    registry.execute("UPDATE track_lenses SET name=?, kind=?, project_id=?, description=?, keywords=?, updated_at=? "
                     "WHERE id=?", (name, kind, project_id, desc, keywords, now, lens_id))
    return lens_id


def delete_lens(registry: Registry, lens_id: int) -> None:
    ensure_schema(registry)
    with registry._lock, registry.conn:  # noqa: SLF001
        registry.conn.execute("DELETE FROM track_state WHERE key=?", (f"screen_last_old:{lens_id}",))
        registry.conn.execute("DELETE FROM track_lens_scores WHERE lens_id=?", (lens_id,))
        registry.conn.execute("DELETE FROM track_lenses WHERE id=?", (lens_id,))


# ------------------------------------------------------------------ what the model is told
def profile(registry: Registry, lens: dict) -> tuple[str, dict[str, str]]:
    """The lens as text, and the research questions it lists (``{"Q3": title}``)."""
    from . import projects

    qmap: dict[str, str] = {}
    if lens["kind"] != "project":
        parts = [f"TOPIC: {lens['name']}"]
        if lens["description"]:
            parts.append("WHAT THE RESEARCHER WORKS ON:\n" + lens["description"])
        if lens["keywords"]:
            parts.append("KEYWORDS: " + lens["keywords"])
        return "\n".join(parts), qmap
    p = projects.get(registry, lens["project_id"]) if lens["project_id"] else None
    if p is None:
        return f"TOPIC: {lens['name']}", qmap
    parts = [f"RESEARCH PROJECT: {p['name']}"]
    if p["goal"]:
        parts.append("GOAL / HYPOTHESIS: " + p["goal"])
    qids = [int(x) for x in projects.links(registry, p["id"])["question"] if str(x).isdigit()]
    if qids:
        qs = registry.query(f"SELECT id, title, judgment FROM evidence_questions WHERE id IN ({','.join('?' * len(qids))}) "
                            "AND status='active'", tuple(qids))
        lines = []
        for q in qs:
            qmap[f"Q{q['id']}"] = q["title"]
            lines.append(f"[Q{q['id']}] {q['title']}" + (f" — current judgment: {q['judgment'][:300]}" if q["judgment"] else ""))
        if lines:
            parts.append("RESEARCH QUESTIONS:\n" + "\n".join(lines))
            try:
                gaps = registry.query(f"SELECT question_id, text FROM question_gaps WHERE status='open' AND question_id IN "
                                      f"({','.join('?' * len(qids))}) LIMIT 15", tuple(qids))
            except sqlite3.OperationalError:  # no gaps table yet
                gaps = []
            if gaps:
                parts.append("OPEN EVIDENCE GAPS:\n" + "\n".join(f"- (Q{g['question_id']}) {g['text']}" for g in gaps))
    if lens["keywords"]:
        parts.append("KEYWORDS: " + lens["keywords"])
    if lens["description"]:
        parts.append("NOTE FROM THE RESEARCHER: " + lens["description"])
    pids = projects.paper_ids(registry, p["id"])[:400]
    if pids:
        rows = registry.query(f"SELECT title, abstract FROM papers WHERE id IN ({','.join('?' * len(pids))}) "
                              "AND status='done' ORDER BY starred DESC, id DESC LIMIT 8", tuple(pids))
        if rows:
            parts.append("PAPERS ALREADY IN THIS PROJECT (examples of what belongs):\n" + "\n".join(
                f"- {r['title']}" + (f": {(r['abstract'] or '')[:220]}" if r["abstract"] else "") for r in rows))
    return "\n\n".join(parts), qmap


def signature(registry: Registry, lens: dict, config=None) -> str:
    text, _ = profile(registry, lens)
    language = i18n.content_language(config) if config is not None else "zh"
    sig = hashlib.sha1((PROMPT_VERSION + "\n" + language + "\n" + text).encode()).hexdigest()[:16]
    # The original signature covered the topic but omitted the output language.
    # Preserve its Chinese feedback when the topic still matches the active one.
    if config is not None and language == "zh":
        old = hashlib.sha1(("screen_v1\n" + text).encode()).hexdigest()[:16]
        match = "lens_id=? AND sig=? AND score BETWEEN 0 AND 10 AND reason GLOB '*[㐀-鿿]*'"
        if registry.one("SELECT 1 FROM track_lens_scores WHERE " + match + " LIMIT 1", (lens["id"], old)):
            registry.execute("UPDATE track_lens_scores SET sig=? WHERE " + match, (sig, lens["id"], old))
    return sig


def examples(registry: Registry) -> str:
    """The researcher's recent decisions on the page, as examples of their taste."""
    yes = registry.query("SELECT title FROM track_candidates WHERE status='imported' AND decided_at IS NOT NULL "
                         "ORDER BY decided_at DESC LIMIT 12")
    no = registry.query("SELECT title FROM track_candidates WHERE status='dismissed' AND decided_at IS NOT NULL "
                        "ORDER BY decided_at DESC LIMIT 12")
    parts = []
    if yes:
        parts.append("RECENTLY TAKEN IN BY THE RESEARCHER:\n" + "\n".join(f"- {r['title']}" for r in yes))
    if no:
        parts.append("RECENTLY MARKED NOT INTERESTING:\n" + "\n".join(f"- {r['title']}" for r in no))
    return "\n\n".join(parts)


SYSTEM = (
    "You help a biomedical researcher screen new papers for ONE topic they work on (the LENS below). Read each "
    "candidate's title and abstract and rate 0-10 how worth reading it is for this lens: 10 = it directly "
    "addresses a research question or gap of the lens; 6-8 = clearly relevant method, population or mechanism; "
    "3-5 = related background; 0-2 = unrelated. Judge relevance to the lens only: do not reward novelty, journal "
    "prestige or general importance by themselves, and do not invent content that is not in the abstract. The "
    "researcher's recent decisions are examples of their taste, not rules. Return JSON {\"ranks\": [{\"id\": \"C12\", "
    "\"score\": 7, \"reason\": \"one short sentence\", \"question\": \"Q3\"}]} with every candidate; \"question\" is the "
    "research question it touches (an id from the lens) or \"\". Write the reason in {lang}."
)


def _eff(pipeline):
    from . import chat

    key = settings(pipeline.config)["model"]
    if key == "main":
        return None
    try:
        return chat.resolve(pipeline.config, key)
    except ValueError:
        return None  # the chosen model is gone: the main model screens


def pending_ids(registry: Registry, lens: dict, limit: int | None = None, *, statuses=ACTIVE, newest=False) -> list[int]:
    """Candidates waiting for a decision that have no current score under this lens (best free score first)."""
    sig = lens.get("sig") or signature(registry, lens)
    rows = registry.query(
        f"SELECT c.id FROM track_candidates c LEFT JOIN track_lens_scores s ON s.candidate_id=c.id AND s.lens_id=? "
        f"AND s.sig=? WHERE c.status IN ({','.join('?' * len(statuses))}) AND s.candidate_id IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM track_medical_reviews h WHERE h.lens_id=? AND h.candidate_id=c.id) "
        "ORDER BY " + ("c.created_at DESC, c.id DESC" if newest else "c.score DESC, c.created_at DESC, c.id DESC") + (" LIMIT ?" if limit else ""),
        (lens["id"], sig, *statuses, lens["id"], *([limit] if limit else [])))
    return [r["id"] for r in rows]


def _auto_ids(registry, lid, sig, ids=None, *, backlog=False, limit=-1):
    """Only untouched new papers. Use the same check for planning, sending and saving."""
    subset = ""
    params = {"lens": lid, "sig": sig, "limit": limit}
    if ids is not None:
        subset = f"AND c.id {'NOT IN' if backlog else 'IN'} (SELECT value FROM json_each(:ids))"
        params["ids"] = json.dumps(list(ids))
    order = "ASC" if backlog else "DESC"
    return [r["id"] for r in registry.query(f"""
        SELECT c.id FROM track_candidates c WHERE c.status='new' {subset}
        AND NOT EXISTS (SELECT 1 FROM track_lens_scores s WHERE s.lens_id=:lens
                        AND s.candidate_id=c.id AND s.sig=:sig)
        AND NOT EXISTS (SELECT 1 FROM track_medical_reviews h WHERE h.lens_id=:lens AND h.candidate_id=c.id)
        ORDER BY c.created_at {order}, c.id {order} LIMIT :limit""", params)]


@dataclass
class _AutoBatch:
    ids: list[int]
    limited: bool = False
    backlog_first: bool | None = None  # None leaves the daily rotation untouched.
    attempts: int = 0
    sig: str = ""
    manual: bool = False


def candidate_batches(rows):
    """Bound each request by count and length. A long abstract gets a call of its own."""
    chunk, size = [], 0
    for row in rows:
        length = len(row["title"]) + len(row["abstract"] or "") + len(row["journal"] or "") + 40
        if chunk and (len(chunk) == BATCH or size + length > BATCH_CHARS):
            yield chunk
            chunk, size = [], 0
        chunk.append(row)
        size += length
    if chunk:
        yield chunk


def _candidates(registry, ids):
    # Preserve the selection order, especially when the daily limit covers only part of the batch.
    for i in range(0, len(ids), BATCH):
        yield from registry.query(
            """SELECT c.id,c.title,c.abstract,c.journal,c.year FROM json_each(?) j
               JOIN track_candidates c ON c.id=j.value ORDER BY j.key""", (json.dumps(ids[i:i + BATCH]),))


def estimate(pipeline, n: int, *, lens=None) -> dict:
    from .llm import compute_cost

    din, dout = TOKENS_PER_CALL
    row = pipeline.registry.one("SELECT count(*) AS c, avg(prompt_tokens) AS i, avg(completion_tokens) AS o "
                                "FROM llm_calls WHERE purpose='tracking_screen' AND ok=1")
    if row and row["c"] >= 3:
        din, dout = int(row["i"]), int(row["o"])
    eff = _eff(pipeline) or pipeline.config.effective_llm()
    calls = -(-n // BATCH) if n else 0
    if n and lens is not None:
        ids = pending_ids(pipeline.registry, lens, n)
        calls = sum(1 for _ in candidate_batches(_candidates(pipeline.registry, ids)))
    subscription = eff.get("billing") == "subscription"
    per = 0.0 if subscription else compute_cost(dict(eff, peak_schedule="none"), din, dout)
    return {"candidates": n, "calls": calls, "cost": per * calls, "subscription": subscription,
            "model": eff.get("model") or "", "budget": float(pipeline.config.llm.get("monthly_budget_usd") or 0),
            "spent": pipeline.registry.month_cost()}


def score(pipeline, lens_id: int, ids: list[int], should_stop=lambda: False, progress=lambda n: None,
          *, medical=False, only_missing=False, protect_existing=False, on_limit=lambda: None, _auto=None) -> int:
    """Score under one lens or fill evidence without asking the model for a score."""
    registry = pipeline.registry
    lens = get(registry, lens_id)
    if lens is None:
        raise ValueError("这个视角不存在。")
    text, qmap = profile(registry, lens)
    sig = signature(registry, lens, pipeline.config)
    if _auto and _auto.sig and _auto.sig != sig:
        raise ValueError("筛选视角已变化，请刷新后再试。")
    language = i18n.content_language(pipeline.config)
    scope = medical_screening.mode(registry, lens) or ("general" if medical or only_missing else "")
    protect_existing = protect_existing or only_missing or _auto is not None

    def eligible(cids):
        current = get(registry, lens_id)
        if not current or signature(registry, current, pipeline.config) != sig:
            raise ValueError("筛选视角已变化，请刷新后再试。")
        if _auto is not None:
            return _auto_ids(registry, lens_id, sig, cids)
        return medical_screening.request_ids(registry, lens_id, sig, cids, only_missing=only_missing)

    if only_missing:
        system = ('Extract medical evidence only. Do not score the candidates. Return JSON '
                  '{"ranks": [{"id":"C12","design":"unknown","design_quote":"","confidence":"low"}]} '
                  'with one entry per supplied candidate.')
        prefix = ""
        ids = medical_screening.request_ids(registry, lens_id, sig, ids, only_missing=True)
    else:
        system = SYSTEM.replace("{lang}", i18n.prose_language(pipeline.config))
        ex = examples(registry)
        prefix = "LENS:\n" + text + ("\n\n" + ex if ex else "") + "\n\n"
    system += medical_screening.prompt(scope)
    eff = _eff(pipeline)
    done = 0
    backlog_first = _auto.backlog_first if _auto else None
    for chunk in candidate_batches(_candidates(registry, ids)):
        if should_stop():
            break
        if protect_existing:
            pending = eligible([r["id"] for r in chunk])
            chunk = [r for r in chunk if r["id"] in pending]
            if not chunk:
                continue
        allowed = medical_budget.reserve(registry, pipeline.config, "review", len(chunk))
        limited = allowed < len(chunk)
        if limited:
            on_limit()
            if not allowed:
                break
            chunk = chunk[:allowed]
        refs = {f"C{r['id']}": r for r in chunk}
        items = "\n\n".join(f"[C{r['id']}] {r['title']} ({r['journal'] or ''} {r['year'] or ''})\n"
                            f"{r['abstract'] or '(no abstract)'}" for r in chunk)

        def validate(data, refs=refs):
            rows = data.get("ranks") if isinstance(data, dict) else None
            if not isinstance(rows, list) or len(rows) != len(refs):
                return ["Return exactly one ranked entry for every supplied candidate id."]
            seen = set()
            for row in rows:
                if not isinstance(row, dict):
                    return ["Each rank must be an object."]
                cid, value, reason = row.get("id"), row.get("score"), row.get("reason")
                if not isinstance(cid, str) or cid not in refs or cid in seen:
                    return ["Return every candidate id exactly once."]
                seen.add(cid)
                if only_missing:
                    continue
                if (type(value) not in (int,float)
                        or not math.isfinite(value) or not 0 <= value <= 10 or not isinstance(reason,str) or not reason.strip()):
                    return ["Each candidate needs its own id, a 0-10 score and a reason."]
                if language in ("zh","zh-TW","bilingual") and not re.search(r"[\u3400-\u9fff]",reason):
                    return ["Write each scoring explanation in the requested Chinese language, retaining technical names."]
            return []

        user = prefix + "CANDIDATES:\n" + items
        kwargs = {"eff": eff} if eff else {}
        try:
            res = pipeline.llm.chat_json(system, user, validate, purpose="tracking_screen",
                                         max_tokens=8000 if scope else 4000, **kwargs)
        except Exception as exc:
            if _auto is not None:
                pending = eligible([r["id"] for r in chunk])
                chunk = [r for r in chunk if r["id"] in pending]
            medical_screening.failed(registry, lens_id, sig, chunk, exc, only_missing=only_missing,
                                     protect_existing=protect_existing)
            raise
        finally:
            if backlog_first is not None:
                # Count attempted turns, including failed calls. Merely planning cannot move the cursor.
                with registry.transaction() as db:
                    db.executemany("INSERT OR REPLACE INTO track_state(key,value) VALUES(?,?)", [
                        ("screen_last_lens", str(lens_id)),
                        (f"screen_last_old:{lens_id}", "1" if backlog_first else "0")])
                backlog_first = None
        now = now_iso()
        with registry.transaction():
            # A lens can be deleted or old candidates pruned while the model is running.
            if not registry.conn.execute("SELECT 1 FROM track_lenses WHERE id=?", (lens_id,)).fetchone():
                break
            current_ids = [c["id"] for c in chunk]
            if protect_existing:
                surviving = eligible(current_ids)
                if only_missing:
                    current = registry.query("SELECT id,title,abstract FROM track_candidates "
                                             "WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(surviving),))
                    surviving = {r["id"] for r in current
                                 if all(r[k] == refs[f"C{r['id']}"][k] for k in ("title", "abstract"))}
            else:
                surviving = {r[0] for r in registry.conn.execute(
                    "SELECT id FROM track_candidates WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps(current_ids),))}
            for x in res.data["ranks"]:
                q = str(x.get("question") or "").strip()
                candidate = refs[x["id"]]
                if candidate["id"] not in surviving:
                    continue
                if not only_missing:
                    registry.conn.execute(
                        "INSERT OR REPLACE INTO track_lens_scores(lens_id, candidate_id, score, reason, matched, sig, scored_at) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (lens_id, candidate["id"], max(0.0, min(10.0, float(x["score"]))), str(x.get("reason") or "")[:300],
                         qmap.get(q, "")[:200], sig, now))
                medical_screening.record(registry.conn, lens_id, sig, candidate, x, scope, now)
        done += len(surviving)
        progress(done)
        if limited:
            break
    return done


# ------------------------------------------------------------------ background runs
_runs: dict[int, dict] = {}
_runs_lock = threading.Condition()


def status(lens_id: int) -> dict:
    with _runs_lock:
        return dict(_runs.get(lens_id) or {"running": False})


_RETRY_DELAYS = (120, 600)
_TRANSIENT = re.compile(r"server_is_overloaded|overload|rate.limit|timed? ?out|temporarily unavailable|"
                        r"\b(?:429|502|503|504)\b|超时|过载|繁忙|连接中断", re.I)


def _checkpoint(registry, lid, sig, batch, st):
    # Each successful chunk already committed its results. The IDs are a ceiling,
    # never a command to grade those same rows again.
    state, due, attempts = "", 0, batch.attempts
    if st["stop"]:
        state = "paused"
    elif st["error"]:
        state = "failed"
        if attempts < len(_RETRY_DELAYS) and _TRANSIENT.search(st["error"]):
            state = "waiting"
            due = time.time() + _RETRY_DELAYS[attempts]
            attempts += 1
    elif st.get("limited") and st["done"] < st["total"]:
        state = "limited"
    if not state:
        registry.execute("DELETE FROM track_screen_jobs WHERE lens_id=? AND sig=?", (lid, sig))
        return
    registry.execute("UPDATE track_screen_jobs SET state=?,attempts=?,due=? WHERE lens_id=? AND sig=?",
                     (state, attempts, due, lid, sig))


def resume_due(pipeline, *, now=None):
    """Recover a stopped process or a transient outage, without invoking any source."""
    registry, config = pipeline.registry, pipeline.config
    prefs = settings(config)
    if not (prefs["enabled"] and prefs["auto"] and config.raw.get("tracking", {}).get("enabled", True)):
        return 0
    ensure_schema(registry)
    rows = registry.query("SELECT * FROM track_screen_jobs WHERE state IN ('queued','waiting','running') AND due<=? "
                          "ORDER BY due,lens_id", (time.time() if now is None else now,))
    if not rows or not config.model_ready():
        return 0
    current = {v["id"]: v for v in lenses(registry, config, with_pending=False) if not v["broken"]}
    for row in rows:
        lid = row["lens_id"]
        with _runs_lock:
            if any(run["running"] for run in _runs.values()):
                return 0
            latest = registry.one("SELECT * FROM track_screen_jobs WHERE lens_id=?", (lid,))
            if not latest or tuple(latest) != tuple(row):
                continue
            if current.get(lid, {}).get("sig") != row["sig"]:
                registry.execute("DELETE FROM track_screen_jobs WHERE lens_id=?", (lid,))
                continue
            ids = _auto_ids(registry, lid, row["sig"], json.loads(row["ids"]))
            if not ids:
                registry.execute("DELETE FROM track_screen_jobs WHERE lens_id=?", (lid,))
                continue
            batch = _AutoBatch(ids, attempts=row["attempts"], sig=row["sig"])
            start(pipeline, lid, len(ids), _auto=batch)
            return 1  # serialize recovery requests over successive scheduler ticks
    return 0


def start(pipeline, lens_id: int, n: int, *, statuses=ACTIVE, newest=False, discovered=None, wait=False,
          medical_ids=None, only_missing=False, _auto=None) -> dict:
    lens = get(pipeline.registry, lens_id)
    if lens is None:
        raise ValueError("这个视角不存在。")
    if not pipeline.config.model_ready():
        raise ValueError("还没有设置模型，无法打分。")
    lens["sig"] = signature(pipeline.registry, lens, pipeline.config)
    with _runs_lock:
        if wait:
            _runs_lock.wait_for(lambda: not (_runs.get(lens_id) or {}).get("running"))
            prefs = settings(pipeline.config)
            if not (prefs["enabled"] and prefs["auto"]):
                return {"ok": True, "done": 0, "total": 0}
        if (_runs.get(lens_id) or {}).get("running"):
            return {"ok": True, "already": True}
        if _auto is not None:
            if _auto.sig and _auto.sig != lens["sig"]:
                raise ValueError("筛选视角已变化，请刷新后再试。")
            if not _auto.manual and pipeline.registry.one(
                    "SELECT 1 FROM track_screen_jobs WHERE lens_id=? AND sig=? AND state='paused'",
                    (lens_id, lens["sig"])):
                return {"ok": True, "done": 0, "total": 0}
            ids = _auto_ids(pipeline.registry, lens_id, lens["sig"], _auto.ids) if _auto.ids else []
            eligible = set(ids)
            ids = [cid for cid in _auto.ids if cid in eligible]
        elif medical_ids is None:
            ids = pending_ids(pipeline.registry, lens, n if n > 0 else None, statuses=statuses, newest=newest)
        else:
            ids = medical_screening.request_ids(pipeline.registry, lens_id, lens["sig"], medical_ids,
                                                only_missing=only_missing)
        if discovered is not None:
            ids = [cid for cid in ids if cid in discovered]
        # Persist the approved set, including scores requested from the legacy UI.
        # Only automatic, still-new candidates can be picked up by the scheduler.
        checkpoint = _auto
        if ids and not only_missing:
            checkpoint = _auto or _AutoBatch(ids, manual=True, sig=lens["sig"])
            pipeline.registry.execute(
                "INSERT OR REPLACE INTO track_screen_jobs VALUES (?,?,?,'running',?,0)",
                (lens_id, lens["sig"], json.dumps(ids), checkpoint.attempts))
        elif not ids and _auto:
            pipeline.registry.execute("DELETE FROM track_screen_jobs WHERE lens_id=? AND sig=? AND state='queued'",
                                      (lens_id, lens["sig"]))
        st = _runs[lens_id] = {"running": bool(ids), "done": 0, "total": len(ids), "error": "", "stop": False,
                               "only_missing": only_missing}
        if _auto and _auto.limited:
            st["limited"] = True

    def work() -> None:
        task = pipeline.registry.activity.start("screen", f"/tracking?lens={lens_id}")

        def update(k):
            st["done"] = k
            task.progress(k, len(ids))

        def stopped():
            prefs = settings(pipeline.config)
            return st["stop"] or not prefs["enabled"] or (_auto is not None and not _auto.manual and not prefs["auto"])

        try:
            update(0)
            score(pipeline, lens_id, ids, should_stop=stopped, _auto=_auto,
                  progress=update, medical=medical_ids is not None, only_missing=only_missing,
                  protect_existing=True, on_limit=lambda: st.update(limited=True))
        except Exception as exc:  # noqa: BLE001 - shown on the page
            st["error"] = str(exc)[:300]
            pipeline.registry.log("warning", f"AI screening stopped: {exc}")
        finally:
            try:
                if checkpoint is not None and ids:
                    _checkpoint(pipeline.registry, lens_id, lens["sig"], checkpoint, st)
                task.finish("error" if st["error"] else "stopped" if st["done"] < st["total"] else "done")
            finally:
                with _runs_lock:
                    st["running"] = False
                    _runs_lock.notify_all()

    result = {"ok": True, "total": len(ids)}
    if wait:
        if ids:
            work()
        if st["error"]:
            raise ValueError(st["error"])
        result["done"] = st["done"]
    elif ids:
        threading.Thread(target=work, daemon=True, name=f"screen-{lens_id}").start()
    if wait and st.get("limited"):
        result["limited"] = True
    return result


def stop(lens_id: int) -> None:
    with _runs_lock:
        if lens_id in _runs:
            _runs[lens_id]["stop"] = True


def pause(registry, lens_id):
    with _runs_lock:
        stop(lens_id)
        registry.execute("UPDATE track_screen_jobs SET state='paused',due=0 WHERE lens_id=?", (lens_id,))


def resume_plan(pipeline, plan):
    """Submit only approved pairs. Recheck the signature and IDs under the worker lock."""
    started = 0
    for lid, (sig, ids) in plan.items():
        batch = _AutoBatch(ids, manual=True, sig=sig)
        result = start(pipeline, lid, len(ids), _auto=batch)
        started += result.get("total", 0)
    return started


def _automatic_batches(registry, config, views, discovered, *, daily):
    """Share the remaining allowance by paper, then group the turns back into model batches."""
    from . import tracking

    cap = medical_budget.limits(config)["review"]
    if cap is None:
        # Reserve a bounded turn for old gaps even on days with new papers.
        for lid, sig in views.items():
            ids = _auto_ids(registry, lid, sig, discovered or None, limit=-1 if discovered else BATCH)
            if daily and discovered:
                old = _auto_ids(registry, lid, sig, discovered, backlog=True, limit=BATCH)
                ids = old[:1] + ids + old[1:]
            yield lid, _AutoBatch(ids)
        return
    if type(cap) is not int or cap < 0:
        raise ValueError("请填写非负整数或留空。")
    remaining = max(0, cap - medical_budget.summary(registry, config)["review"]["used"])
    last = int(tracking._state(registry, "screen_last_lens") or 0)
    fresh, old, turns = {}, {}, {}
    # Look one past the allowance to distinguish "finished" from "limited".
    limit = min(remaining, BATCH) + 1
    for lid in sorted(views, key=lambda i: (i <= last, i)):
        fresh[lid] = (_auto_ids(registry, lid, views[lid], discovered or None, limit=limit)
                      if discovered or not daily else [])
        old[lid] = (_auto_ids(registry, lid, views[lid], discovered or None, backlog=True, limit=limit)
                    if daily else [])
    waiting = deque(lid for lid in fresh if fresh[lid] or old[lid])
    while waiting and remaining:
        lid = waiting.popleft()
        # Dispatch groups in order of their last turn. With 5 slots for A,B,C this ends on B.
        turns[lid] = turns.pop(lid, 0) + 1
        if turns[lid] < min(BATCH, len(fresh[lid]) + len(old[lid])):
            waiting.append(lid)
        remaining -= 1

    # Make progress on both queues even if each lens gets just one turn on most days.
    mixed = [lid for lid in turns if fresh[lid] and old[lid]]
    prefer_old = {lid for lid in turns if old[lid] and (
        not fresh[lid] or turns[lid] > 1 or tracking._state(registry, f"screen_last_old:{lid}") != "1")}
    if mixed and sum(turns.values()) > 1:
        if not prefer_old:
            prefer_old.add(mixed[0])
        if len(prefer_old) == len(turns) and all(turns[i] == 1 for i in mixed):
            prefer_old.remove(mixed[-1])
    # Enabling automatic screening starts workers in parallel. Only the last planned worker
    # advances the cursor, so response times cannot reorder tomorrow's turns.
    last_turn = next(reversed(turns), None)
    for lid in views:
        turns.setdefault(lid, 0)
    for lid, n in turns.items():
        backlog_first = lid in prefer_old
        ids = old[lid][:1] + fresh[lid] + old[lid][1:] if backlog_first else fresh[lid] + old[lid]
        yield lid, _AutoBatch(ids[:n], limited=not remaining and n < len(ids),
                              backlog_first=backlog_first if daily or lid == last_turn else None)


def _automatic(pipeline, discovered=None, *, daily=False, lens_id=None):
    prefs = settings(pipeline.config)
    if not (prefs["enabled"] and prefs["auto"]) or not pipeline.config.model_ready():
        return 0
    views = {v["id"]: v["sig"] for v in lenses(pipeline.registry, pipeline.config, with_pending=False)
             if not v["broken"] and (not lens_id or lens_id == v["id"])}
    for job in pipeline.registry.query("SELECT lens_id,sig,state FROM track_screen_jobs"):
        if job["sig"] == views.get(job["lens_id"]) and job["state"] in ("paused", "queued", "waiting", "running"):
            views.pop(job["lens_id"])
    done, errors = 0, []
    batches = list(_automatic_batches(pipeline.registry, pipeline.config, views, discovered, daily=daily))
    if daily:
        # Stopping in the first lens must not lose the subsequent lenses.
        with _runs_lock, pipeline.registry.transaction() as db:
            db.executemany(
                "INSERT INTO track_screen_jobs VALUES (?,?,?,'queued',0,0) ON CONFLICT(lens_id) DO UPDATE SET "
                "sig=excluded.sig,ids=excluded.ids,state='queued',attempts=0,due=0 "
                "WHERE sig<>excluded.sig OR state IN ('failed','limited')",
                [(lid, views[lid], json.dumps(batch.ids)) for lid, batch in batches
                 if batch.ids and not status(lid)["running"]])
    for lid, batch in batches:
        batch.sig = views[lid]
        try:
            run = start(pipeline, lid, len(batch.ids), wait=daily, _auto=batch)
            done += run.get("done", 0)
        except ValueError as exc:
            errors.append(f"#{lid} {exc}")
    if errors:
        raise ValueError(" / ".join(errors))
    return done


def start_round(pipeline, lens_id=None):
    """Kick off one fresh batch per selected topic, without pulling the historical backlog."""
    _automatic(pipeline, lens_id=lens_id)


def apply_settings(pipeline, body):
    before = settings(pipeline.config)
    current = save_settings(pipeline.config, body)
    if current["enabled"] and current["auto"] and not (before["enabled"] and before["auto"]):
        start_round(pipeline, body.get("lens"))
    return current


def after_run(pipeline, discovered=None) -> int:
    return _automatic(pipeline, discovered, daily=True)


def paper_view(registry, config, paper_id):
    """Reuse the candidate's existing scores for both trial and library copies."""
    ensure_schema(registry)
    paper = registry.get_paper(paper_id)
    if not paper:
        raise ValueError("论文不存在。")
    topics = [dict(r) for r in registry.query("SELECT * FROM track_lenses ORDER BY id")]
    linked = registry.query("""SELECT c.id FROM track_candidates c WHERE c.paper_id=?
        OR c.doi=lower(?) OR c.openalex_id=? OR c.doi IN (SELECT lower(doi) FROM paper_dois WHERE paper_id=?)""",
        (paper_id, paper["doi"] or None, paper["openalex_id"] or None, paper_id))
    ids = [r["id"] for r in linked]
    choice = registry.one("SELECT lens_id FROM paper_screen_lens WHERE paper_id=?", (paper_id,))
    results = {}
    if ids:
        for lens in topics:
            lens["sig"] = signature(registry, lens, config)
            matches = [sc for sc in scores(registry, lens, ids).values() if not sc["stale"]]
            if matches:
                results[lens["id"]] = max(matches, key=lambda sc: sc["score"])
    selected = (choice["lens_id"] or 0) if choice else max(results, key=lambda key: results[key]["score"], default=0)
    return {"topics": topics, "selected": selected, "rating": results.get(selected)}


def select_paper_lens(registry, config, paper_id, lens_id):
    ensure_schema(registry)
    if type(lens_id) is not int or lens_id < 0 or (lens_id and not get(registry, lens_id)):
        raise ValueError("这个视角不存在。")
    if not registry.get_paper(paper_id):
        raise ValueError("论文不存在。")
    registry.execute("INSERT INTO paper_screen_lens(paper_id,lens_id) VALUES(?,?) ON CONFLICT(paper_id) "
                     "DO UPDATE SET lens_id=excluded.lens_id", (paper_id, lens_id or None))
    return paper_view(registry, config, paper_id)


def low_scores(registry, config, lens_id, threshold, preview=None):
    """Preview or file exactly the current new-paper selection for this topic."""
    from . import tracking

    if type(threshold) not in (int, float) or not math.isfinite(threshold) or not 0 < threshold <= 10:
        raise ValueError("请输入大于 0 且不超过 10 的分数。")
    lens = get(registry, lens_id)
    if not lens:
        raise ValueError("这个视角不存在。")
    tracking.sync_library(registry)
    sig = signature(registry, lens, config)
    query = """SELECT c.id FROM track_candidates c JOIN track_lens_scores s ON s.candidate_id=c.id
               WHERE c.status='new' AND s.lens_id=? AND s.sig=? AND s.score<?"""
    params = (lens_id, sig, threshold)
    with registry._lock, registry.conn:
        if preview is not None:
            registry.conn.execute("BEGIN IMMEDIATE")
        ids = [row[0] for row in registry.conn.execute(query + " ORDER BY c.id", params)]
        stamp = hashlib.sha256(f"{lens_id}:{sig}:{float(threshold)}:{ids}".encode()).hexdigest()
        if preview is None:
            return {"count": len(ids), "preview": stamp}
        if preview != stamp:
            raise ValueError("候选已变化，请重新预览。")
        registry.conn.execute("UPDATE track_candidates SET status='dismissed', decided_at=? WHERE id IN ("
                              + query + ")", (now_iso(), *params))
    return {"count": len(ids)}


def shortlist(registry: Registry, views: list[dict], *, minimum=SHORTLIST_MIN, origin="", offset=0,
              include_read=False, journal_ids=None, journal_order=False) -> tuple[list[dict], bool]:
    """One small page of existing, current judgments. Never start a scoring run.

    A paper in multiple views gets one position and the reason from its winning
    view. Keep the sort narrow and hydrate only the five visible records.
    """
    from . import signals, tracking

    active = {v["id"]: v for v in views if not v["broken"]}
    if not active:
        return [], False
    tracking.sync_library(registry)
    seen = signals.read_candidates(registry)
    filters = tracking._origin_filter(origin) or "1"  # noqa: SLF001
    if journal_ids is not None:
        filters += " AND c.id IN (SELECT value FROM json_each(:journal_ids))"
    signatures = {k: v["sig"] for k, v in active.items()}
    exclude = "" if include_read or not seen else "AND c.id NOT IN (SELECT value FROM json_each(:seen))"
    # For the first K distinct papers, only the best K from each lens
    # can matter: within a lens, candidate ids are unique. CROSS JOIN keeps
    # lenses outside the indexed lookup. Match the partial index predicate
    # even when the user requests a higher cutoff. Break equal ratings by id.
    cap = min(offset + SHORTLIST_SIZE + 1, 2**63 - 1)
    journal_join, position = "", "0"
    if journal_order and journal_ids is not None:
        # Score decides eligibility and the winning lens. Journal order applies before the page limit.
        cap = -1
        journal_join, position = "JOIN json_each(:journal_ids) j ON j.value=pool.cid", "j.key"
    ranked = registry.query(f"""
        WITH views AS (SELECT CAST(key AS INTEGER) AS lid, value AS sig FROM json_each(:views)),
        pool AS (
          SELECT s.candidate_id AS cid, s.lens_id AS lid, s.score AS rating, c.score, c.pub_date,
                 row_number() OVER (PARTITION BY s.candidate_id ORDER BY s.score DESC, s.lens_id) AS choice
          FROM views v CROSS JOIN track_lens_scores s JOIN track_candidates c ON c.id=s.candidate_id
          WHERE s.rowid IN (
              SELECT a.rowid FROM track_lens_scores a JOIN track_candidates c ON c.id=a.candidate_id
              WHERE a.lens_id=v.lid AND a.sig=v.sig AND a.score BETWEEN 6 AND 10 AND trim(a.reason)<>''
                  AND a.score>=:minimum AND c.status='new' AND ({filters}) {exclude}
              ORDER BY a.score DESC,c.pub_date DESC,c.score DESC,c.id DESC LIMIT :cap
          )
        ), page AS (
          SELECT cid,lid,rating,pub_date,score,{position} AS journal_position FROM pool {journal_join} WHERE choice=1
          ORDER BY journal_position, rating DESC, pub_date DESC, score DESC, cid DESC LIMIT :n OFFSET :offset
        )
        SELECT p.cid,p.lid,p.rating,s.reason,s.matched FROM page p
        JOIN track_lens_scores s ON s.candidate_id=p.cid AND s.lens_id=p.lid
        ORDER BY p.journal_position,p.rating DESC,p.pub_date DESC,p.score DESC,p.cid DESC
        """, {"views": json.dumps(signatures), "seen": json.dumps(list(seen)) if exclude else "[]",
              "journal_ids": journal_ids,
              "minimum": max(SHORTLIST_MIN, minimum), "n": SHORTLIST_SIZE + 1, "offset": offset, "cap": cap})
    chosen = {r["cid"]: r for r in ranked[:SHORTLIST_SIZE]}
    rows = tracking._candidate_rows(registry, list(chosen))  # noqa: SLF001
    out = []
    for c in tracking._candidate_details(registry, rows):  # noqa: SLF001
        if c["status"] != "new":
            continue  # another window may have acted since the ranking query
        row = chosen[c["id"]]
        ai = dict(score=row["rating"], reason=row["reason"], matched=row["matched"], stale=False)
        out.append({**c, "ai": ai, "ai_lens": active[row["lid"]]["name"], "token": signals.paper_token(c),
                    "read": c["id"] in seen})
    return out, len(ranked) > SHORTLIST_SIZE


def scores(registry: Registry, lens: dict, cand_ids: list[int]) -> dict[int, dict]:
    if not cand_ids:
        return {}
    sig = lens.get("sig") or signature(registry, lens)
    rows = registry.query(f"SELECT * FROM track_lens_scores WHERE lens_id=? AND candidate_id IN "
                          f"({','.join('?' * len(cand_ids))})", (lens["id"], *cand_ids))
    return {r["candidate_id"]: {"score": r["score"], "reason": r["reason"], "matched": r["matched"],
                                "stale": r["sig"] != sig} for r in rows}


LABELS = {"project": L("研究项目"), "custom": L("自己描述")}
