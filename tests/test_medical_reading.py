"""An opt-in medical report must account for every submitted PDF crop."""
import json
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient

from papermap import figures, skills_runtime as skills
from papermap.evidence import document_revision
from papermap.web.app import create_app

from .test_pipeline import make_pipeline

SID = "medical-close-reading"


@pytest.fixture
def paper(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    folder = config.knowledge_dir / "papers" / "test"
    folder.mkdir(parents=True)
    card = folder / "test.md"
    card.write_text("private note")
    pdf = card.with_suffix(".pdf")
    with pymupdf.open() as doc:
        for i in (1, 2):
            page = doc.new_page()
            page.insert_text((50, 60), f"Page {i} " + "Trial. " * 15)
        doc.save(pdf)
    registry.execute("INSERT INTO papers(id,title,status,kb_path,created_at,updated_at) "
                     "VALUES (1,'Report','done','papers/test/test.md','now','now')")
    rev = document_revision(pdf)
    figures.ensure_schema(registry)
    registry.execute("INSERT INTO figures_state VALUES (1,?)", (rev,))
    registry.execute("INSERT INTO figures(id,paper_id,label,page,x0,y0,x1,y1,legend,explanation,created_at) "
                     "VALUES (1,1,'Fig. 1',0,10,10,400,200,'Survival','private comment','now')")
    table = dict(label="Table 1", legend="Adjusted models",
                 parts=[dict(page=p, rect=[20, 20, 410, 220]) for p in (0, 1)])
    registry.execute("INSERT INTO paper_exhibits VALUES (?,?,?,?)", (1, rev, figures.INDEX_VERSION, json.dumps([table])))
    calls = []
    answer = {k: dict(text=f"{k} <script> ![bad](https://example.com)", pages=[1, 2])
              for k in ("summary", "design", "results", "crosscheck", "bias", "reproduce", "gaps")}
    answer["evidence"] = [dict(image=i, observed=f"Read {i}", match="Check", page=2) for i in (1, 2, 3)]

    def chat(system, user, **kwargs):
        calls.append((system, user, kwargs))
        return SimpleNamespace(raw=json.dumps(answer), model="mock")

    monkeypatch.setattr(pipe.llm, "chat_text", chat)
    return SimpleNamespace(pipe=pipe, pdf=pdf, card=card, calls=calls, answer=answer, out=skills.output_path(card, SID),
                           run=lambda: pipe._job_skill({"paper_id": 1, "arg": SID}, lambda *_: None))


def test_joint_reading_is_opt_in_and_links_all_parts(paper, config, registry):
    found = skills.discover(config)
    assert found[SID].supported and found[SID].label == "医学图文精读"
    assert skills.default_skill_id(config, found) == "papermap-close-reading"
    old = skills.output_path(paper.card, skills.FALLBACK_DEFAULT)
    old.write_text("old report")
    paper.run()
    (system, user, args), = paper.calls
    assert args["purpose"] == "skill:" + SID and args["paper_id"] == 1
    assert len(args["images"]) == 3 and all(img.startswith(b"\x89PNG") for img in args["images"])
    assert "IPTW" in system and "Page 1" in user and "Page 2" in user and "private" not in user
    assert '"image": 3, "pdf_page": 2' in user
    report = paper.out.read_text("utf-8")
    assert "Read 3" in report and "/reader/1?page=2" in report and "Table 1" in report
    assert old.read_text() == "old report"
    web = TestClient(create_app(config, registry, paper.pipe), base_url="http://127.0.0.1:8765")
    html = web.get("/paper/1/panel").text
    assert "skill-medical-close-reading" in html and "/api/tables/1/0/1.png" in html
    assert 'src="https://example.com' not in html and 'href="https://example.com' not in html
    registry.execute("UPDATE figures SET x1=x1+1")
    stale = web.get("/paper/1/panel").text
    assert "原文或图表已变更" in stale and "/api/tables/1/0/1.png" not in stale


@pytest.mark.parametrize("problem", ["missing", "duplicate", "page", "invalid", "edit", "replaced", "new"])
def test_incomplete_or_stale_result_preserves_last_report(paper, registry, monkeypatch, problem):
    paper.out.write_text("keep")
    parts = paper.answer["evidence"]
    if problem == "missing":
        parts.pop()
    elif problem == "duplicate":
        parts[-1]["image"] = 1
    elif problem == "page":
        paper.answer["summary"]["pages"] = [3]
    elif problem == "invalid":
        parts[0]["page"] = True
    else:
        chat = paper.pipe.llm.chat_text

        def changed(*a, **kw):
            result = chat(*a, **kw)
            if problem == "edit":
                registry.execute("UPDATE figures SET legend='edited'")
            elif problem == "new":
                registry.execute("INSERT INTO figures(paper_id,label,page,x0,y0,x1,y1,legend,created_at) "
                                 "VALUES (1,'Fig. 2',1,10,10,400,200,'second','now')")
            else:
                paper.pdf.write_bytes(b"changed")
            return result

        monkeypatch.setattr(paper.pipe.llm, "chat_text", changed)
    with pytest.raises(ValueError):
        paper.run()
    assert paper.out.read_text() == "keep"


def test_never_falls_back_to_text_or_silently_omits_charts(paper, registry):
    registry.execute("DELETE FROM figures")
    registry.execute("UPDATE paper_exhibits SET tables_json='[]'")
    with pytest.raises(ValueError, match="图表"):
        paper.run()
    assert not paper.calls
    for i in range(13):
        registry.execute("INSERT INTO figures(paper_id,label,page,x0,y0,x1,y1,legend,created_at) "
                         "VALUES (1,?,0,10,10,400,200,'Data','now')", (f"Fig. {i+1}",))
    with pytest.raises(ValueError, match="12"):
        paper.run()
    assert not paper.calls and not paper.out.exists()


def test_warn_about_missing_caption_without_attaching_extra_pages(paper, monkeypatch):
    from papermap import medical_reading as med

    pages = ["Figure 1: Indexed\nTable 1 | Indexed\nFigure 2 shows results",
             "FIGURE 2: Missing figure\nFig. 2\nTable 2 is a text reference."]
    monkeypatch.setattr(med, "_pages", lambda *_: pages)
    paper.run()
    body = paper.out.read_text("utf-8")
    warning = next(line for line in body.splitlines() if "未附截图" in line)
    assert "FIGURE 2" in warning and "/reader/1?page=2" in warning
    assert "Table 2" not in warning and "Figure 1" not in warning and "Table 1" not in warning
    assert len(paper.calls[0][2]["images"]) == 3


def test_large_paper_uses_all_crops_in_one_request(paper, registry):
    for i in range(6):
        registry.execute("INSERT INTO figures(paper_id,label,page,x0,y0,x1,y1,legend,created_at) "
                         "VALUES (1,?,0,10,10,400,200,'Data','now')", (f"Fig. {i+2}",))
        paper.answer["evidence"].append(dict(image=i+4, observed="Read", match="Check", page=1))
    paper.run()
    assert len(paper.calls) == 1 and len(paper.calls[0][2]["images"]) == 9
    assert "E9 · Table 1 · PDF p.2" in paper.out.read_text("utf-8")


def test_recrop_during_preparation_stops_before_sending(paper, registry, monkeypatch):
    from papermap import medical_gallery as gallery

    prepare = gallery._inputs

    def changed(*args):
        prepared = prepare(*args)
        registry.execute("UPDATE figures SET y1=y1+1")
        return prepared

    monkeypatch.setattr(gallery, "_inputs", changed)
    with pytest.raises(ValueError, match="已变更"):
        paper.run()
    assert not paper.calls and not paper.out.exists()


def test_length_limit_fails_before_charging(paper, monkeypatch):
    from papermap import medical_reading as med

    monkeypatch.setattr(med, "MAX_PAPER_CHARS", 10)
    with pytest.raises(ValueError, match="20 万"):
        paper.run()
    assert not paper.calls and not paper.out.exists()


def test_panel_separates_skill_status_and_retry_history(paper, config, registry):
    web = TestClient(create_app(config, registry, paper.pipe), base_url="http://127.0.0.1:8765")

    def job(sid, state, msg):
        registry.execute("INSERT INTO jobs(kind,paper_id,arg,status,message,created_at,updated_at) "
                         "VALUES ('skill',1,?,?,?,'now','now')", (sid, state, msg))

    job(skills.FALLBACK_DEFAULT, "error", "old failure")
    job(SID, "done", "")
    assert "精读失败：old failure" in web.get("/paper/1/panel").text
    job(skills.FALLBACK_DEFAULT, "done", "")
    assert "old failure" not in web.get("/paper/1/panel").text
    job(SID, "error", "missing evidence")
    assert "医学图文精读失败：missing evidence" in web.get("/paper/1/panel").text
    assert len(registry.query("SELECT id FROM jobs WHERE status='error'")) == 2


def test_local_override_does_not_gain_image_access(paper, config):
    folder = config.data_dir / "skills" / SID
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("Read this.")
    paper.run()
    assert not paper.calls[0][2].get("images")
    assert "figures are not visible" in paper.calls[0][1]
