"""Local-only marks and Office downloads, using the same sources as the comparison page."""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from pptx import Presentation
import pytest

from papermap import remote_web
from .test_medical_gallery import dataset, preview
from .test_web import _token


def test_personal_marks_are_independent_and_revision_bound(dataset, registry):
    d = dataset
    url = "/api/gallery/mark"
    body = dict(csrf=_token(d.client), item=d.refs[0])
    post = lambda **patch: d.client.post(url, json={**body, **patch}).json()
    assert post(favorite=True)["favorite"]
    assert post(note="改善平衡 <检查>", previous="")["favorite"]
    assert not post(note="overwrite", previous="")["ok"]
    assert post(item=d.refs[1], favorite=True)["favorite"]
    assert post(item=d.refs[1], note="continued", previous="")["ok"]
    page = d.client.get("/gallery?tab=favorites&view=list").text
    assert page.count('class="gal-item"') == 2 and "<检查>" not in page
    assert d.client.get("/gallery?tab=annotated&category=baseline").text.count('class="gal-item"') == 1
    assert not registry.query("SELECT * FROM figure_refs")
    assert not post(favorite=False)["favorite"]
    assert post(note="", previous="改善平衡 <检查>")["ok"]
    assert d.client.get("/gallery?tab=annotated").text.count('class="gal-item"') == 1
    registry.execute("UPDATE figures SET x1=x1-1")
    assert not post(favorite=True)["ok"]
    registry.execute("UPDATE figures_state SET signature='another-pdf'")
    assert 'class="gal-item"' not in d.client.get("/gallery?tab=favorites").text
    assert not d.calls


@pytest.mark.parametrize("fmt", ["docx", "pptx"])
def test_exports_include_continuations_saved_answer_and_optional_notes(dataset, fmt):
    d = dataset
    _, body = preview(d, [1, 2])
    rid = d.client.post("/api/gallery/read", json=body).json()["id"]
    note = "手写批注 & <原文>\n第二行"
    assert d.client.post("/api/gallery/mark", json=dict(item=d.refs[1], csrf=body["csrf"],
                                                         note=note, previous="")).json()["ok"]
    args = dict(body, reading=rid)
    info = d.client.post("/api/gallery/export/preview", json=args).json()
    assert info["joint"] and info["notes"] == 1
    for include in (True, False):
        res = d.client.post("/api/gallery/export/" + fmt,
                            json=dict(args, version=info["version"], notes=include))
        assert res.status_code == 200 and "attachment" in res.headers["content-disposition"]
        assert res.headers["cache-control"] == "private, no-store"
        with ZipFile(BytesIO(res.content)) as z:
            assert z.testzip() is None
            assert sum("/media/" in p for p in z.namelist()) == 3
        if fmt == "docx":
            doc = Document(BytesIO(res.content))
            text = "\n".join(p.text for p in doc.paragraphs)
            assert len(doc.inline_shapes) == 3
        else:
            deck = Presentation(BytesIO(res.content))
            text = "\n".join(s.text for page in deck.slides for s in page.shapes if s.has_text_frame)
            assert sum(s.shape_type == 13 for page in deck.slides for s in page.shapes) == 3
        for fragment in ("Synthesis <script>unsafe()</script>", "Finding 1", "Finding 2", "Check the endpoint.",
                         "Study 1", "Study 2", "Table 1", "Fig. 1", "[2]"):
            assert fragment in text
        assert ("手写批注 & <原文>" in text) == include
    assert len(d.calls) == 1


def test_exports_reject_stale_and_unrelated_readings_and_work_with_one_item(dataset, registry):
    d = dataset
    _, body = preview(d, [0, 1])
    rid = d.client.post("/api/gallery/read", json=body).json()["id"]
    url = "/api/gallery/export/"
    post = lambda fmt, **patch: d.client.post(url + fmt, json=dict(csrf=body["csrf"], **patch))
    assert not post("preview", reading=rid, items=d.refs[2:]).json()["ok"]
    single = dict(items=d.refs[:1])
    info = post("preview", **single).json()
    assert not info["joint"] and info["ok"]
    assert post("docx", **single, version=info["version"]).content.startswith(b"PK")
    assert not post("pptx", **single, version="fake").json()["ok"]
    assert not post("preview", items=[d.refs[0]]*2).json()["ok"]
    registry.execute("UPDATE papers SET title='Edited' WHERE id=2")
    assert not post("pptx", **single, version=info["version"]).json()["ok"]
    assert not post("preview", reading=rid, items=body["items"]).json()["ok"]
    assert len(d.calls) == 1


def test_marks_and_office_endpoints_are_local_and_csrf_checked(dataset):
    client = dataset.client
    for path in ("mark", "export/preview", "export/pptx", "export/docx"):
        url = "/api/gallery/" + path
        assert client.post(url, json={}).status_code == 403
        assert client.post(url, headers={remote_web.HEADER: remote_web.SECRET},
                           json={"csrf": _token(client)}).status_code == 403
    for patch in ({"favorite": 1}, {"note": "a" * 4001, "previous": ""}, {"favorite": True, "note": "x"},
                  {"note": "x"}, {"previous": ""}):
        body = dict(csrf=_token(client), item=dataset.refs[0], **patch)
        assert not client.post("/api/gallery/mark", json=body).json()["ok"]



def test_single_medical_reading_and_private_note_rechecked_during_export(dataset, registry, monkeypatch):
    from papermap import gallery_export

    d = dataset
    ref = d.refs[0]
    _, pid, fid, key = ref.split(":")
    registry.execute("INSERT INTO medical_figure_readings VALUES (?,?,?,?,?)",
                     (pid, fid, key, "Matched medical reading", "vision"))
    args = dict(csrf=_token(d.client), items=[ref])
    url = "/api/gallery/export/"
    info = d.client.post(url + "preview", json=args).json()
    assert info["findings"] == 1
    args.update(version=info["version"], notes=True)
    result = d.client.post(url + "docx", json=args)
    assert any(p.text == "Matched medical reading" for p in Document(BytesIO(result.content)).paragraphs)
    original = gallery_export.word

    def change(view, tr):
        doc = original(view, tr)
        registry.execute("UPDATE medical_figure_readings SET source_key='obsolete'")
        return doc

    monkeypatch.setattr(gallery_export, "word", change)
    assert not d.client.post(url + "docx", json=args).json()["ok"]
    assert d.client.post(url + "preview", json=args).json()["findings"] == 0
    assert not d.calls


def test_long_notes_survive_pagination_and_do_not_go_to_the_model(dataset):
    d = dataset
    _, args = preview(d, [0, 1])
    ref = d.refs[0]
    url = "/api/gallery/export/"
    old = d.client.post(url + "preview", json=args).json()
    note = "私有批注" * 999 + "最后一行"
    mark = dict(csrf=args["csrf"], item=ref, previous="", note=note)
    assert d.client.post("/api/gallery/mark", json=mark).json()["ok"]
    assert not d.client.post(url + "docx", json=dict(args, version=old["version"], notes=True)).json()["ok"]
    assert d.client.post("/api/gallery/read", json=args).json()["ok"]
    assert "私有批注" not in str(d.calls[0][:2])
    info = d.client.post(url + "preview", json=args).json()
    download = d.client.post(url + "pptx", json=dict(args, version=info["version"], notes=True))
    deck = Presentation(BytesIO(download.content))
    text = "\n".join(s.text for slide in deck.slides for s in slide.shapes if s.has_text_frame)
    assert len(deck.slides) > 5 and "最后一行" in text
    chunks = [s.text for slide in deck.slides for s in slide.shapes
              if s.has_text_frame and set(s.text) <= set(note)]
    assert "".join(chunks) == note
    assert all(s.top + s.height <= deck.slide_height and s.left + s.width <= deck.slide_width
               for slide in deck.slides for s in slide.shapes)
    assert len(d.calls) == 1
