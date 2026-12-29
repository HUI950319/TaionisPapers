"""Local, opt-in result extraction and review. Never change a paper's general card."""

from __future__ import annotations

import re
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import evidence, i18n, medical_results as medical, paper_meta, seer_analysis as seer, showjcr
from .. import medical_budget, medical_gaps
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

    def download(content, name, media_type):
        return Response(content, media_type=media_type, headers={
            "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    def evidence_view(request, ids, modifier):
        local(request)
        if len(modifier) > 80 or any(ord(c) < 32 for c in modifier):
            raise HTTPException(400)
        items, catalog = selection(request, ids, False)
        audit = seer.analyze(registry, items)
        language = i18n.config_language(config)
        gaps = medical_gaps.build(registry, items, audit, modifier=modifier, tr=lambda k: i18n.translate(language, k))
        return items, catalog, audit, gaps

    @app.get("/medical-results-pairs.csv")
    def medical_pairs(request: Request, ids: str = ""):
        items, _ = selection(request, ids, False)
        return download(seer.pairs_csv(registry, items), "medical-results-pairs.csv", "text/csv")

    @app.get("/medical-matrix", response_class=HTMLResponse)
    def medical_matrix_page(request: Request, ids: str = "", modifier: str = ""):
        from .. import medical_matrix

        items, catalog, audit, gaps = evidence_view(request, ids, modifier)
        return render(request, "medical_matrix.html", items=items, catalog=catalog, audit=audit, gaps=gaps,
                      matrix=medical_matrix.build(registry, items), questions=evidence.questions(registry),
                      ids=",".join(str(item["paper"]["id"]) for item in items), fields=medical.FIELDS,
                      cohort_fields=medical.COHORT_FIELDS, labels={**medical.FIELDS, **medical.COHORT_FIELDS},
                      states=medical.STATES, test_labels=seer.TESTS)

    @app.get("/medical-gaps.md")
    def medical_gaps_report(request: Request, ids: str = "", modifier: str = ""):
        _, _, _, gaps = evidence_view(request, ids, modifier)
        return download(gaps["markdown"], "medical-gaps.md", "text/markdown")

    @app.get("/medical-progress", response_class=HTMLResponse)
    def medical_progress_page(request: Request, ids: str = "", anchor: int = 0, gap: int = 0,
                              days: int = 30, offset: int = 0):
        from .. import medical_progress as progress
        local(request)
        items = selection(request, ids, False)[0] if ids else []
        fields = {k: request.query_params.get(k, "").strip() for k in progress.AXES}
        overrides = {k: v for k, v in fields.items() if v}
        try:
            comparison = progress.compare(registry, items, anchor, overrides)
            signals = progress.signals(registry, gap, days, offset)
        except ValueError:
            raise HTTPException(400) from None

        def link(**changes):
            params = dict(ids=ids, anchor=anchor, gap=gap, days=days, **overrides)
            return "?" + urlencode({**params, **changes})

        response = render(request, "medical_progress.html", compare=comparison, signals=signals, ids=ids,
                          fields=fields, link=link, labels={**medical.FIELDS, **medical.COHORT_FIELDS},
                          tests=seer.TESTS, windows=seer.WINDOWS, decisions=seer.DECISIONS)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/medical-matrix.zip")
    def medical_handoff(request: Request, ids: str = "", modifier: str = ""):
        items, catalog, _, gaps = evidence_view(request, ids, modifier)
        if not gaps["papers"]:
            return problem("请先核对并确认至少一条当前 PDF 的结果。", 409)
        from .. import medical_transfer

        try:
            bundle = medical_transfer.package(items, catalog, gaps, seer.pairs_csv(registry, items))
        except ValueError as exc:
            return problem(exc, 409)
        return download(bundle, "medical-matrix.zip", "application/zip")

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
                result = medical.extract(llm, pid, path, int(config.llm["max_input_chars"]), check_revision,
                                         reserve=lambda: medical_budget.reserve_read(registry, config), page=body.get("page"))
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
