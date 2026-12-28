"""Synthetic ShowJCR files only. The user's database is never required for tests."""
import re
import sqlite3
from contextlib import closing

import pytest

from papermap import screening, showjcr, tracking
from papermap.registry import now_iso
from .test_reader import client
from .test_tracking import PUBMED_XML


@pytest.fixture
def catalog(tmp_path, config):
    path = tmp_path / "sample.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE JCR2024 (Journal,ISSN,eISSN,"IF(2024)",Category,"IF Quartile(2024)");
            INSERT INTO JCR2024 VALUES ('Old name','1000-0001',NULL,5.3,'Area A; Area B','Q4');
            CREATE TABLE JCR2025 (Journal,ISSN,EISSN,"IF(2025)",Category_1,"IF Quartile(2025)_1",
                                  "IF Rank(2025)_1",Category_2,"IF Quartile(2025)_2","IF Rank(2025)_2");
            INSERT INTO JCR2025 VALUES
              ('Sample Clinical','1000-0001','2000-000X',6.7,'Area A','Q2','21/50','Area B','Q1','4/43'),
              ('Same name','3000-0001',NULL,2.8,'Area B','Q3','30/43',NULL,NULL,NULL),
              ('Same name','4000-0001',NULL,1.3,'Area C','Q4','42/43',NULL,NULL,NULL),
              ('Small Journal','5000-0001',NULL,'<0.1','Area C','N/A',NULL,NULL,NULL,NULL);
            CREATE TABLE FQBJCR2025 (Journal,"ISSN/EISSN","大类","大类分区",Top);
            INSERT INTO FQBJCR2025 VALUES ('Sample Clinical','1000-0001','Test area','1 [23/500]','是'),
                                          ('Same name','3000-0001','Test area','3 [250/500]','否');
        """)
    config.raw["tracking"] = {"showjcr_db": str(path), "translate": False, "model_rank": False}
    return showjcr.load(config)


def test_match_issn_unique_title_and_ambiguity(catalog):
    def find(name, ids="", preprint=False):
        return catalog.lookup(dict(journal=name, journal_issns=showjcr.issns(ids), is_preprint=preprint))

    result = find("Abbreviation", "2000-000x")
    assert result["by_issn"] and result["jcr"]["factor"] == 6.7
    assert catalog.factors(result) == [(2024, 5.3), (2025, 6.7)]
    assert result["jcr"]["categories"] == [("Area A", "Q2", "21/50"), ("Area B", "Q1", "4/43")]
    assert result["cas"]["zone"] == "1" and result["cas"]["top"]
    assert not find("sample  CLINICAL")["by_issn"]
    assert not find("Sample Clinical", "6666-1111")
    assert not find("Sample Clinical", "1000-0001", True)
    assert not find("Same name")
    assert find("Same name", "30000001")["jcr"]["factor"] == 2.8
    assert not find("Same name", "3000-0001/4000-0001")
    assert not find("Unknown", "1000-0001/4000-0001")
    assert find("Small Journal")["jcr"]["factor"] == "<0.1"


def test_disabled_missing_invalid_and_replaced_catalog(config, tmp_path, catalog):
    path = tmp_path / "sample.db"
    assert showjcr.load(config) is catalog
    with closing(sqlite3.connect(path)) as db:
        db.execute('UPDATE JCR2025 SET "IF(2025)"=8 WHERE Journal="Sample Clinical"')
        db.execute("CREATE TABLE Extra (v)")
        db.commit()
    assert showjcr.load(config) is not catalog
    missing = tmp_path / "missing.db"
    config.raw["tracking"]["showjcr_db"] = str(missing)
    assert showjcr.load(config) is None and not missing.exists()
    missing.write_bytes(b"malformed database")
    assert showjcr.load(config) is None
    config.raw["tracking"] = {}
    assert showjcr.load(config) is None


def test_if_threshold_uses_only_known_bounds(registry, catalog):
    tracking.ensure_schema(registry)
    registry.execute("""INSERT INTO track_candidates
        (title,title_key,journal,created_at,updated_at)
        VALUES ('Small','small','Small Journal','t','t'), ('Unknown','unknown','Other','t','t')""")
    assert tracking.counts(registry, journal_ids=catalog.eligible(registry, "", "", 0)) == {"new": 1}
    assert not tracking.counts(registry, journal_ids=catalog.eligible(registry, "", "", 0.05))


def test_source_ids_merge_on_duplicate(registry):
    xml = PUBMED_XML.replace("<Journal>", "<Journal><ISSN>2000-000X</ISSN>", 1).replace(
        "</MedlineCitation>", "<MedlineJournalInfo><ISSNLinking>1000-0001</ISSNLinking></MedlineJournalInfo></MedlineCitation>", 1)
    rec, = tracking.PubMedSource.parse(xml)
    assert rec["journal_issns"] == "10000001 2000000X"
    assert tracking.OpenAlexSource.parse({"primary_location": {"source": {"issn_l": "1000-0001",
        "issn": ["2000-000X", "1000-0001"]}}})["journal_issns"] == rec["journal_issns"]
    assert tracking.EuropePMC.parse({"source": "MED", "pmid": "1", "journalInfo": {
        "journal": {"issn": "1000-0001", "essn": "2000-000X"}}})["journal_issns"] == rec["journal_issns"]
    tracking.sync_watches(registry)
    wid = tracking.add_query_watch(registry, "Test", "surgery")
    lib = tracking._library_keys(registry)
    cid, _ = tracking.upsert(registry, dict(rec, journal_issns=""), wid, "openalex", lib)
    assert tracking.upsert(registry, rec, wid, "pubmed", lib) == (cid, False)
    assert registry.one("SELECT journal_issns FROM track_candidates WHERE id=?", (cid,))[0] == rec["journal_issns"]


def test_filters_before_paging_and_scores(catalog, config, registry, pdfs):
    c, _, _ = client(config, registry, pdfs)
    screening.ensure_schema(registry)
    wid = tracking.add_query_watch(registry, "Test watch", "surgery")
    now = now_iso()
    with registry.transaction() as db:
        for i in range(1, 56):
            ids = "2000000X" if i < 28 else "40000001"
            db.execute("""INSERT INTO track_candidates
                (id,title,title_key,journal,journal_issns,score,pmid,created_at,updated_at)
                VALUES (?,?,?,'Clinical',?,?,?,?,?)""", (i, f"Item {i}", str(i), ids, i, str(i), now, now))
            db.execute("INSERT INTO track_hits VALUES (?,?,'pubmed',?)", (i, wid, now))
            db.execute("INSERT INTO track_lens_scores VALUES (1,?,9,'reason','','sig',?)", (i, now))
    query = "jcr=Q2&min_if=6.5&cas=1&origin=pmid"
    page = c.get("/tracking?" + query).text
    assert 'id="cand-27"' in page and 'id="cand-55"' not in page and 'id="cand-2"' not in page
    assert "Area B · Q1 · 4/43" in page and "IF 6.7" in page and "Top" in page
    assert "data-next-candidates" in page and "jcr=Q2&amp;cas=1&amp;min_if=6.5" in page
    assert 'id="cand-1"' in c.get("/tracking?" + query + "&offset=25").text
    assert 'id="cand-' not in c.get("/tracking?jcr=Q1&min_if=9").text
    assert 'id="cand-55"' in c.get("/tracking?" + query + "&candidate=55").text
    for bad in ("min_if=NaN", "min_if=-1", "jcr=Q5", "cas=7"):
        assert c.get("/tracking?" + bad).status_code == 400
    brief = c.get(f"/tracking/brief?watch={wid}&read=1").text
    assert "IF 6.7" in brief or "IF 1.3" in brief
    ordered = c.get("/tracking?journal_sort=if_desc").text
    assert re.findall(r'id="cand-(\d+)"', ordered) == [str(i) for i in range(27, 2, -1)]
    assert "journal_sort=if_desc" in ordered
    assert 'id="cand-55"' in c.get("/tracking?journal_sort=jcr_desc").text
    brief = c.get(f"/tracking/brief?watch={wid}&read=1&journal_sort=if_desc&jcr=Q1").text
    assert "IF 6.7" in brief and "IF 1.3" not in brief
    ids = catalog.eligible(registry, "Q1", "1", 6.7)
    assert tracking.counts(registry, journal_ids=ids) == {"new": 27}
    assert tracking.folded_count(registry, journal_ids=ids) == 0
    lens = {"id": 1, "sig": "sig", "name": "Lens", "broken": False}
    items, more = screening.shortlist(registry, [lens], journal_ids=ids)
    assert more and items[0]["id"] == 27 and all(i["id"] < 28 for i in items)
    assert tracking.candidates(registry, lens=lens, min_score=8, journal_ids=ids)[0]["id"] == 27
    sorted_ids = catalog.eligible(registry, "", "", None, order="if_desc")
    options = dict(journal_ids=sorted_ids, journal_order=True)
    assert tracking.candidates(registry, lens=lens, min_score=8, **options)[0]["id"] == 27
    first, more = screening.shortlist(registry, [lens], **options)
    assert more and first[0]["id"] == 27
    next_page, _ = screening.shortlist(registry, [lens], offset=27, **options)
    assert next_page[0]["id"] == 55
    config.raw["tracking"]["showjcr_db"] = "missing.db"
    assert 'id="cand-' not in c.get("/tracking?" + query).text
    assert 'id="cand-55"' in c.get("/tracking").text


def test_library_journal_paging_filters_and_selection(config, registry, catalog):
    from .test_library_paging import ids, populate
    from .test_web import client as web_client

    web = web_client(config, registry)
    populate(registry, 209)
    registry.execute("UPDATE papers SET journal='Sample Clinical' WHERE id%3=1")
    registry.execute("""UPDATE papers SET journal='Other title',meta_json='{"issn":"3000-0001"}' WHERE id%3=2""")
    registry.execute("UPDATE papers SET trial=1 WHERE id=209")
    registry.execute("UPDATE papers SET status='ignored' WHERE id=208")
    registry.execute("UPDATE papers SET starred=1 WHERE id<=150")
    groups = [[i for i in range(207, 0, -1) if i % 3 == n] for n in (1, 2, 0)]
    expected = sum(groups, [])

    def page(**opts):
        return web.get("/papers/list", params={"journal_sort": "if_desc", **opts}).text

    assert ids(page()) == expected[:80]
    assert ids(page(before=expected[79])) == expected[80:160]
    assert ids(page(after=expected[160])) == expected[80:160]
    assert ids(page(start=160)) == expected[160:]
    assert ids(page(focus=expected[166])) == expected[166:]
    assert ids(page(journal_sort="if_asc")) == (groups[1] + groups[0])[:80]
    assert ids(page(journal_sort="jcr_asc")) == expected[:80]
    assert ids(page(journal_sort="jcr_desc")) == (groups[1] + groups[0])[:80]
    assert ids(page(journal_sort="cas_asc")) == expected[:80]
    assert ids(page(journal_sort="cas_desc")) == (groups[1] + groups[0])[:80]
    assert ids(page(jcr="Q2", cas="1", min_if="6.7")) == groups[0]
    assert 'data-list-total="69"' in page(jcr="Q1")
    assert ids(page(q="number 1", status="starred", jcr="Q1")) == [
        i for i in groups[0] if i <= 150 and str(i).startswith("1")]
    assert ids(page(c="trial", jcr="Q3")) == [209]
    assert ids(page(status="ignored", jcr="Q1")) == [208]
    args = dict(first=expected[15], last=expected[171], journal_sort="if_desc")
    assert web.get("/papers/selection", params=args).json() == list(map(str, expected[15:172]))
    assert web.get("/papers/selection", params={**args, "cas": "1"}).json() == []
    assert web.get("/papers/list?journal_sort=unknown").status_code == 400
    assert ids(web.get("/papers/list").text) == list(range(207, 127, -1))


def test_paper_detail_reader_history_and_preprint(config, registry, catalog, pdfs):
    from .conftest import OWN_DOI

    web, _, _ = client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    registry.update_paper(pid, journal="Clinical abbreviation", meta_json={"journal_issns": "2000-000X"})
    for url in ("/", "/papers/list", f"/paper/{pid}/panel", f"/reader/{pid}", f"/reader/{pid}?embed=1"):
        response = web.get(url)
        assert response.status_code == 200
        page = response.text
        assert "IF 6.7" in page and "JCR Q1" in page and "journal-grade-1" in page
        if url.endswith("/panel"):
            assert "2024 · <b>5.3" in page and "2025 · <b>6.7" in page
            assert "Area A · Q2" in page and "Area B · Q1" in page and "Area A; Area B" not in page
        if "/reader/" in url:
            assert "reader-journal" in page and "Clinical abbreviation" in page
    registry.update_paper(pid, journal="Sample Clinical", meta_json={"type": "posted-content"})
    assert "IF 6.7" not in web.get("/papers/list").text
    assert "reader-journal" not in web.get(f"/reader/{pid}").text
    assert "IF 6.7" not in web.get("/papers/list?jcr=Q1").text


def test_parse_journal_ids_and_manual_edit(config, registry, catalog):
    from papermap import metadata, paper_meta
    from .test_pipeline import make_pipeline

    cr = metadata.parse_crossref({"ISSN": ["1000-0001", "2000-000X"], "container-title": ["Sample Clinical"]})
    oa = metadata.parse_openalex({"primary_location": {"source": {"issn_l": "1000-0001"}}})
    assert cr["journal_issns"] == "10000001 2000000X"
    assert oa["journal_issns"] == "10000001"
    assert metadata.merge({"title": "Example"}, oa)["journal_issns"] == "10000001"
    pid = registry.create_paper(title="Example", journal="Sample Clinical", status="done",
                                meta_json=cr, locked_fields='["journal"]')
    registry.update_paper(pid, journal="Other", meta_json={"journal": "Other", "journal_issns": "30000001"})
    assert catalog.paper(registry.get_paper(pid))["jcr"]["factor"] == 6.7
    pipeline, _ = make_pipeline(config, registry)
    paper_meta.save(pipeline, pid, {"journal": "Small Journal"})
    assert catalog.paper(registry.get_paper(pid))["jcr"]["factor"] == "<0.1"


def test_metrics_in_partial_rows_and_remote_privacy(config, registry, catalog, pdfs):
    from papermap import projects, remote_web
    from .conftest import OWN_DOI

    web, _, _ = client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    registry.update_paper(pid, journal="Abbrev.", meta_json={"journal_issns": "2000-000X"}, needs_review=1)
    project = projects.create(registry, "Journal tests")
    projects.link(registry, project, "paper", pid)
    for url in (f"/project/{project}", f"/compare?ids={pid}", "/review"):
        response = web.get(url)
        assert response.status_code == 200 and "IF 6.7" in response.text, url
    registry.update_paper(pid, trial=1, status="awaiting_pdf")
    for url in ("/awaiting", "/trial/tidy", "/?c=trial"):
        page = web.get(url).text
        assert "IF 6.7" in page and "journal-if-2" in page, url
    remote = web.get("/?c=trial&jcr=Q4", headers={remote_web.HEADER: remote_web.SECRET})
    assert remote.status_code == 200 and "Abbrev." in remote.text
    assert "IF 6.7" not in remote.text and "journal-library-form" not in remote.text
    registry.update_paper(pid, journal="Sample Clinical", meta_json={"type": "preprint"})
    assert "IF 6.7" not in web.get("/awaiting").text


def test_citing_works_show_journal_metrics(config, registry, catalog, monkeypatch):
    from papermap import citations
    from .test_web import client as web_client

    web = web_client(config, registry)
    monkeypatch.setattr(citations, "citing_works", lambda *args: [
        {"journal": "Short", "journal_issns": "10000001"}, {"journal": "Sample Clinical", "is_preprint": True}])
    response = web.get("/api/citations/1/citing").json()
    assert response["ok"]
    cited, preprint = response["works"]
    assert "IF 6.7" in cited["journal_html"] and "JCR Q1/Q2" in cited["journal_html"]
    assert not preprint["journal_html"]
