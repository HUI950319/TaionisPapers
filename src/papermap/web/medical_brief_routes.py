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
                      changes=brief.CHANGES, pending=brief.PENDING, kinds=brief.KINDS, origins=brief.ORIGINS,
                      coverage=brief.COVERAGE, seer_sources=medical_screening.SOURCES, statuses=tracking.STATUSES,
                      auto=brief.automatic(config), progress=brief.status(registry))

    @app.get("/medical-brief.md")
    def medical_brief_download(request: Request, period: str = "rolling"):
        data = report(request, period)
        filename = f"medical-brief-{data['start']}-{data['end']}.md"
        return Response(brief.markdown(config, data), media_type="text/markdown",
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
