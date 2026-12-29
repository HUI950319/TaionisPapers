"""No live metadata or user library. Corrections must be reversible and source-bound."""
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from papermap import medical_identity as mi, screening, tracking


def sample(registry, *, title="Thyroid surgery in adults", doi="10.1234/ref", pmid="100"):
    screening.ensure_schema(registry)
    return registry.execute("""INSERT INTO track_candidates(title,title_key,pmid,doi,landing,oa_urls_json,
        created_at,updated_at) VALUES(?,?,?,?,?,?,'original','original')""",
        (title, title, pmid, doi, "https://doi.org/"+doi, '["https://example.org/a", "pmc:PMC999"]')).lastrowid


def source(title="Thyroid surgery in adults", current="10.1234/current", pmid="100", ref="10.1234/ref"):
    xml = f"""<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article>
      <ArticleTitle>{title}.</ArticleTitle></Article></MedlineCitation><PubmedData><ArticleIdList>
      <ArticleId IdType="doi">{current}</ArticleId><ArticleId IdType="pmc">PMC123</ArticleId></ArticleIdList>
      <ReferenceList><Reference><ArticleIdList><ArticleId IdType="doi">{ref}</ArticleId>
      <ArticleId IdType="pmc">PMC999</ArticleId></ArticleIdList></Reference></ReferenceList>
      </PubmedData></PubmedArticle></PubmedArticleSet>"""
    return SimpleNamespace(request=lambda *a, **kw: httpx.Response(200, text=xml))


def row(registry):
    return dict(registry.one("SELECT * FROM track_candidates WHERE id=1"))


def test_preview_backup_apply_recheck_and_undo(registry):
    cid = sample(registry)
    lid = screening.save_lens(registry, dict(kind="custom", name="SEER", keywords="research"))
    registry.execute("INSERT INTO track_lens_scores VALUES(?,?,7,'old reason','','abc','old')", (lid, cid))
    registry.execute("INSERT INTO track_medical_reviews VALUES(?,?,'used','cohort','keep','old')", (lid, cid))
    before = row(registry)
    assert mi.overview(registry)["counts"]["unchecked"] == 1
    assert mi.verify(registry, source()) == {"checked": 1, "failed": 0}
    preview = mi.overview(registry)
    assert preview["counts"]["repairable"] == 1 and mi.blocked(registry, cid)
    assert row(registry) == before
    result = mi.apply(registry, preview["token"])
    assert result["updated"] == 1
    updated = row(registry)
    assert updated["doi"] == "10.1234/current" and updated["landing"].endswith("/10.1234/current")
    assert json.loads(updated["oa_urls_json"]) == ["https://example.org/a", "pmc:PMC123"]
    assert not mi.blocked(registry, cid)
    [backup] = (registry.db_path.parent / "identity-backups").glob("*.db")
    with sqlite3.connect(backup) as saved:
        assert saved.execute("SELECT doi FROM track_candidates").fetchone()[0] == before["doi"]
    with pytest.raises(mi.IdentityError):
        mi.apply(registry, preview["token"])
    mi.verify(registry, source())
    assert mi.overview(registry)["counts"]["matched"] == 1
    assert mi.rollback(registry, result["batch"])["updated"] == 1
    assert row(registry) == before and mi.blocked(registry, cid)
    assert registry.one("SELECT note FROM track_medical_reviews")[0] == "keep"
    assert registry.one("SELECT reason FROM track_lens_scores")[0] == "old reason"
    with pytest.raises(mi.IdentityError):
        mi.rollback(registry, result["batch"])


@pytest.mark.parametrize("change", [{"title":"Unrelated study"}, {"ref":"10.1234/unknown"}, {"current":""}])
def test_missing_evidence_does_not_replace_old_identifiers(registry, change):
    cid = sample(registry)
    mi.verify(registry, source(**change))
    assert mi.blocked(registry, cid)
    assert mi.overview(registry)["counts"]["conflict"] == 1
    mi.verify(registry, source(pmid="999"))
    assert mi.blocked(registry, cid)
    assert mi.overview(registry)["counts"]["unavailable"] == 1


def test_no_overwrite_on_concurrent_change_or_backup_failure(registry, monkeypatch):
    sample(registry)
    mi.verify(registry, source())
    token = mi.overview(registry)["token"]
    registry.execute("UPDATE track_candidates SET title='Changed'")
    assert mi.overview(registry)["counts"]["stale"] == 1
    with pytest.raises(mi.IdentityError):
        mi.apply(registry, token)
    mi.verify(registry, source(title="Changed"))
    with monkeypatch.context() as m:
        m.setattr(mi, "_backup", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises((mi.IdentityError, OSError)):
            mi.apply(registry, mi.overview(registry)["token"])
    assert not mi.overview(registry)["batch"]
    batch = mi.apply(registry, mi.overview(registry)["token"])["batch"]
    registry.execute("UPDATE track_candidates SET landing='new link'")
    with pytest.raises(mi.IdentityError):
        mi.rollback(registry, batch)
    assert row(registry)["landing"] == "new link"


def test_shared_doi_and_missing_pmid_do_not_auto_merge(registry):
    sample(registry)
    sample(registry, doi="10.1234/current", pmid=None)
    mi.verify(registry, source())
    counts = mi.overview(registry)["counts"]
    assert counts["no_pmid"] == counts["conflict"] == 1
    assert counts["repairable"] == 0
    registry.create_paper(doi="10.1234/ref", title="Wrong paper", status="done")
    tracking.sync_library(registry)
    assert row(registry)["status"] == "new"


def test_subsequent_harvest_is_not_permission_to_change_identifiers(registry):
    from papermap import gaps

    gaps.ensure_schema(registry)
    cid = sample(registry)
    before = row(registry)
    wid = tracking.add_query_watch(registry, "survival", "thyroid", kind="pubmed")
    item = dict(title=before["title"], doi="10.1234/current", pmid="100", oa_urls=["pmc:PMC123"])
    with registry.transaction():
        assert tracking.upsert(registry, item, wid, "pubmed", (set(), set(), set())) == (cid, False)
    assert mi.blocked(registry, cid)
    assert row(registry)["oa_urls_json"] == before["oa_urls_json"]
    mi.verify(registry, source())
    batch = mi.apply(registry, mi.overview(registry)["token"])["batch"]
    registry.execute("UPDATE track_candidates SET status='wanted'")
    assert not mi.blocked(registry, cid)
    with pytest.raises(mi.IdentityError):
        mi.rollback(registry, batch)


def test_never_merge_different_pmids_into_same_candidate(registry):
    from papermap import gaps

    gaps.ensure_schema(registry)
    cid = sample(registry)
    wid = tracking.add_query_watch(registry, "survival", "thyroid", kind="pubmed")
    item = dict(title="Another article about the same topic", doi="10.1234/ref", pmid="101")
    args = registry, item, wid, "pubmed", (set(), set(), set())
    other, added = tracking.upsert(*args)
    assert added and other != cid
    assert tracking.upsert(*args) == (other, False)
    assert mi.unsafe_ids(registry, [cid, other]) == {cid, other}
    assert row(registry)["pmid"] == "100"
