"""Desktop-only IMRaD manuscript editor and Word exchange."""
from __future__ import annotations

from fastapi import Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import i18n, medical_manuscript as ms, medical_notes, zotero_delivery
from ..llm import BudgetExceeded, LLMNotConfigured

_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def mount_medical_manuscript(app, config, registry, pipeline, render, check_desktop):
    def tr(message):
        return i18n.translate(i18n.config_language(config), str(message))

    def run(operation, *args):
        try:
            return JSONResponse({"ok": True, **operation(*args)}, headers={"Cache-Control": "no-store"})
        except ms.Conflict as exc:
            message, status = str(exc), 409
        except LLMNotConfigured:
            message, status = "还没有连接模型，请先在「设置 → AI 服务」里配置。", 400
        except BudgetExceeded:
            message, status = "已达到本月模型预算。", 400
        except ValueError as exc:
            message, status = str(exc), 400
            if message not in (ms.BAD, ms.INVALID_MODEL, ms.word.UNSAFE, ms.word.LOCKED):
                message = ms.BAD
        except Exception:
            message, status = "操作失败，请刷新后重试。", 500
        return JSONResponse({"ok": False, "message": tr(message)}, status_code=status)

    @app.get("/medical-manuscript", response_class=HTMLResponse)
    def manuscript(request: Request, ids: str = "", results: str = "", draft: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        try:
            data = ms.view(config, registry, draft, ms.parse_ids(ids), ms.parse_ids(results, 100))
        except ValueError as exc:
            raise HTTPException(400, tr(ms.BAD)) from exc
        response = render(request, "medical_manuscript.html", **data, zotero_limit=zotero_delivery.LIMIT)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/medical-manuscript/save")
    def save(request: Request, body: dict):
        check_desktop(request, body)
        return run(ms.save, config, registry, body)

    @app.post("/api/medical-manuscript/restore")
    def restore(request: Request, body: dict):
        check_desktop(request, body)
        return run(ms.restore, registry, body)

    @app.post("/api/medical-manuscript/revise")
    def revise(request: Request, body: dict):
        check_desktop(request, body)
        return run(ms.revise, config, registry, pipeline.llm, body)

    @app.post("/api/medical-manuscript/import")
    def upload(request: Request, file: UploadFile, csrf: str = Form("")):
        check_desktop(request, {"csrf": csrf})
        if not file.filename or not file.filename.lower().endswith(".docx"):
            raise HTTPException(400)
        data = file.file.read(ms.word.MAX_DOCX + 1)
        if len(data) > ms.word.MAX_DOCX:
            raise HTTPException(413)
        title = file.filename.replace("\\", "/").split("/")[-1][:-5][:200]
        return run(ms.import_word, registry, data, title)

    @app.get("/medical-manuscript/{draft}/{version}.zip")
    def notes(request: Request, draft: int, version: int):
        if request.state.remote:
            raise HTTPException(403)
        try:
            data = medical_notes.export(config, registry, draft, version, tr)
        except ms.Conflict as exc:
            raise HTTPException(409, tr(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, tr(ms.BAD)) from exc
        return Response(data, media_type="application/zip", headers={"Cache-Control": "no-store",
                        "Content-Disposition": f'attachment; filename="manuscript-{draft}-v{version}.zip"'})

    @app.get("/medical-manuscript/{draft}/{version}.docx")
    def download(request: Request, draft: int, version: int):
        if request.state.remote:
            raise HTTPException(403)
        try:
            document = ms.export_word(config, registry, draft, version, tr)
        except ms.Conflict as exc:
            raise HTTPException(409, tr(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, tr(ms.word.UNSAFE)) from exc
        return Response(document, media_type=_DOCX, headers={"Cache-Control": "no-store",
                        "Content-Disposition": f'attachment; filename="manuscript-{draft}-v{version}.docx"'})
