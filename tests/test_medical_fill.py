"""Cross-page evidence extraction must recheck the exact review set before spending quota."""
import re
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from papermap import medical_screening as medical, screening
from papermap.web.app import create_app

from .test_medical_screening import DESIGN, USE, prepare, queue, rank
from .test_web import _token

URL = "/api/tracking/medical/fill?tab=all&min=7&credibility=missing"


@pytest.fixture
def setup(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=[USE + " " + DESIGN] * 28 + [""])
    lens = screening.lenses(registry, config)[0]
    for i in range(1, 30):
        registry.execute("INSERT INTO track_lens_scores VALUES(?,?,?,'keep','q',?,'old')",
                         (lid, i, 5 if i == 1 else 8, lens["sig"]))
    medical.review(registry, lens, {"candidate": 2, "seer_use": "used", "design": "other", "note": "keep"})
    registry.execute("UPDATE track_candidates SET status='dismissed' WHERE id=3")
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    body = {"csrf": _token(client), "lens": lid, "sig": lens["sig"], "limit": 50}
    return pipe, lens, client, body


def test_filtered_preview_quota_and_resume(setup, registry, config, monkeypatch):
    pipe, lens, client, body = setup
    config.raw["tracking"]["daily_limits"] = {"review": 22}
    seen = []

    def respond(system, user, validate, **kwargs):
        assert "Do not score" in system
        ids = [int(s) for s in re.findall(r"^\[C(\d+)\]", user, re.M)]
        seen.append(ids)
        data = {"ranks": [rank(i) for i in ids]}
        assert not validate(data)
        return SimpleNamespace(data=data)

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    before = [registry.query("SELECT * FROM " + table) for table in ("track_lens_scores", "track_medical_reviews")]
    preview = client.post(URL, json=body).json()
    assert preview["eligible"] == 25 and preview["without_abstract"] == 1
    expected = list(range(28, 6, -1))
    assert preview["remaining"] == 22 and [x["id"] for x in preview["items"]] == expected
    assert not seen and not registry.query("SELECT * FROM medical_daily_usage")
    assert client.post(URL, json={**body, "token": preview["token"]}).json()["total"] == 22
    for _ in range(200):
        if not screening.status(lens["id"])["running"]:
            break
        time.sleep(.01)
    assert screening.status(lens["id"])["done"] == 22 and len(seen) == preview["calls"]
    assert sum(seen, []) == expected
    assert before == [registry.query("SELECT * FROM " + table) for table in ("track_lens_scores", "track_medical_reviews")]
    rest = client.post(URL, json=body).json()
    assert rest["remaining"] == 0 and rest["eligible"] == 3 and rest["items"] == []
    config.raw["tracking"]["daily_limits"]["review"] = None
    assert [x["id"] for x in client.post(URL, json=body).json()["items"]] == [6, 5, 4]


def test_stale_confirmation_and_local_filters(setup, registry):
    pipe, lens, client, body = setup
    page = client.get("/tracking/medical?tab=all").text
    assert 'id="med-preview"' in page
    assert client.post(URL, json={**body, "csrf": "no"}).status_code == 403
    for change in ({"limit": 0}, {"limit": 301}, {"limit": True}, {"token": None}):
        assert client.post(URL, json={**body, **change}).status_code == 400
    for suffix in ("&jcr=Q5", "&min=inf", "&tab=invalid"):
        assert client.post(URL + suffix, json=body).status_code == 400
    assert client.post(URL + "&jcr=Q1", json=body).json()["eligible"] == 0
    assert not client.post(URL + "&tab=reviewed", json=body).json()["items"]
    token = client.post(URL, json=body).json()["token"]
    registry.execute("UPDATE track_candidates SET abstract=abstract||' new' WHERE id=28")
    assert client.post(URL, json={**body, "token": token}).status_code == 409
    token = client.post(URL, json=body).json()["token"]
    medical.review(registry, lens, {"candidate": 28, "seer_use": "unknown", "design": "other"})
    assert client.post(URL, json={**body, "token": token}).status_code == 409
    assert not registry.query("SELECT * FROM medical_daily_usage")


def test_source_change_never_reuses_obsolete_evidence(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=["", USE + " " + DESIGN])
    lens = screening.lenses(registry, config)[0]
    for i, abstract in enumerate(["", USE + " " + DESIGN], 1):
        registry.execute("INSERT INTO track_lens_scores VALUES(?,?,9,'keep','q',?,'old')", (lid, i, lens["sig"]))
        with registry.transaction() as db:
            medical.record(db, lid, lens["sig"], {"id": i, "title": "Paper", "abstract": abstract},
                           rank(i), "seer", "old")
    assert not medical.request_ids(registry, lid, lens["sig"], [1, 2], only_missing=True)
    registry.execute("UPDATE track_candidates SET abstract=? WHERE id=1", (USE + " " + DESIGN,))
    registry.execute("UPDATE track_candidates SET title='Corrected' WHERE id=2")
    assert all(c["missing"] and not c["ai"] for c in queue(config, registry, lid)["items"])

    def respond(*args, **kwargs):
        registry.execute("UPDATE track_candidates SET abstract='Updated again' WHERE id=1")
        return SimpleNamespace(data={"ranks": [rank(1), rank(2)]})

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    assert screening.score(pipe, lid, [1, 2], only_missing=True) == 1
    assert medical.request_ids(registry, lid, lens["sig"], [1, 2], only_missing=True) == [1]
    assert registry.one("SELECT count(*) FROM track_lens_scores WHERE score=9 AND reason='keep'")[0] == 2
