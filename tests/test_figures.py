from fastapi.testclient import TestClient

from papermap import figures as figmod
from papermap.web.app import create_app

from .conftest import BODY
from .test_pipeline import make_pipeline
from .test_web import _token


def figure_pdf(path, fill=(0.8, 0.9, 1)):
    import pymupdf
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_textbox(pymupdf.Rect(50, 40, 550, 70), "Spatial transcriptomics reveals fibroblast niches in liver cancer", fontsize=16)
    p.insert_textbox(pymupdf.Rect(50, 75, 550, 90), "https://doi.org/10.1234/demo.2024.001", fontsize=9)
    p.draw_rect(pymupdf.Rect(60, 120, 540, 400), color=(0, 0, 1), fill=fill)  # the "figure"
    p.insert_textbox(pymupdf.Rect(50, 410, 550, 470), "Fig. 1 | Spatial niches of fibroblasts. a, Visium map. b, Quantification.", fontsize=8)
    p.insert_textbox(pymupdf.Rect(50, 480, 550, 800), "Abstract " + BODY, fontsize=9)
    doc.save(path)
    return path


def test_split_figure_label_needs_a_nearby_caption_in_the_same_column(tmp_path):
    import pymupdf

    pdf = tmp_path / "split.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.draw_rect((60, 100, 440, 280), fill=(0.9, 0.9, 0.9))
        p.insert_text((60, 300), "FIGURE 1", fontsize=8)
        p.insert_text((315, 314), "Unrelated text in the other column.", fontsize=9)
        p.insert_text((60, 314), "Kaplan-Meier survival curves.", fontsize=9)
        p.insert_text((60, 430), "FIGURE 2", fontsize=8)
        p.insert_text((315, 444), "Only the opposite column has text.", fontsize=9)
        p.insert_text((60, 510), "Distant body text.", fontsize=9)
        doc.save(pdf)

    fig, = figmod.find(pdf)
    assert fig["label"] == "FIGURE 1"
    assert fig["legend"] == "FIGURE 1 Kaplan-Meier survival curves."
    assert fig["page"] == 0 and 280 <= fig["rect"][3] < 300
    assert "survival" in figmod.figure_types(fig["legend"])


def test_stacked_figures_do_not_include_the_previous_figure(tmp_path):
    import pymupdf

    pdf = tmp_path / "stacked.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        for n, y in [(1, 275), (2, 520)]:
            p.draw_rect((60, y - 170, 440, y - 30))
            p.insert_text((60, y), f"Figure {n}. Survival curves", fontsize=9)
        doc.save(pdf)
    first, second = figmod.find(pdf)
    assert first["rect"][3] < 275 < second["rect"][1] < 350
    assert second["page"] == 0 and second["rect"][3] > 490


def test_find_and_explain(config, registry, pdfs):
    pdf = figure_pdf(pdfs["paper"].parent / "fig.pdf")
    figs = figmod.find(pdf)
    assert [f["label"] for f in figs] == ["Fig. 1"] and figs[0]["rect"][3] <= 410 and "Visium map" in figs[0]["legend"]
    pipe, comp = make_pipeline(config, registry)
    pipe.handle_path(pdf)
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    lst = c.get("/api/figures/1").json()
    assert lst[0]["label"] == "Fig. 1"
    png = c.get(f"/api/figure/{lst[0]['id']}.png?scale=1")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    tok = _token(c)
    j = c.post(f"/api/figure/{lst[0]['id']}/explain", json={"csrf": tok}).json()
    assert j["ok"]
    sent = comp.last_messages[-1]["content"]
    assert isinstance(sent, list) and sent[1]["type"] == "image_url" and sent[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert c.post(f"/api/figure/{lst[0]['id']}/to-notes", json={"csrf": tok}).json()["ok"]
    from papermap import library
    assert "Fig. 1 讲解" in library.notes_path(config.knowledge_dir, registry.get_paper(1)["kb_path"]).read_text(encoding="utf-8")
    assert "Fig. 1" in c.get("/figures").text


def test_chat_uses_displayed_revision_and_preserves_existing_explanations(config, registry, tmp_path, monkeypatch):
    import os

    pdf = figure_pdf(tmp_path / "paper.pdf")
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdf)
    monkeypatch.setattr(pipe, "pdf_for", lambda _: pdf)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    figmod.sync(registry, 1, pdf)
    fig = registry.one("SELECT * FROM figures WHERE paper_id=1")
    registry.execute("UPDATE figures SET explanation='A saved explanation' WHERE id=?", (fig["id"],))
    st = pdf.stat()
    registry.execute("UPDATE figures_state SET signature=? WHERE paper_id=1", (f"{st.st_size}:{st.st_mtime}",))
    figure_url = f"/api/figure/{fig['id']}"
    first, = client.get("/api/figures/1").json()
    assert first["id"] == fig["id"] and "A saved explanation" in first["explanation_html"]
    params = {"revision": first["revision"]}
    first_png = client.get(figure_url + ".png", params=params)
    assert first_png.status_code == 200
    os.utime(pdf)
    assert client.get("/api/figures/1").json() == [first]

    # A different version can use the same figure label for different pixels.
    original = pdf.read_bytes()
    figure_pdf(tmp_path / "replacement.pdf", fill=(1, 0, 0)).replace(pdf)
    token = _token(client)
    assert client.get(figure_url + ".png", params=params).status_code == 409
    for suffix in ("/explain", "/to-notes"):
        response = client.post(figure_url + suffix, json={"csrf": token, **params})
        assert not response.json()["ok"] and response.json()["message"] == figmod.STALE_FIGURE
    second, = client.get("/api/figures/1").json()
    assert second["revision"] != first["revision"] and not second["explanation_html"]
    second_png = client.get(f"/api/figure/{second['id']}.png", params={"revision": second["revision"]})
    assert second_png.status_code == 200 and second_png.content != first_png.content
    assert second["id"] != first["id"]
    pdf.write_bytes(original)
    assert client.get("/api/figures/1").json() == [first]
    assert client.get(figure_url + ".png", params=params).content == first_png.content


def test_force_reindex_updates_cached_detections_and_keeps_explanations(config, registry, tmp_path, monkeypatch):
    pdf = figure_pdf(tmp_path / "paper.pdf")
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdf)
    monkeypatch.setattr(pipe, "pdf_for", lambda _: pdf)
    figmod.sync(registry, 1, pdf)
    original = registry.one("SELECT id,legend FROM figures WHERE paper_id=1")
    registry.execute("UPDATE figures SET legend='Old caption',explanation='Keep this' WHERE paper_id=1")
    assert figmod.sync(registry, 1, pdf) == 0
    pipe.reindex(1, force=True)
    row = registry.one("SELECT id,legend,explanation FROM figures WHERE paper_id=1")
    assert tuple(row) == (original["id"], original["legend"], "Keep this")


def test_vision_content_translation():
    from papermap.llm import _AnthropicClient, _GeminiClient, _ResponsesClient
    content = [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]
    turns = [{"role": "user", "content": content}]
    _, _, b = _ResponsesClient("https://x/v1", "k", 5).request("m", "", turns, 10, None, False, {})
    assert b["input"][0]["content"] == [{"type": "input_text", "text": "看图"}, {"type": "input_image", "image_url": "data:image/png;base64,QUJD"}]
    _, _, b = _AnthropicClient("https://x", "k", 5).request("m", "", turns, 10, None, False, {})
    assert b["messages"][0]["content"][1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    _, _, b = _GeminiClient("https://x", "k", 5).request("m", "", turns, 10, None, False, {})
    assert b["contents"][0]["parts"][1] == {"inline_data": {"mime_type": "image/png", "data": "QUJD"}}
