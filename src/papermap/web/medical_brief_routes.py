"""Desktop-only medical week view, export and explicitly authorized update checks."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .. import medical_brief as brief, medical_screening, tracking


def mount_medical_brief(app, config, registry, pipeline, render, json_body):
    def local(request):
        if request.state.remote:
            raise HTTPException(403)

    def report(request, period):
        local(request)
        try:
            return brief.build(config, registry, period)
        except (ValueError, OverflowError):
            raise HTTPException(400) from None

    @app.get("/medical-brief", response_class=HTMLResponse)
    def medical_brief_page(request: Request, period: str = "rolling"):
        data = report(request, period)
        return render(request, "medical_brief.html", b=data, note=brief.NOTE, metrics=brief.METRICS,
                      topics=brief.TOPICS, archives=brief.archives(registry),
                      changes=brief.CHANGES, pending=brief.PENDING, kinds=brief.KINDS, origins=brief.ORIGINS,
                      coverage=brief.COVERAGE, seer_sources=medical_screening.SOURCES, statuses=tracking.STATUSES,
                      auto=brief.automatic(config), progress=brief.status(registry))

    @app.get("/medical-brief.md")
    def medical_brief_download(request: Request, period: str = "rolling"):
        data = report(request, period)
        filename = f"medical-brief-{data['start']}-{data['end']}.md"
        return Response(brief.markdown(config, data), media_type="text/markdown",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    @app.post("/api/medical-brief/topics")
    async def medical_topics(request: Request):
        local(request)
        body = await json_body(request)
        if set(body) != {"csrf", "lens", "topics"}:
            raise HTTPException(400)
        try:
            brief.bind_topics(registry, body["lens"], body["topics"])
        except ValueError:
            raise HTTPException(400) from None
        return {"ok": True}

    @app.post("/api/medical-brief/archive")
    async def medical_archive(request: Request):
        local(request)
        body = await json_body(request)
        if set(body) != {"csrf", "period"} or not isinstance(body["period"], str):
            raise HTTPException(400)
        data = report(request, body["period"])
        return {"ok": True, **brief.archive(config, registry, data)}

    @app.post("/api/medical-brief/correct")
    async def medical_correct(request: Request):
        local(request)
        body = await json_body(request)
        if set(body) != {"csrf", "version"} or type(body["version"]) is not int or not 0 < body["version"] < 2**63:
            raise HTTPException(400)
        try:
            return {"ok": True, **brief.correct_archive(registry, body["version"])}
        except KeyError:
            raise HTTPException(404) from None
        except ValueError:
            raise HTTPException(409) from None

    @app.get("/medical-brief/archive/{version}.md")
    def medical_archive_download(request: Request, version: int):
        local(request)
        registry.ensure_schema(brief.SCHEMA)
        row = registry.one("SELECT * FROM medical_brief_archives WHERE id=?", (version,))
        if not row:
            raise HTTPException(404)
        filename = f"medical-brief-{row['start']}-{row['end']}-v{row['revision']}.md"
        return Response(row["content"], media_type="text/markdown",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    @app.post("/api/medical-brief/check")
    async def medical_check(request: Request):
        local(request)
        body = await json_body(request)
        if set(body) != {"csrf"}:
            raise HTTPException(400)
        return {"ok": True, "started": brief.start_check(pipeline)}

    @app.get("/api/medical-brief/status")
    def medical_check_status(request: Request):
        local(request)
        return brief.status(registry)

    @app.post("/api/medical-brief/auto")
    async def medical_automatic(request: Request):
        local(request)
        body = await json_body(request)
        if set(body) != {"csrf", "enabled"} or type(body["enabled"]) is not bool:
            raise HTTPException(400)
        before = brief.automatic(config)
        config.raw["medical_crossref_auto"] = body["enabled"]
        try:
            config.save()
        except OSError:
            config.raw["medical_crossref_auto"] = before
            raise HTTPException(500) from None
        return {"ok": True, "enabled": brief.automatic(config)}
