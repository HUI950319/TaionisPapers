"""Isolated medical triage. No external source, live library or model is needed."""
import json

import pytest

from papermap import medical_triage as triage, remote_web, screening

from .test_showjcr import catalog  # noqa: F401 - synthetic database fixture
from .test_web import _token, client


PAGE = "/medical-triage"
API = "/api/medical-triage/"
REMOTE = {remote_web.HEADER: remote_web.SECRET}


@pytest.fixture
def lenses(config, registry):
    for name in ("Thyroid", "SEER"):
        screening.save_lens(registry, {"name": name, "kind": "custom", "keywords": name})
    a, b = triage.lenses(registry, config)
    for i, title in enumerate(("Thyroid <script>alert()</script>", "Thyroid SEER follow-up", "Thyroid cohort",
                               "Other NCDB", "Heart NCDB", "Lung NCDB", "Excluded"), 1):
        registry.execute("""INSERT INTO track_candidates
            (id,title,title_key,pmid,journal,journal_issns,abstract,year,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,? ,?,'today','today')""",
            (i, title, title, str(100 + i), "Journal", "10000001" if i == 2 else "",
             "SEER cohort" if i <= 3 else "case report", 2010 + i,
             "dismissed" if i == 7 else "later" if i == 4 else "new"))
        if i != 6:
            registry.execute("""INSERT INTO track_lens_scores(lens_id,candidate_id,score,reason,sig,scored_at)
                VALUES(?,?,?,?,?,'today')""", (a["id"], i, 2 * i if i <= 5 else 5, f"why {i}", a["sig"]))
    registry.execute("""INSERT INTO track_medical_reviews VALUES(?,1,'used','trial','evidence preserved','now')""",
                     (a["id"],))
    return a, b


def make_choices(ids, action="include"):
    return [dict(id=i, decision=action) for i in ids]


def save(registry, lens, choices, note="chosen", source="candidates"):
    args = (registry, lens, source, choices, note)
    plan = triage.decide(*args)
    return triage.decide(*args, token=plan["token"])["batch"]


def records(registry, lens, source="candidates"):
    return {r["id"]: r for r in triage.queue(registry, lens, source)["items"]}


def original(registry):
    tables = ("track_candidates", "track_lens_scores", "track_medical_reviews", "track_medical_evidence", "papers")
    return [[tuple(r) for r in registry.query("SELECT * FROM " + table)] for table in tables]


def test_lens_and_evidence_isolation_and_undo_after_same_value_edit(registry, lenses):
    a, b = lenses
    before = original(registry)
    old = save(registry, a, make_choices([1, 2, 3], "exclude"), "out")
    save(registry, b, make_choices([1]))
    save(registry, a, make_choices([1], "undecided"))
    save(registry, a, make_choices([2], "exclude"), "out")
    assert triage.undo(registry, a, old) == dict(updated=1, skipped=2)
    rows = records(registry, a)
    assert [rows[i]["decision"] for i in (1, 2, 3)] == ["undecided", "exclude", "pending"]
    assert rows[3]["note"] == "" and records(registry, b)[1]["decision"] == "include"
    assert triage.queue(registry, a, state="pending")["counts"]["all"] == 6
    assert [r["skipped"] for r in triage.history(registry, a)["batches"][-1]["changes"]] == [1, 1, 0]
    with pytest.raises(triage.Changed):
        triage.undo(registry, a, old)
    assert original(registry) == before


def test_stale_preview_is_atomic_and_specific_to_lens_note_and_source(registry, lenses):
    a, b = lenses
    choices = make_choices([1, 2])
    token = triage.decide(registry, a, "candidates", choices, "old")["token"]
    assert not triage.history(registry, a)["batches"]
    for other, note in ((a, "changed"), (b, "old")):
        with pytest.raises(triage.Changed):
            triage.decide(registry, other, "candidates", choices, note, token=token)
    batch = save(registry, a, make_choices([2], "exclude"), "later")
    with pytest.raises(triage.Changed):
        triage.decide(registry, a, "candidates", choices, "old", token=token)
    with pytest.raises(triage.Changed):
        triage.undo(registry, b, batch)
    assert records(registry, a)[1]["decision"] == "pending"
    next_batch = save(registry, a, choices)
    assert triage.undo(registry, a, next_batch)["updated"] == 2
    assert records(registry, a)[2]["note"] == "later"
    with pytest.raises(triage.Changed):
        save(registry, a, make_choices([1, 7]))


def test_library_ids_are_distinct_and_unique_imports_share_review(registry, lenses):
    a, _ = lenses
    save(registry, a, make_choices([1], "exclude"))
    for i in range(1, 5):
        registry.execute("""INSERT INTO papers(id,title,trial,status,created_at,updated_at,meta_json)
            VALUES(?,?,?,?, 'now','now',?)""",
            (i, "Library " + str(i), i == 3, "ignored" if i == 4 else "done", json.dumps({"pmid": str(500 + i)})))
    registry.execute("UPDATE track_candidates SET paper_id=2,status='imported' WHERE id=1")
    rows = records(registry, a, "library")
    assert set(rows) == {1, 2}
    assert rows[1]["score"] is None and rows[1]["decision"] == "pending" and rows[1]["pmid"] == "501"
    assert rows[2]["decision"] == "exclude" and rows[2]["score"] == 2
    before = original(registry)
    save(registry, a, make_choices([1, 2]), source="library")
    assert triage.insights(registry, a)["included"] == 2
    assert original(registry) == before


def test_insights_describe_cues_and_local_errors_without_imputing_missing_scores(registry, lenses):
    a, _ = lenses
    assert not triage.insights(registry, a)["enough"]
    save(registry, a, make_choices([1, 2, 3]) + make_choices([4, 5, 6], "exclude"))
    data = triage.insights(registry, a)
    assert data["low"] == ["101", "102"] and data["high"] == ["104", "105"] and data["unscored"] == 1
    assert data["proposals"] == [dict(query='"thyroid"[tiab]', missed=[], false_hits=[])]
    assert {x["label"] for x in data["differences"]["database"]} == {"SEER", "NCDB"}
    assert any(x["label"] == "临床试验" and x["a"] == 1 for x in data["differences"]["design"])
    registry.execute("UPDATE track_candidates SET pmid='101' WHERE id=5")
    registry.execute("UPDATE track_candidates SET pmid=NULL WHERE id=4")
    data = triage.insights(registry, a)
    assert data["conflicts"] == ["101"] and "101" not in data["include"] and data["missing"] == 1


def test_page_filter_and_sort_and_library_catalog(config, registry, catalog, lenses):
    a, _ = lenses
    web = client(config, registry)
    assert web.get(PAGE, headers=REMOTE).status_code == 403
    for view in ("table", "cards", "titles"):
        html = web.get(PAGE, params={"view": view, "sort": "score"}).text
        assert f'data-view="{view}"' in html and "&lt;script&gt;" in html
        assert html.index("why 5") < html.index("why 2")
        assert f"/tracking/medical?lens={a['id']}&amp;tab=all&amp;offset=0#medical-1" in html
    page = web.get(PAGE + "?jcr=Q2&cas=1&min_if=6&journal_sort=if_desc")
    assert page.status_code == 200 and "why 2" in page.text and "why 1" not in page.text
    registry.execute("""INSERT INTO papers(title,journal,created_at,updated_at,meta_json)
        VALUES('Library only','Abbrev','now','now','{"issn":"1000-0001"}')""")
    page = web.get(PAGE + "?source=library&jcr=Q1&min_if=6")
    assert page.status_code == 200 and "Library only" in page.text and "6.7" in page.text
    for bad in ("source=all", "sort=foo", "view=unknown", "min=nan", "jcr=Q5", "offset=-1"):
        assert web.get(PAGE + "?" + bad).status_code == 400


def test_desktop_preview_confirm_and_history(config, registry, lenses):
    a, _ = lenses
    web = client(config, registry)
    common = dict(csrf=_token(web), lens=a["id"], sig=a["sig"])
    body = dict(common, choices=make_choices([1, 2]), note="reason <b>", source="candidates")
    endpoint = API + "decide"
    for action, payload in (("decide", body), ("undo", dict(common, batch=1, confirm=True))):
        assert web.post(API + action, headers=REMOTE, json=payload).status_code == 403
        assert web.post(API + action, json=dict(payload, csrf="no")).status_code == 403
    for bad in ([], make_choices([True]), make_choices([1, 1]), make_choices([1], "dismissed")):
        assert web.post(endpoint, json=dict(body, choices=bad)).status_code == 400
    preview = web.post(endpoint, json=body).json()
    assert preview["ok"] and not triage.history(registry, a)["batches"]
    payload = dict(body, token=preview["token"], confirm=True)
    assert web.post(endpoint, json=dict(payload, confirm=1)).status_code == 400
    result = web.post(endpoint, json=payload).json()
    assert result["updated"] == 2 and web.post(endpoint, json=payload).status_code == 409
    assert "reason &lt;b&gt;" in web.get(PAGE).text
    assert web.post(API + "undo", json=dict(common, batch=result["batch"], confirm=True)).json()["updated"] == 2
    assert triage.queue(registry, a)["counts"]["include"] == 0


def test_no_lens_no_write_and_unknown_lens_never_falls_back(config, registry):
    web = client(config, registry)
    assert "请先在" in web.get(PAGE).text
    assert web.get(PAGE + "?lens=222").status_code == 404


def test_intervening_source_edit_deleted_target_and_paging(registry, lenses):
    a, _ = lenses
    for i in range(8, 50):
        registry.execute("""INSERT INTO track_candidates(id,title,title_key,created_at,updated_at)
            VALUES(?,?,?,'new','new')""", (i, str(i), str(i)))
    assert triage.queue(registry, a, offset=500)["offset"] == triage.PAGE_SIZE
    assert triage.review_offsets(registry, a, [8])[8] == 40
    args = (registry, a, "candidates", make_choices([1, 2]), "")
    plan = triage.decide(*args)
    registry.execute("UPDATE track_candidates SET abstract='changed' WHERE id=2")
    with pytest.raises(triage.Changed):
        triage.decide(*args, token=plan["token"])
    batch = save(registry, a, make_choices([1, 2]))
    registry.execute("DELETE FROM track_candidates WHERE id=1")
    assert triage.undo(registry, a, batch) == dict(updated=1, skipped=1)


def test_keyboard_decisions_remain_local_until_preview_and_confirmation():
    from pathlib import Path

    from .test_reader_navigation import run_js

    run_js(r"""
const assert = require('node:assert/strict');
const controls = {}, keys = {}, posts = [], rows = [];
const node = name => controls[name] ||= {
  dataset:{}, classList:{toggle(){}}, value:'', setAttribute(){}, scrollIntoView(){},
  showModal(){this.open=true;}, close(){this.open=false;}, addEventListener(){},
  querySelector(name){return node(this.dataset.id + name);},
  querySelectorAll(){return [];}, replaceChildren(){}
};
for (let id=1;id<=2;id++) {
  const row = node('row'+id);
  row.dataset.id = String(id); rows.push(row);
}
const root = {dataset:{lens:'5',sig:'v1',source:'candidates',view:'titles'},querySelector:node,
  querySelectorAll:s=>s==="tr[data-id]" ? rows : s===".mt-select" ? [node('a'),node('b')] : []};
global.window = {addEventListener(){}};
// The common page includes a hidden lightbox with aria-modal="true".
const lightbox = {hidden:true};
global.document = {getElementById:()=>root,createElement:()=>({}),
  querySelector:s=>s.includes("aria-modal") && (!lightbox.hidden || !s.includes(":not([hidden])")) ? lightbox : null,
  addEventListener:(name,handler)=>{keys[name]=handler;}};
global.t = s=>s;
global.location = {hash:"",reload(){this.reloaded=true;}};
global.pmApi = async (url,body)=>{
  posts.push({url,body});
  return body.confirm ? {ok:true,batch:3,updated:2} : {ok:true,token:"plan",items:[]};
};
require(process.argv[1]);
const press = (key, input=false)=> keys.keydown({key,target:{closest:()=>input},preventDefault(){}});
press("e",true);
lightbox.hidden=false;
press("i");
lightbox.hidden=true;
assert.equal(node("#mt-total").textContent,0);
press("i"); press("e");
assert.equal(posts.length,0);
assert.equal(node("#mt-total").textContent,2);
node("#mt-preview").onclick();
setImmediate(()=>{
  assert.equal(posts.length,1);
  assert.deepEqual(posts[0].body.choices,[{id:1,decision:"include"},{id:2,decision:"exclude"}]);
  assert.equal(posts[0].body.confirm,undefined);
  assert.equal(node("#mt-plan").open,true);
  node("#mt-commit").onclick();
  node("#mt-commit").onclick();
  assert.equal(posts.length,2);
  assert.equal(posts[1].body.confirm,true);
  assert.equal(posts[1].body.token,"plan");
});
""", str(Path(__file__).parents[1] / "src/papermap/web/static/medical-triage.js"))
