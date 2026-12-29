"""Desktop-only comparison of tracking candidates with PubMed's primary identifiers."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n, medical_identity as identity

_ORDER = ("repairable", "conflict", "stale", "unavailable", "unchecked", "no_pmid", "matched")
_PAGE_SIZE = 50


def mount_medical_identity(app, config, registry, pipeline, render, check_desktop):
    # Synchronous endpoints keep EFetch and the SQLite backup in FastAPI's worker pool.
    @app.get("/tracking/identity", response_class=HTMLResponse)
    def identity_page(request: Request, status: str = "", offset: int = 0, candidate: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        if status and status not in _ORDER:
            raise HTTPException(400)
        view = identity.overview(registry)
        rows = [r for r in view["rows"] if not status or r["status"] == status]
        rows.sort(key=lambda r: _ORDER.index(r["status"]))
        if candidate:
            index = next((i for i, r in enumerate(rows) if r["id"] == candidate), 0)
            offset = index // _PAGE_SIZE * _PAGE_SIZE
        # The full proposed batch must be visible before offering the apply action.
        size = max(len(rows), 1) if status == "repairable" else _PAGE_SIZE
        offset = max(0, min(offset, (len(rows) - 1) // size * size))
        page = rows[offset:offset + size]
        ready = sum(r["status"] == "repairable" for r in page)
        response = render(request, "medical_identity.html", rows=page, total=len(view["rows"]),
                          counts=view["counts"], batch=view["batch"], status=status, offset=offset,
                          size=size, more=offset + size < len(rows), order=_ORDER,
                          token=view["token"] if ready and ready == view["counts"]["repairable"] else "")
        response.headers["Cache-Control"] = "no-store"
        return response

    def run(operation, *args):
        try:
            return {"ok": True, **operation(registry, *args)}
        except identity.IdentityError as exc:
            message, code = str(exc), 409
        except ValueError:
            message, code = "请刷新页面后重试。", 409
        except Exception:  # Internal failures can contain local paths, request URLs or credentials.
            message, code = "操作失败", 500
        return JSONResponse({"ok": False, "message": i18n.translate(i18n.config_language(config), message)},
                            status_code=code)

    @app.post("/api/tracking/identity/verify")
    def identity_verify(request: Request, body: dict):
        check_desktop(request, body)
        if set(body) != {"csrf"}:
            raise HTTPException(400)
        return run(identity.verify, pipeline.metadata)

    @app.post("/api/tracking/identity/apply")
    def identity_apply(request: Request, body: dict):
        check_desktop(request, body)
        token = body.get("token")
        if (set(body) != {"csrf", "confirm", "token"} or body["confirm"] is not True
                or not isinstance(token, str) or not token.strip() or len(token) > 256):
            raise HTTPException(400)
        return run(identity.apply, token)

    @app.post("/api/tracking/identity/rollback")
    def identity_rollback(request: Request, body: dict):
        check_desktop(request, body)
        batch = body.get("batch")
        if (set(body) != {"csrf", "confirm", "batch"} or body["confirm"] is not True
                or type(batch) is not int or not 0 < batch < 2**63):
            raise HTTPException(400)
        return run(identity.rollback, batch)
