"""Local comparison is read-only. Only an explicit, CSRF-checked POST can send image crops."""
import logging

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from .. import i18n, medical_gallery as med, pdf_tasks
from ..llm import BudgetExceeded, LLMNotConfigured


def mount_gallery_readings(app, config, registry, pipeline, json_body, render):
    def local(request):
        if request.state.remote:
            raise HTTPException(403)

    @app.get("/gallery/compare", response_class=HTMLResponse)
    def compare(request: Request, reading: int = 0):
        local(request)
        refs = request.query_params.getlist("item")
        try:
            view = med.comparison(registry, pipeline, refs, i18n.content_language(config), reading)
        except med.GalleryError as exc:
            view = dict(problem=str(exc))
        except OSError:
            view = dict(problem=med.STALE)
        response = render(request, "gallery_compare.html", **view)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def read(refs, key):
        with pdf_tasks.key_lock(("gallery", registry.db_path, key)):
            return med.generate(config, registry, pipeline, refs, key)

    @app.post("/api/gallery/read")
    async def joint_reading(request: Request):
        local(request)
        body = await json_body(request)
        key = body.get("source_key")
        if not isinstance(key, str) or len(key) != 64:
            raise HTTPException(400)
        try:
            rid = await run_in_threadpool(read, body.get("items"), key)
            return {"ok": True, "id": rid}
        except med.GalleryError as exc:
            message = str(exc)
        except (BudgetExceeded, LLMNotConfigured):
            message = "请检查模型配置、订阅和可用额度。"
        except Exception as exc:
            logging.getLogger(__name__).warning("Gallery reading failed (%s)", type(exc).__name__)
            message = "联合解读未完成，请检查原文和视觉模型连接后重试。"
        return {"ok": False, "message": i18n.translate(i18n.config_language(config), message)}
