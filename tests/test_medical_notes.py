"""Saved-version Obsidian handoff, offline Zotero selection and source boundaries."""
import io
from zipfile import ZipFile

from papermap import medical_results, remote_web
from .test_medical_manuscript import API, QUOTE, _docx, desk, draft  # noqa: F401


def test_export_links_back_to_verified_quotes_and_deduplicates(desk):
    web = desk.client
    body = draft(desk)
    body["sections"]["results"] = "Effect [[R1]] <b> ![x](file:///tmp) [[R1]]"
    assert web.post(API+"save", json=body).json()["version"] == 1
    body2 = dict(body, draft=1, version=1, title="Second version")
    assert web.post(API+"save", json=body2).json()["version"] == 2
    url = "/medical-manuscript/1/1.zip"
    assert web.get(url, headers={remote_web.HEADER: remote_web.SECRET}).status_code == 403
    res = web.get(url)
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    with ZipFile(io.BytesIO(res.content)) as z:
        assert set(z.namelist()) == {"manuscript.md","evidence/R1.md","zotero.ris"}
        draft_md = z.read("manuscript.md").decode()
        assert "Second version" not in draft_md and draft_md.count("[R1](evidence/R1.md)") == 3
        assert "<b>" not in draft_md and "![x](file:" not in draft_md
        note = z.read("evidence/R1.md").decode()
        assert "0.82" in note and "PDF 2" in note and "支持" in note and "待核对" in note
        assert "../manuscript.md" in note
        ris = z.read("zotero.ris").decode()
        assert ris.count("TY  -") == 1 and "10.1234/sample" in ris
    page = web.get("/medical-manuscript?draft=1").text
    assert "/medical-manuscript/1/2.zip" in page and "ms-zotero" in page and "ms-section" in page
    desk.registry.execute("UPDATE medical_results SET version=version+1 WHERE id=1")
    assert web.get(url).status_code == 409
    assert not desk.mock.calls


def test_two_results_same_paper_keep_both_source_notes(desk):
    from papermap import medical_manuscript as ms
    body = draft(desk)
    result = {"page": 2, "quote": QUOTE, "endpoint": "DSS",
              "revision": ms.sources(desk.config,desk.registry,[desk.pid])["1"]["revision"],"confirmed": True}
    rid = str(medical_results.save(desk.registry,desk.pid,desk.pdf,result,lambda: None)["id"])
    body["sections"]["introduction"] = f"Further evidence [[R{rid}]]"
    body["stamps"][rid] = ms.sources(desk.config,desk.registry,[desk.pid])[rid]["stamp"]
    assert desk.client.post(API+"save", json=body).json()["version"] == 1
    with ZipFile(io.BytesIO(desk.client.get("/medical-manuscript/1/1.zip").content)) as z:
        ris = z.read("zotero.ris").decode()
        assert ris.count("TY  -") == 1 and "R1" in ris and "R"+rid in ris
        assert "evidence/R1.md" in z.namelist() and f"evidence/R{rid}.md" in z.namelist()


def test_imported_zotero_text_does_not_mint_new_references(desk):
    web = desk.client
    assert web.post(API+"import", data={"csrf":desk.csrf}, files={"file":("Study.docx", _docx())}).json()["ok"]
    with ZipFile(io.BytesIO(web.get("/medical-manuscript/1/1.zip").content)) as z:
        assert z.namelist() == ["manuscript.md"]
        text = z.read("manuscript.md").decode()
        assert "Smith, 2020" in text and "ADDIN ZOTERO" not in text
    assert web.get("/medical-manuscript/1/0.zip").status_code == 400
    assert web.get("/medical-manuscript/1/999.zip").status_code == 409
