"""Local-only medical review of existing tracking candidates."""
from __future__ import annotations

import secrets

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n, medical_screening as medical, screening, showjcr


def mount_medical_screening(app, config, registry, pipeline, render, csrf_token):
    def check(request, body):
        csrf = body.get("csrf")
        if request.state.remote or not isinstance(csrf, str) or not secrets.compare_digest(csrf.encode(), csrf_token.encode()):
            raise HTTPException(403)
        lid = body.get("lens")
        if type(lid) is not int or not 0 < lid < 2**63:
            raise HTTPException(400)
        lens = next((x for x in screening.lenses(registry, config, with_pending=False)
                     if x["id"] == lid and not x["broken"]), None)
        if not lens or body.get("sig", lens["sig"]) != lens["sig"]:
            raise HTTPException(409)
        return lens

    def error(exc):
        return JSONResponse({"ok": False, "message": i18n.translate(i18n.config_language(config), str(exc))},
                            status_code=400)

    @app.get("/tracking/medical", response_class=HTMLResponse)
    def medical_page(request: Request, lens: int = 0, tab: str = "", offset: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        choices = [x for x in screening.lenses(registry, config, with_pending=False) if not x["broken"]]
        current = next((x for x in choices if x["id"] == lens), choices[0] if choices else None)
        page = medical.queue(registry, current, tab, offset) if current else {}
        return render(request, "medical_screening.html", lens=current, lenses=choices, tabs=medical.TABS,
                      catalog=showjcr.load(config),
                      sources=medical.SOURCES, designs=medical.DESIGNS, reasons=medical.FLAGS, failures=medical.FAILURES,
                      enabled=screening.settings(config)["enabled"], **page)

    @app.post("/api/tracking/medical/review")
    def medical_review(request: Request, body: dict):
        lens = check(request, body)
        try:
            medical.review(registry, lens, body)
        except ValueError as exc:
            return error(exc)
        return {"ok": True}

    @app.post("/api/tracking/medical/score")
    def medical_score(request: Request, body: dict):
        lens = check(request, body)
        ids = body.get("ids")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= medical.PAGE_SIZE
                or any(type(i) is not int or not 0 < i < 2**63 for i in ids)):
            raise HTTPException(400)
        if not screening.settings(config)["enabled"]:
            return error("请先打开 AI 筛选。")
        try:
            return screening.start(pipeline, lens["id"], len(ids), medical_ids=ids)
        except ValueError as exc:
            return error(exc)
