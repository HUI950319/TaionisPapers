"""Read-only query comparison using explicit reference PMIDs and prior watch decisions."""
import re

from papermap import remote_web, tracking
from .test_reader import client
from .test_tracking import rec
from .test_web import _token


def test_reference_set_is_scoped_local_and_does_not_save(config, registry, pdfs, monkeypatch):
    c, _, _ = client(config, registry, pdfs)
    token = _token(c)
    wid = tracking.add_query_watch(registry, "Original", "old[tiab]", kind="pubmed")
    other = tracking.add_query_watch(registry, "Other", "other[tiab]", kind="pubmed")
    for pmid, status, which in [("12", "imported", wid), ("14", "dismissed", wid),
                                ("16", "new", wid), ("19", "imported", other), (None, "dismissed", wid)]:
        row = rec(None, f"Study {pmid}", pmid=pmid)
        row["openalex_id"] = str(pmid)
        cid, _ = tracking.upsert(registry, row, which, "pubmed", (set(), set(), set()))
        registry.execute("UPDATE track_candidates SET status=? WHERE id=?", (status, cid))
    calls = []

    def mock(self, term, limit):
        calls.append(term)
        if "[uid]" not in term:
            return {"count": "321", "idlist": ["1", "2", "3"]}
        assert set(re.findall(r"(\d+)\[uid\]", term)) == {"11", "12", "13", "14"}
        ids = ["11", "14"] if "old[tiab]" in term else ["11", "12"]
        return {"count": "2", "idlist": ids}
    monkeypatch.setattr(tracking.PubMedSource, "_esearch", mock)
    url = "/api/tracking/pubmed/compare"
    req = dict(query="new[tiab]", include="11, 11", exclude="13", recent=True,
               watch=wid, history=True, csrf=token)
    assert c.post(url, json={**req, "csrf": ""}).status_code == 403
    assert c.post(url, json=req, headers={remote_web.HEADER: remote_web.SECRET}).status_code == 403
    for invalid in [dict(include="0"), dict(include="12x"), dict(exclude="11"), dict(watch=45678),
                    dict(include=" ".join(map(str, range(1, 503))))]:
        assert not c.post(url, json={**req, **invalid}).json()["ok"]
    assert not calls
    report = c.post(url, json=req).json()
    assert report["ok"] and report["unavailable"] == 1
    assert report["current"]["count"] == 321 and report["current"]["matched"] == ["11", "12"]
    assert report["saved"]["matched"] == ["11", "14"] and report["titles"]["12"] == "Study 12"
    assert len(calls) == 4 and all("[EDAT]" in term for term in calls)
    assert registry.one("SELECT count(*) FROM track_candidates")[0] == 5
    assert registry.one("SELECT query FROM track_watches WHERE id=?", (wid,))[0] == "old[tiab]"
    tracking.set_watch(registry, wid, query="new[tiab]")
    assert next(w for w in tracking.watches(registry) if w["id"] == wid)["previous_query"] == "old[tiab]"
    assert "data-pm-compare" in c.get("/tracking").text


def test_no_silent_partial_comparison(config, registry, pdfs, monkeypatch):
    c, _, _ = client(config, registry, pdfs)
    req = dict(query="test", include="11 12", csrf=_token(c))
    url = "/api/tracking/pubmed/compare"
    for ids in [["11"], ["11", "11"], ["1", "11"]]:
        monkeypatch.setattr(tracking.PubMedSource, "_esearch", lambda *a: {"idlist": ids, "count": "2"})
        assert c.post(url, json=req).json()["ok"] is False
    monkeypatch.setattr(tracking.PubMedSource, "_esearch", lambda *a: {"idlist": [], "count": "0"})
    data = c.post(url, json=req).json()
    assert data["ok"] and data["saved"] is None and not data["current"]["matched"]
