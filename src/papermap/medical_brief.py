"""Local weekly cohorts and opt-in monitoring of Crossref post-publication notices."""
from __future__ import annotations

import html
import json
import re
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote
from weakref import WeakKeyDictionary

import httpx

from . import __version__, digest, doi, gaps, i18n, medical_screening, projects, screening, tracking
from .i18n import L
from .metadata import CROSSREF

TOPICS = {"seer": "SEER", "thyroid": L("甲状腺"), "parathyroid": L("甲状旁腺")}
METRICS = {
    "high": L("主题分 ≥ 6"), "scored": L("已有评分"), "unscored": L("未打分"),
    "failed": L("打分失败"), "review": L("待复核"), "reviewed": L("已人工复核"),
}
CHANGES = {
    "entries": (L("新增证据摘录"), "/evidence"), "opposing": (L("其中相反证据"), "/evidence"),
    "added": (L("新增缺口"), "/evidence"), "closed": (L("已补缺口"), "/evidence"),
    "updates": (L("已处理的更新卡"), "/review"), "judgments": (L("研究判断变更"), "/evidence"),
    "results": (L("结构化结果更新行"), "#mb-results"),
}
PENDING = {
    "pdf": (L("待补 PDF"), "/awaiting"), "gaps": (L("未补缺口"), "/evidence"),
    "cards": (L("待处理的更新卡"), "/review"), "windows": (L("未完成的 PubMed 窗口"), "/tracking"),
    "fulltext": (L("待全文复核"), "/medical-research"), "unavailable": (L("全文未获取"), "/medical-research"),
}
KINDS = {"retraction": L("撤稿"), "concern": L("关注声明"), "correction": L("更正"),
         "withdrawal": L("撤回"), "reinstatement": L("恢复发表"), "other": L("其他出版后更新")}
ORIGINS = {"publisher": L("出版方"), "retraction-watch": "Retraction Watch", "crossref": "Crossref"}
FAILURES = {"missing": L("Crossref 未收录"), "mismatch": L("返回的 DOI 不一致"),
            "invalid": L("返回的元数据不完整"), "request": L("请求未成功")}
COVERAGE = {"total": L("可检查 DOI"), "fresh": L("有效缓存"), "unchecked": L("尚未检查"),
            "stale": L("上次结果已过期"), "failed": L("最近检查失败"), "in_period": L("公告日期在所选周内")}
NOTE = L("按本地日期统计首次发现的候选。各主题和合计分别按候选编号去重。评分、人工复核和来源状态按当前记录重算。")
LIMIT = 30
TTL = timedelta(days=7)
SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_crossref (
    doi TEXT PRIMARY KEY, attempted_at TEXT NOT NULL, checked_at TEXT NOT NULL DEFAULT '',
    failure TEXT NOT NULL DEFAULT '', notices TEXT NOT NULL DEFAULT '[]'
);
"""


def _window(period, today):
    if period == "rolling":
        start, end = today - timedelta(days=6), today
    else:
        first, after = digest.period_range("week", period)
        start, end = first.date(), min(today, after.date() - timedelta(days=1))
        if start > today:
            raise ValueError("Invalid week")
    # The registry stores UTC timestamps. Use each local midnight separately across DST.
    def utc(day):
        return datetime.combine(day, datetime.min.time()).astimezone(timezone.utc).isoformat(timespec="seconds")
    return start, end, (utc(start), utc(end + timedelta(days=1)))


def _topics(registry, lens):
    fields = [lens["name"], lens["keywords"], lens["description"]]
    if lens["kind"] == "project":
        project = projects.get(registry, lens["project_id"])
        if project:
            fields.extend([project["name"], project["goal"]])
    text = " ".join(filter(None, fields))
    if medical_screening._SEER.search(text):
        yield "seer"
    if re.search(r"(?<!para)thyroid|甲[状狀]腺|(?<!neben)schilddrüs", text, re.I):
        yield "thyroid"
    if re.search(r"parathyroid|甲[状狀]旁腺|nebenschilddrüs", text, re.I):
        yield "parathyroid"


def _screening(config, registry, bounds, total):
    groups = {key: defaultdict(set) for key in (*TOPICS, "union")}
    views = {key: [] for key in groups}
    judgments, ranked = defaultdict(set), {}
    for lens in screening.lenses(registry, config, with_pending=False):
        keys = [] if lens["broken"] else list(_topics(registry, lens))
        if not keys:
            continue
        for key in (*keys, "union"):
            views[key].append({"id": lens["id"], "name": lens["name"]})
        lid, sig = lens["id"], lens["sig"]
        rows = registry.query("""SELECT c.id,c.status,s.score,e.failure,e.needs_review,h.design,h.seer_use
            FROM track_candidates c
            LEFT JOIN track_lens_scores s ON c.id=s.candidate_id AND s.lens_id=? AND s.sig=?
                AND s.score BETWEEN 0 AND 10 AND trim(s.reason)<>''
            LEFT JOIN track_medical_evidence e ON c.id=e.candidate_id AND e.lens_id=? AND e.sig=?
            LEFT JOIN track_medical_reviews h ON c.id=h.candidate_id AND h.lens_id=?
            WHERE c.created_at>=? AND c.created_at<? AND
             (s.candidate_id IS NOT NULL OR e.candidate_id IS NOT NULL OR h.candidate_id IS NOT NULL)""",
            (lid, sig, lid, sig, lid, *bounds))
        for row in rows:
            cid, score = row["id"], row["score"]
            if "seer" in keys and row["seer_use"]:
                judgments[cid].add(row["seer_use"])
            if score is not None and score >= screening.SHORTLIST_MIN:
                hit = ranked.setdefault(cid, {"score": score, "topics": set()})
                hit["score"] = max(score, hit["score"])
                hit["topics"].update(keys)
            for key in (*keys, "union"):
                group = groups[key]
                if score is not None:
                    group["scored"].add(cid)
                    if score >= screening.SHORTLIST_MIN:
                        group["high"].add(cid)
                if row["design"] and ("seer" not in keys or row["seer_use"]):
                    group["reviewed"].add(cid)
                elif row["failure"]:
                    group["failed"].add(cid)
                elif row["status"] in screening.ACTIVE and score is not None and row["needs_review"] != 0:
                    group["review"].add(cid)
    topics = []
    for key, group in groups.items():
        counts = {k: len(group[k]) for k in METRICS}
        counts["unscored"] = total - len(group["scored"] | group["failed"])
        topics.append(dict(key=key, label=TOPICS.get(key, L("跨主题去重")), lenses=views[key], **counts))
    seer = {k: sum(values == {k} for values in judgments.values()) for k in medical_screening.SOURCES}
    seer["conflict"] = sum(len(values) > 1 for values in judgments.values())
    ids = sorted(ranked, key=lambda cid: (ranked[cid]["score"], cid), reverse=True)[:12]
    papers = []
    for r in registry.query("""SELECT c.id,c.title,c.doi,c.pmid,c.status FROM json_each(?) j
                             JOIN track_candidates c ON c.id=j.value ORDER BY j.key""", (json.dumps(ids),)):
        hit = ranked[r["id"]]
        papers.append(dict(r, url=doi_url(clean_doi(r["doi"])), score=hit["score"],
                           topics=[label for k, label in TOPICS.items() if k in hit["topics"]]))
    return dict(topics=topics, high=len(ranked), seer=seer, papers=papers)


def build(config, registry, period="rolling", *, today=None):
    today = today or date.today()
    start, end, bounds = _window(period, today)
    screening.ensure_schema(registry)
    gaps.ensure_schema(registry)
    total = registry.one("SELECT count(*) FROM track_candidates WHERE created_at>=? AND created_at<?", bounds)[0]
    hits = {r["source"]: r["n"] for r in registry.query("""
        SELECT h.source,count(DISTINCT c.id) AS n FROM track_hits h JOIN track_candidates c ON c.id=h.candidate_id
        WHERE c.created_at>=? AND c.created_at<? AND h.found_at>=? AND h.found_at<? GROUP BY h.source""", bounds * 2)}
    feeds = {x["name"]: x for x in tracking.source_status(registry)}
    sources = []
    for k, label in tracking.SOURCE_NAMES.items():
        feed = feeds.get(k, {})
        if k in hits or feed.get("n"):
            sources.append(dict(name=k, label=label, hits=hits.get(k, 0), newest=feed.get("newest"),
                                errs=feed.get("errs") or 0, watches=feed.get("n", 0)))
    def changed(where):
        return registry.one("SELECT count(*) FROM " + where, bounds)[0]
    evidence = registry.query("""SELECT q.id,q.title,count(*) AS n,sum(e.stance='opposes') AS opposing
        FROM evidence_entries e JOIN evidence_questions q ON e.question_id=q.id JOIN papers p ON e.paper_id=p.id
        WHERE q.status='active' AND p.status!='ignored' AND e.created_at>=? AND e.created_at<?
        GROUP BY q.id ORDER BY opposing DESC,n DESC,q.id""", bounds)
    results = []
    if registry.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='medical_results'"):
        results = registry.query("""SELECT p.id,p.title,count(*) AS n FROM medical_results r
            JOIN papers p ON p.id=r.paper_id WHERE p.status!='ignored' AND r.updated_at>=? AND r.updated_at<?
            GROUP BY p.id ORDER BY max(r.updated_at) DESC,p.id""", bounds)
    changes = dict(entries=sum(r["n"] for r in evidence), opposing=sum(r["opposing"] for r in evidence),
                   added=changed("question_gaps WHERE created_at>=? AND created_at<?"),
                   closed=changed("question_gaps WHERE closed_at>=? AND closed_at<?"),
                   updates=changed("update_cards WHERE status IN ('confirmed','rewritten','kept') "
                                   "AND decided_at>=? AND decided_at<?"),
                   judgments=changed("evidence_questions WHERE status='active' AND judgment_at>=? AND judgment_at<?"),
                   results=sum(r["n"] for r in results))
    pending = dict(registry.one("""SELECT
        (SELECT count(*) FROM papers WHERE status='awaiting_pdf') AS pdf,
        (SELECT count(*) FROM question_gaps g JOIN evidence_questions q ON q.id=g.question_id
         WHERE g.status='open' AND q.status='active') AS gaps,
        (SELECT count(*) FROM update_cards WHERE status='pending') AS cards,
        (SELECT count(*) FROM track_pubmed_windows w JOIN track_watches t ON w.watch_id=t.id
         WHERE w.finished=0 AND t.enabled=1) AS windows"""))
    plans = []
    if registry.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='med_records'"):
        plans = registry.query("""WITH reviews AS (
                SELECT protocol_id,json_extract(review,'$.state') AS state,json_extract(review,'$.updated_at') AS stamp
                FROM med_records WHERE json_valid(review))
            SELECT p.id,p.title,sum(iif(r.state='fulltext',1,0)) AS fulltext,
                sum(iif(r.state='unavailable',1,0)) AS unavailable,
                sum(iif(r.state='included' AND r.stamp>=? AND r.stamp<?,1,0)) AS included
            FROM med_protocols p JOIN reviews r ON p.id=r.protocol_id GROUP BY p.id
            HAVING fulltext+unavailable+included>0 ORDER BY p.id DESC""", bounds)
    for key in ("fulltext", "unavailable"):
        pending[key] = sum(p[key] for p in plans)
    crossref = monitor(registry)
    for notice in crossref["alerts"]:
        notice["in_period"] = start.isoformat() <= notice["date"] <= end.isoformat()
    crossref["alerts"].sort(key=lambda n: not n["in_period"])
    crossref["in_period"] = sum(n["in_period"] for n in crossref["alerts"])
    prior = digest.week_key(today-timedelta(days=7)) if period == "rolling" else digest.week_key(start-timedelta(days=1))
    return dict(period=period, start=start.isoformat(), end=end.isoformat(), previous=prior,
                current=digest.week_key(today), following=digest.week_key(end+timedelta(days=1)) if end < today else "",
                total=total, sources=sources, changes=changes, pending=pending, evidence=evidence, crossref=crossref,
                plans=plans, results=results,
                **_screening(config, registry, bounds, total))


def clean_doi(raw):
    """Only a DOI field may supply an identifier. Never extract one from arbitrary text or URLs."""
    if not isinstance(raw, str) or len(raw) > 512:
        return ""
    raw = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", raw.strip(), flags=re.I)
    if (not doi.DOI_RE.fullmatch(raw) or re.search(r"[?#\\\x00-\x1f\x7f]", raw)
            or any(p in (".", "..") for p in raw.split("/"))):
        return ""
    return doi.normalize(raw) or ""


def doi_url(value):
    return "https://doi.org/" + quote(value, safe="/") if value else ""


def _endpoint(value):
    return CROSSREF + "/works/" + quote(value, safe="/")


def notices(expected, payload):
    """Read incoming updates on the original work, never a notice's outgoing update-to."""
    work = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(work, dict) or not expected or clean_doi(work.get("DOI")) != expected:
        raise ValueError("mismatch")
    updates = work.get("updated-by", [])
    if not isinstance(updates, list):
        raise ValueError("invalid")
    records = {}
    for update in updates:
        if not isinstance(update, dict) or not isinstance(update.get("type"), str) or not update["type"].strip():
            raise ValueError("invalid")
        kind = re.sub(r"[-_ ]+", " ", update["type"].strip().lower())
        kind = {"expression of concern": "concern", "erratum": "correction", "corrigendum": "correction"}.get(kind, kind)
        value = clean_doi(update.get("DOI"))
        if update.get("DOI") and not value:
            raise ValueError("invalid")
        entry = records.setdefault((kind, value), dict(kind=kind if kind in KINDS else "other",
                                   doi=value, date="", sources=[]))
        source = update.get("source")
        if source not in ("publisher", "retraction-watch"):
            source = "crossref"
        if source not in entry["sources"]:
            entry["sources"].append(source)
        stamp = update.get("updated") or {}
        if isinstance(stamp, dict):
            try:
                entry["date"] = date(*stamp["date-parts"][0]).isoformat()
            except (KeyError, IndexError, ValueError, TypeError, OverflowError):
                try:
                    entry["date"] = date.fromisoformat(str(stamp.get("date-time"))[:10]).isoformat()
                except ValueError:
                    pass
    return list(records.values())


def _inventory(registry):
    registry.ensure_schema(SCHEMA)
    papers = {}
    for row in registry.query("""SELECT id,doi FROM papers WHERE trial=0 AND status IN ('done','awaiting_pdf')
                               AND doi IS NOT NULL ORDER BY id"""):
        value = clean_doi(row["doi"])
        if value:
            papers.setdefault(value, row["id"])
    cache = {r["doi"]: r for r in registry.query("SELECT * FROM medical_crossref")}
    return papers, cache


def _fresh(row, now):
    return bool(row and not row["failure"] and row["checked_at"] and
                timedelta(0) <= now - datetime.fromisoformat(row["checked_at"]) < TTL)


def monitor(registry, *, now=None):
    now = now or datetime.now(timezone.utc)
    papers, cache = _inventory(registry)
    report = dict(total=len(papers), fresh=0, stale=0, failed=0, unchecked=0, alerts=[], problems=[], last="")
    for value, pid in papers.items():
        row = cache.get(value)
        if not row:
            report["unchecked"] += 1
            continue
        fresh = _fresh(row, now)
        report["last"] = max(report["last"], row["attempted_at"])
        report["failed"] += bool(row["failure"])
        if row["failure"] and len(report["problems"]) < 12:
            report["problems"].append(dict(doi=value, url=_endpoint(value), reason=FAILURES[row["failure"]]))
        report["fresh"] += fresh
        report["stale"] += bool(row["checked_at"] and not fresh)
        if row["notices"] == "[]":
            continue
        title = registry.one("SELECT title FROM papers WHERE id=?", (pid,))
        for notice in json.loads(row["notices"]):
            report["alerts"].append(dict(notice, pid=pid, title=(title[0] if title else "") or value,
                original=value, url=doi_url(notice["doi"]), source_url=_endpoint(value),
                checked=row["checked_at"], stale=not fresh))
    report["alerts"].sort(key=lambda r: r["date"], reverse=True)
    return report


def check(registry, client, *, now=None, progress=None, keep_going=lambda: True):
    """One bounded batch. Only a successful exact match can replace prior notices."""
    now = now or datetime.now(timezone.utc)
    papers, cache = _inventory(registry)
    pending = [v for v in papers if not _fresh(cache.get(v), now)]
    pending.sort(key=lambda v: cache[v]["attempted_at"] if v in cache else "")
    batch = pending[:LIMIT]
    if progress is not None:
        progress.update(total=len(batch))
    for i, value in enumerate(batch):
        if i:
            time.sleep(0.5)
        if registry._closing or not keep_going():
            return
        # The user may have removed a paper or corrected its DOI during an earlier request.
        record = registry.one("SELECT doi FROM papers WHERE id=? AND trial=0 AND status IN ('done','awaiting_pdf')",
                              (papers[value],))
        if not record or clean_doi(record["doi"]) != value:
            continue
        stop = False
        try:
            # No contact information, keywords, titles, or paper contents. No redirects.
            res = client.get(_endpoint(value), follow_redirects=False)
            if res.status_code == 404:
                raise ValueError("missing")
            if res.status_code != 200:
                stop = True
                raise ValueError("request")
            records = notices(value, res.json())
        except (httpx.HTTPError, ValueError) as exc:
            if isinstance(exc, httpx.HTTPError):
                reason, stop = "request", True
            else:
                reason = str(exc) if str(exc) in FAILURES else "invalid"
            registry.execute("""INSERT INTO medical_crossref(doi,attempted_at,failure) VALUES(?,?,?)
                ON CONFLICT(doi) DO UPDATE SET attempted_at=excluded.attempted_at,failure=excluded.failure""",
                (value, now.isoformat(), reason))
        else:
            registry.execute("""INSERT OR REPLACE INTO medical_crossref(doi,attempted_at,checked_at,notices)
                                VALUES(?,?,?,?)""", (value, now.isoformat(), now.isoformat(), json.dumps(records)))
        if progress is not None:
            progress.update(done=i + 1)
        if stop:
            return


_running = WeakKeyDictionary()
_lock = threading.Lock()


def status(registry):
    with _lock:
        return dict(_running.get(registry, {"running": False}))


def automatic(config):
    return config.raw.get("medical_crossref_auto") is True


def start_check(pipeline, *, auto=False):
    registry = pipeline.registry
    with _lock:
        if _running.get(registry, {}).get("running"):
            return False
        state = _running[registry] = dict(running=True, done=0, total=0, error=False)

    def work():
        try:
            with httpx.Client(timeout=httpx.Timeout(12, connect=5),
                              headers={"User-Agent": f"TaionisPapers/{__version__}"}) as client:
                check(registry, client, progress=state, keep_going=lambda: not auto or automatic(pipeline.config))
        except Exception:  # Never expose a request URL, response body or local paths.
            state["error"] = True
            registry.log("warning", "Medical publication update check interrupted")
        finally:
            state["running"] = False

    try:
        started = registry.start_worker(work, "medical-crossref")
    except Exception:
        state["running"] = False
        raise
    if not started:
        state["running"] = False
    return started


def maybe_check(pipeline):
    """A local preference gates the scheduler. The default does no work or network I/O."""
    if not automatic(pipeline.config):
        return False
    registry = pipeline.registry
    tracking.ensure_schema(registry)
    last = tracking._state(registry, "medical_crossref_auto_at")
    now = datetime.now(timezone.utc)
    if last and now - datetime.fromisoformat(last) < timedelta(days=1):
        return False
    if not start_check(pipeline, auto=True):
        return False
    tracking._state(registry, "medical_crossref_auto_at", now.isoformat())
    return True


def markdown(config, data):
    """Render the same cohort as the page, without embedding publisher HTML or arbitrary links."""
    language = i18n.config_language(config)

    def tr(value):
        return i18n.translate(language, value)

    def plain(value):
        text = html.escape(" ".join((value or "").split()), quote=False)
        return re.sub(r"([\\[\]()*_!#|~])", r"\\\1", text)

    def table(values):
        return "| " + " | ".join(map(str, values)) + " |"

    lines = [f"# {tr('医学周报')} · {data['start']} – {data['end']}", "", tr(NOTE), "",
             f"{tr('全部候选')} · {data['total']}", "",
             table([tr("医学主题"), *map(tr, METRICS.values())]), table(["---"] * (1 + len(METRICS)))]
    for topic in data["topics"]:
        name = tr(topic["label"]) if topic["lenses"] else f"{tr(topic['label'])} ({tr('未配置视角')})"
        lines.append(table([name, *(topic[k] if topic["lenses"] else "—" for k in METRICS)]))
    if data["topics"][0]["lenses"]:
        labels = {**medical_screening.SOURCES, "conflict": L("视角间结论不一致")}
        lines += ["", tr("SEER 人工复核") + " · " + " · ".join(f"{tr(v)} {data['seer'][k]}" for k, v in labels.items())]
    lines += ["", tr("同一论文在不同视角的状态可以重叠。主题分不代表实际使用 SEER。")]
    if data["papers"]:
        lines += ["", "## " + tr("高分候选（最多 12 篇）"), ""]
        for p in data["papers"]:
            fields = [f"{p['score']:g}/10", *map(tr, p["topics"]), tr(tracking.STATUSES[p["status"]]), plain(p["title"])]
            if p["url"]:
                fields.append(f"[{plain(p['doi'])}]({p['url']})")
            if p["pmid"]:
                fields.append("PMID " + plain(p["pmid"]))
            lines.append("- " + " · ".join(fields))
    lines += ["", "## " + tr("来源覆盖"), "", tr("同一候选可被多个来源命中。检查失败或记录缺失时，命中数只反映已保存的记录。"), ""]
    if not data["sources"]:
        lines.append(tr("暂无来源检查记录。"))
    for s in data["sources"]:
        failed = f"{s['errs']}/{s['watches']}" if s["watches"] else "—"
        lines.append(f"- {s['label']} · {tr('本期命中候选')} {s['hits']} · {tr('当前失败')} {failed} · "
                     f"{tr('最近成功日期')} {plain(s['newest']) or '—'}")
    lines += ["", "## " + tr("全库证据变动"), ""]
    lines.extend(f"- {tr(label)} · {data['changes'][k]}" for k, (label, _) in CHANGES.items())
    if data["evidence"]:
        lines += ["", "### " + tr("按研究问题核对新增证据"), ""]
        lines.extend(f"- {plain(q['title'])} · {q['n']} · {tr('其中相反证据')} {q['opposing']}" for q in data["evidence"])
    if data["results"]:
        lines += ["", "### " + tr("结构化结果更新行"), ""]
        lines.extend(f"- {plain(p['title'])} · {p['n']}" for p in data["results"])
    lines += ["", "## " + tr("当前全库待办"), ""]
    lines.extend(f"- {tr(label)} · {data['pending'][k]}" for k, (label, _) in PENDING.items())
    if data["plans"]:
        lines += ["", "### " + tr("专题调研（按方案记录计数）"), ""]
        for p in data["plans"]:
            lines.append(f"- {plain(p['title'])} · {tr('本期复核纳入')} {p['included']} · "
                         f"{tr('待全文复核')} {p['fulltext']} · {tr('全文未获取')} {p['unavailable']}")
    cr = data["crossref"]
    lines += ["", "## " + tr("更正与撤稿监测"), "",
              tr("显示当前文献库的最近一次成功结果。失败时保留旧通知。未发现通知不能排除更正或撤稿。"), ""]
    lines.extend(f"- {tr(label)} · {cr[k]}" for k, label in COVERAGE.items())
    if cr["last"]:
        lines.append(f"- {tr('最近尝试')} · {cr['last'][:16].replace('T',' ')} UTC")
    if cr["problems"]:
        lines += ["", "### " + tr("检查失败的 DOI（最多 12 条）"), ""]
        lines.extend(f"- [{plain(p['doi'])}]({p['url']}) · {tr(p['reason'])}" for p in cr["problems"])
    for n in cr["alerts"]:
        fields = [tr(KINDS[n["kind"]]), n["date"] or tr("日期未知"), plain(n["title"]),
                  f"[{plain(n['original'])}]({doi_url(n['original'])})"]
        if n["in_period"]:
            fields.append(tr(COVERAGE["in_period"]))
        if n["url"]:
            fields.append(f"[{tr('公告')} {plain(n['doi'])}]({n['url']})")
        fields.extend([f"[Crossref]({n['source_url']})", *[tr(ORIGINS[s]) for s in n["sources"]],
                       f"{tr('查于')} {n['checked'][:10]} UTC"])
        if n["stale"]:
            fields.append(tr("上次结果已过期"))
        lines += ["", "- " + " · ".join(fields)]
    return "\n".join(lines) + "\n"
