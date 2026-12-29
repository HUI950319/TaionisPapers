"""Weekly medical reporting and Crossref checks against disposable local records."""
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from papermap import evidence, gaps, medical_brief as brief, medical_identity, medical_research, projects, remote_web, screening
from papermap.web.app import create_app

from .test_pipeline import make_pipeline
from .test_web import _token


STAMP = "2025-01-01T12:00:00+00:00"
PERIOD = "2025-W01"
DOI = "10.1234/alpha"


def paper(registry, doi=DOI, status="done", title="One article"):
    return registry.execute("INSERT INTO papers(doi,status,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                            (doi, status, title, STAMP, STAMP)).lastrowid


def lens(config, registry, name, scores):
    lid = screening.save_lens(registry, {"name": name, "kind": "custom", "keywords": "survival"})
    sig = screening.signature(registry, screening.get(registry, lid), config)
    for cid, score in scores.items():
        registry.execute("INSERT INTO track_lens_scores VALUES(?,?,?,'reason','',?,?)", (lid, cid, score, sig, STAMP))
    return lid


def test_topic_exclusion_is_not_a_binding_and_overrides_survive_recalculation(config, registry):
    screening.ensure_schema(registry)
    registry.execute("INSERT INTO track_candidates(id,title,title_key,created_at,updated_at) VALUES(1,'T','t',?,?)",
                     (STAMP, STAMP))
    lid = screening.save_lens(registry, {"name": "甲状腺癌｜临床进展", "kind": "custom",
                                        "description": "良性结节、单纯甲状旁腺疾病或只在背景提及者降权。"})
    sig = screening.signature(registry, screening.get(registry, lid), config)
    registry.execute("INSERT INTO track_lens_scores VALUES(?,1,8,'reason','',?,?)", (lid, sig, STAMP))
    def counts():
        return [t["high"] for t in brief.build(config, registry, PERIOD)["topics"]]
    assert counts() == [0, 1, 0, 1]
    brief.bind_topics(registry, lid, ["seer", "parathyroid"])
    assert counts() == [1, 0, 1, 1]
    brief.bind_topics(registry, lid, [])
    assert counts() == [0, 0, 0, 0]
    brief.bind_topics(registry, lid, None)
    assert counts() == [0, 1, 0, 1]
    assert registry.one("SELECT sig FROM track_lens_scores")[0] == sig
    for bad in (["bogus"], ["seer", "seer"], "seer", [[1]]):
        with pytest.raises(ValueError):
            brief.bind_topics(registry, lid, bad)
    with pytest.raises(ValueError):
        brief.bind_topics(registry, 999, [])


def test_weekly_snapshot_keeps_old_bytes_and_protects_local_mutations(config, registry):
    pipe, _ = make_pipeline(config, registry)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    screening.ensure_schema(registry)
    registry.execute("INSERT INTO track_candidates(id,title,title_key,created_at,updated_at) VALUES(1,'T','t',?,?)",
                     (STAMP, STAMP))
    lid = lens(config, registry, "SEER", {1: 8})
    token = _token(client)
    url = "/api/medical-brief/archive"
    data = {"csrf": token, "period": PERIOD}
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert client.post(url, json=data, headers=remote).status_code == 403
    assert client.post(url, json={**data, "csrf": "bad"}).status_code == 403
    assert client.post(url, json={**data, "period": "bad"}).status_code == 400
    first = client.post(url, json=data).json()
    assert first["revision"] == 1 and client.post(url, json=data).json()["id"] == first["id"]
    path = f"/medical-brief/archive/{first['id']}.md"
    assert client.get(path, headers=remote).status_code == 403
    assert client.get("/medical-brief/archive/999.md").status_code == 404
    original = client.get(path).content
    assert b"| SEER | 1 |" in original
    bind = "/api/medical-brief/topics"
    mapping = {"csrf": token, "lens": lid, "topics": ["thyroid"]}
    assert client.post(bind, json=mapping, headers=remote).status_code == 403
    assert client.post(bind, json={**mapping, "lens": True}).status_code == 400
    assert client.post(bind, json=mapping).json()["ok"]
    second = client.post(url, json=data).json()
    assert second["revision"] == 2 and first["id"] != second["id"]
    assert client.get(path).content == original
    assert path in client.get("/medical-brief").text
    assert b"| SEER | 1 |" not in client.get(f"/medical-brief/archive/{second['id']}.md").content


@pytest.mark.parametrize("period", ["rolling", PERIOD])
def test_archived_identifier_correction_is_local_exact_and_idempotent(config, registry, monkeypatch, period):
    pipe, _ = make_pipeline(config, registry)
    screening.ensure_schema(registry)
    registry.execute("""INSERT INTO track_candidates(id,title,title_key,doi,pmid,created_at,updated_at)
                        VALUES(1,'Archived title','t',?,'12345',?,?)""", (DOI, STAMP, STAMP))
    lens(config, registry, "SEER", {1: 8})
    corrected = "10.1234/new(1)_a"
    fetch = Mock(return_value={"12345": dict(title="Archived title", doi=corrected, pmc="",
                                             cited_doi={DOI}, cited_pmc=set())})
    monkeypatch.setattr(medical_identity, "_fetch", fetch)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    old = brief.build(config, registry, period, today=date(2025, 1, 3))
    first = brief.archive(config, registry, old)
    path = f"/medical-brief/archive/{first['id']}.md"
    raw = client.get(path).content
    original = b"[10.1234/alpha](https://doi.org/10.1234/alpha)"
    assert original in raw
    assert not brief.archives(registry)[0]["affected"]
    page = f"/medical-brief?period={PERIOD}"
    post = "/api/medical-brief/correct"
    body = {"csrf": _token(client), "version": first["id"]}
    assert client.post(post, json=body, headers={remote_web.HEADER: remote_web.SECRET}).status_code == 403
    assert client.post(post, json={**body, "csrf": "bad"}).status_code == 403
    for extra in ({"version": True}, {"version": 2**64}, {"doi": "10.1234/other"}):
        assert client.post(post, json={**body, **extra}).status_code == 400
    assert client.post(post, json={**body, "version": 999}).status_code == 404
    assert client.post(post, json=body).status_code == 409

    fetch.assert_not_called()
    medical_identity.verify(registry, None)
    html = client.get(page).text
    assert "/tracking/identity" in html and "PMID 12345" in html
    assert "data-correct=" not in html and "https://doi.org/10.1234/alpha" not in html
    md = client.get(f"/medical-brief.md?period={PERIOD}").text
    assert "https://pubmed.ncbi.nlm.nih.gov/12345/" in html and "https://pubmed.ncbi.nlm.nih.gov/12345/" in md
    assert DOI not in md
    assert brief.archives(registry)[0]["affected"] == ["12345"]
    assert client.post(post, json=body).status_code == 409
    assert client.get(path).content == raw
    registry.execute("UPDATE track_candidates SET pmid='12345/invalid'")
    unsafe = client.get(f"/medical-brief.md?period={PERIOD}").text
    assert "pubmed.ncbi.nlm.nih.gov/" not in unsafe and DOI not in unsafe
    registry.execute("UPDATE track_candidates SET pmid='12345'")

    # Changing scores and the interface language must not change the old report's scope or text.
    medical_identity.apply(registry, medical_identity.overview(registry)["token"])
    registry.execute("UPDATE track_lens_scores SET score=0")
    config.raw["appearance"] = {"language": "de"}
    assert f'data-correct="{first["id"]}"' in client.get(page).text
    registry.execute("UPDATE track_candidates SET title='Different article'")
    assert client.post(post, json=body).status_code == 409
    registry.execute("UPDATE track_candidates SET title='Archived title'")
    registry.execute("""INSERT INTO track_candidates(id,title,title_key,pmid,created_at,updated_at)
                        VALUES(2,'Duplicate','d','12345',?,?)""", (STAMP, STAMP))
    assert client.post(post, json=body).status_code == 409
    registry.execute("DELETE FROM track_candidates WHERE id=2")
    second = client.post(post, json=body).json()
    assert second["ok"] and second["revision"] == 2
    revised = f"/medical-brief/archive/{second['id']}.md"
    link = rb"[10.1234/new\(1\)\_a](https://doi.org/10.1234/new%281%29_a)"
    assert client.get(revised).content == raw.replace(original, link)
    assert client.get(path).content == raw
    history = brief.archives(registry)
    assert [(r["period"], r["start"], r["end"]) for r in history] == [(period, old["start"], old["end"])] * 2
    assert not history[0]["affected"] and history[1]["corrected"]["id"] == second["id"]
    assert "data-correct=" not in client.get(page).text
    assert client.post(post, json=body).json() == second
    assert len(brief.archives(registry)) == 2
    later = brief.build(config, registry, period, today=date(2025, 1, 3))
    assert brief.archive(config, registry, later)["revision"] == 3
    assert client.post(post, json=body).json() == second
    assert len(brief.archives(registry)) == 3
    fetch.assert_called_once()


def test_archived_dois_are_compared_per_line_and_uncertain_editions_wait_for_review():
    wrong = "[10.1234/old](https://doi.org/10.1234/old)"
    one = f"- 8/10 · Study A · {wrong} · PMID 123\r\n"
    two = f"- 7/10 · Study B · {wrong} · PMID 456\r\n"
    other = f"- 6/10 · {wrong} · PMID 789\r\n- {wrong}\r\n- PMID 123\r\n"
    original = one + two + other
    checks = {"123": [dict(doi=DOI, primary_doi=DOI, status="matched")],
              "456": [dict(doi="10.1234/old", primary_doi="10.1234/b", status="unavailable")]}
    assert brief._corrected_content(original, checks) == (["123", "456"], None)
    checks["456"][0].update(doi="10.1234/b", status="matched")
    changed, content = brief._corrected_content(original, checks)
    assert changed == ["123", "456"]
    assert content == one.replace("10.1234/old", DOI) + two.replace("10.1234/old", "10.1234/b") + other


def test_scheduled_archive_once_after_the_week_closes(config, registry):
    pipe, _ = make_pipeline(config, registry)
    screening.ensure_schema(registry)
    registry.execute("INSERT INTO track_candidates(id,title,title_key,created_at,updated_at) VALUES(1,'T','t',?,?)",
                     (STAMP, STAMP))
    lens(config, registry, "SEER", {1: 8})
    config.raw["digest"] = {"weekly": False}
    assert not brief.maybe_archive(pipe, today=date(2025, 1, 6))
    config.raw["digest"]["weekly"] = True
    first = brief.maybe_archive(pipe, today=date(2025, 1, 6))
    assert first["revision"] == 1
    registry.execute("UPDATE track_lens_scores SET score=0")
    assert not brief.maybe_archive(pipe, today=date(2025, 1, 7))
    assert brief.archives(registry)[0]["period"] == PERIOD


def test_weekly_counts_are_distinct_and_use_only_current_scores(config, registry):
    screening.ensure_schema(registry)
    for i in range(1, 5):
        at = STAMP if i != 4 else "2024-12-22T12:00:00+00:00"
        registry.execute("""INSERT INTO track_candidates(id,title,title_key,created_at,updated_at)
                            VALUES(?,?,?,?,?)""", (i, f"Title {i}", str(i), at, at))
    for i in (1, 2):
        registry.execute("INSERT INTO track_watches(id,kind,label,ref,created_at) VALUES(?,'query','demo',?,?)",
                         (i, str(i), STAMP))
        registry.execute("INSERT INTO track_hits VALUES(?,?,'pubmed',?)", (1, i, STAMP))
    registry.execute("INSERT INTO track_hits VALUES(1,1,'europepmc',?)", (STAMP,))
    registry.execute("INSERT INTO track_cursors(watch_id,source,last_error) VALUES(1,'pubmed','private error')")
    first = lens(config, registry, "SEER thyroid", {1: 9, 2: 0, 4: 10})
    lens(config, registry, "SEER", {1: 6})
    lens(config, registry, "Parathyroid", {2: 7})
    old = lens(config, registry, "甲状腺", {3: 10})
    registry.execute("UPDATE track_lens_scores SET sig='obsolete' WHERE lens_id=?", (old,))
    registry.execute("INSERT INTO track_medical_reviews VALUES(?,1,'background','review','',?)", (first, STAMP))
    report = brief.build(config, registry, PERIOD)
    assert report["start"] == "2024-12-30" and report["end"] == "2025-01-05"
    assert report["total"] == 3 and report["high"] == 2
    topics = {t["key"]: t for t in report["topics"]}
    assert [topics[k]["high"] for k in ("seer", "thyroid", "parathyroid")] == [1, 1, 1]
    assert topics["seer"]["scored"] == 2 and topics["seer"]["unscored"] == 1
    assert report["seer"]["background"] == 1 and report["seer"]["used"] == 0
    feeds = {s["name"]: s for s in report["sources"]}
    assert feeds["pubmed"]["hits"] == feeds["europepmc"]["hits"] == 1
    assert feeds["pubmed"]["errs"] == 1
    assert "private error" not in str(report)


def test_evidence_and_backlog_are_separate_and_do_not_require_optional_modules(config, registry):
    pid = paper(registry, status="awaiting_pdf")
    q = evidence.create_question(registry, "First question")
    gid = gaps.add_gap(registry, q, "Missing follow-up")
    registry.execute("UPDATE question_gaps SET created_at=? WHERE id=?", (STAMP, gid))
    registry.execute("""INSERT INTO evidence_entries(question_id,paper_id,page,revision,rects_json,quote,
        source,stance,note,anchor_key,created_at) VALUES(?,?,0,'r','[]','text','native','opposes','','a',?)""",
        (q, pid, STAMP))
    report = brief.build(config, registry, PERIOD)
    assert report["changes"]["opposing"] == report["changes"]["added"] == 1
    assert report["pending"]["pdf"] == report["pending"]["gaps"] == 1
    assert report["changes"]["results"] == 0
    assert report["topics"][0]["lenses"] == []
    assert brief.build(config, registry, "2025-W02")["changes"]["opposing"] == 0
    registry.execute("CREATE TABLE medical_results(id INTEGER PRIMARY KEY,paper_id INTEGER,updated_at TEXT)")
    registry.execute("INSERT INTO medical_results VALUES(1,?,?)", (pid, STAMP))
    assert brief.build(config, registry, PERIOD)["changes"]["results"] == 1


def response(doi=DOI):
    return {"message": {"DOI": doi.upper(), "updated-by": [
        {"DOI": "10.1234/R", "type": "retraction", "updated": {"date-parts": [[2025, 1, 2]]}, "source": "publisher"},
        {"DOI": "10.1234/r", "type": "retraction", "source": "retraction-watch"},
        {"DOI": "10.1234/e", "type": "expression_of_concern", "source": "publisher"},
        {"DOI": "10.1234/c", "type": "corrigendum"}],
        "update-to": [{"DOI": "10.1234/other", "type": "retraction"}]}}


def test_crossref_match_cache_stale_and_failure_retains_confirmed_alerts(config, registry):
    paper(registry, title="[unsafe](javascript:foo) <b>title</b>")
    paper(registry, doi="10.1234/ignore", status="ignored")
    paper(registry, doi="10.1234/unverified", status="doi_unverified")
    paper(registry, doi=None)
    handler = Mock(side_effect=[httpx.Response(200, json=response()),
                                httpx.Response(200, json=response("10.1234/wrong")),
                                httpx.Response(503)])
    now = datetime.now(timezone.utc)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        brief.check(registry, client, now=now)
        brief.check(registry, client, now=now)
        assert handler.call_count == 1
        request = handler.call_args.args[0]
        assert request.url.host == "api.crossref.org" and not request.url.query and not request.content
        assert "alpha" in str(request.url)
        data = brief.build(config, registry, PERIOD)["crossref"]
        assert data["fresh"] == 1 and data["total"] == 1 and data["in_period"] == 1
        assert sorted(n["kind"] for n in data["alerts"]) == ["concern", "correction", "retraction"]
        assert not any("other" in n["url"] for n in data["alerts"])
        later = now + timedelta(days=8)
        assert brief.monitor(registry, now=later)["stale"] == 1
        brief.check(registry, client, now=later)
        result = brief.monitor(registry, now=later)
        assert result["failed"] == result["stale"] == 1 and len(result["alerts"]) == 3
        brief.check(registry, client, now=later)
        assert handler.call_count == 3
        assert brief.monitor(registry, now=later)["failed"] == 1
    md = brief.markdown(config, brief.build(config, registry, PERIOD))
    assert "10.1234/r" in md and "https://api.crossref.org/works/" in md
    assert "<b>" not in md and "](javascript:foo)" not in md


def test_doi_direction_malformed_metadata_and_fixed_links():
    assert brief.notices(DOI, {"message": {"DOI": DOI, "update-to": [{"DOI": "10.1/retracted"}]}}) == []
    for payload in (response("10.9999/mismatch"), {}, {"message": {"DOI": DOI, "updated-by": {}}}):
        with pytest.raises(ValueError):
            brief.notices(DOI, payload)
    for malformed in ("unknown", "https://evil.example/10.1234/a", "10.1234/a/../b", "10.1234/a\nX"):
        assert not brief.clean_doi(malformed)


def test_routes_are_desktop_only_and_network_requires_opt_in(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    paper(registry)
    run = Mock(return_value=True)
    monkeypatch.setattr(brief, "start_check", run)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    assert not brief.maybe_check(pipe)
    html = client.get("/medical-brief").text
    assert "医学周报" in html and "/medical-research" in html
    export = client.get("/medical-brief.md?period=2025-W01")
    assert export.status_code == 200 and "2024-12-30" in export.text and "2025-01-05" in export.text
    assert "attachment" in export.headers["content-disposition"]
    assert client.get("/medical-brief?period=2100-W99").status_code == 400
    token = _token(client)
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert client.get("/medical-brief", headers=remote).status_code == 403
    url = "/api/medical-brief/check"
    assert client.post(url, json={"csrf": "bad"}).status_code == 403
    assert client.post(url, json={"csrf": token}, headers=remote).status_code == 403
    assert client.post(url, json={"csrf": token, "doi": "10.1234/other"}).status_code == 400
    run.assert_not_called()
    assert client.post(url, json={"csrf": token}).json()["ok"]
    run.assert_called_once()
    url = "/api/medical-brief/auto"
    assert client.post(url, json={"csrf": token, "enabled": "false"}).status_code == 400
    assert client.post(url, json={"csrf": token, "enabled": True}).json()["ok"]
    brief.maybe_check(pipe)
    assert run.call_count == 2
    assert not brief.maybe_check(pipe)
    assert run.call_count == 2
    assert client.post(url, json={"csrf": token, "enabled": False}).json()["ok"]
    assert not brief.maybe_check(pipe)


def test_rolling_period_project_scopes_conflicts_and_failure_state(config, registry):
    screening.ensure_schema(registry)
    pid = projects.create(registry, "研究", "甲状旁腺疾病")
    screening.save_lens(registry, {"kind": "project", "project_id": pid})
    for i in (1, 2, 3):
        registry.execute("INSERT INTO track_candidates(id,title,title_key,created_at,updated_at) VALUES(?,?,?,?,?)",
                         (i, f"Study {i}", str(i), STAMP, STAMP))
    first = lens(config, registry, "SEER", {1: 8})
    second = lens(config, registry, "SEER registry", {1: 9})
    for lid, source in ((first, "used"), (second, "background")):
        registry.execute("INSERT INTO track_medical_reviews VALUES(?,1,?,'unknown','',?)", (lid, source, STAMP))
    sig = screening.signature(registry, screening.get(registry, first), config)
    registry.execute("""INSERT INTO track_medical_evidence(lens_id,candidate_id,sig,failure,assessed_at)
                        VALUES(?,2,?,'model',?)""", (first, sig, STAMP))
    result = brief.build(config, registry, today=date(2025, 1, 6))
    assert result["start"] == "2024-12-31" and result["end"] == "2025-01-06"
    assert result["seer"]["conflict"] == 1 and result["seer"]["used"] == 0
    assert result["topics"][0]["failed"] == result["topics"][0]["unscored"] == 1
    assert not result["topics"][1]["lenses"] and result["topics"][2]["lenses"]
    assert result["high"] == 1 and len(result["papers"]) == 1 and result["papers"][0]["score"] == 9


def test_protocol_full_text_and_evidence_changes_show_on_page_and_in_export(config, registry):
    pipe, _ = make_pipeline(config, registry)
    registry.ensure_schema(medical_research.SCHEMA)
    registry.execute("INSERT INTO med_protocols(id,title,protocol,created_at) VALUES(1,'Protocol <A>','{}',?)", (STAMP,))
    for state, stamp in (("fulltext", STAMP), ("unavailable", STAMP), ("included", STAMP), ("included", "2025-02-01")):
        registry.execute("INSERT INTO med_records(protocol_id,article,review) VALUES(1,'{}',?)",
                         (json.dumps({"state": state, "updated_at": stamp}),))
    pid = paper(registry)
    registry.execute("CREATE TABLE medical_results(id INTEGER PRIMARY KEY,paper_id INTEGER,updated_at TEXT)")
    registry.execute("INSERT INTO medical_results VALUES(1,?,?)", (pid, STAMP))
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=response()))) as client:
        brief.check(registry, client)
    report = brief.build(config, registry, PERIOD)
    assert report["pending"]["fulltext"] == report["pending"]["unavailable"] == report["plans"][0]["included"] == 1
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = client.get(f"/medical-brief?period={PERIOD}").text
    assert "/medical-research?plan=1" in page and f"/medical-results?ids={pid}" in page
    assert "https://doi.org/10.1234/r" in page and "Retraction Watch" in page
    assert "Protocol &lt;A&gt;" in page and "Protocol &lt;A&gt;" in brief.markdown(config, report)


def test_redirect_rate_limit_and_untrusted_doi_never_forward_requests(registry):
    paper(registry, "10.1234/a?private=value")
    paper(registry, DOI)
    paper(registry, "10.1234/not-yet")
    for response_code in (302, 429):
        handler = Mock(return_value=httpx.Response(response_code, headers={"Location": "https://invalid.example"}))
        with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            brief.check(registry, client)
        assert handler.call_count == 1 and handler.call_args.args[0].url.host == "api.crossref.org"
    assert brief.monitor(registry)["failed"] == 2


def test_worker_respects_batch_limit_and_skips_fresh_dois(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    for i in range(3):
        paper(registry, f"10.1234/test{i}")
    handler = Mock(side_effect=lambda r: httpx.Response(200, json={"message": {"DOI": r.url.path[7:]}}))
    transport = httpx.MockTransport(handler)
    client_type = httpx.Client
    monkeypatch.setattr(brief, "LIMIT", 2)
    monkeypatch.setattr(brief.time, "sleep", lambda _: None)
    monkeypatch.setattr(brief.httpx, "Client", lambda **kwargs: client_type(transport=transport, **kwargs))
    monkeypatch.setattr(registry, "start_worker", lambda work, name: work() or True)
    assert brief.start_check(pipe)
    assert brief.status(registry)["done"] == 2 and brief.monitor(registry)["fresh"] == 2
    assert brief.start_check(pipe)
    assert handler.call_count == 3 and brief.monitor(registry)["fresh"] == 3


def test_batch_rechecks_membership_before_sending_a_doi(registry, monkeypatch):
    paper(registry)
    removed = paper(registry, "10.1234/removed")
    changed = paper(registry, "10.1234/changed")
    requests = []

    def send(request):
        requests.append(str(request.url))
        registry.execute("UPDATE papers SET status='ignored' WHERE id=?", (removed,))
        registry.execute("UPDATE papers SET doi='10.1234/new' WHERE id=?", (changed,))
        return httpx.Response(404)

    monkeypatch.setattr(brief.time, "sleep", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        brief.check(registry, client)
    assert requests == ["https://api.crossref.org/works/" + DOI]
    report = brief.monitor(registry)
    assert report["total"] == 2 and report["failed"] == report["unchecked"] == 1
