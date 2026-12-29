"""Synthetic, local result evidence for SEER comparison and interaction auditing."""

import csv
import hashlib
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from html import escape, unescape
from urllib.parse import parse_qs, urlsplit

import pytest

from papermap import evidence, medical_results as medical, remote_web, seer_analysis as seer

from .conftest import make_pdf
from .test_medical_results import QUOTE, ROW, example, export  # noqa: F401

METHODS = "SEER 2010 to 2019. Adults n=50. Cox model of OS."
DETAILS = {"registry_release": "2020 release", "registry_coverage": "18 registries", "cancer_site": "Thyroid",
           "histology": "H1", "stage": "II", "eligibility": "Adults", "time_zero": "Diagnosis",
           "effect_scale": "Multiplicative", "interaction_test": "Likelihood ratio", "confounding": "Age only",
           "methods_page": 1, "methods_quote": METHODS}
PAIR_API = "/api/medical-results/overlap"


@pytest.mark.parametrize(("left", "right", "kind", "years"), [
    (("2010", "2019"), ("2010", "2019"), "same", 10),
    (("2010", "2019"), ("2019", "2021"), "shared", 1),
    (("2000", "2020"), ("2012", "2014"), "shared", 3),
    (("2010", "2019"), ("2020", "2021"), "disjoint", 0),
    (("2010", ""), ("2019", "2021"), "unknown", None),
    (("2019", "2010"), ("2019", "2021"), "unknown", None),
])
def test_diagnosis_intersection_is_inclusive_and_symmetric(left, right, kind, years):
    a, b = [{"start_year": first, "end_year": last} for first, last in (left, right)]
    result = seer.window(a, b)
    assert result == seer.window(b, a)
    assert result["kind"] == kind and result.get("years") == years


@pytest.mark.parametrize(("name", "included"), [
    ("SEER-Medicare", True), ("SEER 18", True), ("Surveillance, Epidemiology, and End Results", True),
    ("SEER only mentioned as background", False), ("non-SEER", False), ("未使用 SEER", False),
    ("NCDB", False), ("Foreseer", False), ("", False),
])
def test_only_a_reviewed_database_field_can_identify_seer(name, included):
    assert seer.seer_source({"database": name, "cohort": "SEER 18"}) is included


def test_interaction_classification_never_depends_on_significance():
    for p in ("0.001", "0.99", "<0.01"):
        row = dict(ROW, interaction_p=p, quote="HR 1.01. P for interaction " + p)
        assert seer.interaction(row) == "formal"
    assert seer.interaction(dict(ROW, interaction_p="0.06")) == "check"
    assert seer.interaction(dict(ROW, modifier="")) == "check"
    assert seer.interaction(dict(ROW, interaction_p="", quote="In women, HR 0.85, P = 0.06.")) == "subgroup"
    assert seer.interaction(dict(ROW, interaction_p="", quote="No test supplied.", subgroup="", subgroup_p="")) == "missing"


def test_legacy_json_read_and_extended_csv_without_rewriting(example, registry):
    web, pid, _, body, _ = example
    url = f"/api/medical-results/{pid}/save"
    first = web.post(url, json={**body, **ROW, "confirmed": True}).json()
    original = json.dumps({k: ROW[k] for k in medical.FIELDS})
    registry.execute("UPDATE medical_results SET fields_json=? WHERE id=?", (original, first["id"]))
    assert web.get(f"/medical-results?ids={pid}").status_code == 200
    old, = export(web, pid)
    assert all(not old[k] for k in medical.EXTRA_FIELDS)
    assert registry.one("SELECT fields_json FROM medical_results")["fields_json"] == original
    edit = {**body, **ROW, "id": first["id"], "version": 1, "confirmed": True}
    assert web.post(url, json={**edit, **DETAILS}).status_code == 200
    # Older clients still posting the original fields must not discard new cohort evidence.
    assert web.post(url, json={**edit, "version": 2, "model": "Cox 2"}).status_code == 200
    current, = export(web, pid)
    assert current["model"] == "Cox 2" and all(current[k] == str(v) for k, v in DETAILS.items())


def test_optional_methods_passage_is_verified_on_both_preview_and_save(example):
    web, pid, _, body, mock = example
    api = f"/api/medical-results/{pid}"
    result = {**ROW, **DETAILS}
    mock.outputs.append(json.dumps({"rows": [result, dict(result, methods_page=2)]}))
    preview = web.post(api + "/extract", json=body).json()
    assert preview["rows"] == [result] and preview["skipped"] == 1
    assert "registry_coverage" in mock.last_system and "interaction_test" in mock.last_system
    for bad in [{"methods_quote": "A different sentence"}, {"methods_page": 2}, {"methods_page": False},
                {"methods_page": ""}, {"methods_quote": ""}, {"eligibility": "x" * 501}]:
        assert web.post(api + "/save", json={**result, **body, **bad}).status_code == 400
    assert not export(web, pid)


@pytest.fixture
def comparison(example, registry, tmp_path):
    web, pid, pdf, body, _ = example
    other = registry.create_paper(title="Second paper")
    path = make_pdf(tmp_path / "second.pdf", ["SEER-Medicare 2019 to 2020.", "Among women HR 1.1, P < 0.04."])
    revision = evidence.document_revision(path)
    registry.upsert_file(revision, str(path), path.stat().st_size, path.stat().st_mtime, other)
    row = {**body, **ROW, **DETAILS, "confirmed": True}
    b = {**body, **ROW, "revision": revision, "database": "SEER-Medicare", "confirmed": True,
         "start_year": "2019", "end_year": "2020", "interaction_p": "", "subgroup_p": "< 0.04",
         "effect": "HR 1.1", "ci95": "", "quote": "Among women HR 1.1, P < 0.04."}
    first = web.post(f"/api/medical-results/{pid}/save", json=row).json()
    second = web.post(f"/api/medical-results/{other}/save", json=b).json()
    assert first["ok"] and second["ok"]
    return web, pid, other, pdf, row, first["id"], second["id"]


def pair_body(comparison):
    web, pid, other, _, row, a, b = comparison
    html = web.get(f"/medical-results?ids={pid},{other}").text
    context = re.search(r'data-context="([0-9a-f]{64})"', html)
    assert context, html[-500:]
    return {"a": a, "b": b, "csrf": row["csrf"], "context": context[1], "decision": "possible",
            "note": "Check regions <A> & <B>", "version": 0}


def test_adjudication_protects_edits_order_and_changed_source(comparison):
    web, pid, other, pdf, row, a, b = comparison
    body = pair_body(comparison)
    page = f"/medical-results?ids={other},{pid}"
    assert web.post(PAIR_API, json=body).json()["version"] == 1
    assert escape(body["note"]) in web.get(page).text
    assert web.post(PAIR_API, json=body).status_code == 409
    reverse = {**body, "a": b, "b": a, "version": 1, "decision": "uncertain"}
    assert web.post(PAIR_API, json=reverse).json()["version"] == 2
    change = {**row, "id": a, "version": 1, "stage": "III"}
    assert web.post(f"/api/medical-results/{pid}/save", json=change).json()["ok"]
    assert web.post(PAIR_API, json={**body, "version": 2}).status_code == 409
    assert "原记录已更新，旧判断需重审。" in web.get(page).text
    fresh = dict(pair_body(comparison), version=2)
    assert web.post(PAIR_API, json=fresh).json()["version"] == 3
    with pdf.open("ab") as f:
        f.write(b"\n% revised source\n")
    assert web.post(PAIR_API, json={**fresh, "version": 3}).status_code == 409
    html = web.get(page).text
    assert "data-context=" not in html and escape(body["note"]) not in html
    assert "原文已变更或缺失" in html and QUOTE in html


def test_adjudication_rejects_invalid_remote_and_pending_results(comparison, registry):
    web, pid, _, _, row, a, _ = comparison
    body = pair_body(comparison)
    assert web.post(PAIR_API, json=body, headers={remote_web.HEADER: remote_web.SECRET}).status_code == 403
    assert web.post(PAIR_API, json={**body, "csrf": "invalid"}).status_code == 403
    for changes in ({"decision": "same"}, {"a": True}, {"b": a}, {"note": " "}, {"note": "a" * 2001}):
        assert web.post(PAIR_API, json={**body, **changes}).status_code == 400
    pending = {**row, "id": a, "version": 1, "confirmed": False}
    assert web.post(f"/api/medical-results/{pid}/save", json=pending).json()["ok"]
    assert web.post(PAIR_API, json=body).status_code == 409
    assert not registry.one("SELECT 1 FROM sqlite_master WHERE name='seer_overlap_reviews'")


def test_simultaneous_review_and_change_during_pdf_lookup(comparison, registry):
    web, _, _, _, _, a, _ = comparison
    body = pair_body(comparison)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: web.post(PAIR_API, json={**body, "note": str(i)}), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = registry.one("SELECT * FROM seer_overlap_reviews")
    assert winner["version"] == 1 and results[int(winner["note"])].status_code == 200

    def changed_revision(pid):
        assert not registry.conn.in_transaction
        registry.execute("UPDATE medical_results SET version=version+1 WHERE id=?", (a,))
        return registry.one("SELECT revision FROM medical_results WHERE paper_id=?", (pid,))["revision"]

    with pytest.raises(medical.Conflict):
        seer.adjudicate(registry, {**body, "version": 1}, changed_revision)
    assert dict(registry.one("SELECT * FROM seer_overlap_reviews")) == dict(winner)


def test_grouping_preserves_distinct_scales_and_never_combines_effects(registry):
    row = {**ROW, **DETAILS, "paper_id": 1, "state": "confirmed"}
    rows = [row, dict(row, model="M2"), dict(row, effect_scale="Additive"),
            dict(row, reference="Z"), dict(row, modifier="", state="pending"), dict(row, state="stale")]
    results = seer.analyze(registry, [{"rows": rows}])
    assert results["counts"] == {"confirmed": 4, "pending": 1, "stale": 1}
    assert [len(g["rows"]) for g in results["groups"]] == [2, 1, 1]
    assert not results["pairs"]
    assert [entry["row"]["model"] for entry in results["groups"][0]["rows"]] == ["Cox", "M2"]
    assert "Multiplicative" in results["groups"][0]["topic"] and "Additive" in results["groups"][1]["topic"]
    assert not seer._topic(dict(row, modifier="NR"))
    assert len(seer._topic({k: "long " * 100 for k in row})) <= 220


def test_traceable_gaps_and_prefilled_topic_exclude_pending(comparison):
    web, pid, other, _, row, a, _ = comparison
    extra = {**row, "exposure": "A & B", "confirmed": False}
    web.post(f"/api/medical-results/{pid}/save", json=extra)
    page = web.get(f"/medical-results?ids={pid},{other}").text
    assert f"/zotero-delivery?ids={pid}" in page
    assert f"#med-result-{a}" in page and f"/reader/{pid}?page=1" in page
    assert "诊断年份有交集" in page and "仅录入亚组结果" in page and "原文标明交互检验 P 值" in page
    links = [unescape(s) for s in re.findall(r'href="(/medical-research\?topic=[^"]+)"', page)]
    assert len(links) == 2
    topics = [parse_qs(urlsplit(link).query)["topic"][0] for link in links]
    assert all("sex" in t and "OS" in t and "A & B" not in t and QUOTE not in t for t in topics)
    assert "data-count-pending=\"1\"" in page


def test_pair_pagination_no_duplicates_with_multiple_models(registry, monkeypatch):
    monkeypatch.setattr(seer, "PAIR_SIZE", 2)

    def item(pid, ids):
        return {"rows": [{**ROW, **DETAILS, "paper_id": pid, "revision": "x", "version": 1,
                          "id": i, "state": "confirmed"} for i in ids]}

    items = [item(1, [1, 2]), item(2, [3, 4]), item(3, [5])]
    pages = [seer.analyze(registry, items, n) for n in range(1, 5)]
    assert all(a["total"] == 8 and a["pages"] == 4 for a in pages)
    pairs = {(p["a"]["id"], p["b"]["id"]) for page in pages for p in page["pairs"]}
    assert len(pairs) == 8 and (1, 2) not in pairs and (3, 4) not in pairs


def test_population_and_registry_signals_are_separate_from_review(registry):
    row = dict(ROW, **DETAILS, id=1, paper_id=1, revision="x", version=1, state="confirmed")
    other = dict(row, id=2, paper_id=2)
    pair = seer._pair(row, other, None)
    assert pair["registry"] == pair["population"] == "match" and pair["possible_duplicate"]
    assert not pair["previous"]
    for change, field, status in [
        ({"registry_coverage": ""}, "registry", "missing"),
        ({"registry_release": "Other release"}, "registry", "different"),
        ({"histology": "H2"}, "population", "different"),
        ({"histology": "", "cancer_site": ""}, "population", "missing"),
    ]:
        pair = seer._pair(row, dict(other, **change), None)
        assert pair[field] == status and not pair["possible_duplicate"]
    assert not seer._pair(row, dict(other, start_year="2021", end_year="2022"), None)["possible_duplicate"]
    same = dict(row, effect_measure="HR", morphology_code="1234")
    rows = [same, dict(same, histology="H2"), dict(same, morphology_code="0000"),
            dict(same, effect_measure="OR"), dict(same, effect_scale="Additive")]
    assert len(seer.analyze(registry, [{"rows": rows}])["groups"]) == len(rows)
    assert len(seer._gaps([row, dict(row, effect="OR 1.2")])) == 2
    assert seer.comparison_key(row) == seer.comparison_key(dict(row, modifier="age"))
    assert seer._topic(same) != seer._topic(dict(same, histology="H2"))
    assert seer._topic(same) != seer._topic(dict(same, effect_measure="OR"))
    assert seer.interaction(dict(row, quote=QUOTE + " P for interaction = 0.40.")) == "check"


def test_old_review_context_and_pair_export_only_current_decisions(comparison, registry):
    web, pid, other, pdf, row, a, b = comparison
    body = pair_body(comparison)

    def read_items():
        return [{"paper": {"id": p}, "rows": medical.saved_rows(registry, p, rev)}
                for p, rev in [(pid, evidence.document_revision(pdf)),
                               (other, registry.one("SELECT revision FROM medical_results WHERE id=?", (b,))["revision"])]]

    def read_csv(items):
        result = seer.pairs_csv(registry, items)
        assert result.startswith("\ufeff") and QUOTE not in result and METHODS not in result
        return list(csv.DictReader(io.StringIO(result[1:])))

    items = read_items()
    old_fields = ("paper_id", "id", "version", "revision", "page", "quote", *medical.FIELDS, *DETAILS)
    snapshot = [[item["rows"][0][k] for k in old_fields] for item in items]
    assert body["context"] == hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()
    assert not read_csv(items)
    body.update(decision="duplicate", note="=Methods p.1 describes reuse")
    assert web.post(PAIR_API, json=dict(body, note=" ")).status_code == 400
    assert web.post(PAIR_API, json=body).status_code == 200
    item, = read_csv(items[::-1])
    assert item["decision"] == "duplicate" and item["note"] == "'" + body["note"]
    assert item["a_result_id"] == str(a) and item["b_result_id"] == str(b)
    assert item["window"] == "shared" and item["years"] == "1"
    assert item["a_source"] == f"/reader/{pid}?page=2"
    route = f"/medical-results-pairs.csv?ids={pid},{other}"
    response = web.get(route)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.content.decode() == seer.pairs_csv(registry, items)
    html = web.get(f"/medical-results?ids={pid},{other}").text
    assert f"/medical-results-pairs.csv?ids={pid},{other}" in html
    assert not read_csv(items[:1])
    assert web.post(f"/api/medical-results/{pid}/save", json=dict(row, id=a, version=1, site_code="C73.9")).json()["ok"]
    assert not read_csv(items) and not read_csv(read_items())
    fresh = dict(pair_body(comparison), version=1)
    assert web.post(PAIR_API, json=fresh).status_code == 200
    assert len(read_csv(read_items())) == 1
    with pdf.open("ab") as file:
        file.write(b"\n% revised\n")
    assert not read_csv(read_items())
    assert not list(csv.DictReader(io.StringIO(web.get(route).content.decode("utf-8-sig"))))
