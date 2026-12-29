"""Local daily view. Reading this page never runs a search or requests a model."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

from . import medical_budget, medical_screening, screening, tracking, tracking_recovery


def _stamp(day):
    return datetime.combine(day, datetime.min.time()).astimezone(timezone.utc).isoformat()


def day_bounds(day=None):
    day = day or datetime.now().date()
    return _stamp(day), _stamp(day + timedelta(days=1))


# Compare instants, including timestamps imported with a non-UTC offset.
DAY_FILTER = "julianday(c.created_at)>=julianday(?) AND julianday(c.created_at)<julianday(?)"


def dashboard(registry, config):
    day = datetime.now().date()
    views = [v for v in screening.lenses(registry, config, with_pending=False) if not v["broken"]]
    made = registry.one("SELECT count(*) FROM track_candidates c WHERE " + DAY_FILTER, day_bounds(day))[0]
    total = registry.one("SELECT count(*) FROM track_candidates WHERE status='new'")[0]
    stored = {r["lens_id"]: r for r in registry.query("SELECT * FROM track_screen_jobs")}
    rows, plan, incomplete = [], {}, set()
    for v in views:
        lid, sig = v["id"], v["sig"]
        state = screening.status(lid)
        job = stored.get(lid)
        if job and job["sig"] != sig:
            job = None
        # The denominator is all new candidates. A human decision blocks automatic
        # scoring but must never be counted as a successful model response.
        missing, failed, manual = [], 0, 0
        for row in registry.query("""
                SELECT c.id,h.candidate_id AS human,e.failure FROM track_candidates c
                LEFT JOIN track_lens_scores s ON s.candidate_id=c.id AND s.lens_id=:lid AND s.sig=:sig
                LEFT JOIN track_medical_reviews h ON h.candidate_id=c.id AND h.lens_id=:lid
                LEFT JOIN track_medical_evidence e ON e.candidate_id=c.id AND e.lens_id=:lid AND e.sig=:sig
                WHERE c.status='new' AND s.candidate_id IS NULL ORDER BY c.created_at,c.id""",
                {"lid": lid, "sig": sig}):
            incomplete.add(row["id"])
            if row["human"] is not None:
                manual += 1
            else:
                missing.append(row["id"])
                failed += bool(row["failure"])
        high = registry.one(f"""
            SELECT count(*),count(*) FILTER (WHERE h.candidate_id IS NULL AND {medical_screening.FILLABLE}
                    AND trim(c.abstract)<>'') FROM track_lens_scores s
            JOIN track_candidates c ON c.id=s.candidate_id
            LEFT JOIN track_medical_reviews h ON h.candidate_id=c.id AND h.lens_id=s.lens_id
            LEFT JOIN track_medical_evidence e ON e.candidate_id=c.id AND e.lens_id=s.lens_id AND e.sig=s.sig
            WHERE s.lens_id=? AND s.sig=? AND c.status='new' AND s.score>=?""",
            (lid, sig, screening.SHORTLIST_MIN))
        phase = "running" if state["running"] else (job["state"] if job and missing else "")
        if phase == "running" and not state["running"]:
            phase = "interrupted"
        if missing and not state["running"]:
            plan[lid] = (sig, missing)
        rows.append(dict(id=lid, name=v["name"], scored=total-len(missing)-manual, missing=len(missing),
                         failed=failed, manual=manual, high=high[0], fill=high[1], phase=phase,
                         done=state.get("done", 0), target=state.get("total", 0),
                         stopping=state.get("stop", False), filling=state.get("only_missing", False),
                         retry=datetime.fromtimestamp(job["due"]).strftime("%H:%M")
                         if phase == "waiting" and job else ""))
    watches = [w for w in tracking.watches(registry) if w["enabled"]]
    sources = [s for w in watches for s in w["sources"]]
    last = tracking._state(registry, "last_run")
    prefs = screening.settings(config)
    usage = medical_budget.summary(registry, config)["review"]
    remaining = None if usage["limit"] is None else max(0, usage["limit"] - usage["used"])
    token = hashlib.sha256(json.dumps([plan, remaining, day.isoformat()]).encode()).hexdigest()
    return dict(date=day.isoformat(), today=made, total=total, complete=total-len(incomplete) if views else 0,
                missing=sum(v["missing"] for v in rows), scored=sum(v["scored"] for v in rows),
                planned=sum(len(ids) for sig, ids in plan.values()), token=token, lenses=rows,
                running=any(v["phase"] == "running" for v in rows),
                enabled=prefs["enabled"], auto=prefs["auto"], usage=usage, remaining=remaining,
                watches=len(watches), sources=len(sources), errors=sum(bool(s.get("last_error")) for s in sources),
                untried=sum(bool(s.get("never")) for s in sources),
                partial=sum(bool(w["pubmed_window"] and not w["pubmed_window"]["finished"]) for w in watches),
                progress=tracking_recovery.progress(registry) or {},
                last=datetime.fromisoformat(last).astimezone().strftime("%m-%d %H:%M") if last else "",
                next=tracking.next_check(registry, config).strftime("%m-%d %H:%M")
                if tracking.settings(config)["enabled"] else ""), plan


def reading_list(registry, views):
    """Shortlist from today's arrivals, ranked once per paper across current topics."""
    day = datetime.now().date()
    return [dict(r) for r in registry.query(f"""
        WITH ranked AS (
            SELECT c.id,c.title,c.title_tr,c.journal,c.journal_issns,c.is_preprint,s.score,s.reason,l.name,
                row_number() OVER (PARTITION BY c.id ORDER BY s.score DESC,l.id) AS n
            FROM json_each(?) j JOIN track_lenses l ON l.id=cast(j.key AS integer)
            JOIN track_lens_scores s ON s.lens_id=l.id AND s.sig=j.value
            JOIN track_candidates c ON c.id=s.candidate_id
            WHERE c.status='new' AND {DAY_FILTER} AND s.score>=?
        ) SELECT * FROM ranked WHERE n=1 ORDER BY score DESC,id DESC LIMIT 4""",
        (json.dumps({v["id"]:v["sig"] for v in views if not v["broken"]}),
         *day_bounds(day), screening.SHORTLIST_MIN))]
