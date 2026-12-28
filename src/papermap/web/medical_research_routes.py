"""Local research protocols and their explicitly requested network actions."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import i18n, medical_research as med
from ..llm import BudgetExceeded, LLMNotConfigured


def mount_medical_research(app, config, registry, pipeline, render, json_body):
    def local(request):
        if request.state.remote:
            raise HTTPException(403)

    def tr(message):
        return i18n.translate(i18n.config_language(config), str(message))

    def problem(message, code=400):
        return JSONResponse({"ok": False, "message": tr(message)}, status_code=code)

    def overview(pid):
        try:
            return med.overview(registry, pid)
        except ValueError:
            raise HTTPException(404) from None

    @app.get("/medical-research", response_class=HTMLResponse)
    def research(request: Request, plan: int = 0, topic: str = "", question: int = 0):
        local(request)
        registry.ensure_schema(med.SCHEMA)
        if question:
            row = registry.one("SELECT title FROM evidence_questions WHERE id=?",
                               (question,)) if 0 < question < 2**63 else None
            if not row:
                raise HTTPException(404)
            topic = row["title"]
        plans = registry.query("SELECT id,title,created_at FROM med_protocols ORDER BY id DESC")
        view = overview(plan) if plan else None
        delivery = []
        if view:
            for item in view["records"]:
                if item["doi"]:
                    paper = registry.paper_by_doi(item["doi"])
                    if paper and paper["status"] != "ignored" and paper["doi"] == item["doi"]:
                        item["paper_id"] = paper["id"]
                        if item["state"] == "included":
                            delivery.append(str(paper["id"]))
        return render(request, "medical_research.html", plans=plans, view=view, topic=topic[:300],
                      fields=med.FIELDS, sources=med.SOURCES, states=med.STATES, directions=med.DIRECTIONS,
                      checks=med.CHECKS, delivery=delivery)

    @app.get("/medical-research/{pid}.md")
    def research_export(request: Request, pid: int):
        local(request)
        return Response(med.report(overview(pid), tr), media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="medical-research-{pid}.md"'})

    @app.post("/api/medical-research/plan")
    async def research_plan(request: Request):
        local(request)
        body = await json_body(request)
        try:
            return {"ok": True, "id": med.save_plan(registry, body)}
        except ValueError as exc:
            return problem(exc)

    @app.post("/api/medical-research/draft")
    async def research_draft(request: Request):
        local(request)
        body = await json_body(request)
        if body.get("confirmed") is not True:
            return problem("请先确认生成草案。")
        try:
            fields = med.plan_fields(body)
            draft = await run_in_threadpool(med.draft, pipeline.llm, fields)
            return {"ok": True, "draft": draft}
        except LLMNotConfigured:
            return problem("还没有连接模型，请先在「设置 → AI 服务」里配置。")
        except BudgetExceeded:
            return problem("已达到本月模型预算。")
        except Exception:
            return problem("未能生成草案，请检查调研问题和模型配置。", 422)

    @app.post("/api/medical-research/{pid}/search")
    async def research_search(request: Request, pid: int):
        local(request)
        body = await json_body(request)
        try:
            success = await run_in_threadpool(med.search, registry, pipeline.metadata, pid,
                                              body.get("source"), body.get("seed"), body.get("previous"))
            return {"ok": True, "success": success}
        except med.Conflict as exc:
            return problem(exc, 409)
        except ValueError as exc:
            return problem(exc)

    @app.post("/api/medical-research/{pid}/review/{rid}")
    async def research_review(request: Request, pid: int, rid: int):
        local(request)
        body = await json_body(request)
        try:
            med.review(registry, pid, rid, body)
            return {"ok": True}
        except med.Conflict as exc:
            return problem(exc, 409)
        except ValueError as exc:
            return problem(exc)
