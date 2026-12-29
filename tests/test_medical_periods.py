"""Medical digests. No publisher queries or model calls."""
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from papermap import evidence, gaps, medical_brief as brief, query, search, tracking
from papermap.web.app import create_app

from .test_medical_brief import paper
from .test_pipeline import make_pipeline
from .test_web import _token


def stamp(day):
    return datetime.fromisoformat(day + "T13:00:00").astimezone(timezone.utc).isoformat(timespec="seconds")


@pytest.mark.parametrize("period,first,last,previous,following", [
    ("2024-02-29", "2024-02-29", "2024-02-29", "2024-02-28", "2024-03-01"),
    ("2025-W01", "2024-12-30", "2025-01-05", "2024-W52", "2025-W02"),
    ("2024-02", "2024-02-01", "2024-02-29", "2024-01", "2024-03"),
    ("2025-Q1", "2025-01-01", "2025-03-31", "2024-Q4", "2025-Q2"),
    ("2024", "2024-01-01", "2024-12-31", "2023", "2025"),
    ("2025-Q2", "2025-04-01", "2025-04-03", "2025-Q1", ""),
])
def test_period_boundaries(config, registry, period, first, last, previous, following):
    data = brief.build(config, registry, period, today=date(2025, 4, 3))
    assert (data["start"], data["end"], data["previous"], data["following"]) == (first, last, previous, following)
    assert data["comparison"]["total"] == 0
    assert data["period"] == period


def test_periods_are_local_and_archives_are_stable(config, registry, monkeypatch):
    tracking.ensure_schema(registry)
    pipe, _ = make_pipeline(config, registry)
    for day in ("2024-01-29", "2024-01-31", "2024-02-01", "2024-03-01"):
        registry.execute("INSERT INTO track_candidates(title,title_key,created_at,updated_at) VALUES(?,?,?,?)",
                         (day, day, stamp(day), stamp(day)))
    monkeypatch.setattr(brief, "start_check", lambda *_: pytest.fail("network"))
    data = brief.build(config, registry, "2024-02")
    assert data["total"] == 1 and data["comparison"]["total"] == 2
    with TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765") as c:
        for key in ("2024-02-31", "2024-Q0", "2024-Q5", "202412", "2999", "2024-03-01%20"):
            assert c.get("/medical-brief?period="+key).status_code == 400
        assert "医学月报" in c.get("/medical-brief?period=2024-02").text
        assert "医学季报" in c.get("/medical-brief.md?period=2024-Q1").text
        body = {"csrf": _token(c), "period": "2024-02"}
        post = "/api/medical-brief/archive"
        assert c.post(post, json=body).json()["id"] == c.post(post, json=body).json()["id"]
        assert len(brief.archives(registry)) == 1


def test_comparison_not_from_scores_or_stale_pdf(config, registry, monkeypatch, tmp_path):
    search.ensure_schema(registry)
    q = evidence.create_question(registry, "Clinical endpoint")
    gid = gaps.add_gap(registry, q, "Is follow-up comparable?")
    registry.execute("UPDATE question_gaps SET created_at=? WHERE id=?", (stamp("2024-03-01"), gid))
    files = {}
    for idx, (day,stance) in enumerate([("2024-02-20","supports"), ("2024-03-01","opposes")]):
        pid = paper(registry, doi=f"10.1234/{idx}", title=f"Paper {idx}")
        f = tmp_path / f"{pid}.pdf"
        f.write_bytes(b"first" + bytes([idx]))
        files[pid] = f
        quote = f"Original result excerpt number {idx}"
        registry.execute("""INSERT INTO evidence_entries(question_id,paper_id,page,revision,rects_json,quote,
            source,stance,note,anchor_key,created_at) VALUES(?,?,1,?,'[]',?,'native',?,'','a',?)""",
            (q,pid,evidence.document_revision(f),quote,stance,stamp(day)))
        registry.execute("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES(?,'page',1,'p.2',?)",
                         (pid, quote))
    monkeypatch.setattr(query, "pdf_for", lambda root, reg, p: files[p])
    data = brief.build(config, registry, "2024-03")
    pair, = data["pairs"]
    assert pair["kind"] == "challenge" and pair["old"]["page"] == 2
    assert data["opportunities"][0]["text"] == "Is follow-up comparable?"
    md = brief.markdown(config, data)
    assert "Original result excerpt number 0" in md and "Original result excerpt number 1" in md
    files[pid].write_bytes(b"changed edition")
    changed = brief.build(config, registry, "2024-03")["pairs"][0]
    assert changed["kind"] == "review" and not changed["new"]["located"]
