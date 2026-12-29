"""Local-only enrichment, review, linkage, delta and export tests with synthetic metadata."""
import csv
import io
import json
from types import SimpleNamespace

import httpx
from papermap import medical_budget, medical_research as med, remote_web
from papermap.llm import LLMClient
from papermap.workbench import office
from .test_medical_research import PLAN, REVIEW
from .test_showjcr import catalog  # noqa: F401
from .test_web import client, _token

TITLE = "A clinical study of outcome & exposure"
PASSAGE = "We followed adults after surgery."
ABSTRACT = "Background. " * 1100 + PASSAGE + " p < 0.05 and HR > 1."


def seed(registry, monkeypatch, articles):
    pid = med.save_plan(registry, {**PLAN, "criteria": "Adult cohort, exclude case reports."})
    rows = [med._article({"pmid": str(100+i), "title": TITLE+str(i), **values})
            for i, values in enumerate(articles)]
    monkeypatch.setattr(med, "_fetch", lambda *_: (len(rows), len(rows), rows, "", ""))
    assert med.search(registry, None, pid, "pubmed")
    return pid, [r["id"] for r in med.overview(registry, pid)["records"]]


def test_legacy_enrichment_efetch_matches_by_pmid_and_preserves_review(registry, monkeypatch, catalog):
    pid, ids = seed(registry, monkeypatch, [{"title": TITLE, "year": "2024"}, {"pmid": ""}])
    rid = ids[0]
    registry.execute("UPDATE med_records SET article=json_remove(article,'$.journal_issns','$.is_preprint')")
    calls = []

    def request(url, params, **kwargs):
        calls.append((url, params["id"]))
        med.review(registry, pid, rid, REVIEW)
        return httpx.Response(200, text="""<PubmedArticleSet><PubmedArticle><MedlineCitation>
          <PMID>100</PMID><Article><ArticleTitle>A clinical STUDY of outcome &amp; exposure.</ArticleTitle>
          <Journal><ISSN>2000-000X</ISSN><Title>Sample Clin</Title></Journal>
          <Abstract><AbstractText>p &lt; 0.05 and HR &gt; 1</AbstractText></Abstract>
          <ArticleDate><Year>2025</Year></ArticleDate>
          <AuthorList><Author><ForeName>Ana</ForeName><LastName>Li</LastName></Author></AuthorList>
          </Article></MedlineCitation><PubmedData><ArticleIdList>
          <ArticleId IdType="doi">10.1000/Enriched</ArticleId></ArticleIdList></PubmedData>
          </PubmedArticle></PubmedArticleSet>""")

    result = med.enrich(registry, SimpleNamespace(request=request), pid, ids)
    assert result == dict(updated=1, conflicts=0, skipped=1)
    assert calls == [(med.PubMedSource.BASE + "/efetch.fcgi", "100")]
    view = med.overview(registry, pid, catalog)
    first, second = view["records"]
    assert first["origins"] == [1] and first["version"] == 1 and first["note"] == REVIEW["note"]
    assert first["year"] == "2024" and first["title"] == TITLE and first["authors"] == "Ana Li"
    assert first["journal"] == "Sample Clin" and first["journal_issns"] == "2000000X"
    assert first["abstract"] == "p < 0.05 and HR > 1" and first["doi"] == "10.1000/enriched"
    assert set(first["enrichment"]["fields"]) == {"journal", "journal_issns", "abstract", "authors", "doi"}
    assert first["metrics"]["jcr"]["quartiles"] == ["Q1", "Q2"] and first["metrics"]["cas"]["zone"] == "1"
    assert not first["enrich"] and not first["suggest"] and not second["enrich"]
    assert med.search(registry, None, pid, "pubmed")  # old JSON missing the newly added keys
    assert len(med.overview(registry, pid)["records"]) == 2


def test_conflicts_do_not_receive_abstracts_or_merge(registry, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [{}, {"doi": "10.1000/old"}, {}, {}, {}])
    rows = [dict(pmid=str(100+i), title=TITLE+str(i), abstract=PASSAGE) for i in range(4)]
    rows[0]["title"] = "Another publication"
    rows[1]["doi"] = "10.1000/new"
    rows[2]["doi"] = rows[3]["doi"] = "10.1000/conflict"
    monkeypatch.setattr(med.PubMedSource, "articles", lambda self, pmids: reversed(rows))
    assert med.enrich(registry, None, pid, ids) == dict(updated=0, conflicts=4, skipped=1)
    items = med.overview(registry, pid)["records"]
    assert all(not r["abstract"] for r in items) and items[1]["doi"] == "10.1000/old"
    assert [r["enrichment"]["status"] for r in items] == ["conflict"]*4 + ["unavailable"]


def test_batch_routes_guards_fail_closed_and_do_not_leak_service_details(registry, config, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [{}])
    other = med.save_plan(registry, PLAN)
    web = client(config, registry)
    body = {"csrf": _token(web), "ids": ids, "confirmed": True}
    remote = {remote_web.HEADER: remote_web.SECRET}
    for action in ("enrich", "suggest"):
        path = f"/api/medical-research/{pid}/{action}"
        assert web.post(path, json=body, headers=remote).status_code == 403
        assert web.post(path, json={"ids": ids, "confirmed": True}).status_code == 403
        assert web.post(path, json={**body, "confirmed": 1}).status_code == 400
        assert web.post(f"/api/medical-research/{other}/{action}", json=body).status_code == 409
        for bad in ([True], ids*2, [0], [], list(range(1, 52)), "100"):
            assert web.post(path, json={**body, "ids": bad}).status_code == 400

    def failure(*args):
        raise ValueError("private service error")

    monkeypatch.setattr(med.PubMedSource, "articles", failure)
    answer = web.post(f"/api/medical-research/{pid}/enrich", json=body)
    assert answer.status_code == 502 and "private" not in answer.text
    assert "enrichment" not in med.overview(registry, pid)["records"][0]
    monkeypatch.setattr(med.PubMedSource, "articles", lambda *args: [dict(title="wrong", pmid="8765")])
    assert web.post(f"/api/medical-research/{pid}/enrich", json=body).status_code == 502


def test_suggestions_are_opt_in_bounded_and_use_verified_full_abstracts(registry, config, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [{"abstract": ABSTRACT}]*4 + [{}])
    med.review(registry, pid, ids[3], REVIEW)
    config.raw.setdefault("tracking", {})["daily_limits"] = {"review": 2}
    calls = []

    def chat(self, prompt, text, validate, purpose, **kwargs):
        data = json.loads(text)
        calls.append(data)
        assert data["abstract"].endswith("p < 0.05 and HR > 1.") and len(data["abstract"]) > 12000
        assert set(data) == {"protocol", "title", "abstract"} and "pubmed" not in data["protocol"]
        assert data["protocol"]["criteria"].startswith("Adult") and purpose == "medical_research_review"
        result = {"decision": "include", "reason": "adult cohort", "quote": PASSAGE}
        assert not validate(result)
        for bad in ({"decision": "included"}, {"quote": "We followed adults... HR > 1."}, {"reason": ""}):
            assert validate({**result, **bad})
        if len(calls) == 2:
            result["quote"] = "Fabricated quote."
        return SimpleNamespace(data=result, model="test")

    monkeypatch.setattr(LLMClient, "chat_json", chat)
    web = client(config, registry)
    assert web.get(f"/medical-research?plan={pid}").status_code == 200 and not calls
    body = {"csrf": _token(web), "ids": ids, "confirmed": True}
    path = f"/api/medical-research/{pid}/suggest"
    assert web.post(path, json=body).json() == {"ok": True, "updated": 1, "failed": 1, "limited": 1, "skipped": 2}
    assert len(calls) == 2 and medical_budget.summary(registry, config)["review"]["used"] == 2
    assert web.post(path, json=body).json()["limited"] == 2 and len(calls) == 2
    rows = med.overview(registry, pid)["records"]
    assert rows[0]["suggestion"]["quote"] == PASSAGE and rows[0]["state"] == "pending" and rows[0]["version"] == 0
    assert all("suggestion" not in r for r in rows[1:]) and rows[3]["state"] == "included"
    assert "adult cohort" in web.get(f"/medical-research?plan={pid}").text
    med.review(registry, pid, ids[0], {"state": "screened_out", "note": "human override", "version": 0})
    assert med.overview(registry, pid)["records"][0]["state"] == "screened_out"


def test_review_during_model_call_wins(registry, config, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [{"abstract": PASSAGE}])

    def chat(*args, **kwargs):
        med.review(registry, pid, ids[0], REVIEW)
        return SimpleNamespace(data={"decision": "exclude", "quote": PASSAGE, "reason": "irrelevant"})

    result = med.suggest(registry, config, SimpleNamespace(chat_json=chat), pid, ids)
    row = med.overview(registry, pid)["records"][0]
    assert result["updated"] == 0 and result["skipped"] == 1
    assert row["state"] == "included" and "suggestion" not in row


def test_legacy_abstract_cutoff_is_not_assumed_complete():
    text = "x" * 12000
    assert not med._can_suggest({"abstract": text}, "pending")
    assert med._can_suggest(med._article({"abstract": text}), "pending")


def test_pmid_trial_and_doi_links_exclude_conflicts(config, registry, monkeypatch, pdfs, catalog):
    pid, _ = seed(registry, monkeypatch, [{"journal": "Abbreviated", "journal_issns": "1000-0001"},
                                          {"doi": "10.1000/ambiguous"}, {"doi": "10.1000/unique"}])
    paper = registry.create_paper(status="done", trial=1, meta_json='{"pmid":100}')
    registry.upsert_file("sha", str(pdfs["paper"]), 100, 1, paper)
    registry.create_paper(status="ignored", meta_json='{"pmid":"100"}')
    registry.create_paper(status="done", meta_json='{"pmid":"101"}')
    registry.create_paper(status="done", doi="10.1000/ambiguous")
    doi = registry.create_paper(status="done", doi="10.1000/unique")
    rows = med.overview(registry, pid)["records"]
    assert rows[0]["paper_id"] == paper and rows[0]["trial"]
    assert rows[1]["library_conflict"] and "paper_id" not in rows[1] and rows[2]["paper_id"] == doi
    web = client(config, registry)
    page = web.get(f"/medical-research?plan={pid}").text
    for link in (f"/?id={paper}", f"/reader/{paper}", f"/medical-results?ids={paper}"):
        assert link in page
    assert "试读区" in page and "Area B · Q1 · 4/43" in page and "IF 6.7" in page and "Test area" in page
    assert 'id="mr-category"' in page and 'id="mr-cas"' in page and 'id="mr-min-if"' in page
    assert f'/reader/{doi}"' not in page


def test_delta_includes_continuations_and_ignores_failed_runs(registry, monkeypatch, config):
    monkeypatch.setattr(med, "LIMIT", 1)
    pid = med.save_plan(registry, PLAN)
    calls = iter(["11", "12", None, "12", "13"])

    def fetch(*args):
        if pmid := next(calls):
            return 2, 1, [med._article(dict(pmid=pmid, title=f"Title {pmid}"))], "", ""
        raise RuntimeError

    monkeypatch.setattr(med, "_fetch", fetch)
    for prior in (None, 1, None, None, 4):
        med.search(registry, None, pid, "pubmed", previous=prior)
    med.review(registry, pid, 1, {"state": "unavailable", "note": "missing PDF", "version": 0})
    med.review(registry, pid, 2, REVIEW)
    med.review(registry, pid, 3, {"state": "screened_out", "note": "reason", "version": 0})
    view = med.overview(registry, pid)
    assert view["searches"][3]["diff"] == {"prior": 1, "new": [3], "absent": [1]}
    assert view["flow"] == {"screened": 3, "sought": 2, "assessed": 1}
    assert view["retrieved"] == 4 and view["duplicates"] == 1 and view["failures"] == 1
    assert "本次新出现" in med.report(view, str)
    page = client(config, registry).get(f"/medical-research?plan={pid}").text
    assert "本次新出现" in page and "全文未获取 · missing PDF · 1" in page


def test_exports_escape_records_and_keep_human_decisions_separate(config, registry, monkeypatch, catalog):
    pid, ids = seed(registry, monkeypatch, [{"title": "=formula & {a} \\input{evil}\nER  - injected",
                                          "authorString": "Ana Li, Ben Wu", "abstract": ABSTRACT,
                                          "doi": "10.1000/test", "journal_issns": "2000-000X"}, {}])
    med.review(registry, pid, ids[0], {**REVIEW, "note": "@formula <script>bad</script>"})
    web = client(config, registry)
    remote = {remote_web.HEADER: remote_web.SECRET}
    page = f"/medical-research/{pid}."
    for fmt in ("csv", "xlsx", "ris", "bib", "md"):
        assert web.get(page+fmt, headers=remote).status_code == 403
        assert "attachment" in web.get(page+fmt).headers["content-disposition"]
    assert web.get(page+"foo").status_code == web.get(page+"csv?scope=oops").status_code == 400
    rows = list(csv.DictReader(io.StringIO(web.get(page+"csv").content.decode("utf-8-sig"))))
    assert len(rows) == 2 and rows[0]["title"].startswith("'=") and rows[0]["note"].startswith("'@")
    assert rows[0]["state"] == "included" and rows[0]["impact_factor"] == "6.7" and rows[0]["cas_zone"] == "1"
    assert rows[0]["jcr_quartiles"] == "Q1/Q2" and rows[0]["abstract"].endswith("HR > 1.")
    book = office.preview(web.get(page+"xlsx?scope=included").content, ".xlsx")
    cells = book["sheets"][0]["cells"]
    assert all(not formula and n <= 2 for _, n, _, formula in cells)
    assert any(raw.startswith("=formula") for _, _, raw, _ in cells)
    ris = web.get(page+"ris?scope=included").text
    assert ris.count("\nER  -") == 1 and "AU  - Ana Li\nAU  - Ben Wu" in ris and "AN  - 100" in ris
    bib = web.get(page+"bib").text
    assert bib.count("@article{research") == 2 and "\\input" not in bib and "\\&" in bib
    assert "@formula" not in bib + ris and "p < 0.05 and HR > 1." in ris
    md = web.get(page+"md").text
    assert "JCR 2025" in md and "Area A" in md and "<script>" not in md
