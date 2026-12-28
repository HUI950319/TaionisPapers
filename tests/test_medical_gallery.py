"""Only revision-checked, user-selected PDF crops may reach the vision model."""
import json
import re
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from papermap import figures, medical_gallery as med, remote_web
from papermap.evidence import document_revision
from papermap.web.app import create_app

from .test_pipeline import make_pipeline
from .test_web import _token


@pytest.mark.parametrize("caption,expected", [
    ("Selected baseline characteristics before and after IPTW", {"baseline", "iptw"}),
    ("Multivariable Cox regression after propensity score matching", {"cox", "psm"}),
    ("累积发生率与竞争风险分析", {"incidence", "competing"}),
    ("Subgroup analyses by treatment", {"subgroup"}),
    ("P for interaction, restricted cubic spline", {"interaction", "rcs"}),
    ("列线图和校准曲线", {"prediction", "roc"}),
    ("IPTW-adjusted Kaplan–Meier survival curves", {"survival", "iptw"}),
    ("Forest plot of hazard ratios by subgroup", {"forest", "subgroup"}),
    ("Raw microscopy", {"other"}),
])
def test_clinical_filters(caption, expected):
    assert set(med.categories(caption)) == expected


def test_estimate_names_are_not_plot_types():
    assert "survival" not in figures.figure_types("Forest plot of hazard ratios")
    assert "forest" not in figures.figure_types("Odds ratio, CI")
    assert "survival" in figures.figure_types("图 1 生存曲线")
    assert "forest" in figures.figure_types("图 2 森林图")
    assert "forest" not in med.categories("Forest plot", [])


@pytest.fixture
def dataset(config, registry, tmp_path, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    figures.ensure_schema(registry)
    paths = {}
    for pid in (1, 2):
        path = tmp_path / f"{pid}.pdf"
        with pymupdf.open() as doc:
            for page in (1, 2):
                doc.new_page().insert_text((70, 70), f"Study {pid} Page {page}")
            doc.save(path)
        paths[pid] = path
        rev = document_revision(path)
        registry.execute("INSERT INTO papers(id,title,first_author,year,status,created_at,updated_at)"
                         " VALUES(?,?,?,2023,'done','now','now')", (pid, f"Study {pid}", f"Author{pid}"))
        registry.execute("INSERT INTO figures_state VALUES (?,?)", (pid, rev))
        registry.execute("INSERT INTO figures(id,paper_id,label,page,x0,y0,x1,y1,legend,created_at) "
                         "VALUES (?,?,'Fig. 1',0,10,10,350,230,'Forest plot of hazard ratios by subgroup','now')",
                         (pid, pid))
        table = dict(label="Table 1", legend="Baseline characteristics after IPTW",
                     parts=[dict(page=p, rect=[30, 40, 280, 170]) for p in (0, 1)])
        registry.execute("INSERT INTO paper_exhibits VALUES (?,?,?,?)",
                         (pid, rev, figures.INDEX_VERSION, json.dumps([table])))
    monkeypatch.setattr(pipe, "pdf_for", paths.get)
    calls = []
    answer = dict(findings=[dict(source=i, text=f"Finding {i}") for i in (1, 2)],
                  synthesis=dict(sources=[1, 2], text="Synthesis <script>unsafe()</script>"),
                  limits=dict(sources=[2], text="Check the endpoint."))
    def chat(system, user, **kwargs):
        calls.append((system, json.loads(user), kwargs))
        return SimpleNamespace(raw=json.dumps(answer), model="mock")
    monkeypatch.setattr(pipe.llm, "chat_text", chat)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = client.get("/gallery")
    refs = re.findall(r'checkbox" value="([ft]:[^"]+)"', page.text)
    assert len(refs) == 4
    return SimpleNamespace(client=client, refs=refs, answer=answer, calls=calls, paths=paths, pipe=pipe)


def preview(d, indices):
    items = [d.refs[i] for i in indices]
    page = d.client.get("/gallery/compare", params={"item": items})
    assert page.status_code == 200 and not page.context.get("problem")
    return page, dict(items=items, csrf=_token(d.client), source_key=page.context["source_key"])


def test_cross_paper_preview_does_not_send_images_and_saved_view_reuses_result(dataset, registry):
    d = dataset
    assert d.client.get("/gallery?category=forest").text.count('class="fig-card"') == 2
    assert 'class="tbl-card"' not in d.client.get("/gallery?category=subgroup").text
    assert d.client.get("/gallery?category=baseline&tab=tables").text.count('class="tbl-card"') == 2
    page, body = preview(d, [1, 3])
    assert page.context["cross"] and page.text.count('class="gal-image"') == 4 and not d.calls
    response = d.client.post("/api/gallery/read", json=body).json()
    assert response["ok"] and len(d.calls) == 1
    prompt, manifest, options = d.calls[0]
    assert "across papers" in prompt and "interaction" in prompt
    assert len(options["images"]) == 4 and all(png.startswith(b"\x89PNG") for png in options["images"])
    assert [e["image"] for e in manifest[1]["images"]] == [3, 4]
    assert manifest[0]["paper"] != manifest[1]["paper"] and "pdf" not in manifest[0]
    assert d.client.post("/api/gallery/read", json=body).json() == response and len(d.calls) == 1
    url = "/gallery/compare?reading=" + str(response["id"])
    saved = d.client.get(url).text
    assert "Finding 1" in saved and 'href="#source-2"' in saved and "<script>unsafe()" not in saved
    assert url in d.client.get("/gallery").text
    registry.execute("UPDATE papers SET title='Correction' WHERE id=1")
    assert "Finding 1" not in d.client.get(url).text
    assert not d.client.post("/api/gallery/read", json=body).json()["ok"] and len(d.calls) == 1


def test_single_paper_and_stale_sources(dataset, registry):
    d = dataset
    page, body = preview(d, [0, 1])
    assert not page.context["cross"]
    assert d.client.post("/api/gallery/read", json=body).json()["ok"]
    assert d.calls[0][2]["paper_id"] == 2 and len(d.calls[0][2]["images"]) == 3
    registry.execute("UPDATE figures SET x0=x0+1 WHERE paper_id=2")
    assert not d.client.post("/api/gallery/read", json=body).json()["ok"]
    _, body = preview(d, [1, 3])
    registry.execute("UPDATE paper_exhibits SET tables_json='[]' WHERE paper_id=2")
    assert not d.client.post("/api/gallery/read", json=body).json()["ok"]
    assert len(d.calls) == 1


def test_changed_while_generating_is_not_saved(dataset, registry, monkeypatch):
    d = dataset
    _, body = preview(d, [0, 2])
    original = d.pipe.llm.chat_text
    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        registry.execute("UPDATE figures SET legend='New caption' WHERE id=1")
        return result
    monkeypatch.setattr(d.pipe.llm, "chat_text", changed)
    assert not d.client.post("/api/gallery/read", json=body).json()["ok"]
    assert len(d.calls) == 1 and med.recent(registry) == []


def test_invalid_requests_never_use_the_model(dataset):
    d = dataset
    _, body = preview(d, [1, 3])
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert d.client.get("/gallery/compare", headers=remote).status_code == 403
    assert d.client.post("/api/gallery/read", headers=remote, json=body).status_code == 403
    assert d.client.post("/api/gallery/read", json={}).status_code == 403
    for refs in ([], [d.refs[0]], d.refs*2, d.refs[:1]*2, ["../private.pdf", d.refs[0]], [None, 1]):
        assert not d.client.post("/api/gallery/read", json=dict(body, items=refs)).json()["ok"]
    d.paths[1].write_bytes(b"changed")
    assert not d.client.post("/api/gallery/read", json=body).json()["ok"]
    assert not d.calls


def test_out_of_range_or_missing_source_ids_are_not_saved(dataset, registry):
    d = dataset
    _, body = preview(d, [0, 2])
    for ids in ([1, 3], [1], [1, 1], [True, 2]):
        d.answer["synthesis"]["sources"] = ids
        assert not d.client.post("/api/gallery/read", json=body).json()["ok"]
    assert med.recent(registry) == []
