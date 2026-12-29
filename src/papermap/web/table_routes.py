"""Local table gallery and optional, DOI-checked PMC source material."""
from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET

import httpx
from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

from .. import figures, i18n, pdf_exhibits, pdf_tasks, pmc_exhibits as pmc
from ..evidence import document_revision
from ..pdf_import import staged_file


def cache_file(config, row):
    key = hashlib.sha256((row["doi"] or "").encode()).hexdigest()
    return config.data_dir / "cache" / "pmc-exhibits" / f"{key}.json"


def cached(config, row):
    try:
        data = json.loads(cache_file(config, row).read_bytes())
        if data["doi"] == row["doi"]:
            return data
    except (OSError, ValueError, KeyError):
        pass
    return None


def mount_tables(app, config, registry, pipeline, json_body):
    def tr(text):
        return i18n.translate(i18n.config_language(config), text)

    def local(request):
        if request.state.remote:
            raise HTTPException(403)

    def article(pid):
        row = registry.get_paper(pid) if 0 < pid < 2**63 else None
        if not row or row["status"] == "ignored":
            raise HTTPException(404)
        return row

    def csv(rows, name):
        return Response(pmc.csv_bytes(rows), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"',
                                 "Cache-Control": "no-store"})

    def refresh(row):
        with httpx.Client(timeout=16) as client:
            data = pmc.fetch(row["doi"], client)
        out = cache_file(config, row)
        with staged_file(out.parent) as temp:
            temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            temp.replace(out)

    @app.post("/api/tables/{paper_id}/pmc")
    async def lookup(paper_id: int, request: Request):
        local(request)
        await json_body(request)
        row = article(paper_id)
        if not row["doi"]:
            raise HTTPException(400)
        try:
            await run_in_threadpool(refresh, row)
        except (httpx.HTTPError, OSError):
            return {"ok": False, "message": tr("PMC 暂不可用，已保留本地结果。")}
        except (ValueError, ET.ParseError, KeyError, TypeError):
            return {"ok": False, "message": tr("未取得可核对 DOI 和版本的 PMC 开放全文，已保留本地结果。")}
        return {"ok": True}

    @app.get("/api/tables/{paper_id}/pmc/{number}.csv")
    def pmc_csv(request: Request, paper_id: int, number: int, version: str):
        local(request)
        data = cached(config, article(paper_id))
        if not data or data["version"] != version:
            raise HTTPException(409)
        if not 0 <= number < len(data["tables"]) or not data["tables"][number]["rows"]:
            raise HTTPException(404)
        return csv(data["tables"][number]["rows"], f"{version}-table-{number+1}")

    @app.get("/api/tables/{paper_id}/{number}/{segment}.{ext}")
    def part(request: Request, paper_id: int, number: int, segment: int, ext: str, revision: str):
        local(request)
        article(paper_id)
        if number < 0 or segment < 0 or ext not in ("png", "csv"):
            raise HTTPException(404)
        figures.ensure_schema(registry)
        row = registry.one("SELECT tables_json FROM paper_exhibits WHERE paper_id=? AND revision=? AND version=?",
                           (paper_id, revision, figures.INDEX_VERSION))
        pdf = pipeline.pdf_for(paper_id)
        if not row or not pdf or document_revision(pdf) != revision:
            raise HTTPException(409)
        try:
            item = json.loads(row["tables_json"])[number]["parts"][segment]
        except IndexError:
            raise HTTPException(404) from None
        name = f"paper-{paper_id}-table-{number+1}-p{item['page']+1}"
        if ext == "csv":
            rows = pdf_tasks.run(pdf_exhibits.draft_rows, pdf, item)
            if document_revision(pdf) != revision:
                raise HTTPException(409)
            if not rows:
                return Response(tr("未检测到可可靠定位的单元格，请查看原表或使用 PMC 数据。"), status_code=422,
                                media_type="text/plain")
            return csv(rows, name+"-draft")
        crop = dict(paper_id=paper_id, id=name, rotate=item.get("rotate", 0), page=item["page"], revision=revision,
                    **dict(zip(("x0", "y0", "x1", "y1"), item["rect"])))
        try:
            from ..exhibit_settings import scale
            png = figures.image(pdf, crop, config.data_dir / "cache" / "tables", scale(registry, 2.5))
        except ValueError as exc:
            raise HTTPException(409) from exc
        return FileResponse(png, media_type="image/png", headers={"Cache-Control": "private, no-cache"})
