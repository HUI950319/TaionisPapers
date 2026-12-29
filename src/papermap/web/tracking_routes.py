"""New-literature page: candidates with their reasons, watches, sources (stage 7 task 6)."""
from __future__ import annotations

import re
import secrets
import threading
from datetime import date, datetime

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import chat, daily_picks, i18n, medical_budget, medical_identity, screening, signals, source_health
from .. import medical_today, tracking, tracking_recovery, tracking_translate, trial
from ..metadata import MetadataUnavailable
from . import journal_filters
from .medical_identity_routes import mount_medical_identity


def mount_tracking(app, config, registry, pipeline, render, csrf_token):
    tracking.ensure_schema(registry)
    queued = threading.Lock()

    def running():
        return queued.locked() or tracking._run_lock.locked()

    def msg(exc: Exception) -> str:
        return i18n.translate(i18n.config_language(config), str(exc))

    def check(body: dict) -> None:
        csrf = body.get("csrf")
        if not isinstance(csrf, str) or not secrets.compare_digest(csrf.encode(), csrf_token.encode()):
            raise HTTPException(403, "请刷新页面后重试。")

    @app.get("/tracking/brief", response_class=HTMLResponse)
    def brief(request: Request, project: int = 0, days: int = 7, clock: str = "found", watch: int = 0,
              read: bool = False):
        journals, ids = journal_filters.options(request, config, registry)
        try:
            view = signals.brief(registry, pid=project, days=days, clock=clock, watch=watch, include_read=read,
                                 journal_ids=ids, journal_order=bool(ids and journals["journal_filters"].get("journal_sort")))
        except ValueError as exc:
            raise HTTPException(400, msg(exc)) from exc
        catalog = journals["catalog"]
        if catalog:
            catalog.annotate(view["candidates"])
        return render(request, "signals.html", s=view, intervals=signals.INTERVALS, **journals,
                      **tracking_translate.for_page(pipeline, view["candidates"]),
                      projects=registry.query("SELECT id,name FROM research_projects WHERE status='active' ORDER BY name"))

    @app.post("/api/tracking/brief")
    def brief_mark(body: dict):
        check(body)
        try:
            signals.mark(registry, body.get("project"), body.get("token"), body.get("seen"))
            return {"ok": True}
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": msg(exc)}, status_code=400)

    @app.get("/tracking", response_class=HTMLResponse)
    def tracking_page(request: Request, status: str = "new", lens: int = 0, min: float = 0,  # noqa: A002
                      offset: int = 0, candidate: int = 0, all: int = 0, origin: str = "",  # noqa: A002
                      focus: int = 0, read: bool = False):
        if status not in tracking.STATUSES:
            status = "new"
        if origin not in ("europepmc", "pmid") or candidate:
            origin = ""
        try:
            tracking.sync_watches(registry, pipeline.taxonomy())
        except Exception:  # noqa: BLE001 - a broken taxonomy must not hide the page
            tracking.sync_watches(registry, None)
        try:
            tracking.maybe_migrate_wanted(pipeline)
        except Exception:  # noqa: BLE001 - the page still opens
            pass
        page_size = 25
        offset = max(0, offset) if offset < 2**63 else 0
        if 0 < candidate < 2**63:
            # Follow a digest/bookmark even after the paper has moved to another tab.
            tracking.sync_library(registry)
            target = registry.one("""SELECT status, pos FROM (
                SELECT id, status, row_number() OVER (ORDER BY score DESC, pub_date DESC, id DESC) - 1 AS pos
                FROM track_candidates WHERE status=(SELECT status FROM track_candidates WHERE id=?)
                ) WHERE id=?""", (candidate, candidate))
            if target:
                status, offset = target["status"], target["pos"] // page_size * page_size
                lens, min, all = 0, 0, 1  # its position counts every candidate
        journals, journal_ids = journal_filters.options(request, config, registry, clear=bool(candidate))
        catalog = journals["catalog"]
        ordered = bool(journal_ids and journals["journal_filters"].get("journal_sort"))
        all_lenses = screening.lenses(registry, config)
        cur = next((x for x in all_lenses if x["id"] == lens), None)
        screen = screening.settings(config)
        can_focus = not request.state.remote and any(not v["broken"] for v in all_lenses)
        # The sidebar can include the last lens. Preserve explicit filters,
        # status tabs, source links and jumps from a digest or a bookmark.
        automatic = screen["enabled"] and set(request.query_params) <= {"lens"} and (
            not lens or cur is not None and not cur["broken"])
        focused = can_focus and not candidate and status == "new" and (focus == 1 or automatic)
        if focused:
            min_score = 8 if min == 8 else screening.SHORTLIST_MIN
            views = [cur] if cur else ([] if lens else all_lenses)
            items, has_next = screening.shortlist(registry, views, minimum=min_score, origin=origin,
                                                  offset=offset, include_read=read, journal_ids=journal_ids, journal_order=ordered)
            page_size = screening.SHORTLIST_SIZE
        else:
            min_score = float(min) if cur and min > 0 else None
            items = tracking.candidates(registry, status, limit=page_size + 1, lens=cur,
                                        min_score=min_score, offset=offset, fold=not all, origin=origin,
                                        journal_ids=journal_ids, journal_order=ordered)
            has_next = len(items) > page_size
            items = items[:page_size]
            if cur:
                ai = screening.scores(registry, cur, [c["id"] for c in items])
                for c in items:
                    c["ai"] = ai.get(c["id"])
        if catalog:
            catalog.annotate(items)
        counts = tracking.counts(registry, origin=origin, journal_ids=journal_ids)
        folded = tracking.folded_count(registry, origin=origin, journal_ids=journal_ids)
        if not all and folded:
            counts["new"] = counts.get("new", 0) - folded
        digest = tracking.digest_for_page(registry)
        if digest:
            tracking_translate.for_page(pipeline, digest["items"], schedule=False)
        watches = tracking.watches(registry)
        control = picks = None
        if not request.state.remote:
            control = control_view(watches)
            if status == "new" and not (offset or candidate or origin or lens or min or journal_ids):
                picks = daily_picks.today(config, registry)
        item_ids = {c["id"] for c in items}
        return render(request, "tracking.html", status=status, items=items, item_ids=item_ids,
                      unsafe_ids=medical_identity.unsafe_ids(registry, item_ids),
                      focused=focused, can_focus=can_focus, include_read=read and focused,
                      **journals,
                      offset=offset, page_size=page_size, has_next=has_next,
                      **tracking_translate.for_page(pipeline, items, schedule=not origin),
                      trial_settings=trial.settings(config),
                      counts=counts, folded=folded, show_all=bool(all), statuses=tracking.STATUSES, watches=watches,
                      control=control, picks=picks,
                      sources=tracking.source_status(registry), kinds=tracking.KINDS,
                      running=running(), origin=origin,
                      recovery=None if request.state.remote else tracking_recovery.coverage(registry),
                      proxy_configured=not request.state.remote and source_health.proxy_configured(),
                      settings=tracking.settings(config), last_run=tracking._state(registry, "last_run"),  # noqa: SLF001
                      has_key=bool((config.raw.get("metadata") or {}).get("openalex_api_key")),
                      digest=digest,
                      lenses=all_lenses, lens=cur, min_score=min_score or 0, screen=screen,
                      lens_status=screening.status(cur["id"]) if cur else {},
                      projects=_projects(),
                      lens_kinds=screening.LABELS)

    def _projects():
        from .. import projects

        return projects.all_projects(registry)

    @app.post("/api/papers/{pid}/screen-lens")
    def select_paper_view(pid: int, body: dict):
        check(body)
        try:
            view = screening.select_paper_lens(registry, config, pid, body.get("lens"))
            return {"ok": True, "selected": view["selected"], "rating": view["rating"]}
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/tracking/screen")
    def tracking_screen_settings(body: dict):
        check(body)
        try:
            return {"ok": True, "settings": screening.apply_settings(pipeline, body)}
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/tracking/lenses")
    def tracking_lens_new(body: dict):
        check(body)
        try:
            lid = screening.save_lens(registry, body)
            prefs = screening.settings(config)
            if prefs["enabled"] and prefs["auto"]:
                screening.start_round(pipeline, lid)
            return {"ok": True, "id": lid}
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/tracking/lenses/{lid}")
    def tracking_lens_edit(lid: int, body: dict):
        check(body)
        try:
            if body.get("delete"):
                screening.stop(lid)
                screening.delete_lens(registry, lid)
                return {"ok": True}
            return {"ok": True, "id": screening.save_lens(registry, body, lid)}
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/tracking/lenses/{lid}/low-scores")
    def tracking_low_scores(lid: int, body: dict):
        check(body)
        try:
            return {"ok": True, **screening.low_scores(registry, config, lid, body.get("threshold"), body.get("preview"))}
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.get("/api/tracking/screen/models")
    def tracking_models():
        return {"models": [{"key": m["key"], "label": m["label"]} for m in chat.model_choices(config)]}

    @app.get("/api/tracking/lenses/{lid}/estimate")
    def tracking_lens_estimate(lid: int, n: int = 0):
        lens = next((x for x in screening.lenses(registry, config) if x["id"] == lid), None)
        if lens is None:
            raise HTTPException(404)
        k = lens["pending"] if n <= 0 else min(n, lens["pending"])
        return {"ok": True, "pending": lens["pending"], **screening.estimate(pipeline, k, lens=lens)}

    @app.post("/api/tracking/lenses/{lid}/score")
    def tracking_lens_score(lid: int, body: dict):
        check(body)
        if not screening.settings(config)["enabled"]:
            return {"ok": False, "message": msg(ValueError("请先打开 AI 筛选。"))}
        try:
            if body.get("newest") is True:
                return screening.start(pipeline, lid, screening.BATCH, statuses=("new",), newest=True)
            return screening.start(pipeline, lid, int(body.get("n") or 0))
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/tracking/lenses/{lid}/stop")
    def tracking_lens_stop(lid: int, body: dict):
        check(body)
        screening.pause(registry, lid)
        return {"ok": True}

    @app.get("/api/tracking/lenses/{lid}/status")
    def tracking_lens_status(lid: int):
        return screening.status(lid)

    def check_desktop(request, body):
        check(body)
        if request.state.remote:
            raise HTTPException(403)

    mount_medical_identity(app, config, registry, pipeline, render, check_desktop)

    @app.get("/today", response_class=HTMLResponse)
    @app.get("/api/today")
    def today(request: Request):
        if request.state.remote:
            raise HTTPException(403)
        data, _ = medical_today.dashboard(registry, config)
        data["tracking"] = running()
        if request.url.path == "/api/today":
            return JSONResponse(data, headers={"Cache-Control": "no-store"})
        picks = medical_today.reading_list(registry, screening.lenses(registry, config, with_pending=False))
        journals, _ = journal_filters.options(request, config, registry, clear=True)
        if journals["catalog"]:
            journals["catalog"].annotate(picks)
        page = render(request, "medical_today.html", daily=data, picks=picks, **journals)
        page.headers["Cache-Control"] = "no-store"
        return page

    @app.post("/api/today/resume")
    def resume(request: Request, body: dict):
        check_desktop(request, body)
        lid = body.get("lens", 0)
        if type(lid) is not int or not 0 <= lid < 2**63:
            raise HTTPException(400)
        data, plan = medical_today.dashboard(registry, config)
        if (body.get("token") != data["token"] or (lid and lid not in plan)
                or not plan or running() or not data["enabled"] or data["remaining"] == 0):
            raise HTTPException(409)
        try:
            started = screening.resume_plan(pipeline, {lid: plan[lid]} if lid else plan)
        except ValueError as exc:
            return JSONResponse({"ok": False, "message": msg(exc)}, status_code=409)
        return {"ok": True, "started": started}

    @app.post("/api/today/pause")
    def pause(request: Request, body: dict):
        check_desktop(request, body)
        lid = body.get("lens")
        if type(lid) is not int or not 0 < lid < 2**63:
            raise HTTPException(400)
        screening.pause(registry, lid)
        return {"ok": True}

    def control_view(watches):
        now = datetime.now()
        target = tracking.next_check(registry, config, now=now)
        rows = sorted(watches, key=lambda w: (not w["enabled"], not any(s.get("last_error") for s in w["sources"]),
                                              not w["first_run"], w["label"]))
        return dict(budgets=medical_budget.summary(registry, config), rows=rows,
                    next_check=target.strftime("%Y-%m-%d %H:%M") if target > now else None,
                    failed=sum(1 for w in rows if w["enabled"] for src in w["sources"] if src.get("last_error")),
                    first=sum(w["first_run"] for w in watches))

    @app.post("/api/tracking/control")
    def save_control(request: Request, body: dict):
        check_desktop(request, body)
        if set(body) != {"csrf", "daily_time", "daily_limits"}:
            raise HTTPException(400)
        daily, limits = body["daily_time"], body["daily_limits"]
        if not isinstance(daily, str) or (daily and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", daily)):
            raise HTTPException(400)
        if (not isinstance(limits, dict) or set(limits) != set(medical_budget.KINDS) or
                any(v is not None and (type(v) is not int or not 0 <= v < 2**63) for v in limits.values())):
            raise HTTPException(400)
        before = config.raw.get("tracking")
        prefs = dict(before or {}, daily_limits=limits)
        if daily:
            if not prefs.get("daily_time"):
                prefs["daily_since"] = date.today().isoformat()
            prefs["daily_time"] = daily
        else:
            prefs.pop("daily_time", None)
            prefs.pop("daily_since", None)
        config.raw["tracking"] = prefs
        try:
            config.save()
        except OSError:
            if before is None:
                config.raw.pop("tracking", None)
            else:
                config.raw["tracking"] = before
            raise HTTPException(500) from None
        return {"ok": True}

    @app.post("/api/tracking/connection")
    def test_connection(request: Request, body: dict):
        check_desktop(request, body)
        name = body.get("source")
        if name not in source_health.SOURCES or set(body) != {"source", "csrf"}:
            raise HTTPException(400)
        result = source_health.probe(name)
        if not result["ok"] and result["reason"] != "busy":
            result["label"] = i18n.translate(i18n.config_language(config), tracking._failure_label(result["reason"]))
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/tracking/recovery")
    def get_recovery(request: Request):
        if request.state.remote:
            raise HTTPException(403)
        return tracking_recovery.coverage(registry)

    @app.post("/api/tracking/recovery")
    def set_recovery(request: Request, body: dict):
        check_desktop(request, body)
        if type(body.get("enabled")) is not bool:
            raise HTTPException(400)
        tracking_recovery.set_automatic(registry, body["enabled"])
        return {"ok": True, **tracking_recovery.coverage(registry)}

    @app.post("/api/tracking/run")
    def tracking_run(request: Request, body: dict):
        check(body)
        source = body.get("retry_source", "")
        wid = body.get("watch_id", 0)
        if "watch_id" in body:
            check_desktop(request, body)
            if type(wid) is not int or not 0 < wid < 2**63 or set(body) != {"watch_id", "csrf"}:
                raise HTTPException(400)
            if not any(w["id"] == wid and w["first_run"] for w in tracking.watches(registry)):
                return {"ok": False, "message": msg(ValueError("此订阅已检查或已停用。"))}
        if not isinstance(source, str) or (source and source not in tracking.SOURCE_NAMES):
            raise HTTPException(400)
        if source and request.state.remote:
            raise HTTPException(403)
        if tracking._run_lock.locked() or not queued.acquire(blocking=False):
            return {"ok": False, "message": "正在检查中，请稍候"}

        def run():
            try:
                tracking.run(pipeline, force=bool(body.get("force")), retry_source=source, watch_id=wid)
            finally:
                queued.release()

        try:
            started = registry.start_worker(run, "tracking-run")
        except Exception:
            queued.release()
            raise
        if not started:
            queued.release()
            raise HTTPException(503)
        return {"ok": True}

    @app.get("/api/tracking/status")
    def tracking_status(request: Request):
        return {"running": running(), "badge": tracking.badge(registry),
                "progress": None if request.state.remote else tracking_recovery.progress(registry),
                "last_run": tracking._state(registry, "last_run")}  # noqa: SLF001

    @app.post("/api/tracking/candidates/{cid}")
    def tracking_candidate(cid: int, body: dict):
        check(body)
        action = str(body.get("action", ""))
        try:
            if action == "take":
                dest = body.get("dest")
                return tracking.take_in_background(pipeline, cid, dest if dest in ("trial", "library") else None)
            tracking.decide(registry, cid, action)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    @app.get("/api/tracking/candidates/{cid}/take")
    def tracking_take_status(cid: int):
        return tracking.take_status(cid)

    @app.get("/api/tracking/translations")
    def tracking_translations(ids: str = ""):
        wanted = [int(x) for x in ids.split(",")[:300] if 0 < len(x) <= 19 and x.isdecimal() and int(x) < 2**63]
        lang = tracking_translate.target(config) if tracking_translate.enabled(config) else None
        # Sample activity first so a last write racing with the query gets another poll.
        busy = bool(lang) and tracking_translate.running(registry)
        items = tracking_translate.results(registry, wanted, lang)
        return {"running": busy, "items": {str(k): v for k, v in items.items()}}

    @app.post("/api/tracking/translate")
    def tracking_translate_now(body: dict):
        check(body)
        ids = body.get("ids")
        if "ids" in body and (not isinstance(ids, list) or not 1 <= len(ids) <= 25
                              or any(type(i) is not int or not 0 < i < 2**63 for i in ids)):
            raise HTTPException(400, "Invalid candidate selection")
        return {"ok": True, "started": tracking_translate.start(pipeline, ids)}

    @app.get("/trial/tidy", response_class=HTMLResponse)
    def trial_tidy(request: Request):
        return render(request, "trial_tidy.html", groups=trial.tidy_groups(config, registry))

    @app.post("/api/trial/batch")
    def trial_batch(body: dict):
        check(body)
        ids = [int(i) for i in body.get("ids") or [] if str(i).isdigit()][:1000]
        action = str(body.get("action", ""))
        if action not in ("keep", "drop") or not ids:
            return {"ok": False, "message": msg(ValueError("没有选中论文"))}
        if action == "drop" and not body.get("confirm"):
            n = sum(trial.evidence_count(registry, i) for i in ids)
            if n:
                return {"ok": False, "confirm": True, "evidence": n}
        return trial.batch(pipeline, ids, action)

    @app.post("/api/trial/{paper_id}/keep")
    def trial_keep(paper_id: int, body: dict):
        check(body)
        try:
            return trial.keep(pipeline, paper_id)
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/trial/{paper_id}/drop")
    def trial_drop(paper_id: int, body: dict):
        check(body)
        n = trial.evidence_count(registry, paper_id)
        if n and not body.get("confirm"):
            return {"ok": False, "confirm": True, "evidence": n}
        try:
            return trial.drop(pipeline, paper_id)
        except (ValueError, OSError) as exc:
            return {"ok": False, "message": msg(exc)}

    @app.post("/api/tracking/pubmed/preview")
    def tracking_pubmed_preview(request: Request, body: dict):
        check_desktop(request, body)
        try:
            src = tracking.PubMedSource(pipeline.metadata)
            result = src.preview(body.get("query"), recent=body.get("recent") is True)
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}
        except (MetadataUnavailable, httpx.HTTPError, RuntimeError):
            return {"ok": False, "message": msg(ValueError("PubMed 预览失败，请检查网络和检索式。"))}
        return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    @app.post("/api/tracking/pubmed/compare")
    def tracking_pubmed_compare(request: Request, body: dict):
        from .. import pubmed_watch

        check_desktop(request, body)
        try:
            result = pubmed_watch.compare(registry, tracking.PubMedSource(pipeline.metadata), body)
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}
        except (MetadataUnavailable, httpx.HTTPError, RuntimeError):
            return {"ok": False, "message": msg(ValueError("PubMed 对照未完成，请检查网络和检索式。"))}
        return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    @app.post("/api/tracking/watches")
    def tracking_add_watch(request: Request, body: dict):
        check_desktop(request, body)
        try:
            wid = tracking.add_query_watch(registry, body.get("label"), body.get("query"),
                                           kind=body.get("kind", "query"))
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}
        return {"ok": True, "id": wid}

    @app.post("/api/tracking/watches/{wid}")
    def tracking_watch(request: Request, wid: int, body: dict):
        check(body)
        if request.state.remote and registry.one("SELECT 1 FROM track_watches WHERE id=? AND kind='pubmed'", (wid,)):
            raise HTTPException(403)
        if running() and (body.get("delete") or "query" in body):
            return {"ok": False, "message": msg(ValueError("正在检查中，请稍候"))}
        try:
            tracking.set_watch(registry, wid, body.get("enabled"), body.get("query"), bool(body.get("delete")))
        except ValueError as exc:
            return {"ok": False, "message": msg(exc)}
        return {"ok": True}

    @app.get("/api/tracking/authors")
    def tracking_author_search(q: str = ""):
        q = " ".join(q.split())[:100]
        if len(q) < 3:
            return {"ok": True, "authors": []}
        md = pipeline.metadata
        try:
            body = md._get_json("https://api.openalex.org/authors",  # noqa: SLF001
                                {"search": q, "per_page": 8, **md._openalex_params()}, cache=True)  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"OpenAlex：{exc}"}
        out = []
        for a in (body or {}).get("results", []):
            inst = (a.get("last_known_institutions") or [{}])[0] or {}
            out.append({"id": (a.get("id") or "").rsplit("/", 1)[-1], "name": a.get("display_name", ""),
                        "institution": inst.get("display_name", ""), "works": a.get("works_count", 0),
                        "orcid": a.get("orcid") or ""})
        return {"ok": True, "authors": out}

    @app.post("/api/tracking/authors")
    def tracking_follow(body: dict):
        check(body)
        try:
            wid = tracking.follow_author(registry, str(body.get("id", "")), str(body.get("name", "")))
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "id": wid}
