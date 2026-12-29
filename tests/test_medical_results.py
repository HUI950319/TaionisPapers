"""Medical reading uses a synthetic two-page PDF and the existing metered fake model."""

import csv
import io
import json
from html import escape

import pytest
from fastapi.testclient import TestClient

from papermap import evidence, medical_results, remote_web
from papermap.web.app import create_app

from .conftest import make_pdf
from .test_pipeline import make_pipeline
from .test_showjcr import catalog  # noqa: F401
from .test_web import _token

QUOTE = ("Among women, the adjusted HR was 0.85 (95% CI 0.60-1.01), P = 0.06. "
         "P for interaction = 0.40.")
ROW = {"database": "SEER", "cohort": "Adults", "start_year": "2010", "end_year": "2019", "n": "50",
       "exposure": "X", "reference": "Y", "endpoint": "OS", "model": "Cox", "adjustments": "age",
       "effect": "HR 0.85", "ci95": "0.60-1.01", "modifier": "sex", "subgroup": "women",
       "subgroup_p": "0.06", "interaction_p": "0.40", "page": 2, "quote": QUOTE}


@pytest.fixture
def example(config, registry, tmp_path):
    pdf = make_pdf(tmp_path / "study.pdf", ["SEER 2010 to 2019. Adults n=50. Cox model of OS.",
                                           "Results\n" + QUOTE + "\nIn men, HR 1.1, P < 0.04."])
    pid = registry.create_paper(title="Study <R>", doi="10.1234/example", status="done",
                                card_json={"key_findings": ["Card only, never a PDF quote."]})
    revision = evidence.document_revision(pdf)
    registry.upsert_file(revision, str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, pid)
    pipe, mock = make_pipeline(config, registry)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    body = {"csrf": _token(client), "revision": revision}
    return client, pid, pdf, body, mock


def export(web, ids):
    response = web.get(f"/medical-results.csv?ids={ids}")
    assert response.status_code == 200 and response.content.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))


def test_result_journal_context_and_export(example, registry, catalog):
    web, pid, _, body, _ = example
    registry.execute("UPDATE papers SET journal=?,meta_json=? WHERE id=?",
                     ("Sample Clinical", json.dumps({"pmid": "31452104", "issn": "1000-0001"}), pid))
    assert web.post(f"/api/medical-results/{pid}/save", json={**body, **ROW}).json()["ok"]
    page = web.get(f"/medical-results?ids={pid}").text
    assert "IF 6.7" in page and "JCR Q1" in page and "31452104" in page
    row, = export(web, pid)
    assert row["pmid"] == "31452104" and row["jcr_year"] == "2025" and row["impact_factor"] == "6.7"
    assert row["jcr_quartiles"] == "Q1/Q2" and row["jcr_match"] == "ISSN"
    assert "Area A" in row["jcr_categories"] and "Area B" in row["jcr_categories"]


def test_manual_rows_confirm_edit_and_export(example, registry):
    web, pid, _, body, mock = example
    save = f"/api/medical-results/{pid}/save"
    original = registry.get_paper(pid)["card_json"]
    other = registry.create_paper(title="No PDF", abstract=QUOTE, status="awaiting_pdf")
    link = f"/medical-results?ids={pid},{other}"
    assert "医学结果对比" in web.get(f"/compare?ids={pid}").text
    assert "这篇论文现在没有 PDF。" in web.get(link).text
    assert not registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_results'")
    first = web.post(save, json={**body, **ROW, "confirmed": True}).json()
    assert first["ok"] and first["version"] == 1
    second = {**ROW, **body, "model": "Unadjusted", "adjustments": "", "cohort": "=2+3"}
    assert web.post(save, json=second).json()["ok"]
    rows = export(web, f"{pid},{other},{pid}")
    assert len(rows) == 2
    assert all(rows[0][k] == str(v) for k, v in ROW.items())
    assert rows[0]["state"] == "confirmed" and rows[0]["revision"] == body["revision"]
    assert rows[1]["state"] == "pending" and rows[1]["cohort"] == "'=2+3"
    html = web.get(link).text
    assert escape("Study <R>") in html and f"/reader/{pid}?page=2" in html
    update = {**body, **ROW, "id": first["id"], "version": 1, "model": "M2"}
    assert web.post(save, json=update).json()["version"] == 2
    assert web.post(save, json=update).status_code == 409
    row = export(web, pid)[0]
    assert row["model"] == "M2" and row["state"] == "pending"
    assert registry.get_paper(pid)["card_json"] == original and not mock.calls


def test_structured_reading_obeys_daily_limit_but_manual_entry_is_available(example, config):
    web, pid, _, body, mock = example
    config.raw.setdefault("tracking", {})["daily_limits"] = {"read": 0}
    api = f"/api/medical-results/{pid}"
    denied = web.post(api + "/extract", json=body)
    assert denied.status_code == 400 and "今日精读" in denied.json()["message"]
    assert not mock.calls
    assert web.post(api + "/save", json={**body, **ROW, "confirmed": True}).json()["ok"]


def test_opt_in_only_and_strict_quotation(example, registry):
    web, pid, _, body, mock = example
    api = f"/api/medical-results/{pid}"
    assert web.get(f"/medical-results?ids={pid}").status_code == 200
    assert not mock.calls
    wrong = dict(ROW, quote=QUOTE.replace("0.85", "0.95"))
    incorrect_page = dict(ROW, page=1)
    mislabeled = dict(ROW, interaction_p="0.06", subgroup_p="0.40", effect="HR 1.21")
    only_subgroup = dict(ROW, quote="In men, HR 1.1, P < 0.04.", subgroup="men", effect="HR 1.1",
                         ci95="", subgroup_p="< 0.04", interaction_p="< 0.04")
    mock.outputs.append(json.dumps({"rows": [ROW, wrong, incorrect_page, ROW, mislabeled, only_subgroup]}))
    preview = web.post(api + "/extract", json=body).json()
    assert preview["ok"] and mock.calls == 1 and preview["cost"] > 0
    assert preview["skipped"] == 3
    assert preview["rows"][0] == ROW
    assert preview["rows"][1] == dict(mislabeled, interaction_p="", subgroup_p="", effect="")
    assert preview["rows"][2] == dict(only_subgroup, interaction_p="")
    assert "[PDF page 2]" in mock.last_messages[1]["content"] and QUOTE in mock.last_messages[1]["content"]
    assert not export(web, pid)
    assert registry.one("SELECT paper_id FROM llm_calls WHERE purpose='medical_results'")["paper_id"] == pid
    for bad in (wrong, incorrect_page, dict(ROW, endpoint=""), dict(ROW, page=True), dict(ROW, page=3),
                dict(ROW, start_year="2022"), dict(ROW, quote="Card only, never a PDF quote."),
                dict(ROW, confirmed="false")):
        assert web.post(api + "/save", json={**body, **bad}).status_code == 400
    assert not export(web, pid)


def test_stale_source_conflict_and_doi_merge(example, registry):
    web, pid, pdf, body, mock = example
    save = f"/api/medical-results/{pid}/save"
    saved = web.post(save, json={**body, **ROW, "confirmed": True}).json()
    existing = registry.create_paper(title="Merged paper", status="done")
    registry.merge_duplicate_paper(pid, existing)
    assert export(web, existing)[0]["state"] == "confirmed"
    with pdf.open("ab") as f:
        f.write(b"\n% changed file\n")
    api = f"/api/medical-results/{existing}"
    update = {**body, **ROW, "id": saved["id"], "version": 1, "confirmed": True}
    assert web.post(api + "/save", json=update).status_code == 409
    assert web.post(api + "/extract", json=body).status_code == 409
    assert not mock.calls
    assert export(web, existing)[0]["state"] == "stale"
    assert "原文已变更或缺失" in web.get(f"/medical-results?ids={existing}").text
    update["revision"] = evidence.document_revision(pdf)
    assert web.post(api + "/save", json=update).json()["ok"]
    assert export(web, existing)[0]["state"] == "confirmed"
    pdf.unlink()
    assert export(web, existing)[0]["state"] == "stale"
    assert web.post(api + "/save", json=update).status_code == 409


def test_local_only_csrf_and_missing_full_text(example, registry):
    web, pid, _, body, mock = example
    remote = {remote_web.HEADER: remote_web.SECRET}
    for route in ("/medical-results", "/medical-results.csv", "/medical-results-pairs.csv"):
        assert web.get(f"{route}?ids={pid}", headers=remote).status_code == 403
        assert web.get(f"{route}?ids={pid}&pv=4").status_code == 400
        assert web.get(route + "?ids=" + "9" * 80).status_code == 400
    other = registry.create_paper(title="No PDF", abstract=QUOTE)
    for action in ("save", "extract"):
        api = f"/api/medical-results/{pid}/{action}"
        assert web.post(api, json=body, headers=remote).status_code == 403
        assert web.post(api, json={**body, "csrf": "wrong"}).status_code == 403
        assert web.post(f"/api/medical-results/{other}/{action}", json=body).status_code == 409
    assert not mock.calls


def test_native_quotes_only_from_current_paper_revision(example, registry):
    web, pid, _, body, _ = example
    qid = evidence.create_question(registry, "Example")
    for rev, text, source in [(body["revision"], QUOTE, "native"), ("old", "Old passage", "native"),
                              (body["revision"], "Unverified OCR", "ocr")]:
        evidence.add_entry(registry, qid, "", pid, 1, rev, [[1, 1, 25, 10]], text, source, "pending", "")
    page = web.get(f"/medical-results?ids={pid}").text
    assert f'data-page="2" data-quote="{QUOTE}"' in page
    assert "Old passage" not in page and "Unverified OCR" not in page


def test_partial_extraction_only_accepts_sent_pages(example, config):
    web, pid, pdf, body, mock = example
    config.llm["max_input_chars"] = 47
    mock.outputs.append(json.dumps({"rows": [ROW]}))
    result = web.post(f"/api/medical-results/{pid}/extract", json=body).json()
    assert result["partial"] and result["rows"] == [] and result["skipped"] == 1
    assert len(mock.last_messages[1]["content"]) <= 47
    pages, partial = medical_results._page_text(pdf, 60000)
    assert not partial and QUOTE in pages[2]


def test_extract_only_selected_result_page_and_keep_input_limit(example, config):
    web, pid, _, body, mock = example
    api = f"/api/medical-results/{pid}/extract"
    for invalid in (0, True, 3, "1", -1):
        assert web.post(api, json={**body, "page": invalid}).status_code == 400
    assert not mock.calls
    mock.outputs.append(json.dumps({"rows": [ROW, dict(ROW, page=1)]}))
    data = web.post(api, json={**body, "page": 2}).json()
    assert data["page"] == 2 and len(data["rows"]) == 1 and not data["partial"]
    sent = mock.last_messages[1]["content"]
    assert "[PDF page 2]" in sent and "[PDF page 1]" not in sent and "Adults n=50" not in sent
    config.llm["max_input_chars"] = 47
    mock.outputs.append(json.dumps({"rows": [ROW]}))
    data = web.post(api, json={**body, "page": 2}).json()
    assert data["partial"] and data["rows"] == []
    assert len(mock.last_messages[1]["content"]) <= 47


def test_source_changed_during_model_call_discards_preview(example, monkeypatch):
    web, pid, pdf, body, mock = example
    mock.outputs.append(json.dumps({"rows": [ROW]}))
    original = mock.create

    def change(**kwargs):
        result = original(**kwargs)
        with pdf.open("ab") as f:
            f.write(b"\n% source changed during extraction\n")
        return result

    monkeypatch.setattr(mock, "create", change)
    response = web.post(f"/api/medical-results/{pid}/extract", json=body)
    assert response.status_code == 409 and "rows" not in response.json()
    assert mock.calls == 1 and not export(web, pid)


def test_no_guesses_about_effect_sign_interval_level_or_interaction():
    row = dict(ROW, quote="Women beta -0.85 (90% CI 0.60-1.01), P = 0.06. P for interaction < 0.40.",
               effect="beta 0.85")
    medical_results._ground_candidate(row)
    assert not row["effect"] and not row["ci95"] and not row["interaction_p"]
    assert row["subgroup_p"] == "0.06"


def test_compares_selected_papers_without_allowing_cross_paper_updates(example, registry, tmp_path):
    web, pid, _, body, mock = example
    first = web.post(f"/api/medical-results/{pid}/save", json={**body, **ROW}).json()
    other = registry.create_paper(title="Another study")
    pdf = make_pdf(tmp_path / "other.pdf", ["Results for another study."])
    revision = evidence.document_revision(pdf)
    registry.upsert_file(revision, str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, other)
    url = f"/api/medical-results/{other}/save"
    row = {**body, "revision": revision, "endpoint": "DFS", "quote": "Results for another study.", "page": 1}
    assert web.post(url, json={**row, "id": first["id"], "version": 1}).status_code == 409
    assert web.post(url, json=row).json()["ok"]
    assert [r["endpoint"] for r in export(web, f"{other},{pid}")] == ["DFS", "OS"]
    assert len(export(web, other)) == 1 and not mock.calls


def test_seer_fields_preview_review_and_export(example, registry, tmp_path):
    web, _, _, body, mock = example
    methods = "SEER included C73.9 and morphology 8260/3. Surgery plus radiotherapy. No chemotherapy."
    quote = "Table 3. OS: HR 0.81, P < 0.01. P for interaction = 0.36."
    pdf = make_pdf(tmp_path / "details.pdf", [methods, quote])
    pid = registry.create_paper(title="SEER details", status="done")
    revision = evidence.document_revision(pdf)
    registry.upsert_file(revision, str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, pid)
    body = dict(body, revision=revision)
    api = f"/api/medical-results/{pid}"
    fields = dict(site_code="C73.9", morphology_code="8260", behavior_code="/3", surgery="Surgery",
                  radiotherapy="radiotherapy", chemotherapy="No chemotherapy",
                  treatment_combination="Surgery plus radiotherapy", outcome_code="OS", effect_measure="HR",
                  effect_p="< 0.01", exhibit="Table 3")
    row = dict(ROW, **fields, effect="HR 0.81", ci95="", subgroup="", subgroup_p="", interaction_p="0.36",
               page=2, quote=quote, methods_page=1, methods_quote=methods)
    guessed = dict(row, site_code="C73", morphology_code="8261", behavior_code="/1", chemotherapy="chemotherapy",
                   outcome_code="DSS", effect_measure="OR", effect_p="0.36", exhibit="Table 2")
    mock.outputs.append(json.dumps({"rows": [row, guessed]}))
    first, second = web.post(api + "/extract", json=body).json()["rows"]
    assert first == row
    assert all(not second[k] for k in fields if guessed[k] != row[k])
    assert all(k in mock.last_system for k in fields)
    assert not export(web, pid)
    saved = web.post(api + "/save", json={**body, **row, "confirmed": True}).json()
    current, = export(web, pid)
    assert all(current[k] == value for k, value in fields.items())
    assert current["site_code_source"] == "methods_quote" and current["outcome_code_source"] == "quote"
    html = web.get(f"/medical-results?ids={pid}").text
    assert all(f'name="{key}"' in html for key in fields)
    assert f"/medical-matrix?ids={pid}" in html
    reviewed = {**body, **row, "id": saved["id"], "version": 1, "outcome_code": "Reviewer OS"}
    assert web.post(api + "/save", json=reviewed).json()["ok"]
    # Older clients omit new fields, even when supplying the methods quote.
    legacy = {k: v for k, v in reviewed.items() if k not in fields}
    assert web.post(api + "/save", json={**legacy, "version": 2}).json()["ok"]
    current, = export(web, pid)
    assert current["outcome_code"] == "Reviewer OS" and current["outcome_code_source"] == "manual"
    assert current["exhibit"] == "Table 3"
    assert web.post(api + "/save", json={**body, **row, "exhibit": "x" * 501}).status_code == 400


def test_no_borrowing_p_values_or_codes_from_unrelated_labels():
    for quote in ("HR 0.85, P for trend = 0.04.", "HR 0.85, heterogeneity P = 0.04.",
                  "HR 0.85, interaction P = 0.04.", "HR 0.85, P = 0.03 and P = 0.04."):
        row = dict(ROW, quote=quote, subgroup="", effect_p="0.04", behavior_code="4")
        medical_results._ground_candidate(row)
        assert not row["effect_p"] and not row["behavior_code"]
    subgroup = dict(ROW, effect_p="0.06", outcome_code="OS")
    medical_results._ground_candidate(subgroup)
    assert not subgroup["effect_p"] and not subgroup["outcome_code"]
    assert subgroup["subgroup_p"] == "0.06" and subgroup["interaction_p"] == "0.40"
    other = dict(ROW, subgroup="men", quote="In women, HR 0.85, P = 0.06.")
    medical_results._ground_candidate(other)
    assert not other["subgroup_p"]


def test_candidates_cannot_relabel_years_table_numbers_or_ratios():
    row = dict(ROW, quote="Table 3. Among women HR 0.85, P = 0.06.", methods_quote="SEER 2010 to 2019.",
               site_code="3", behavior_code="3", morphology_code="2010", effect="OR 0.85",
               exhibit="3", effect_measure="OR", subgroup="", effect_p="0.06")
    medical_results._ground_candidate(row)
    assert not any(row[k] for k in ("site_code", "behavior_code", "morphology_code", "effect",
                                    "exhibit", "effect_measure", "effect_p"))
    repeated = dict(ROW, quote=QUOTE + " P for interaction = 0.40.")
    medical_results._ground_candidate(repeated)
    assert not repeated["interaction_p"]
