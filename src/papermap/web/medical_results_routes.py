"""Local, opt-in result extraction and review. Never change a paper's general card."""

from __future__ import annotations

import re

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import evidence, i18n, medical_results as medical, paper_meta, seer_analysis as seer, showjcr
from ..llm import BudgetExceeded, LLMNotConfigured


def mount_medical_results(app, config, registry, render, json_body, reader_pdf, llm):
    def local(request):
        if request.state.remote:
            raise HTTPException(403)
        # Always use the preferred article, never let ?pv select a different file behind the UI.
        if "pv" in request.query_params:
            raise HTTPException(400)

    def problem(message, status=400):
        text = i18n.translate(i18n.config_language(config), str(message))
        return JSONResponse({"ok": False, "message": text}, status_code=status)

    def paper(pid):
        p = registry.get_paper(pid) if 0 < pid < 2**63 else None
        if p is None or p["status"] == "ignored":
            raise HTTPException(404)
        return p

    def source(pid):
        try:
            path = reader_pdf(pid)
            return path, evidence.document_revision(path)
        except (HTTPException, OSError):
            return None, ""

    def selection(request, ids, include_quotes):
        local(request)
        parts = ids.split(",")
        if len(parts) > 32 or any(not re.fullmatch(r"[1-9][0-9]{0,18}", s.strip()) for s in parts):
            raise HTTPException(400, i18n.translate(i18n.config_language(config), "请选择 1 至 32 篇论文。"))
        items = []
        catalog = showjcr.load(config)
        for pid in dict.fromkeys(map(int, parts)):
            p = dict(paper(pid))
            p["pmid"] = paper_meta.values(p)["pmid"]
            p["metrics"] = catalog.paper(p) if catalog else None
            _, revision = source(pid)
            quotes = registry.query("""SELECT page,quote FROM evidence_entries
                WHERE paper_id=? AND revision=? AND source='native' AND length(quote) BETWEEN 8 AND 3000
                ORDER BY page,id""", (pid, revision)) if revision and include_quotes else ()
            items.append({"paper": p, "revision": revision, "quotes": quotes,
                          "rows": medical.saved_rows(registry, pid, revision)})
        return items, catalog

    @app.get("/medical-results", response_class=HTMLResponse)
    def medical_page(request: Request, ids: str = "", pair_page: int = 1):
        items, catalog = selection(request, ids, True)
        return render(request, "medical_results.html", items=items, fields=medical.FIELDS, states=medical.STATES,
                      cohort_fields=medical.COHORT_FIELDS, labels={**medical.FIELDS, **medical.COHORT_FIELDS},
                      audit=seer.analyze(registry, items, pair_page), decision_labels=seer.DECISIONS,
                      window_labels=seer.WINDOWS, test_labels=seer.TESTS, catalog=catalog)

    @app.get("/medical-results.csv")
    def medical_csv(request: Request, ids: str = ""):
        items, catalog = selection(request, ids, False)
        return Response(medical.to_csv(items, catalog), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="medical-results.csv"'})

    @app.post("/api/medical-results/overlap")
    async def save_overlap(request: Request):
        local(request)
        body = await json_body(request)
        try:
            version = await run_in_threadpool(seer.adjudicate, registry, body, lambda pid: source(pid)[1])
            return {"ok": True, "version": version}
        except medical.Conflict as exc:
            return problem(exc, 409)
        except ValueError as exc:
            return problem(exc)

    def review(pid, body, extract):
        paper(pid)
        path, revision = source(pid)
        if not path:
            return problem("这篇论文现在没有 PDF。", 409)
        if revision != body.get("revision"):
            return problem("PDF 已经改变，请重新核对原文。", 409)

        def check_revision():
            paper(pid)
            if source(pid)[1] != revision:
                raise medical.Conflict("PDF 已经改变，请重新核对原文。")

        try:
            if extract:
                result = medical.extract(llm, pid, path, int(config.llm["max_input_chars"]), check_revision)
            else:
                result = medical.save(registry, pid, path, body, check_revision)
            return {"ok": True, "revision": revision, **result}
        except medical.Conflict as exc:
            return problem(exc, 409)
        except LLMNotConfigured:
            return problem("还没有连接模型，请先在「设置 → AI 服务」里配置。")
        except BudgetExceeded:
            return problem("已达到本月模型预算。")
        except HTTPException:
            raise
        except ValueError as exc:
            return problem(exc)
        except Exception:
            if not extract:
                raise
            return problem("模型提取失败，请检查配置或手动录入。", 502)

    @app.post("/api/medical-results/{pid}/extract")
    async def preview(request: Request, pid: int):
        local(request)
        return await run_in_threadpool(review, pid, await json_body(request), True)

    @app.post("/api/medical-results/{pid}/save")
    async def save(request: Request, pid: int):
        local(request)
        return await run_in_threadpool(review, pid, await json_body(request), False)
