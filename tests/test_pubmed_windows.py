"""Exercise the subscription path including real XML parsing, deduplication and restart."""
from datetime import date, timedelta

import httpx
import pytest

from papermap import tracking


class Fixture(tracking.PubMedSource):
    def __init__(self, count=123):
        super().__init__(None)
        self.count = count
        self.searched, self.fetched = [], []
        self.stop = None

    def _get(self, path, params):
        if path == "esearch.fcgi":
            self.searched.append(params["term"])
            ids = [str(i + 1) for i in range(min(params["retmax"], self.count))]
            return httpx.Response(200, json={"esearchresult": {"count": str(self.count), "idlist": ids}})
        assert path == "efetch.fcgi"
        ids = params["id"].split(",")
        self.fetched.append(ids)
        if ids[0] == self.stop:
            raise RuntimeError("timeout")
        def article(i):
            kind = "Editorial" if i == "120" else "Journal Article"
            return (f"<PubmedArticle><MedlineCitation><PMID>{i}</PMID><Article>"
                    f"<ArticleTitle>Study {i}</ArticleTitle><PublicationType>{kind}</PublicationType>"
                    "</Article></MedlineCitation></PubmedArticle>")
        return httpx.Response(200, text="<PubmedArticleSet>" + "".join(map(article, ids)) + "</PubmedArticleSet>")


def setup(registry):
    tracking.sync_watches(registry)
    wid = tracking.add_query_watch(registry, "Trial", "SEER[tiab]", kind="pubmed")
    return registry.one("SELECT * FROM track_watches WHERE id=?", (wid,))


def run(registry, watch, src, today, last=None):
    batch = tracking._Round(registry, {"per_query": 50}, today)
    batch.check(watch, "pubmed", src, last)
    return registry.one("SELECT * FROM track_cursors WHERE watch_id=?", (watch["id"],))


def progress(registry):
    return registry.one("SELECT * FROM track_pubmed_windows")


def test_complete_before_success_and_deduplicate(registry):
    watch = setup(registry)
    src, day = Fixture(), date.today()
    cursor = run(registry, watch, src, day)
    assert list(map(len, src.fetched)) == [50, 50, 23]
    assert cursor["last_found"] == 122 and cursor["last_success"] == str(day)
    p = progress(registry)
    assert (p["total"], p["fetched"], p["filtered"], p["added"], p["duplicates"]) == (123, 123, 1, 122, 0)
    assert p["ids"] is None and p["finished"]
    cursor = run(registry, watch, src, day + timedelta(days=1), str(day))
    assert cursor["last_found"] == 0 and progress(registry)["duplicates"] == 122
    assert registry.one("SELECT count(*) FROM track_candidates")[0] == 122


def test_interrupted_round_resumes_frozen_ids_and_window(registry):
    watch, src, day = setup(registry), Fixture(), date.today()
    src.stop = "51"
    first = run(registry, watch, src, day)
    assert first["last_success"] is None and first["last_error"] == "timeout"
    assert progress(registry)["fetched"] == 50
    src.stop = None
    retry = run(registry, watch, src, day + timedelta(days=12))
    assert [xs[0] for xs in src.fetched] == ["1", "51", "51", "101"] and len(src.searched) == 1
    assert retry["last_found"] == 122 and retry["last_success"] == str(day)
    assert not retry["last_error"]
    assert registry.one("SELECT count(*) FROM track_hits")[0] == 122


def test_new_query_drops_old_pending_ids(registry):
    watch, src = setup(registry), Fixture()
    src.stop = "51"
    run(registry, watch, src, date.today())
    tracking.set_watch(registry, watch["id"], query="other[tiab]")
    assert progress(registry) is None
    assert registry.one("SELECT count(*) FROM track_candidates")[0] == 50


@pytest.mark.parametrize("response", [
    {"count": "3", "idlist": ["1", "2"]}, {"count": "2", "idlist": ["2", "2"]},
    {"idlist": []}, {"count": "-1", "idlist": ["1"]},
])
def test_invalid_search_cannot_advance(registry, response):
    watch, src, day = setup(registry), Fixture(), date.today()
    src._esearch = lambda term, n: response
    bad = run(registry, watch, src, day)
    assert bad["last_success"] is None and bad["last_error"] and not src.fetched
    del src._esearch
    src.count = 0
    ok = run(registry, watch, src, day + timedelta(days=12))
    assert (day - timedelta(days=30)).strftime("%Y/%m/%d") in src.searched[0]
    assert not ok["last_error"] and progress(registry)["total"] == 0


def test_budget_defers_instead_of_advancing(registry, monkeypatch):
    monkeypatch.setattr(tracking.pubmed_watch, "BATCHES_PER_PASS", 2)
    src, watch, day = Fixture(), setup(registry), date.today()
    assert run(registry, watch, src, day)["last_error"] == "pending_batches"
    assert progress(registry)["fetched"] == 100
    assert run(registry, watch, src, day)["last_found"] == 122
    assert len(src.searched) == 1


def test_day_and_uid_splitting(monkeypatch):
    import re
    monkeypatch.setattr(tracking.pubmed_watch, "SEARCH_LIMIT", 2)
    src, day = Fixture(), date(2025, 3, 2)

    def shard(term, limit):
        dates = re.findall(r'"(\d{4}/\d{2}/\d{2})"', term)
        ids = [1, 2, 3, 4, 5] if dates[0].endswith("01") else []
        if dates[1].endswith("02"):
            ids += [6, 7]
        if match := re.search(r"(\d+):(\d+)\[uid\]", term):
            lo, hi = map(int, match.groups())
            assert hi <= 2**31 - 1
            ids = [i for i in ids if lo <= i <= hi]
        return {"count": str(len(ids)), "idlist": list(map(str, ids[:limit]))}
    src._esearch = shard
    found = tracking.pubmed_watch.complete_ids(src, "SEER", day - timedelta(days=1), day)
    assert found == list("1234567")


def test_rollback_if_storage_fails_mid_batch(registry, monkeypatch):
    src, watch = Fixture(4), setup(registry)
    real = tracking.upsert

    def store(*args, **kwargs):
        if args[1]["pmid"] == "3":
            raise RuntimeError("disk")
        return real(*args, **kwargs)
    monkeypatch.setattr(tracking, "upsert", store)
    assert run(registry, watch, src, date.today())["last_success"] is None
    assert progress(registry)["fetched"] == 0 and not registry.one("SELECT 1 FROM track_candidates")
