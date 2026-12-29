"""Confirmed-source boundaries, suggestion provenance and desktop-only export."""
import json
from copy import deepcopy

from papermap import evidence, medical_gaps, medical_research, medical_results, remote_web, seer_analysis as seer

from .test_medical_results import ROW, example  # noqa: F401


def entry(rid=1, **values):
    row = {**dict.fromkeys(medical_results.EXTRA_FIELDS, ""), **ROW, "id": rid, "paper_id": rid,
           "version": 1, "revision": "v1", "state": "confirmed", "cancer_site": "Thyroid", **values}
    return {"paper": {"id": rid, "doi": "", "pmid": "", "title": "Study"}, "rows": [row]}


def test_local_evidence_scope_and_proposed_combinations(registry):
    items = [entry(), entry(2, exposure="Surgery", interaction_p="", quote="In women, P = 0.06."),
             entry(3, state="pending", quote="Pending secret"), entry(4, state="stale", quote="Changed source"),
             entry(5, exposure="Surgery", modifier="Age", cancer_site="Other", interaction_p="0.01")]
    before = deepcopy(items)
    data = medical_gaps.build(registry, items, seer.analyze(registry, items), modifier="Age")
    assert items == before
    assert data["counts"] == {"formal": 1, "subgroup": 1, "check": 1, "missing": 0}
    assert len(data["proposals"]) == 2
    assert all("Thyroid" in r["topic"] and "Age" in r["topic"] for r in data["proposals"])
    assert "Pending secret" not in data["markdown"] and "Changed source" not in data["markdown"]
    assert "R1" in data["markdown"] and "R2" in data["markdown"]
    assert "0.40" in data["markdown"]
    assert medical_gaps.build(registry, items, seer.analyze(registry, items))["proposals"] == []


def test_ambiguous_evidence_never_promoted_to_a_new_study(registry):
    items = [entry(modifier="", reference="", quote="Some *text* <script>alert(1)</script>", interaction_p=""),
             entry(2, state="stale")]
    data = medical_gaps.build(registry, items, seer.analyze(registry, items), modifier="Age")
    assert not data["proposals"] and not data["groups"][0]["topic"]
    assert "reference" in data["groups"][0]["missing"]
    assert "<script>" not in data["markdown"]


def test_linked_plans_and_gap_draft_do_not_change_the_notebook(example, registry):
    web, pid, _, body, _ = example
    qid = evidence.create_question(registry, "Surgery and age")
    assert web.post(f"/api/medical-results/{pid}/save", json={**body, **ROW, "confirmed": True}).json()["ok"]
    registry.ensure_schema(medical_research.SCHEMA)
    plan = medical_research.save_plan(registry, dict(title="Thyroid plan", framework="PICO", pubmed="thyroid"))
    registry.execute("INSERT INTO med_records(protocol_id,article) VALUES(?,?)",
                     (plan, json.dumps({"doi":"10.1234/example", "title":"Study <R>"})))
    md = web.get(f"/medical-gaps.md?ids={pid}").text
    assert "Thyroid plan" in md and "1/1" in md
    get = f"/evidence?question={qid}"
    draft = web.get("/evidence", params={"question": qid, "gap_draft": 'Age " <script>'})
    assert 'Age &#34; &lt;script&gt;' in draft.text
    assert "Age &#34;" not in web.get(get).text
    assert not registry.one("SELECT 1 FROM question_gaps")
    registry.execute("UPDATE med_records SET article=json_set(article,'$.enrichment.status','conflict')")
    assert "Thyroid plan" not in web.get(f"/medical-gaps.md?ids={pid}").text


def test_matrix_live_routes_preserve_unreviewed_and_stale(example):
    web, pid, pdf, body, _ = example
    url = f"/medical-matrix?ids={pid}"
    files = [f"/{p}?ids={pid}" for p in ("medical-matrix.zip", "medical-results-pairs.csv", "medical-gaps.md")]
    remote = {remote_web.HEADER: remote_web.SECRET}
    for p in [url, *files]:
        assert web.get(p, headers=remote).status_code == 403
        assert web.get(p + "&pv=1").status_code == 400
        assert remote_web.denied(p)
    assert web.get("/medical-matrix?ids=x").status_code == 400
    assert web.get(url + "&modifier=" + "x" * 81).status_code == 400
    assert web.get(files[0]).status_code == 409
    api = f"/api/medical-results/{pid}/save"
    saved = web.post(api, json={**body, **ROW, "confirmed": False}).json()
    assert web.get(files[0]).status_code == 409
    assert "HR 0.85" not in web.get(files[2]).text
    assert web.post(api, json={**body, **ROW, "id": saved["id"], "version": 1, "confirmed": True}).json()["ok"]
    page = web.get(url + "&modifier=Age")
    assert page.status_code == 200 and "matrix-gaps" in page.text and "Age" in page.text
    assert "HR 0.85" in web.get(files[2]).text
    assert web.get(files[1]).status_code == 200
    assert web.get(files[0]).content.startswith(b"PK")
    pdf.unlink()
    assert web.get(files[0]).status_code == 409
    assert "HR 0.85" not in web.get(files[2]).text
