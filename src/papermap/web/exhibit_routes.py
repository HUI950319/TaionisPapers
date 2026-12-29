"""Local PDF review. Preview tokens reference server-generated boxes only."""
import secrets
import threading

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from .. import exhibit_review as review, exhibit_settings as settings, figures, i18n, pdf_tasks, reader
from ..evidence import document_revision


def mount_exhibits(app, config, registry, pipeline, json_body, render):
    previews = {}
    lock = threading.Lock()

    def local(request):
        if request.state.remote:
            raise HTTPException(403)

    def source(pid):
        paper = registry.get_paper(pid) if 0 < pid < 2**63 else None
        pdf = pipeline.pdf_for(pid) if paper and paper["status"] != "ignored" else None
        if not pdf or not pdf.is_file():
            raise HTTPException(404)
        return pdf, document_revision(pdf)

    @app.get("/gallery/extract", response_class=HTMLResponse)
    def editor(request: Request, paper: int = 0):
        local(request)
        figures.ensure_schema(registry)
        papers = registry.query("SELECT id,title,first_author,year FROM papers WHERE status!='ignored' AND "
                                "(kb_path IS NOT NULL OR id IN (SELECT paper_id FROM files) OR "
                                "id IN (SELECT paper_id FROM figures_state)) ORDER BY id DESC")
        if not paper:
            paper = next((r["id"] for r in papers if pipeline.pdf_for(r["id"])), 0)
        doc = None
        if paper:
            pdf, rev = source(paper)
            pages = reader.info(pdf)["pages"]
            with registry.transaction() as db:
                current = review.existing(db, paper, rev)
            doc = dict(pid=paper, revision=rev, pages=pages, items=current, expected=review.digest(current))
        prefs, caps = settings.load(registry), settings.capabilities()
        if prefs["language"] not in caps["languages"]:
            prefs["language"] = "off"
        if prefs["engine"] == "yolo" and not caps["yolo"]:
            prefs["engine"] = "layout"
        response = render(request, "gallery_extract.html", papers=papers, paper=paper, doc=doc,
                          prefs=prefs, caps=caps)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    def process(pid, action, body):
        if action == "settings":
            return dict(ok=True, prefs=settings.save(registry, body))
        figures.ensure_schema(registry)
        pdf, rev = source(pid)
        expected = body.get("expected")
        with registry.transaction() as db:
            current = review.existing(db, pid, rev)
        if rev != body.get("revision") or expected != review.digest(current):
            raise ValueError(figures.STALE_FIGURE)
        correction = None
        if action == "preview":
            opts = settings.validate(body)
            detected, warnings = pdf_tasks.run(review.preview, pdf, opts["engine"], opts["language"])
            if source(pid) != (pdf, rev):
                raise ValueError(figures.STALE_FIGURE)
            with registry.transaction() as db:
                items = review.merge(db, pid, rev, detected, current)
            token = secrets.token_hex(16)
            with lock:
                if len(previews) >= 6:
                    previews.pop(next(iter(previews)))
                previews[token] = (pid, rev, expected, detected)
            return dict(ok=True, token=token, items=items, warnings=warnings)
        if action == "apply":
            with lock:
                record = previews.pop(str(body.get("token")), None)
            if not record or record[:3] != (pid, rev, expected):
                raise ValueError(figures.STALE_FIGURE)
            detected = record[3]
        elif action == "crop":
            correction = review.correction(pdf, current, body)
            detected = current
        else:
            raise HTTPException(404)
        if source(pid) != (pdf, rev):
            raise ValueError(figures.STALE_FIGURE)
        figures.publish(registry, pid, pdf, rev, detected, expected=expected, correction=correction)
        with registry.transaction() as db:
            items = review.existing(db, pid, rev)
        return dict(ok=True, items=items, expected=review.digest(items))

    @app.post("/api/gallery/extract/{pid}/{action}")
    async def edit(request: Request, pid: int, action: str):
        local(request)
        body = await json_body(request)
        try:
            return await run_in_threadpool(process, pid, action, body)
        except ValueError as exc:
            return dict(ok=False, message=i18n.translate(i18n.config_language(config), str(exc)))
