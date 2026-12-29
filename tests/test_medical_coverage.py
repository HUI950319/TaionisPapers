"""Local source coverage separates pending first runs, open windows and recovered retries."""
from fastapi.testclient import TestClient

from papermap import medical_brief as brief, medical_research, screening
from papermap.web.app import create_app

from .test_medical_brief import PERIOD, STAMP, lens
from .test_pipeline import make_pipeline


def test_watch_coverage_and_retry_match(config, registry):
    pipe, _ = make_pipeline(config, registry)
    screening.ensure_schema(registry)
    registry.ensure_schema(medical_research.SCHEMA)
    for i in range(1, 4):
        registry.execute("""INSERT INTO track_watches(id,kind,label,ref,created_at,enabled)
                         VALUES(?,'gap',?,?,?,?)""", (i, f"Watch <{i}>", str(i), STAMP, int(i != 3)))
    registry.execute("INSERT INTO track_cursors(watch_id,source,last_error) VALUES(1,'openalex','unpublished-token')")
    registry.execute("INSERT INTO track_cursors(watch_id,source,last_success) VALUES(1,'biorxiv',?)", (STAMP,))
    registry.execute("""INSERT INTO track_pubmed_windows(watch_id,query,since,through,total,fetched)
                        VALUES(1,'private query','2024-12-30','2025-01-01',50,12)""")
    registry.execute("INSERT INTO med_protocols(id,title,protocol,created_at) VALUES(1,'A','{}',?)", (STAMP,))
    for source, query, offset, total in (("citations", "q", 0, None), ("pubmed", "q", 0, None),
                                         ("citations", "q", 0, 0), ("pubmed", "q", 50, 4),
                                         ("pubmed", "other", 0, 2)):
        registry.execute("""INSERT INTO med_searches(protocol_id,created_at,source,query,translation,hits,start_at,total)
                         VALUES(1,?,?,?,'','[]',?,?)""", (STAMP, source, query, offset, total))
    result = brief.build(config, registry, PERIOD)
    assert len(result["issues"]) == 2
    issue, new = result["issues"]
    assert issue["failed"] == ["OpenAlex"] and not issue["never"] and issue["window"]["fetched"] == 12
    assert len(new["never"]) == 3 and not new["failed"]
    assert result["retries"] == [{"id": 1, "title": "A", "recovered": 1, "unresolved": 1}]
    text = brief.markdown(config, result)
    assert "Watch &lt;1&gt;" in text and "12/50" in text and "unpublished-token" not in text
    assert "private query" not in text and "Watch &lt;3&gt;" not in text
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    html = client.get("/medical-brief?period=" + PERIOD).text
    assert "Watch &lt;2&gt;" in html and "12/50" in html and "unpublished-token" not in html
    assert "medical-research?plan=1" in html


def test_backlog_is_live_and_counts_only_eligible_high_scores(config, registry):
    screening.ensure_schema(registry)
    for i in range(1, 6):
        registry.execute("INSERT INTO track_candidates(id,title,title_key,abstract,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?)", (i, "T", str(i), "Text" if i != 2 else "", STAMP, STAMP))
    lid = lens(config, registry, "SEER", {1: 9, 2: 8, 3: 6, 4: 7, 5: 5})
    registry.execute("UPDATE track_candidates SET status='dismissed' WHERE id=3")
    registry.execute("INSERT INTO track_medical_reviews VALUES(?,4,'used','other','kept',?)", (lid, STAMP))
    result = brief.build(config, registry, "2025-W04")
    assert result["total"] == 0 and result["high"] == 0
    assert result["backlog"] == [{"id": lid, "name": "SEER", "missing": 2, "ready": 1}]
