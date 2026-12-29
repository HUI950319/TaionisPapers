"""Local-only Zotero delivery. Opening the page never contacts Zotero."""
from __future__ import annotations

import re

import httpx
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n, zotero_delivery as zd


def mount_zotero_delivery(app, config, registry, pipeline, render, json_body):
    delivery = zd.Delivery(registry)

    def local(request):
        if request.state.remote:
            raise HTTPException(403)

    def error(message, code):
        return JSONResponse({"ok": False, "message": i18n.translate(i18n.config_language(config), str(message))},
                            status_code=code)

    @app.get("/zotero-delivery", response_class=HTMLResponse)
    def delivery_page(request: Request, ids: str = "", q: str = "", offset: int = 0):
        local(request)
        q = q.strip()[:200]
        offset = max(0, min(offset, 2**31))
        if ids:
            parts = ids.split(",")
            if len(parts) > zd.LIMIT or any(not re.fullmatch(r"[1-9][0-9]{0,18}", p.strip()) for p in parts):
                raise HTTPException(400)
            try:
                selected = zd.papers(registry, list(dict.fromkeys(map(int, parts))))
            except zd.Problem as exc:
                return error(exc, 400)
            rows = [dict(id=pid, title=item["title"], year=item.get("date"), doi=item.get("DOI"),
                         journal=item.get("publicationTitle")) for pid, item in selected.items()]
        else:
            rows = registry.query(
                "SELECT id,title,year,journal,doi FROM papers WHERE status!='ignored' AND "
                "(title LIKE ? OR doi LIKE ? OR authors_json LIKE ?) ORDER BY id DESC LIMIT ? OFFSET ?",
                (f"%{q}%",) * 3 + (zd.LIMIT + 1, offset))
        return render(request, "zotero_delivery.html", rows=rows[:zd.LIMIT], preselected=bool(ids), q=q,
                      offset=offset, more=len(rows) > zd.LIMIT, limit=zd.LIMIT)

    async def action(request, confirm):
        local(request)
        body = await json_body(request)
        try:
            if confirm:
                result = await run_in_threadpool(delivery.confirm, body.get("ids"), body.get("token"), body.get("confirmed"))
            else:
                result = await run_in_threadpool(delivery.preview, body.get("ids"))
        except zd.Problem as exc:
            return error(exc, 409 if str(exc) == zd.STALE else 400)
        except httpx.TimeoutException:
            return error(zd.TIMEOUT, 504)
        except httpx.HTTPError:
            return error(zd.OFFLINE, 503)
        language = i18n.config_language(config)
        rows = [dict(row, label=i18n.translate(language, zd.STATES[row["state"]])) for row in result["rows"]]
        return {"ok": True, **result, "rows": rows}

    @app.post("/api/zotero-delivery/preview")
    async def preview(request: Request):
        return await action(request, False)

    @app.post("/api/zotero-delivery/confirm")
    async def confirm(request: Request):
        return await action(request, True)
