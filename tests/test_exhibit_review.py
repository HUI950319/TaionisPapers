import html
import json
import re

import pymupdf
import pytest
from fastapi.testclient import TestClient

from papermap import exhibit_layout, exhibit_settings, figures, pdf_exhibits
from papermap.web.app import create_app
from .test_figures import figure_pdf
from .test_pipeline import make_pipeline
from .test_web import _token


def test_side_top_and_rotated_layout(tmp_path, monkeypatch):
    file = tmp_path / "article.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((45, 90), "Figure 1. Top caption")
        p = doc.new_page()
        p.draw_rect((40, 110, 365, 360))
        p.insert_text((380, 120), "Figure 2. Side caption")
        p = doc.new_page()
        p.insert_text((60, 700), "Table 2. Clinical treatment data", rotate=90)
        for x in (70, 95, 280):
            p.draw_line((x, 65), (x, 710))
        p.insert_text((390, 170), "This paragraph must be excluded.")
        doc.save(file)
    calls = []

    def layout(page, engine, warnings):
        calls.append(page.number)
        return {"picture": [pymupdf.Rect(60, 108, 350, 360)] if page.number == 0 else [], "table": []}
    monkeypatch.setattr(exhibit_layout, "regions", layout)
    figs, tables = pdf_exhibits.extract(file)
    assert calls == [0, 1, 2]
    assert [(f["label"], f["page"]) for f in figs] == [("Fig. 1", 0), ("Fig. 2", 1)]
    assert figs[0]["rect"][1] > 90 and figs[1]["rect"][2] < 380
    part = tables[0]["parts"][0]
    assert part["rotate"] == 90 and part["rect"][2] < 300


def test_no_layout_without_model_or_caption(tmp_path, monkeypatch):
    def fail(*args):
        raise RuntimeError("model absent")
    monkeypatch.setattr(exhibit_layout, "yolo", fail)
    monkeypatch.delattr(pymupdf.Page, "get_layout", raising=False)
    file = figure_pdf(tmp_path / "paper.pdf")
    with pymupdf.open(file) as doc:
        warnings = []
        assert exhibit_layout.regions(doc[0], "yolo", warnings) == {"picture": [], "table": []}
        assert warnings == ["DocLayout-YOLO"]
        assert exhibit_layout.regions(doc[0], "rules") == {"picture": [], "table": []}
    assert len(pdf_exhibits.extract(file, engine="yolo")[0]) == 1


@pytest.fixture
def review(config, registry, tmp_path, monkeypatch):
    pdf = figure_pdf(tmp_path / "article.pdf")
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdf)
    with pymupdf.open(pdf) as doc:
        doc.new_page()
        doc.save(tmp_path / "two.pdf")
    pdf = tmp_path / "two.pdf"
    monkeypatch.setattr(pipe, "pdf_for", lambda _: pdf)
    figures.sync(registry, 1, pdf)
    web = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = web.get("/gallery/extract?paper=1")
    assert page.status_code == 200
    data = json.loads(html.unescape(re.search(r'data-doc="([^"]+)"', page.text)[1]))
    body = dict(csrf=_token(web), expected=data["expected"], revision=data["revision"],
                engine="rules", language="off", dpi=216)
    return web, body, pdf


API = "/api/gallery/extract/1/"


def test_settings_and_read_only_preview(review, registry):
    web, body, _ = review
    assert web.post(API+"settings", json={}).status_code == 403
    for invalid in [dict(dpi=900), dict(language="../other"), dict(engine="remote")]:
        assert not web.post(API+"settings", json={**body, **invalid}).json()["ok"]
    assert web.post(API+"settings", json=body).json()["ok"]
    assert exhibit_settings.load(registry) == dict(engine="rules", language="off", dpi=216)
    row = registry.one("SELECT * FROM figures")
    full = web.get(f"/api/figure/{row['id']}.png?revision=" + body["revision"])
    assert full.status_code == 200
    pix = pymupdf.Pixmap(full.content)
    assert abs(pix.width - 3*(row["x1"]-row["x0"])) < 2
    before = tuple(row)
    preview = web.post(API+"preview", json=body).json()
    assert preview["ok"] and preview["items"][0][0]["label"] == "Fig. 1"
    assert tuple(registry.one("SELECT * FROM figures")) == before
    assert not web.post(API+"apply", json=dict(body, token="fake")).json()["ok"]
    apply = dict(body, token=preview["token"], items=[[], []])
    assert web.post(API+"apply", json=apply).json()["items"] == preview["items"]
    assert not web.post(API+"apply", json=apply).json()["ok"]
    assert registry.one("SELECT id FROM figures")[0] == before[0]


def test_manual_exhibits_persist_and_stale_preview_cannot_overwrite(review, registry):
    web, body, pdf = review
    token = web.post(API+"preview", json=body).json()["token"]

    def crop(**payload):
        data = dict(body, kind="t", label="Table 1", page=0, rect=[60, 80, 320, 490])
        data.update(payload)
        result = web.post(API+"crop", json=data).json()
        if result["ok"]:
            body["expected"] = result["expected"]
        return result

    stale = dict(body, token=token)
    assert not crop(add=True, label="<img>")["ok"]
    assert not crop(add=True, label="图1", kind="f")["ok"]
    assert not crop(add=True, page=-1)["ok"]
    assert not crop(add=True, rect=[0, 0, 3, 4])["ok"]
    assert crop(add=True, legend="Baseline")["ok"]
    assert not web.post(API+"apply", json=stale).json()["ok"]
    assert not crop(add=True, label="表 1")["ok"]
    assert not crop(append=True, segment=1)["ok"]
    assert crop(append=True, segment=1, page=1)["ok"]
    assert crop(segment=0, rect=[60, 135, 380, 420])["ok"]
    assert crop(kind="f", label="Fig. 2", add=True, page=1)["ok"]
    registry.execute("UPDATE figures SET explanation='old' WHERE label='Fig. 1'")
    assert crop(kind="f", label="Fig. 1", rect=[55, 92, 450, 420])["ok"]
    figures.sync(registry, 1, pdf, force=True)
    assert registry.one("SELECT COUNT(*) FROM figures")[0] == 2
    assert tuple(registry.one("SELECT x0,explanation FROM figures WHERE label='Fig. 1'")) == (55, None)
    parts = json.loads(registry.one("SELECT tables_json FROM paper_exhibits")[0])[0]["parts"]
    assert [p["page"] for p in parts] == [0, 1] and parts[0]["rect"][1] == 135
    assert not crop(label="Table 3")["ok"]
    assert not web.post(API+"crop", json={**body,"revision":"old"}).json()["ok"]
