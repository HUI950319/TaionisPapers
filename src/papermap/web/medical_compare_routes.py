"""Desktop-only PubMed comparisons. The preview endpoint never contacts a source."""
from __future__ import annotations

import hashlib
import json
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n, medical_compare as compare, medical_triage as triage, tracking
from ..i18n import L
from ..metadata import MetadataUnavailable

FIELDS = {
    "preview": {"queries"},
    "run": {"queries", "token", "confirm"},
    "draft": {"version", "slot", "label", "confirm"},
    "status": {"version", "slot", "id", "revision", "enabled", "confirm"},
}
NO_STORE = {"Cache-Control": "no-store"}


def mount_medical_compare(app, config, registry, pipeline, render, check_desktop):
    pending = {}
    schema = None
    nonce = ""

    def digest(*parts):
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    def context(lid, wid):
        # A restore reuses the connection but resets the registry's schema cache.
        # Bind open pages and one-use confirmations to this exact library session.
        nonlocal schema, nonce
        if schema is not registry._schemas:
            pending.clear()
            schema, nonce = registry._schemas, secrets.token_hex(20)
        lenses = triage.lenses(registry, config)
        lens = next((x for x in lenses if x["id"] == lid), None) if lid else (lenses or [None])[0]
        if not lens:
            if lid or wid:
                raise triage.Changed
            return dict(lens=None)
        registry.ensure_schema(compare.SCHEMA)
        watches = compare.watches(registry, lens)
        if wid is None:
            watch = next((x for x in watches if x["included"]
                          or x["label"].casefold() == lens["name"].casefold()), None)
        else:
            watch = next((x for x in watches if x["id"] == wid), None)
        if wid and not watch:
            raise triage.Changed
        scope = digest(nonce, str(registry.db_path.resolve()), lens,
                       [watch[k] for k in ("id", "label", "query")] if watch else None)
        return dict(lens=lens, lenses=lenses, watch=watch, watches=watches, scope=scope)

    @app.get("/medical-compare", response_class=HTMLResponse)
    def medical_compare_page(request: Request, lens: int = 0, watch: int | None = None, version: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        if any(x is not None and not 0 <= x < 2**63 for x in (lens, watch, version)):
            raise HTTPException(400)
        try:
            with registry._lock:
                page = context(lens, watch)
                current = page["lens"]
                if current:
                    insights = triage.insights(registry, current)
                    history = registry.query("""SELECT id,created_at FROM medical_compare_versions
                        WHERE lens_id=? ORDER BY id DESC""", (current["id"],))
                    vid = version or (history[0]["id"] if history else 0)
                    trial = compare.version(registry, current, vid) if vid else None
                    queries = compare.suggestions(page["watch"], insights)
                    if version:
                        saved = {row["slot"]: row["query"] for row in trial["rows"]}
                        queries = [saved.get(i, "") for i in range(3)]
                    url = "?" + urlencode(dict(lens=current["id"], watch=(page["watch"] or {}).get("id", 0)))
                    page.update(insights=insights, queries=queries, history=history, url=url, trial=trial)
                elif version:
                    raise triage.Changed
        except triage.Changed:
            raise HTTPException(404) from None
        response = render(request, "medical_compare.html", **page)
        response.headers.update(NO_STORE)
        return response

    def failure(message, status):
        return JSONResponse(dict(ok=False, message=i18n.translate(i18n.config_language(config), message)),
                            status_code=status, headers=NO_STORE)

    def validate(body):
        page = context(body["lens"], body["watch"])
        if page["scope"] != body["scope"] or page["lens"]["sig"] != body["sig"]:
            raise triage.Changed
        return page["lens"], page["watch"]

    def perform(action, body):
        with registry._lock:
            lens, watch = validate(body)
            if action in ("draft", "status"):
                if not tracking._run_lock.acquire(blocking=False):
                    return failure(L("正在检查中，请稍候"), 409)
                try:
                    wid = compare.change(registry, lens, body, create=action == "draft")
                finally:
                    tracking._run_lock.release()
                return JSONResponse(dict(ok=True, id=wid), headers=NO_STORE)
            plan = compare.preview(body["queries"], triage.insights(registry, lens), watch)
            stamp = digest(body["scope"], plan, getattr(pipeline.metadata, "email", ""))
            if action == "preview":
                token = secrets.token_urlsafe(24)
                if len(pending) >= 32:
                    pending.pop(next(iter(pending)))
                pending[token] = stamp
                return JSONResponse(dict(ok=True, token=token, **plan), headers=NO_STORE)
            if pending.pop(body["token"], None) != stamp:
                raise triage.Changed
            start_schema = registry._schemas

        def check():
            if start_schema is not registry._schemas:
                raise triage.Changed

        # No database lock or transaction may span a network request.
        compare.measure(tracking.PubMedSource(pipeline.metadata), plan, check)
        with registry._lock:
            check()
            validate(body)
            vid = compare.save(registry, lens, plan)
        return JSONResponse(dict(ok=True, version=vid), headers=NO_STORE)

    @app.post("/api/medical-compare/{action}")
    def medical_compare_action(request: Request, action: str, body: dict):
        check_desktop(request, body)
        if action not in FIELDS:
            raise HTTPException(404)
        if (set(body) != {"csrf", "lens", "sig", "scope", "watch"} | FIELDS[action]
                or not triage.valid_id(body["lens"]) or type(body["watch"]) is not int
                or not 0 <= body["watch"] < 2**63 or not isinstance(body["scope"], str)
                or not isinstance(body["sig"], str) or action != "preview" and body["confirm"] is not True
                or action == "run" and not isinstance(body["token"], str)):
            raise HTTPException(400)
        try:
            return perform(action, body)
        except triage.Changed:
            return failure(L("视角、订阅或预览已变化，请刷新后重试。"), 409)
        except compare.Duplicate:
            return failure(L("已有相同检索式的订阅，请在「新文献」中查看。"), 409)
        except ValueError as exc:
            return failure(str(exc) or L("请检查检索式。"), 400)
        except (MetadataUnavailable, httpx.HTTPError, RuntimeError):
            return failure(L("PubMed 对照未完成，请检查网络和检索式。"), 502)
