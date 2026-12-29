"""Desktop-only medical field templates, review and export."""

import re

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import i18n, medical_extract as extract
from ..llm import BudgetExceeded, LLMNotConfigured
from ..medical_results import Conflict


def mount_medical_extract(app, config, registry, pipeline, render, check_desktop):
    def local(request):
        if request.state.remote:
            raise HTTPException(403)
        if "pv" in request.query_params:
            raise HTTPException(400)

    def selection(request, ids, template, include_abstract=False):
        local(request)
        parts = ids.split(",") if ids else []
        if (not parts and not include_abstract) or len(parts) > extract.MAX_PAPERS or any(
                not re.fullmatch("[1-9][0-9]{0,18}", x.strip()) for x in parts):
            raise HTTPException(400)
        try:
            return extract.sheet(registry, config, list(map(int, parts)), template,
                                 include_abstract=include_abstract)
        except ValueError:
            raise HTTPException(400) from None

    @app.get("/medical-extract", response_class=HTMLResponse)
    def medical_extract_page(request: Request, ids: str = "", template: str = "seer"):
        view = selection(request, ids, template, True)
        response = render(request, "medical_extract.html", view=view, templates=extract.templates(registry),
                          states=extract.STATES, checks=extract.CHECKS, labels=extract.LABELS,
                          batches=extract.batches(registry, view), max_fields=extract.MAX_FIELDS,
                          max_papers=extract.MAX_PAPERS, model=config.effective_llm().get("model", ""))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/medical-extract/papers")
    def medical_extract_papers(request: Request, q: str = "", offset: int = 0):
        local(request)
        if len(q) > 200 or not 0 <= offset < 2**31:
            raise HTTPException(400)
        rows = registry.query("""SELECT id,title,doi,year FROM papers WHERE status!='ignored'
            AND (instr(lower(coalesce(title,'')),lower(?)) OR instr(lower(coalesce(doi,'')),lower(?))
                 OR CAST(id AS TEXT)=?) ORDER BY id DESC LIMIT 41 OFFSET ?""", (q, q, q, offset))
        return JSONResponse(dict(papers=[dict(row) for row in rows[:40]], more=len(rows) > 40),
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/medical-extract/history")
    def medical_extract_history(request: Request, paper_id: int, template: str, field: str):
        local(request)
        if not 0 < paper_id < 2**63 or len(template) > 80 or len(field) > 80:
            raise HTTPException(400)
        history = extract.history(registry, paper_id, template, field)
        return JSONResponse(dict(history=history), headers={"Cache-Control": "no-store"})

    @app.get("/medical-extract.csv")
    def medical_extract_csv(request: Request, ids: str, template: str = "seer"):
        view = selection(request, ids, template)
        return Response(extract.to_csv(view), media_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="medical-extract.csv"', "Cache-Control": "no-store"})

    def run(request, body, operation, *args):
        local(request)
        check_desktop(request, body)
        try:
            return {"ok": True, **operation(registry, *args, body)}
        except Conflict as exc:
            message, status = str(exc), 409
        except LLMNotConfigured:
            message, status = "还没有连接模型，请先在「设置 → AI 服务」里配置。", 400
        except BudgetExceeded:
            message, status = "已达到本月模型预算。", 400
        except ValueError as exc:
            message, status = str(exc), 400
        except Exception:
            message = "模型提取失败，请检查配置或手动录入。" if operation is extract.extract else "操作失败"
            status = 502 if operation is extract.extract else 500
        return JSONResponse({"ok": False, "message": i18n.translate(i18n.config_language(config), message)},
                            status_code=status)

    @app.post("/api/medical-extract/template")
    def medical_extract_template(request: Request, body: dict):
        return run(request, body, extract.save_template)

    @app.post("/api/medical-extract/extract")
    def medical_extract_run(request: Request, body: dict):
        return run(request, body, extract.extract, config, pipeline.llm)

    @app.post("/api/medical-extract/confirm")
    def medical_extract_confirm(request: Request, body: dict):
        return run(request, body, extract.confirm, config)

    @app.post("/api/medical-extract/undo")
    def medical_extract_undo(request: Request, body: dict):
        return run(request, body, extract.undo)
