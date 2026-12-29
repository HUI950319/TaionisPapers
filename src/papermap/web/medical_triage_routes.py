"""Desktop-only, lens-specific medical triage."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n, medical_screening, medical_triage as triage, tracking
from . import journal_filters
from .. import medical_workspace as workspace


def mount_medical_triage(app, config, registry, pipeline, render, check_desktop):
    @app.get("/medical-workspace", response_class=HTMLResponse)
    def workspace_page(request: Request, source: str = "candidates", mode: str = "all", q: str = "",
                       project: int = 0, offset: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        views, names = workspace.context(registry, config)
        if project and project not in names:
            raise HTTPException(404)
        journals, ids = journal_filters.options(request, config, registry, library=source == "library")
        try:
            selected = {int(x) for x in request.query_params.getlist("lens")}
            data = workspace.board(registry, config, views, source, mode, selected, project, q, offset,
                                   ids, bool(journals["journal_filters"].get("journal_sort")))
        except ValueError:
            raise HTTPException(400) from None

        def link(**changes):
            scope = dict(source=source, mode=mode, q=q, project=project, lens=sorted(selected),
                         **journals["journal_filters"])
            return "?" + urlencode({k: v for k, v in {**scope, **changes}.items() if v}, doseq=True)

        return render(request, "medical_workspace.html", lenses=views, names=names, project=project,
                      source=source, sources=triage.SOURCES, states=triage.STATES, mode=mode, modes=workspace.MODES,
                      link=link, q=q, selected=selected, **data, **journals)

    @app.post("/api/medical-workspace/project")
    def workspace_project(request: Request, body: dict):
        check_desktop(request, body)
        if set(body) != {"csrf", "lens", "sig", "old", "project", "confirm"} or body["confirm"] is not True:
            raise HTTPException(400)
        try:
            workspace.bind(registry, config, body["lens"], body["sig"], body["old"], body["project"])
            return dict(ok=True)
        except ValueError:
            raise HTTPException(400) from None
        except triage.Changed:
            return conflict()

    @app.get("/medical-triage", response_class=HTMLResponse)
    def medical_triage_page(request: Request, lens: int = 0, source: str = "candidates", state: str = "all",
                            view: str = "table", sort: str = "new", q: str = "", offset: int = 0, history: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        if (source not in triage.SOURCES or view not in triage.VIEWS or state not in triage.STATES
                or sort not in triage.SORTS or not 0 <= history < 2**63 or not 0 <= offset < 2**63):
            raise HTTPException(400)
        lenses = triage.lenses(registry, config)
        current = next((x for x in lenses if x["id"] == lens), None) if lens else (lenses or [None])[0]
        if not current:
            if lens:
                raise HTTPException(404)
            return render(request, "medical_triage.html", lens=None)
        journals, ids = journal_filters.options(request, config, registry, library=source == "library")
        try:
            minimum = float(request.query_params.get("min") or 0)
            page = triage.queue(registry, current, source, state, sort, q, minimum, offset,
                                journal_ids=ids, journal_order=bool(journals["journal_filters"].get("journal_sort")))
        except ValueError:
            raise HTTPException(400) from None
        scope = dict(lens=current["id"], source=source, state=state, view=view, sort=sort, q=q,
                     min=f"{minimum:g}" if minimum else "", offset=page["offset"], **journals["journal_filters"])

        def link(**changes):
            return "?" + urlencode({k: v for k, v in {**scope, **changes}.items() if v})

        offsets = triage.review_offsets(registry, current, [r["id"] for r in page["items"]]) if source == "candidates" else {}
        return render(request, "medical_triage.html", lens=current, lenses=lenses, link=link, scope=scope,
                      sources=triage.SOURCES, views=triage.VIEWS, states=triage.STATES, sorts=triage.SORTS,
                      designs=medical_screening.DESIGNS, databases=medical_screening.SOURCES, statuses=tracking.STATUSES,
                      history=triage.history(registry, current, history), insights=triage.insights(registry, current),
                      offsets=offsets, **page, **journals)

    def validate(request, body, fields):
        check_desktop(request, body)
        if (set(body) != {"csrf", "lens", "sig"} | fields or not triage.valid_id(body["lens"])
                or not isinstance(body["sig"], str)):
            raise HTTPException(400)
        lens = next((x for x in triage.lenses(registry, config) if x["id"] == body["lens"]), None)
        if not lens or lens["sig"] != body["sig"]:
            raise triage.Changed
        return lens

    def conflict():
        message = i18n.translate(i18n.config_language(config), "文献或判断已变化，请刷新后重新预览。")
        return JSONResponse({"ok": False, "message": message}, status_code=409)

    @app.post("/api/medical-triage/decide")
    def medical_triage_decide(request: Request, body: dict):
        confirm = "token" in body or "confirm" in body
        try:
            fields = {"source", "choices", "note"} | ({"confirm", "token"} if confirm else set())
            lens = validate(request, body, fields)
            if (not isinstance(body["source"], str) or confirm and
                    (body["confirm"] is not True or not isinstance(body["token"], str) or not body["token"])):
                raise HTTPException(400)
            return dict(ok=True, **triage.decide(registry, lens, body["source"], body["choices"], body["note"],
                                                  token=body.get("token")))
        except ValueError:
            raise HTTPException(400) from None
        except triage.Changed:
            return conflict()

    @app.post("/api/medical-triage/undo")
    def medical_triage_undo(request: Request, body: dict):
        try:
            lens = validate(request, body, {"batch", "confirm"})
            if body["confirm"] is not True:
                raise HTTPException(400)
            return dict(ok=True, **triage.undo(registry, lens, body["batch"]))
        except ValueError:
            raise HTTPException(400) from None
        except triage.Changed:
            return conflict()
