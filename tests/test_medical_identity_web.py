"""Local web workflow on a temporary registry and a simulated EFetch response."""
import re
from pathlib import Path
from unittest.mock import Mock

from papermap import medical_identity as identity, remote_web
from .conftest import FakeMetadata
from .test_medical_identity import sample, source
from .test_reader_navigation import run_js
from .test_web import _token, client

PAGE = "/tracking/identity"
API = "/api/tracking/identity/"
REMOTE = {remote_web.HEADER: remote_web.SECRET}


def test_explicit_verify_preview_apply_and_rollback(config, registry, monkeypatch):
    config.raw["tracking"] = {"translate": False}
    cid = sample(registry)
    request = Mock(return_value=source().request())
    monkeypatch.setattr(FakeMetadata, "request", request, raising=False)
    web = client(config, registry)
    csrf = _token(web)
    before = dict(registry.one("SELECT * FROM track_candidates"))
    initial = web.get(PAGE)
    assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
    assert 'data-status="unchecked"' in initial.text and 'id="mi-verify"' in initial.text
    assert 'id="mi-apply"' not in initial.text and 'id="mi-rollback"' not in initial.text
    assert 'href="https://pubmed.ncbi.nlm.nih.gov/100/"' in initial.text
    request.assert_not_called()
    assert web.post(API + "verify", json=dict(csrf=csrf)).json() == {"ok": True, "checked": 1, "failed": 0}
    request.assert_called_once()
    url, params = request.call_args.args
    assert url.endswith("/efetch.fcgi") and params["id"] == "100" and "term" not in params
    page = web.get(PAGE).text
    assert all(part in page for part in ("10.1234/ref", "10.1234/current", "PMC999", "PMC123",
                                         "UTC", 'data-status="repairable"', 'id="mi-apply"', "备份"))
    assert dict(registry.one("SELECT * FROM track_candidates")) == before
    preview = re.search(r'data-token="([^"]+)"', page)[1]
    body = dict(csrf=csrf, confirm=True)
    assert web.post(API + "apply", json=dict(body, token="outdated")).status_code == 409
    assert dict(registry.one("SELECT * FROM track_candidates")) == before
    change = web.post(API + "apply", json=dict(body, token=preview)).json()
    assert change["ok"] and change["updated"] == 1
    page = web.get(PAGE).text
    assert 'id="mi-apply"' not in page and 'data-status="matched"' in page
    assert f'data-batch="{change["batch"]}"' in page
    assert 'href="https://doi.org/10.1234/current"' in web.get("/tracking").text
    undo = dict(body, batch=change["batch"])
    assert web.post(API + "rollback", json=undo).json() == {"ok": True, "updated": 1}
    assert dict(registry.one("SELECT * FROM track_candidates WHERE id=?", (cid,))) == before
    assert web.post(API + "rollback", json=undo).status_code == 409
    page = web.get(PAGE).text
    assert 'id="mi-rollback"' not in page and 'data-status="stale"' in page
    request.assert_called_once()
    assert not registry.query("SELECT * FROM llm_calls")


def test_local_only_and_strict_confirmation(config, registry, monkeypatch):
    web = client(config, registry)
    csrf = _token(web)
    assert web.get(PAGE, headers=REMOTE).status_code == 403
    assert f'href="{PAGE}"' in web.get("/tracking").text
    assert PAGE not in web.get("/tracking", headers=REMOTE).text
    assert 'id="mi-verify"' not in web.get(PAGE).text
    for action, args in (("verify", {}), ("apply", {"confirm": True, "token": "preview"}),
                         ("rollback", {"confirm": True, "batch": 5})):
        operation = Mock()
        monkeypatch.setattr(identity, action, operation)
        body = dict(args, csrf=csrf)
        assert web.get(API + action).status_code == 405
        assert web.post(API + action, headers=REMOTE, json=body).status_code == 403
        assert web.post(API + action, json=args).status_code == 403
        assert web.post(API + action, json=dict(body, csrf="wrong")).status_code == 403
        assert web.post(API + action, json=dict(body, changes=[{"doi": "10.1234/forged"}])).status_code == 400
        if args:
            for bad in (False, 1, "true", None):
                assert web.post(API + action, json=dict(body, confirm=bad)).status_code == 400
            del body["confirm"]
            assert web.post(API + action, json=body).status_code == 400
            field = "token" if action == "apply" else "batch"
            for bad in (False, True, None, " ", {}, [], -1, 0, 2**63):
                assert web.post(API + action, json={**body, field: bad, "confirm": True}).status_code == 400
        operation.assert_not_called()


def test_conflicted_candidate_links_and_imports_are_withheld(config, registry):
    config.raw["tracking"] = {"translate": False}
    cid = sample(registry)
    web = client(config, registry)
    identity.verify(registry, source(title="A different article"))
    assert 'data-status="conflict"' in web.get(PAGE).text
    assert 'id="mi-apply"' not in web.get(PAGE).text
    for headers in ({}, REMOTE):
        listing = web.get("/tracking", headers=headers).text
        assert 'href="https://doi.org/10.1234/ref"' not in listing and 'data-tact="take"' not in listing
        assert 'data-tact="later"' in listing
        assert (f'{PAGE}?candidate={cid}#mi-{cid}' in listing) == (not headers)
    identity.verify(registry, source(pmid="999"))
    page = web.get(PAGE).text
    assert 'data-status="unavailable"' in page and 'id="mi-apply"' not in page
    assert "此前的 PubMed 主记录" in page
    assert 'href="https://doi.org/10.1234/ref"' not in web.get("/tracking").text


def test_unexpected_errors_do_not_leak_internal_details(config, registry, monkeypatch):
    web = client(config, registry)
    csrf = _token(web)
    for error, status in ((RuntimeError, 500), (OSError, 500), (ValueError, 409)):
        monkeypatch.setattr(identity, "verify", Mock(side_effect=error("secret request URL")))
        response = web.post(API + "verify", json=dict(csrf=csrf))
        assert response.status_code == status and not response.json()["ok"]
        assert response.json()["message"] and "secret" not in response.text


def test_batch_requires_full_preview_and_candidate_jumps_work(config, registry, monkeypatch):
    web = client(config, registry)
    rows = [dict(id=n, pmid=str(n), title=f"Title {n} <script>bad()</script>", status="repairable",
                 doi="", pmc="", primary_doi="10.1234/test", primary_pmc="", checked_at="") for n in range(1, 55)]
    counts = dict.fromkeys(identity.STATES, 0)
    counts["repairable"] = len(rows)
    monkeypatch.setattr(identity, "overview", lambda _: dict(rows=rows, counts=counts, batch=0, token="preview"))
    first = web.get(PAGE).text
    assert 'id="mi-apply"' not in first and 'data-token="preview"' not in first and 'id="mi-54"' not in first
    assert "<script>bad()" not in first
    assert 'id="mi-54"' in web.get(PAGE + "?candidate=54").text
    all_repairs = web.get(PAGE + "?status=repairable").text
    assert all_repairs.count('data-status="repairable"') == len(rows) and 'data-token="preview"' in all_repairs
    assert web.get(PAGE + "?status=unknown").status_code == 400


def test_buttons_confirm_before_post_and_block_duplicate_clicks():
    script = Path(__file__).parents[1] / "src/papermap/web/static/medical-identity.js"
    run_js(r"""
const assert = require("node:assert/strict");
const live = {}, posts = [], reloads = [];
const controls = ["verify","apply","rollback"].map(action => ({
  dataset: {action, confirm: action + "?", token: "preview", batch: "7"}
}));
global.document = {getElementById: () => live, querySelectorAll: () => controls};
global.location = {replace: url => reloads.push(url)};
global.t = s => s;
global.pmApi = async (url, body) => {
  posts.push([url, body]);
  return {ok: true, checked: 2, failed: 1, updated: 2};
};
global.pmConfirm = () => false;
require(process.argv[1]);
(async () => {
  for (const button of controls) await button.onclick();
  assert.deepEqual(posts, []);
  for (const button of controls) {
    global.pmConfirm = msg => msg === button.dataset.confirm;
    const pending = button.onclick();
    assert.ok(controls.every(b => b.disabled));
    await button.onclick();
    await pending;
  }
  assert.deepEqual(posts, [
    ["/api/tracking/identity/verify", {}],
    ["/api/tracking/identity/apply", {confirm: true, token: "preview"}],
    ["/api/tracking/identity/rollback", {confirm: true, batch: 7}]
  ]);
  assert.deepEqual(reloads, Array(3).fill("/tracking/identity"));
  global.pmApi = async () => ({ok: false, message: "Refresh the preview"});
  await controls[2].onclick();
  assert.equal(live.textContent, "Refresh the preview");
  assert.ok(controls.every(b => !b.disabled));
  assert.equal(reloads.length, 3);
})().catch(err => { console.error(err); process.exitCode = 1; });
""", str(script))
