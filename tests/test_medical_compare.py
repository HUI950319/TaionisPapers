"""Lens-specific PubMed comparisons with a fake ESearch service and a temporary library."""
import json
import re

import pytest

from papermap import medical_triage as triage, screening, tracking
from .test_medical_triage import REMOTE, lenses, make_choices, original, save  # noqa: F401
from .test_web import _token, client

PAGE = "/medical-compare"
API = "/api/medical-compare/"
QUERIES = ["SEER[tiab]", "SEER[tiab] AND thyroid", "SEER[tiab] OR thyroid"]


@pytest.fixture
def trial(config, registry, lenses, monkeypatch):
    lens, _ = lenses
    save(registry, lens, make_choices([1, 2, 3]) + make_choices([4, 5, 6], "exclude"), "private note")
    wid = tracking.add_query_watch(registry, "Original <b>", QUERIES[0], kind="pubmed")
    registry.execute("INSERT INTO track_hits VALUES (1,?,'pubmed','today')", (wid,))
    tracking.add_query_watch(registry, "Other", "test")
    registry.execute("INSERT INTO track_cursors(watch_id,source,last_success) VALUES(?,'pubmed','2025-01-01')", (wid,))
    registry.execute("""INSERT INTO track_pubmed_windows(watch_id,query,since,through,ids,total)
        VALUES(?,?,'2025-01-02','2025-01-04','["5"]',1)""", (wid, QUERIES[0]))
    registry.execute("""INSERT INTO papers(title,created_at,updated_at,meta_json)
        VALUES('Library record','now','now','{"pmid":800}')""")
    calls = []

    def search(self, term, limit):
        assert "private note" not in term and "alert()" not in term
        calls.append((term, limit))
        slot = next(i for i, q in enumerate(QUERIES) if term.startswith(f"({q}) AND ("))
        if "[EDAT]" in term:
            assert "[uid]" not in term
            ids = [["101", "107", "700", "800"], ["101", "700"], ["106", "700", "800", "900"]][slot]
        else:
            assert set(re.findall(r"(\d+)\[uid\]", term)) == {"101", "102", "103", "104", "105", "106"}
            ids = [["101", "104"], ["101", "102"], ["101", "102", "103", "106"]][slot]
        return dict(count=str(len(ids)), idlist=ids, querytranslation="Parsed <b>")

    monkeypatch.setattr(tracking.PubMedSource, "_esearch", search)
    web = client(config, registry)
    html = web.get(PAGE, params={"lens": lens["id"]}).text
    scope = re.search(r'data-scope="([^"]+)"', html)
    assert scope and not calls, html[:200]
    common = dict(csrf=_token(web), lens=lens["id"], sig=lens["sig"], scope=scope[1], watch=wid)
    return web, common, calls


def preview(web, common, queries=QUERIES):
    body = dict(common, queries=queries)
    result = web.post(API + "preview", json=body).json()
    assert result["ok"]
    return dict(body, token=result["token"], confirm=True)


def run(web, common):
    result = web.post(API + "run", json=preview(web, common)).json()
    assert result["ok"]
    return result["version"]


def test_page_defaults_and_manual_mode(config, registry):
    web = client(config, registry)
    assert "请先在" in web.get(PAGE).text
    assert web.get(PAGE + "?lens=999").status_code == 404
    assert web.get(PAGE, headers=REMOTE).status_code == 403


def test_zero_labels_manual_comparison_and_explicit_watch_choice(config, registry, lenses, monkeypatch):
    lens, other = lenses
    wid = tracking.add_query_watch(registry, lens["name"], "thyroid[tiab]", kind="pubmed")
    web = client(config, registry)
    assert f'data-watch="{wid}"' in web.get(PAGE).text
    html = web.get(PAGE, params={"lens": other["id"]}).text
    assert 'data-watch="0"' in html and "thyroid[tiab]" not in html and '去速筛' in html
    assert "thyroid[tiab]" in web.get(PAGE, params={"lens": other["id"], "watch": wid}).text
    common = dict(csrf=_token(web), lens=other["id"], sig=other["sig"], watch=0,
                  scope=re.search(r'data-scope="([^"]+)"', html)[1])
    terms = []

    def empty(self, term, limit):
        terms.append(term)
        return dict(count="0", idlist=[])

    monkeypatch.setattr(tracking.PubMedSource, "_esearch", empty)
    payload = preview(web, common, [QUERIES[0], "", QUERIES[2]])
    assert not terms
    version = web.post(API + "run", json=payload).json()["version"]
    assert len(terms) == 2 and all("[EDAT]" in term and "[uid]" not in term for term in terms)
    html = web.get(PAGE, params={"lens": other["id"], "version": version}).text
    assert 'data-item="2"' in html and '<td>—</td>' in html and '0 / 0' in html


def test_reference_cap_balances_groups_and_keeps_all_eligible_pmids(registry, lenses):
    from papermap import medical_compare as compare

    lens, _ = lenses
    save(registry, lens, make_choices([1, 2, 3]) + make_choices([4, 5, 6], "exclude"))
    registry.execute("UPDATE track_candidates SET pmid='101' WHERE id=4")
    registry.execute("UPDATE track_candidates SET pmid=NULL WHERE id=5")
    data = triage.insights(registry, lens)
    plan = compare.preview(QUERIES, data, None)
    assert plan["include"] == ["102", "103"] and plan["exclude"] == ["106"]
    assert plan["missing"] == plan["conflicts"] == 1
    data["include"] = list(map(str, range(1000, 1400)))
    data["exclude"] = list(map(str, range(2000, 2400)))
    plan = compare.preview(QUERIES, data, None)
    assert len(plan["include"]) == len(plan["exclude"]) == 250 and plan["skipped"] == 300
    data["include"] = data["include"][:150]
    plan = compare.preview(QUERIES, data, None)
    assert len(plan["exclude"]) == 350 and plan["requests"] == 42


def test_proposals_local_preview_and_direct_access(registry, lenses, trial):
    web, common, calls = trial
    html = web.get(PAGE).text
    assert 'Original &lt;b&gt;' in html and "<b>Original <b>" not in html
    assert '(SEER[tiab]) AND (&#34;thyroid&#34;[tiab])' in html
    assert '(SEER[tiab]) OR (&#34;thyroid&#34;[tiab])' in html
    assert "private note" not in html and "Original <b>" not in html
    assert 'thyroid&#34;[tiab]' not in web.get(PAGE, params={"lens": lenses[1]["id"]}).text
    assert web.get(PAGE + "?watch=2").status_code == 404
    for action in ("preview", "run", "draft", "status"):
        assert web.post(API + action, json=common, headers=REMOTE).status_code == 403
        assert web.post(API + action, json=dict(common, csrf="bad")).status_code == 403
    for bad in (None, 3, [], ["a"], ["a", "a ", "a"], ["bad)", "b"], ["a", True], ["a"] * 4):
        assert web.post(API + "preview", json=dict(common, queries=bad)).status_code == 400
    body = dict(common, queries=[*QUERIES[:2], "  SEER[tiab]    AND thyroid "])
    result = web.post(API + "preview", json=body).json()
    assert result["ok"] and result["requests"] == 4
    assert [row["query"] for row in result["rows"]] == QUERIES[:2]
    assert result["include"] == ["101", "102", "103"]
    assert result["exclude"] == ["104", "105", "106"]
    assert not calls and not registry.query("SELECT * FROM medical_compare_versions")


def test_preview_bound_to_library_lens_inputs_and_current_decisions(config, registry, lenses, trial):
    web, common, calls = trial
    lens, other = lenses
    body = preview(web, common)
    url = API + "run"
    assert web.post(url, json=dict(body, confirm=1)).status_code == 400
    assert web.post(url, json=dict(body, token="bad")).status_code == 409
    for change in (dict(lens=other["id"], sig=other["sig"]), dict(scope="other"),
                   dict(queries=QUERIES[:2]), dict(watch=0)):
        assert web.post(url, json=dict(preview(web, common), **change)).status_code == 409
    save(registry, lens, make_choices([2], "exclude"))
    assert web.post(url, json=body).status_code == 409
    body = preview(web, common)
    registry.initialize_schema()
    assert web.post(url, json=body).status_code == 409
    assert not calls


def test_known_set_is_independent_from_window_and_not_a_real_import(registry, lenses, trial):
    web, common, calls = trial
    before = original(registry)
    body = preview(web, common)
    assert not calls
    reply = web.post(API + "run", json=body).json()
    assert reply["ok"] and len(calls) == 6
    assert web.post(API + "run", json=body).status_code == 409 and len(calls) == 6
    version = reply["version"]
    data = json.loads(registry.one("SELECT payload FROM medical_compare_versions WHERE id=?", (version,))[0])
    assert len(data["rows"]) == 3
    first, narrow, wide = data["rows"]
    assert first["count"] == 4 and first["unseen"] == 1 and not first["truncated"]
    assert first["missed"] == ["102", "103"] and first["false_hits"] == ["104"]
    assert narrow["extra"] == 0 and narrow["missed"] == ["103"]
    assert wide["extra"] == 1 and wide["unseen"] == 2 and wide["false_hits"] == ["106"]
    html = web.get(PAGE, params={"version": version}).text
    assert "Parsed &lt;b&gt;" in html and "Parsed <b>" not in html
    assert 'data-slot="1">SEER[tiab] AND thyroid</textarea>' in html
    assert "data-draft data-mc-init disabled" in html
    assert web.get(PAGE, params={"lens": lenses[1]["id"], "version": version}).status_code == 404
    assert original(registry) == before and len(calls) == 6
    assert registry.one("SELECT count(*) FROM track_watches")[0] == 2


def test_truncated_baseline_does_not_create_false_increment(registry, trial, monkeypatch):
    from papermap import medical_compare

    web, common, calls = trial
    monkeypatch.setattr(medical_compare, "SAMPLE_LIMIT", 2)
    search = tracking.PubMedSource._esearch

    def limited(self, term, limit):
        result = search(self, term, limit)
        result["idlist"] = result["idlist"][:limit]
        return result

    monkeypatch.setattr(tracking.PubMedSource, "_esearch", limited)
    version = run(web, common)
    data = json.loads(registry.one("SELECT payload FROM medical_compare_versions WHERE id=?", (version,))[0])
    first, narrow, wide = data["rows"]
    assert first["truncated"] and first["sampled"] == 2 and first["count"] == 4
    assert narrow["extra"] is None and wide["extra"] is None
    assert not wide["missed"] and wide["false_hits"] == ["106"]
    assert "基准式截断" in web.get(PAGE).text


def test_service_failures_do_not_become_empty_results(registry, trial, monkeypatch):
    web, common, _ = trial
    for result in ({"count": "1", "idlist": []}, {"count": "2", "idlist": ["1", "1"]},
                   {"count": "1", "idlist": [""]}, {"count": "1", "idlist": ["999"]},
                   {"count": "0", "idlist": [], "warninglist": {"phrasesignored": ["SEER"]}}):
        monkeypatch.setattr(tracking.PubMedSource, "_esearch", lambda *args: result)
        response = web.post(API + "run", json=preview(web, common))
        assert response.status_code == 502 and response.json()["ok"] is False
    assert not registry.query("SELECT * FROM medical_compare_versions")


def test_restore_during_request_aborts_remaining_queries_and_save(registry, trial, monkeypatch):
    web, common, calls = trial
    search = tracking.PubMedSource._esearch

    def restore(self, term, limit):
        registry.initialize_schema()
        return search(self, term, limit)

    monkeypatch.setattr(tracking.PubMedSource, "_esearch", restore)
    response = web.post(API + "run", json=preview(web, common))
    assert response.status_code == 409 and len(calls) == 1
    assert not registry.query("SELECT * FROM medical_compare_versions")


def test_disabled_draft_explicit_activation_and_withdrawal_keep_cursors(registry, trial):
    web, common, calls = trial
    version = run(web, common)
    before = original(registry)
    draft = dict(common, version=version, slot=1, label="New draft", confirm=True)
    endpoint = API + "draft"
    assert web.post(endpoint, json=dict(draft, confirm=1)).status_code == 400
    assert web.post(endpoint, json=dict(draft, slot=0)).status_code == 409
    assert web.post(endpoint, json=dict(draft, label=" Original  <b> ")).status_code == 400
    wid = web.post(endpoint, json=draft).json()["id"]
    assert web.post(endpoint, json=dict(draft, label="Duplicate")).status_code == 409
    watch = registry.one("SELECT * FROM track_watches WHERE id=?", (wid,))
    assert watch["query"] == QUERIES[1] and not watch["enabled"] and watch["user_disabled"]
    assert "New draft" in web.get(PAGE).text
    activate = dict(common, version=version, slot=1, id=wid, revision=0, enabled=True, confirm=True)
    endpoint = API + "status"
    other = tracking.add_query_watch(registry, "Other one", "SEER[tiab]  AND THYROID", kind="pubmed")
    assert web.post(endpoint, json=activate).status_code == 409
    tracking.set_watch(registry, other, enabled=False)
    with tracking._run_lock:
        assert web.post(endpoint, json=activate).status_code == 409
    assert web.post(endpoint, json=dict(activate, id=common["watch"])).status_code == 409
    assert web.post(endpoint, json=activate).json()["ok"]
    assert web.post(endpoint, json=activate).status_code == 409
    registry.execute("INSERT INTO track_cursors(watch_id,source,last_success) VALUES(?,'pubmed','2025-01-03')", (wid,))
    withdraw = dict(activate, revision=1, enabled=False)
    assert web.post(endpoint, json=withdraw).json()["ok"]
    assert web.post(endpoint, json=activate).status_code == 409
    assert registry.one("SELECT enabled FROM track_watches WHERE id=?", (wid,))[0] == 0
    assert [x[0] for x in registry.query("SELECT last_success FROM track_cursors ORDER BY watch_id")] == [
        "2025-01-01", "2025-01-03"]
    assert registry.one("SELECT ids FROM track_pubmed_windows WHERE watch_id=?", (common["watch"],))[0] == '["5"]'
    assert registry.one("SELECT enabled FROM track_watches WHERE id=?", (common["watch"],))[0] == 1
    tracking.set_watch(registry, wid, query="Modified")
    assert web.post(endpoint, json=dict(activate, revision=2)).status_code == 409
    assert len(calls) == 6 and original(registry) == before


def test_older_versions_survive_and_old_lens_allows_only_withdrawal(config, registry, trial):
    web, common, calls = trial
    first, second = run(web, common), run(web, common)
    assert first != second
    assert f'data-version="{second}"' in web.get(PAGE).text
    assert f'data-version="{first}"' in web.get(PAGE, params={"version": first}).text
    draft = dict(common, version=first, slot=1, label="Original draft", confirm=True)
    wid = web.post(API + "draft", json=draft).json()["id"]
    status = dict(common, version=first, slot=1, id=wid, revision=0, enabled=True, confirm=True)
    assert web.post(API + "status", json=status).json()["ok"]
    screening.save_lens(registry, {"name": "Changed", "keywords": "another", "kind": "custom"}, common["lens"])
    html = web.get(PAGE, params={"version": first}).text
    assert "视角定义已变化" in html
    new = dict(scope=re.search(r'data-scope="([^"]+)"', html)[1], sig=triage.lenses(registry, config)[0]["sig"])
    assert web.post(API + "draft", json=dict(draft, **new, slot=2, label="Alternative")).status_code == 409
    assert web.post(API + "status", json=dict(status, **new, revision=1, enabled=False)).json()["ok"]
    assert web.post(API + "status", json=dict(status, **new, revision=2)).status_code == 409
    assert len(calls) == 12
