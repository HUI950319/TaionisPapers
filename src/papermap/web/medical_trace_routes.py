"""Local PDF trace view. No model, network call or database writes."""
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

import pymupdf

from .. import i18n, medical_trace as trace
from ..medical_results import Conflict


def mount_medical_trace(app, config, registry, pipeline, render, check_desktop):
    def local(request):
        if request.state.remote:
            raise HTTPException(403)
        if "pv" in request.query_params:
            raise HTTPException(400)

    def tr(text):
        return i18n.translate(i18n.config_language(config), str(text))

    def run(operation, *args):
        try:
            return operation(registry, config, *args)
        except Conflict as exc:
            raise HTTPException(409, tr(exc)) from None
        except (OSError, RuntimeError, pymupdf.FileDataError):
            raise HTTPException(409, tr(trace.UNREADABLE)) from None
        except ValueError as exc:
            raise HTTPException(400, tr(exc)) from None

    @app.get("/medical-trace", response_class=HTMLResponse)
    def medical_trace_page(request: Request, paper: int | None = None, claim: int = 0, number: int | None = None,
                           revision: str | None = None, q: str = "", offset: int = 0):
        local(request)
        if len(q) > 200 or not 0 <= offset < 2**31 or ((claim or number is not None) and not revision):
            raise HTTPException(400)
        rows, view = [], None
        if paper is None:
            rows = registry.query("""SELECT id,title,year,doi FROM papers WHERE status!='ignored'
                AND (instr(lower(coalesce(title,'')),lower(?)) OR instr(lower(coalesce(doi,'')),lower(?))
                     OR CAST(id AS TEXT)=?) ORDER BY id DESC LIMIT 31 OFFSET ?""", (q, q, q, offset))
        else:
            view = run(trace.review, paper, claim, number, revision)
        response = render(request, "medical_trace.html", view=view, papers=rows[:30], more=len(rows) > 30,
                          q=q, offset=offset, sections=trace.SECTIONS, warning=trace.warning)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/medical-trace/{pid}/locate")
    def locate(request: Request, pid: int, body: dict):
        local(request)
        check_desktop(request, body)
        result = run(trace.locate, pid, body)
        result["warning"] = tr(result["warning"])
        result["label"] = tr(trace.SECTIONS[result["section"]])
        return JSONResponse(dict(ok=True, **result), headers={"Cache-Control": "no-store"})
