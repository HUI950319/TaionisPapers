"""Medical reading uses the existing vision client with synthetic data only."""

import base64

import pytest
from fastapi.testclient import TestClient

from papermap import figures, library
from papermap.web.app import create_app

from .test_figures import figure_pdf
from .test_pipeline import make_pipeline
from .test_web import _token


@pytest.fixture
def paper(config, registry, tmp_path, monkeypatch):
    pdf = figure_pdf(tmp_path / "study.pdf")
    pipe, comp = make_pipeline(config, registry)
    pipe.handle_path(pdf)
    monkeypatch.setattr(pipe, "pdf_for", lambda _: pdf)
    figures.sync(registry, 1, pdf)
    registry.execute("UPDATE figures SET label='Fig. S1', legend='Fig. S1. A, Kaplan-Meier. B, Forest plot.', "
                     "explanation='General reading' WHERE paper_id=1")
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    return pdf, client, comp


def medical_request(client):
    row, = client.get("/api/figures/1").json()
    return f"/api/figure/{row['id']}", {"csrf": _token(client), "mode": "medical",
                                       "revision": row["revision"], "reading_key": row["reading_key"]}


def test_opt_in_medical_reading_and_notes(config, registry, paper):
    _, client, comp = paper
    url, body = medical_request(client)
    gallery = client.get("/figures").text
    assert 'id="lb_reading_mode"' in gallery and 'value="medical"' in gallery
    assert not registry.query("SELECT * FROM llm_calls WHERE purpose='figure'")
    config.raw["output_language"] = "de"
    response = client.post(url + "/explain", json=body).json()
    assert response["ok"] and response["html"]
    prompt = comp.last_system
    for term in ("Kaplan-Meier", "number at risk", "forest plot", "interaction P", "HR", "CI",
                 "RCS", "competing", "nomogram", "flowchart", "supplement", "unknown", "German"):
        assert term.casefold() in prompt.casefold()
    text, image = comp.last_messages[-1]["content"]
    assert "Fig. S1" in text["text"] and "p.1" in text["text"] and "B, Forest plot" in text["text"]
    assert base64.b64decode(image["image_url"]["url"].split(",")[1]) == client.get(url + ".png").content
    row, = client.get("/api/figures/1").json()
    assert row["medical_html"] == response["html"] and "General reading" in row["explanation_html"]
    assert client.post(url + "/to-notes", json=body).json()["ok"]
    note = library.notes_path(config.knowledge_dir, registry.get_paper(1)["kb_path"]).read_text("utf-8")
    assert "Fig. S1 医学读图" in note and "p.1" in note and "General reading" not in note
    assert len(registry.query("SELECT * FROM llm_calls WHERE purpose='figure'")) == 1
    assert client.post(url + "/explain", json={"csrf": body["csrf"]}).json()["ok"]
    assert comp.last_system == figures.EXPLAIN
    assert client.get("/api/figures/1").json()[0]["medical_html"] == response["html"]


def test_stale_medical_reading_is_not_sent_or_copied(registry, paper):
    _, client, _ = paper
    url, body = medical_request(client)
    for invalid in (dict(mode="bad"), dict(reading_key=None), dict(revision="old")):
        assert not client.post(url + "/explain", json={**body, **invalid}).json()["ok"]
    assert not registry.query("SELECT * FROM llm_calls WHERE purpose='figure'")
    assert client.post(url + "/explain", json=body).json()["ok"]
    assert client.post(url + "/crop", json={**body, "page": 0, "rect": [42, 112, 312, 329]}).json()["ok"]
    row, = client.get("/api/figures/1").json()
    assert row["reading_key"] != body["reading_key"] and not row["medical_html"]
    for action in ("explain", "to-notes"):
        assert not client.post(url + "/" + action, json=body).json()["ok"]
    assert len(registry.query("SELECT * FROM llm_calls WHERE purpose='figure'")) == 1


@pytest.mark.parametrize("change", ["pdf", "removed", "crop", "legend"])
def test_change_while_model_is_running_discards_answer(registry, paper, change, tmp_path, monkeypatch):
    pdf, client, comp = paper
    url, body = medical_request(client)
    original = comp.create

    def respond(**kwargs):
        if change == "pdf":
            figure_pdf(tmp_path / "different.pdf", (1, 0, 0)).replace(pdf)
        elif change == "removed":
            pdf.rename(tmp_path / "moved.pdf")
        elif change == "crop":
            registry.execute("UPDATE figures SET x0=x0+1")
        else:
            registry.execute("UPDATE figures SET legend='Corrected legend'")
        return original(**kwargs)

    monkeypatch.setattr(comp, "create", respond)
    result = client.post(url + "/explain", json=body).json()
    assert not result["ok"] and result["message"] == figures.STALE_FIGURE
    assert not registry.query("SELECT * FROM medical_figure_readings")
