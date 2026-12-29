"""Local-only medical review of existing tracking candidates."""
from __future__ import annotations

import hashlib
import json
import secrets
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n, medical_budget, medical_screening as medical, screening
from . import journal_filters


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

    def error(exc, code=400):
        return JSONResponse({"ok": False, "message": i18n.translate(i18n.config_language(config), str(exc))},
                            status_code=code)

    def selection(request):
        journals, ids = journal_filters.options(request, config, registry)
        params = request.query_params
        filters = {k: params[k] for k in medical.OPTIONS if params.get(k)}
        try:
            minimum = float(params.get("min") or 0)
            if not 0 <= minimum <= 10 or any(v not in medical.OPTIONS[k] for k, v in filters.items()):
                raise ValueError
        except ValueError:
            raise HTTPException(400) from None
        scope = dict(filters, **journals["journal_filters"])
        if minimum:
            scope["min"] = f"{minimum:g}"
        return journals, scope, dict(filters=filters, minimum=minimum, journal_ids=ids,
                                     journal_order=bool(journals["journal_filters"].get("journal_sort")))

    @app.get("/tracking/medical", response_class=HTMLResponse)
    def medical_page(request: Request, lens: int = 0, tab: str = "", offset: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        choices = [x for x in screening.lenses(registry, config, with_pending=False) if not x["broken"]]
        current = next((x for x in choices if x["id"] == lens), choices[0] if choices else None)
        journals, scope, options = selection(request)
        page = medical.queue(registry, current, tab, offset, **options) if current else {}
        status = screening.status(current["id"]) if current else {}
        return render(request, "medical_screening.html", lens=current, lenses=choices, tabs=medical.TABS,
                      filling=status.get("running") and status.get("only_missing"),
                      dimensions=medical.rules.DIMENSIONS, options=medical.OPTIONS, filters=scope,
                      filter_scope="&" + urlencode(scope) if scope else "", high=screening.SHORTLIST_MIN, **journals,
                      sources=medical.SOURCES, designs=medical.DESIGNS, reasons=medical.FLAGS, failures=medical.FAILURES,
                      enabled=screening.settings(config)["enabled"], fill_limit=medical.FILL_LIMIT, **page)

    @app.post("/api/tracking/medical/fill")
    def medical_fill(request: Request, body: dict, tab: str):
        lens = check(request, body)
        limit = body.get("limit")
        if (type(limit) is not int or not 1 <= limit <= medical.FILL_LIMIT or tab not in medical.TABS
                or "token" in body and not isinstance(body["token"], str)):
            raise HTTPException(400)
        if not screening.settings(config)["enabled"]:
            return error("请先打开 AI 筛选。")
        _, scope, options = selection(request)
        usage = medical_budget.summary(registry, config)["review"]
        remaining = None if usage["limit"] is None else max(0, usage["limit"] - usage["used"])
        cap = limit if remaining is None else min(limit, remaining)
        eligible, skipped, rows = medical.queue(registry, lens, tab, 0, fill_limit=cap, **options)
        estimate = screening.estimate(pipeline, 1)
        calls = sum(1 for _ in screening.candidate_batches(rows))
        # Bind the confirmation to the exact submitted material, not to client-provided IDs.
        snapshot = [lens["id"], lens["sig"], scope, tab, limit, remaining, rows,
                    estimate["model"], estimate["subscription"]]
        token = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        if "token" not in body:
            return dict(ok=True, token=token, eligible=eligible, without_abstract=skipped, remaining=remaining,
                        items=[{k: r[k] for k in ("id", "title", "score")} for r in rows], calls=calls,
                        model=estimate["model"], subscription=estimate["subscription"], cost=calls * estimate["cost"])
        if not rows or not secrets.compare_digest(body["token"].encode(), token.encode()):
            return error("候选、筛选条件或可用额度已变化，请重新预览。", 409)
        try:
            return screening.start(pipeline, lens["id"], len(rows), medical_ids=[r["id"] for r in rows],
                                   only_missing=True)
        except ValueError as exc:
            return error(exc)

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
        only_missing = body.get("only_missing", False)
        if (type(only_missing) is not bool or not isinstance(ids, list) or not 1 <= len(ids) <= medical.PAGE_SIZE
                or any(type(i) is not int or not 0 < i < 2**63 for i in ids)):
            raise HTTPException(400)
        if not screening.settings(config)["enabled"]:
            return error("请先打开 AI 筛选。")
        try:
            return screening.start(pipeline, lens["id"], len(ids), medical_ids=ids, only_missing=only_missing)
        except ValueError as exc:
            return error(exc)
