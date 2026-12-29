"""Offline version, evidence and Word-field round trips using synthetic source files."""
import io
import json
import zipfile
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from lxml import etree

from papermap import evidence, medical_manuscript as ms, medical_results, remote_web
from papermap import medical_manuscript_docx as word
from papermap.web.app import create_app

from .conftest import make_pdf
from .test_pipeline import make_pipeline
from .test_web import _token

API = "/api/medical-manuscript/"
QUOTE = "The hazard ratio was 0.82 (95% CI 0.71 to 0.96)."
FIELD = ' ADDIN ZOTERO_ITEM CSL_CITATION {"citationID":"fixture","citationItems":[{"id":15}]} '


@pytest.fixture
def desk(config, registry, tmp_path):
    pdf = make_pdf(tmp_path / "sample.pdf", ["Methods section", QUOTE])
    pid = registry.create_paper(title="Evidence <A>", status="done", doi="10.1234/sample")
    rev = evidence.document_revision(pdf)
    registry.upsert_file(rev, str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, pid)
    result = {"page": 2, "quote": QUOTE, "endpoint": "OS", "revision": rev, "confirmed": True}
    rid = medical_results.save(registry, pid, pdf, result, lambda: None)["id"]
    medical_results.save(registry, pid, pdf, {**result, "confirmed": False}, lambda: None)
    pipe, mock = make_pipeline(config, registry)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    return SimpleNamespace(client=client, registry=registry, config=config, tmp_path=tmp_path,
                           pid=pid, rid=str(rid), pipe=pipe, mock=mock, csrf=_token(client), pdf=pdf)


def draft(desk):
    ref = ms.sources(desk.config, desk.registry, [desk.pid])[desk.rid]
    section = "Reported 0.82 [[R" + desk.rid + "]]"
    return {"draft": 0, "version": 0, "csrf": desk.csrf, "title": "Test <draft>",
            "sections": dict(dict.fromkeys(ms.SECTIONS, ""), discussion=section),
            "stamps": {desk.rid: ref["stamp"]},
            "reviews": {"discussion-0-" + desk.rid: {"vote": "supports", "line": section, "stamp": ref["stamp"]}}}


def test_entry_is_read_only_local_and_escaped(desk):
    c = desk.client
    assert c.get("/medical-manuscript").status_code == 200
    page = c.get(f"/medical-manuscript?ids={desk.pid}&results={desk.rid}")
    assert page.status_code == 200 and "Evidence &lt;A&gt;" in page.text
    assert "Evidence <A>" not in page.text and f"/reader/{desk.pid}?page=2" in page.text
    assert 'data-rid="2"' not in page.text
    assert c.get("/medical-manuscript?ids=-1").status_code == 400
    assert c.post(API+"save", json={}).status_code == 403
    assert c.post(API+"import", files={"file": ("x.docx", b"x")}).status_code == 403
    assert not desk.registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_manuscript_versions'")
    assert not desk.mock.calls


def test_save_restore_edit_conflict_and_recheck(desk):
    c = desk.client
    body = draft(desk)
    res = c.post(API+"save", json=body)
    assert res.json() == {"ok": True, "draft": 1, "version": 1}
    assert "Test &lt;draft&gt;" in c.get("/medical-manuscript?draft=1").text
    assert ms.load(desk.registry, 1)["reviews"]["discussion-0-1"]["vote"] == "supports"
    body.update(draft=1, version=1)
    body["sections"]["discussion"] = "Changed wording [[R1]]"
    assert c.post(API+"save", json=body).status_code == 400
    body["reviews"] = {}
    assert c.post(API+"save", json=body).json()["version"] == 2
    assert c.post(API+"save", json=body).status_code == 409
    assert c.post(API+"restore", json={**body, "version": 2, "restore": 1}).json()["version"] == 3
    assert ms.load(desk.registry, 1)["sections"] == ms.load(desk.registry, 1, 1)["sections"]
    download = c.get("/medical-manuscript/1/3.docx")
    assert download.status_code == 200
    assert word.read(download.content)[0]["discussion"] == "Reported 0.82 [[R1]]"
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        doc = archive.read("word/document.xml").decode()
        assert QUOTE in doc and "ADDIN ZOTERO" not in doc
    desk.registry.execute("UPDATE medical_results SET version=version+1 WHERE id=1")
    view = ms.view(desk.config, desk.registry, 1, [desk.pid], [])
    assert not view["initial"]["refs"]["1"]["available"] and view["choices"]["1"]["available"]
    assert c.get("/medical-manuscript/1/3.docx").status_code == 409
    desk.pdf.unlink()
    assert not ms.sources(desk.config, desk.registry, [desk.pid])["1"]["available"]
    assert c.post(API+"save", json=draft(desk)).status_code == 409


def test_ai_requires_click_and_never_saves_on_preview(desk, monkeypatch):
    c = desk.client
    assert c.post(API+"save", json=draft(desk)).json()["ok"]
    req = {"csrf": desk.csrf, "draft": 1, "version": 1, "section": "discussion"}
    calls = []

    def fake(prompt, text, validate, purpose, max_tokens):
        calls.append((json.loads(text), purpose))
        assert QUOTE not in text
        assert validate({"text": "Changed 1.2 [[R1]]"})
        assert validate({"text": "Changed 0.82 [[R2]]"})
        assert not validate({"text": "Observed 0.82 [[R1]]"})
        return SimpleNamespace(data={"text": "Observed 0.82 [[R1]]"}, model="fake", cost_usd=0)

    monkeypatch.setattr(desk.pipe.llm, "chat_json", fake)
    assert c.post(API+"revise", json=req).status_code == 400 and not calls
    result = c.post(API+"revise", json={**req, "confirm": True}).json()
    assert result["ok"] and result["changes"][0][0] == "replace" and len(calls) == 1
    assert ms.load(desk.registry, 1)["version"] == 1
    assert ms.load(desk.registry, 1)["sections"]["discussion"].startswith("Reported")
    desk.registry.execute("UPDATE medical_results SET quote='wrong quote' WHERE id=1")
    assert c.post(API+"revise", json={**req, "confirm": True}).status_code == 409
    assert len(calls) == 1


def _run(p, key, text=""):
    node = OxmlElement("w:instrText" if text else "w:fldChar")
    if text:
        node.text = text
    else:
        node.set(qn("w:fldCharType"), key)
    p.add_run()._r.append(node)


def _docx(code=FIELD):
    doc = Document()
    doc.add_heading("Introduction", 1)
    p = doc.add_paragraph("First ")
    _run(p, "begin")
    _run(p, "", code[:23])
    _run(p, "", code[23:])
    _run(p, "separate")
    p.add_run("(Smith, 2020)")
    _run(p, "end")
    p.add_run(" sentence.")
    doc.add_heading("Discussion", 1)
    p = doc.add_paragraph("Discuss ")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), FIELD.replace("fixture", "second"))
    p._p.append(field)
    p = doc.add_paragraph()
    _run(p, "begin")
    _run(p, "", ' ADDIN ZOTERO_BIBL {"uncited":[],"omitted":[]} CSL_BIBLIOGRAPHY ')
    _run(p, "separate")
    p.add_run("Bibliography A")
    p = doc.add_paragraph("Bibliography B")
    _run(p, "end")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def test_word_existing_citation_fields_roundtrip(desk):
    c = desk.client
    source = _docx()
    res = c.post(API+"import", data={"csrf": desk.csrf}, files={"file": ("Study.docx", source)})
    assert res.json() == {"ok": True, "draft": 1, "version": 1}
    state = ms.load(desk.registry, 1)
    assert state["sections"]["introduction"] == "First [[Z1]] sentence."
    assert state["bibliography"] and state["zotero"]["[[Z1]]"] == "(Smith, 2020)"
    state["csrf"] = desk.csrf
    state["sections"]["introduction"] = "Removed."
    assert c.post(API+"save", json=state).status_code == 400
    state["sections"]["introduction"] = "Revised [[Z1]] sentence."
    state["sections"]["discussion"] = "New text [[Z2]]"
    assert c.post(API+"save", json=state).json()["version"] == 2
    reply = c.get("/medical-manuscript/1/2.docx")
    assert reply.status_code == 200
    sections, fields, bib = word.read(reply.content)
    assert sections == state["sections"] and fields == state["zotero"] and bib

    def codes(data):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = etree.fromstring(z.read("word/document.xml"))
            assert b"Bibliography B" in z.read("word/document.xml")
            return ([n.text for n in xml.iter(qn("w:instrText"))],
                    [n.get(qn("w:instr")) for n in xml.iter(qn("w:fldSimple"))],
                    [n.get(qn("w:fldCharType")) for n in xml.iter(qn("w:fldChar"))])

    assert codes(reply.content) == codes(source)
    assert not desk.mock.calls


@pytest.mark.parametrize("data", [b"bad", _docx(" HYPERLINK https://example.org/ "),
                                  _docx(" ADDIN ZOTERO_ITEM CSL_CITATION {}")])
def test_reject_invalid_or_unsupported_word(data):
    with pytest.raises(ValueError, match=word.UNSAFE):
        word.read(data)


def test_remote_and_stale_import_require_explicit_rebinding(desk):
    c = desk.client
    body = draft(desk)
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert c.get("/medical-manuscript", headers=remote).status_code == 403
    assert c.post(API+"save", json=body, headers=remote).status_code == 403
    assert c.post(API+"save", json=body).json()["ok"]
    assert c.get("/medical-manuscript/1/1.docx", headers=remote).status_code == 403
    data = c.get("/medical-manuscript/1/1.docx").content
    imported = c.post(API+"import", data={"csrf": desk.csrf}, files={"file": ("Other.docx", data)}).json()
    assert imported["draft"] == 2 and imported["version"] == 1
    state = ms.load(desk.registry, 2)
    assert not state["refs"][desk.rid]["available"] and not state["reviews"]
    assert c.get("/medical-manuscript/2/1.docx").status_code == 409
    req = {"draft": 2, "version": 1, "title": "Imported", "sections": state["sections"],
           "csrf": desk.csrf, "stamps": body["stamps"]}
    assert c.post(API+"save", json=req).json()["version"] == 2
    assert c.get("/medical-manuscript/2/2.docx").status_code == 200


@pytest.mark.parametrize("labels", [
    ("Introduction", "Method", "Results", "Discussion"),
    ("Einleitung", "Methode", "Ergebnisse", "Diskussion"),
    ("引言", "方法", "結果", "討論"),
])
def test_all_imrad_sections_survive_export(labels):
    sections = dict(zip(word.SECTIONS, ("Abstract content", "One\nTwo", "Three", "Four", "Five")))
    payload = word.write(None, "Discussion", sections, dict(zip(word.SECTIONS[1:], labels)), [])
    result, zotero, bibliography = word.read(payload)
    assert result == dict(sections, front="Discussion\nAbstract content")
    assert zotero == {} and not bibliography


def test_model_accept_is_new_version_and_restore_recovers_verdict(desk):
    request = draft(desk)
    c = desk.client
    assert c.post(API+"save", json=request).json()["ok"]
    request.update(draft=1, version=1, reviews={}, revision=True)
    request["sections"]["discussion"] = "Observed 0.82 [[R1]]"
    assert c.post(API+"save", json=request).json()["version"] == 2
    assert ms.load(desk.registry, 1)["reviews"] == {}
    assert c.post(API+"restore", json={**request, "version": 2, "restore": 1}).json()["version"] == 3
    assert ms.load(desk.registry, 1)["reviews"]["discussion-0-1"]["vote"] == "supports"
    assert not desk.mock.calls
