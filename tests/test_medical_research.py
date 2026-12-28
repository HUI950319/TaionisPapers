"""Isolated protocol, registry, transport and review tests. Never contact a real service."""
from types import SimpleNamespace

import httpx
import pytest

from papermap import evidence, medical_research as med, remote_web
from .test_web import client, _token

PLAN = dict(title="SEER: effect heterogeneity", framework="PICO", population="Adults",
            pubmed="thyroid[tiab]", europe="TITLE_ABS:thyroid", counter="thyroid AND null")
ONE = dict(pmid="1234", title="Clinical study with a unique title", doi="10.1000/study", year=2025)
REVIEW = dict(state="included", direction="oppose", note="Compared primary outcomes", locator="Table 1",
              quality="Retrospective, residual confounding", population=True, exposure=True, outcome=True, version=0)


def sample(metadata, source, query, start, cursor):
    return 1, 1, [med._article(ONE)], "", ""


@pytest.fixture
def case(registry, monkeypatch):
    monkeypatch.setattr(med, "_fetch", sample)
    pid = med.save_plan(registry, PLAN)
    assert med.search(registry, None, pid, "counter")
    return pid, med.overview(registry, pid)["records"][0]["id"]


def test_protocol_versions_are_separate_and_pcc_omits_pico(registry, case):
    pid, rid = case
    two = med.save_plan(registry, {**PLAN, "framework": "PCC", "concept": "care", "outcome": "OS", "parent_id": pid})
    current = med.get_plan(registry, two)
    assert current["parent_id"] == pid and current["concept"] == "care" and "outcome" not in current
    assert med.overview(registry, two)["records"] == []
    assert med.overview(registry, pid)["records"][0]["direction"] == "unclear"
    with pytest.raises(med.Conflict):
        med.review(registry, two, rid, REVIEW)
    with pytest.raises(ValueError):
        med.search(registry, None, two, "references", rid)
    for fields in ({"title": " "}, {"framework": []}, {"europe": 1}, {"title": "x"*301}, {"parent_id": True},
                   {"pubmed": "", "europe": "", "counter": ""}):
        with pytest.raises(ValueError):
            med.save_plan(registry, {**PLAN, **fields})


def test_review_comparability_required_and_stale_tab_cannot_overwrite(registry, case):
    pid, rid = case
    for wrong in ({"quality": ""}, {"locator": ""}, {"note": ""}, {"population": False}, {"outcome": 1},
                  {"exposure": "yes"}, {"state": "bad"}, {"direction": "bad"}, {"version": False}):
        with pytest.raises(ValueError):
            med.review(registry, pid, rid, {**REVIEW, **wrong})
    med.review(registry, pid, rid, REVIEW)
    with pytest.raises(med.Conflict):
        med.review(registry, pid, rid, {**REVIEW, "state": "excluded"})
    for source in ("pubmed", "europe", "references", "citations"):
        assert med.search(registry, None, pid, source, rid)
    view = med.overview(registry, pid)
    assert view["retrieved"] == 5 and view["duplicates"] == 4 and len(view["records"]) == 1
    assert view["directions"]["oppose"] == 1 and view["records"][0]["version"] == 1
    assert view["records"][0]["origins"] == [1, 2, 3, 4, 5]
    assert view["searches"][-1]["query"] == ONE["pmid"]
    report = med.report(view, str)
    assert "Table 1" in report and "https://pubmed.ncbi.nlm.nih.gov/1234/" in report
    assert "residual confounding" in report and "相反" in report
    med.review(registry, pid, rid, {**REVIEW, "version": 1, "state": "excluded"})
    next_view = med.overview(registry, pid)
    assert not next_view["directions"] and "Table 1" not in med.report(next_view, str)


def test_unknown_never_becomes_zero_and_failed_rerun_preserves_decisions(registry, case, monkeypatch):
    pid, rid = case
    med.review(registry, pid, rid, dict(state="fulltext", note="eligible abstract", version=0))

    def response(metadata, source, query, start, cursor):
        if source == "pubmed":
            raise RuntimeError("private details")
        return (0, 0, [], "", "") if source == "europe" else (500, 2, [med._article(ONE)], "translated", "")

    monkeypatch.setattr(med, "_fetch", response)
    assert not med.search(registry, None, pid, "pubmed")
    assert med.search(registry, None, pid, "europe")
    assert med.search(registry, None, pid, "counter")
    view = med.overview(registry, pid)
    assert [s["total"] for s in view["searches"]] == [1, None, 0, 500]
    assert view["counts"]["fulltext"] == 1 and view["partial"] == view["failures"] == 1
    assert view["retrieved"] == 3 and view["filtered"] == view["duplicates"] == 1
    report = med.report(view, str)
    assert "private details" not in report and "命中数未知" in report and "仅取回部分结果" in report


def test_identifier_conflicts_are_not_merged_by_title(registry, case, monkeypatch):
    pid, _ = case
    rows = [dict(ONE, pmid=""), dict(title=ONE["title"].upper()+"."), dict(ONE, pmid="4321", doi="10.1000/x"),
            dict(title=ONE["title"]), dict(ONE, pmid="3456", doi="10.1000/study")]
    monkeypatch.setattr(med, "_fetch", lambda *_: (5, 5, list(map(med._article, rows)), "", ""))
    assert med.search(registry, None, pid, "europe")
    view = med.overview(registry, pid)
    assert len(view["records"]) == 4 and view["duplicates"] == 2


def test_pubmed_epmc_and_snowball_use_fixed_hosts_and_validate_counts(registry):
    calls = []

    def request(url, params, **kwargs):
        calls.append((url, params))
        if url.endswith("esearch.fcgi"):
            return httpx.Response(200, json={"esearchresult": {"count": "100", "idlist": ["1234"],
                                                              "querytranslation": "MeSH"}})
        if url.endswith("efetch.fcgi"):
            xml = """<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>1234</PMID><Article>
                <ArticleTitle>Clinical study with a unique title</ArticleTitle>
                </Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"""
            return httpx.Response(200, text=xml)
        if url.endswith("/search"):
            return httpx.Response(200, json={"hitCount": 1, "resultList": {"result": [{**ONE, "source": "MED"}]}})
        if url.endswith("/MED/1234/references"):
            return httpx.Response(200, json={"hitCount": 2, "referenceList": {"reference": [
                {"title": "An unindexed work", "doi": "10.1000/new"}, {"authorString": "A"}]}})
        if url.endswith("/MED/1234/citations"):
            return httpx.Response(200, json={"hitCount": 1, "citationList": {"citation": [
                {"source": "MED", "id": "8765", "title": "A cited paper"}]}})
        raise AssertionError(url)

    pid = med.save_plan(registry, PLAN)
    md = SimpleNamespace(request=request)
    for source in ("pubmed", "europe", "citations", "references"):
        assert med.search(registry, md, pid, source, 1)
    view = med.overview(registry, pid)
    assert view["searches"][0]["translation"] == "MeSH"
    assert calls[0][1]["retmax"] == 50 and calls[2][1]["query"] == PLAN["europe"]
    assert calls[2][0].startswith("https://www.ebi.ac.uk/") and "api_key" not in calls[2][1]
    assert view["filtered"] == 1 and view["duplicates"] == 1 and view["partial"] == 1
    assert view["records"][0]["doi"] == ONE["doi"] and view["records"][1]["pmid"] == "8765"
    assert view["records"][2]["url"] == "https://doi.org/10.1000/new"
    for bad in ({"hitCount": 1}, {"hitCount": -1}, {"hitCount": 0, "resultList": {"result": [ONE]}},
                {"hitCount": 1, "resultList": {"result": [{}]}}, {}):
        md.request = lambda *a, **kw: httpx.Response(200, json=bad)
        assert not med.search(registry, md, pid, "europe")


def test_routes_exports_permission_and_escaped_input(config, registry, case, monkeypatch):
    pid, rid = case
    web = client(config, registry)
    token = _token(web)
    remote = {remote_web.HEADER: remote_web.SECRET}
    for page in ("/medical-research", f"/medical-research/{pid}.md"):
        assert web.get(page, headers=remote).status_code == 403
    for name in ("plan", "draft", f"{pid}/search", f"{pid}/review/{rid}"):
        path = "/api/medical-research/" + name
        assert web.post(path, json={}).status_code == 403
        assert web.post(path, json={"csrf": token}, headers=remote).status_code == 403
    assert web.get("/medical-research?plan=999").status_code == 404
    assert web.get("/medical-research?question=999").status_code == 404
    qid = evidence.create_question(registry, "A <script>alert(1)</script> question")
    assert "A &lt;script&gt;" in web.get(f"/medical-research?question={qid}").text
    assert web.post("/api/medical-research/draft", json={**PLAN, "csrf": token}).status_code == 400
    assert web.post("/api/medical-research/plan", json={**PLAN, "csrf": token}).json()["id"] != pid
    post = f"/api/medical-research/{pid}/"
    assert web.post(post+"search", json={"csrf": token, "source": "counter"}).json()["success"]
    assert web.post(post+"search", json={"csrf": token, "source": "https://example.org"}).status_code == 400
    body = {**REVIEW, "note": "<script>bad()</script>", "csrf": token}
    url = post + f"review/{rid}"
    assert web.post(url, json=body).json()["ok"]
    assert web.post(url, json=body).status_code == 409
    paper_id = registry.create_paper(title=ONE["title"], doi=ONE["doi"], status="done")
    page = web.get(f"/medical-research?plan={pid}")
    assert f"/zotero-delivery?ids={paper_id}" in page.text and body["note"] not in page.text
    report = web.get(f"/medical-research/{pid}.md")
    assert "attachment" in report.headers["content-disposition"] and body["note"] not in report.text
    assert "Table 1" in report.text and "10.1000/study" in report.text
    assert f"/medical-research?plan={pid}" in web.get("/medical-brief").text


def test_model_draft_is_opt_in_and_cannot_replace_user_fields(config, registry, monkeypatch):
    class Model:
        @staticmethod
        def chat_json(prompt, text, validate, purpose, **kwargs):
            assert "SEER" in text and purpose == "medical_research"
            result = {key: "new" for key in med.FIELDS}
            assert not validate(result)
            return SimpleNamespace(data=result)

    web = client(config, registry)
    token = _token(web)
    original = med.draft
    monkeypatch.setattr(med, "draft", lambda llm, data: original(Model(), data))
    draft = web.post("/api/medical-research/draft", json={**PLAN, "csrf": token, "confirmed": True}).json()["draft"]
    assert "pubmed" not in draft and draft["criteria"] == "new" and "concept" not in draft
    registry.ensure_schema(med.SCHEMA)
    assert not registry.query("SELECT * FROM med_protocols")


@pytest.mark.parametrize("source", ["pubmed", "counter", "europe", "citations", "references"])
def test_continue_validates_source_and_protocol_and_allows_failed_retry(registry, monkeypatch, source):
    monkeypatch.setattr(med, "LIMIT", 1)
    pid = med.save_plan(registry, PLAN)
    other = med.save_plan(registry, PLAN)
    attempts = []

    def fake(md, key, query, start, cursor):
        attempts.append((key, query, start, cursor))
        if start == 1 and len(attempts) == 3:
            raise RuntimeError("unavailable")
        return 2, 1, [med._article(dict(ONE, pmid=str(1234+start), doi=f"10.1234/e{start}"))], "", (
            "opaque" if key == "europe" else "")

    monkeypatch.setattr(med, "_fetch", fake)
    med.search(registry, None, pid, "pubmed")
    med.search(registry, None, pid, source, 1)
    view = med.overview(registry, pid)
    batch = view["searches"][-1]
    assert batch["more"] and batch["partial"]
    for bad_pid, bad_source in ((pid, "counter" if source == "pubmed" else "pubmed"), (other, source)):
        with pytest.raises(med.Conflict):
            med.search(registry, None, bad_pid, bad_source, previous=batch["id"])
    assert not med.search(registry, None, pid, source, previous=batch["id"])
    assert med.overview(registry, pid)["searches"][1]["more"]
    assert med.search(registry, None, pid, source, previous=batch["id"])
    assert attempts[2] == attempts[3] == (source, batch["query"], 1, batch["next_cursor"])
    after = med.overview(registry, pid)
    assert after["failures"] == 1 and after["partial"] == 1
    assert not any(r["more"] for r in after["searches"][1:])
    assert len(after["records"]) == 2 and "起始序号" in med.report(after, str)
    with pytest.raises(med.Conflict):
        med.search(registry, None, pid, source, previous=batch["id"])


def test_backend_offsets_cursors_and_response_bounds(monkeypatch):
    monkeypatch.setattr(med, "LIMIT", 1)
    calls = []

    def request(url, params, **kwargs):
        calls.append(params)
        if url.endswith("esearch.fcgi"):
            return httpx.Response(200, json={"esearchresult": {"count": "2", "idlist": ["1234"], "retstart": 0}})
        if url.endswith("/search"):
            return httpx.Response(200, json={"hitCount": 3, "nextCursorMark": "next",
                                             "resultList": {"result": [ONE]}})
        if url.endswith("/references"):
            return httpx.Response(200, json={"hitCount": 2, "request": {"offSet": 2},
                                             "referenceList": {"reference": [ONE]}})
        return httpx.Response(200, json={"hitCount": 2, "request": {"offSet": 1},
                                         "citationList": {"citation": [ONE]}})

    md = SimpleNamespace(request=request)
    with pytest.raises(RuntimeError):
        med._fetch(md, "pubmed", "query", 1, "")
    assert calls[-1]["retstart"] == 1
    assert med._fetch(md, "europe", "query", 1, "cursor")[-1] == "next"
    assert calls[-1]["cursorMark"] == "cursor"
    for key in ("references", "citations"):
        assert med._fetch(md, key, "1234", 1, "")[1] == 1
        assert calls[-1]["page"] == 2
