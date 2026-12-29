"""Desktop medical field review, using only synthetic local sources and a metered fake model."""
import csv
import io
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from papermap import evidence, medical_extract as fields, medical_results, remote_web
from papermap.web.app import create_app
from papermap.web.mcp_api import _LibraryReader

from .conftest import make_pdf
from .test_pipeline import make_pipeline
from .test_web import _token

API = "/api/medical-extract/"
QUOTE = "Table 2. Among 53 adults with thyroid cancer, 32 had surgery."
ABSTRACT = "Among 51 patients, 29 received radiation."
VALUE = dict(field_id="n", value="53", page=2, quote=QUOTE, exhibit="Table 2")
MANUAL = dict(field_id="n", value="51", page=None, quote=ABSTRACT, confirm=True, version=0)


@pytest.fixture
def study(config, registry, tmp_path):
    pdf = make_pdf(tmp_path / "study.pdf", ["Methods\nSEER was used for all analyses.", QUOTE])
    pid = registry.create_paper(title="=1+2 <script>", status="done", doi="10.1111/example",
                                abstract=ABSTRACT, meta_json={"pmid": "123456"}, card_json={"text": "Private notes"})
    revision = evidence.document_revision(pdf)
    registry.upsert_file(revision, str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, pid)
    pipe, mock = make_pipeline(config, registry)
    web = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    body = dict(csrf=_token(web), template_id="seer", template_version=1,
                source="pdf", paper_id=pid, revision=revision, approve=True)
    return web, pid, pdf, mock, body


def cell(view, key="n"):
    return next(c for c in view["papers"][0]["cells"] if c["field_id"] == key)


def abstract_body(registry, config, body):
    paper = fields.sheet(registry, config, [body["paper_id"]])["papers"][0]
    return {**body, "source": "abstract", "revision": paper["abstract_revision"]}


def test_no_writes_on_view_and_readonly_mcp(study, registry, config):
    web, pid, _, mock, _ = study
    assert web.get("/medical-extract").status_code == 200
    page = web.get(f"/medical-extract?ids={pid},{pid}")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "&lt;script&gt;" in page.text and "Private notes" not in page.text and ABSTRACT in page.text
    assert web.get(API + "papers?q=example").json()["papers"][0]["id"] == pid
    assert not registry.one("SELECT 1 FROM sqlite_master WHERE name LIKE 'medical_extract_%'")
    assert not mock.calls
    with sqlite3.connect(":memory:", factory=_LibraryReader) as reader:
        reader.row_factory = sqlite3.Row
        registry.conn.backup(reader)
        reader.execute("PRAGMA query_only=ON")
        view = fields.sheet(reader, config.knowledge_dir, [pid, pid])
        assert {f["id"] for f in fields.templates(reader)[0]["fields"]} == set(fields.LABELS)
        assert view["counts"]["empty"] == len(medical_results.FIELDS) + len(medical_results.COHORT_FIELDS)
        assert "abstract" not in view["papers"][0] and view["papers"][0]["pdf_revision"]
        assert view["papers"][0]["pmid"] == "123456"


def test_local_access_and_approval(study):
    web, pid, _, mock, body = study
    remote = {remote_web.HEADER: remote_web.SECRET}
    for url in ("/medical-extract", "/medical-extract.csv", API + "papers", API + "history"):
        assert web.get(url + f"?ids={pid}&paper_id={pid}&template=seer&field=n", headers=remote).status_code == 403
    for action in ("template", "extract", "confirm", "undo"):
        assert web.post(API + action, json=body, headers=remote).status_code == 403
        assert web.post(API + action, json=dict(body, csrf="wrong")).status_code == 403
    for approve in (False, 1, "true"):
        assert web.post(API + "extract", json=dict(body, approve=approve)).status_code == 400
    assert web.post(API + "extract", json=dict(body, revision="old")).status_code == 409
    assert web.get("/medical-extract?ids=" + ",".join([str(pid)] * 33)).status_code == 400
    assert web.get(f"/medical-extract?ids={pid}&pv=3").status_code == 400
    assert web.get("/medical-extract?ids=9999999999999999999999").status_code == 400
    assert not mock.calls


def test_pdf_extraction_literal_quotes_and_formal_test(study, registry, config):
    web, pid, _, mock, body = study
    invalid = [dict(VALUE, page=1), dict(VALUE, page=True), dict(VALUE, exhibit="Fig. 1"),
               dict(VALUE, value="5"), dict(VALUE, quote="No such sentence."), dict(VALUE, field_id="unknown"),
               dict(VALUE, field_id="interaction_p", value="32")]
    mock.outputs.append(json.dumps({"values": [*invalid, VALUE, VALUE]}))
    result = web.post(API + "extract", json=body).json()
    assert result["ok"] and result["saved"] == 1 and result["skipped"] == len(invalid) + 1
    assert result["cost"] > 0 and mock.calls == 1
    message = mock.last_messages[1]["content"]
    assert "[PDF page 2]" in message and QUOTE in message and ABSTRACT not in message and "Private notes" not in message
    saved = cell(fields.sheet(registry, config, [pid]))
    assert saved["state"] == "pending" and not saved["confirmed"] and saved["exhibit"] == "Table 2"
    assert saved["revision"] == body["revision"] and saved["assisted_by"]
    page = web.get(f"/medical-extract?ids={pid}").text
    assert QUOTE in page and f"/reader/{pid}?page=2" in page
    for item in invalid:
        assert web.post(API + "confirm", json={**body, **item, "version": saved["version"], "confirm": True}).status_code == 400
    assert registry.one("SELECT paper_id FROM llm_calls WHERE purpose='medical_extract'")["paper_id"] == pid


def test_confirmation_correction_history_and_changed_pdf(study, registry, config):
    web, pid, path, mock, body = study
    edit = dict(body, **VALUE, confirm=True, version=0)
    saved = web.post(API + "confirm", json=edit).json()
    assert saved["ok"]
    assert web.post(API + "confirm", json=edit).status_code == 409
    update = dict(edit, value="32", version=saved["version"])
    assert web.post(API + "confirm", json=update).json()["ok"]
    prior = web.get(API + f"history?paper_id={pid}&template=seer&field=n").json()["history"]
    assert [entry["value"] for entry in prior] == ["32", "53"]
    mock.outputs.append(json.dumps({"values": [VALUE]}))
    assert web.post(API + "extract", json=body).json()["saved"] == 0
    assert '"id": "n"' not in mock.last_messages[1]["content"]
    with path.open("ab") as stream:
        stream.write(b"\n% revised PDF\n")
    stale = cell(fields.sheet(registry, config, [pid]))
    assert stale["state"] == "stale" and stale["source_changed"] and stale["confirmed"] and stale["value"] == "32"
    assert web.post(API + "confirm", json=dict(update, version=stale["version"])).status_code == 409
    assert web.post(API + "extract", json=body).status_code == 409 and mock.calls == 1
    path.unlink()
    page = web.get(f"/medical-extract?ids={pid}").text
    assert "原文已变更或缺失" in page and QUOTE in page and f"/reader/{pid}?page=2" not in page


def test_custom_template_and_abstract_review_no_duplicate(study, registry, config):
    web, pid, _, mock, body = study
    raw = dict(name="@review", definition="=test", timepoint="baseline", unit="people")
    new = dict(csrf=body["csrf"], name="My study", fields=[raw])
    saved = web.post(API + "template", json=new).json()
    assert saved["ok"] and saved["version"] == 1
    fid = saved["fields"][0]["id"]
    key = saved["id"]
    args = dict(abstract_body(registry, config, body), template_id=key)
    mock.outputs.append(json.dumps({"values": [dict(MANUAL, field_id=fid)]}))
    assert web.post(API + "extract", json=args).json()["saved"] == 1
    message = mock.last_messages[1]["content"]
    assert "baseline" in message and "people" in message and ABSTRACT in message and QUOTE not in message
    assert web.post(API + "extract", json=args).json()["saved"] == 0 and mock.calls == 1
    pending = cell(fields.sheet(registry, config, [pid], key), fid)
    assert pending["state"] == "pending" and pending["source"] == "abstract" and pending["page"] is None
    checked = {**args, **MANUAL, "field_id": fid, "version": pending["version"]}
    assert web.post(API + "confirm", json=checked).json()["ok"]
    change = dict(args, name="My study", fields=[dict(raw, id=fid, unit="participants")])
    assert web.post(API + "template", json=change).json()["version"] == 2
    assert web.post(API + "template", json=change).status_code == 409
    stale = cell(fields.sheet(registry, config, [pid], key), fid)
    assert stale["state"] == "stale" and stale["field_changed"] and not stale["source_changed"]
    assert stale["field"]["unit"] == "people" and stale["confirmed"]
    registry.update_paper(pid, abstract="New abstract reports 46 participants.")
    stale = cell(fields.sheet(registry, config, [pid], key), fid)
    assert stale["source_changed"] and stale["field_changed"] and stale["value"] == "51"
    assert web.post(API + "confirm", json=dict(checked, template_version=2, version=stale["version"])).status_code == 409
    response = web.get(f"/medical-extract.csv?ids={pid}&template={key}")
    assert response.content.startswith(b"\xef\xbb\xbf")
    row, = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    assert row["title"].startswith("'=") and row["name"] == "'@review" and row["definition"] == "'=test"
    assert row["unit"] == "people" and row["state"] == "stale" and row["quote"] == ABSTRACT
    assert row["template_version"] == "1" and row["current_template_version"] == "2"


def test_retain_core_adding_fields_and_respect_limits(study, registry, config):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    assert web.post(API + "confirm", json={**args, **MANUAL}).json()["ok"]
    core = fields.templates(registry)[0]
    edit = dict(body, name=core["name"], fields=core["fields"] + [{"name": "Additional"}])
    assert web.post(API + "template", json=dict(edit, fields=core["fields"][1:])).status_code == 400
    assert web.post(API + "template", json=dict(edit, fields=edit["fields"] + [{"name": "additional"}])).status_code == 400
    assert web.post(API + "template", json=edit).json()["version"] == 2
    assert cell(fields.sheet(registry, config, [pid]))["state"] == "confirmed"
    config.raw.setdefault("tracking", {})["daily_limits"] = {"read": 0}
    result = web.post(API + "extract", json=dict(body, template_version=2))
    assert result.status_code == 400 and "今日精读" in result.json()["message"] and not mock.calls


def test_recheck_source_after_model_returns(study, registry, config, monkeypatch):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    original = mock.create

    def changed(**kwargs):
        registry.update_paper(pid, abstract="New abstract.")
        return original(**kwargs)

    monkeypatch.setattr(mock, "create", changed)
    mock.outputs.append(json.dumps({"values": [MANUAL]}))
    assert web.post(API + "extract", json=args).status_code == 409
    assert cell(fields.sheet(registry, config, [pid]))["state"] == "empty"


def test_manual_entry_during_model_request_wins(study, registry, config, monkeypatch):
    web, pid, _, mock, body = study
    original = mock.create

    def changed(**kwargs):
        fields.confirm(registry, config, {**abstract_body(registry, config, body), **MANUAL})
        return original(**kwargs)

    monkeypatch.setattr(mock, "create", changed)
    mock.outputs.append(json.dumps({"values": [VALUE]}))
    assert web.post(API + "extract", json=body).json()["saved"] == 0
    saved = cell(fields.sheet(registry, config, [pid]))
    assert saved["state"] == "confirmed" and saved["value"] == "51" and saved["source"] == "abstract"


def test_payload_cap_partial_source_and_model_change(study, config, registry):
    web, pid, _, mock, body = study
    assert web.post(API + "extract", json=dict(body, model="different")).status_code == 409
    config.llm["max_input_chars"] = 32
    assert web.post(API + "extract", json=body).status_code == 400
    assert not mock.calls
    prefix = json.dumps(fields.templates(registry)[0]["fields"], ensure_ascii=False) + "\n\n"
    config.llm["max_input_chars"] = len(prefix) + 45
    mock.outputs.append(json.dumps({"values": [VALUE]}))
    result = web.post(API + "extract", json=body).json()
    assert result["partial"] and result["saved"] == 0
    assert len(mock.last_messages[1]["content"]) <= config.llm["max_input_chars"]
    assert cell(fields.sheet(registry, config, [pid]))["state"] == "empty"


def test_multiple_papers_keep_sources_and_values_separate(study, registry, config):
    web, pid, _, mock, body = study
    other = registry.create_paper(title="Other study", abstract="Of 38 participants, 25 were survivors.")
    for paper_id, value, quote in [(pid, "51", ABSTRACT), (other, "38", "Of 38 participants, 25 were survivors.")]:
        args = abstract_body(registry, config, dict(body, paper_id=paper_id))
        mock.outputs.append(json.dumps({"values": [dict(MANUAL, value=value, quote=quote)]}))
        assert web.post(API + "extract", json=args).json()["saved"] == 1
    page = web.get(f"/medical-extract?ids={pid},{other}").text
    assert "Other study" in page and ABSTRACT in page
    view = fields.sheet(registry, config, [pid, other])
    assert view["counts"]["pending"] == 2
    assert [next(c["value"] for c in p["cells"] if c["field_id"] == "n") for p in view["papers"]] == ["51", "38"]


def test_reject_substrings_and_neutralize_formulas(study, config, registry):
    web, pid, _, _, body = study
    for quote in ("The rate was 0.51 in adults.", "We observed 1,510 patients.", "The score was -51 overall."):
        registry.update_paper(pid, abstract=quote)
        args = abstract_body(registry, config, body)
        assert web.post(API + "confirm", json={**args, **MANUAL, "quote": quote}).status_code == 400
    for value in ("\t=1+2", "\ufeff@SUM(A1)", " ＋1+3", "-1+2", "=cmd"):
        assert fields._csv_cell(value) == "'" + value
    assert fields._csv_cell("-0.2") == "-0.2"


def test_complete_empty_reply_skips_repeat_and_budget_until_explicit_recheck(study, config, registry):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    mock.outputs.extend(['{"values":[]}'] * 3)
    first = web.post(API + "extract", json=args).json()
    second = web.post(API + "extract", json=args).json()
    assert mock.calls == 1
    assert first["not_found"] == len(fields.LABELS) and first["saved"] == 0
    assert second["ok"] and second["cost"] == 0 and second["not_found"] == 0
    assert registry.one("SELECT used FROM medical_daily_usage WHERE kind='read'")[0] == 1
    view = fields.sheet(registry, config, [pid])
    missing = cell(view)
    assert missing["state"] == "not_found" and missing["checked_sources"] == ["abstract"]
    assert not missing["confirmed"] and not missing["value"] and missing["version"] == 0
    assert not registry.query("SELECT * FROM medical_extract_values")
    page = web.get(f"/medical-extract?ids={pid}").text
    assert "已查未找到" in page and 'data-checked="abstract"' in page
    assert web.post(API + "extract", json=dict(args, recheck=1)).status_code == 400
    assert web.post(API + "extract", json=dict(args, recheck=True)).json()["not_found"] == len(fields.LABELS)
    assert web.post(API + "extract", json=body).json()["not_found"] == len(fields.LABELS)
    for source in (args, body):
        assert web.post(API + "extract", json=source).json()["cost"] == 0
    assert mock.calls == 3
    assert set(cell(fields.sheet(registry, config, [pid]))["checked_sources"]) == {"pdf", "abstract"}
    assert web.post(API + "confirm", json={**args, **MANUAL}).json()["ok"]
    assert cell(fields.sheet(registry, config, [pid]))["state"] == "confirmed"
    history = fields.history(registry, pid, "seer", "n")
    assert [r["status"] for r in history] == ["confirmed", "not_found", "not_found", "not_found"]


def test_not_found_reuses_only_matching_source_and_definitions(study, config, registry):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    mock.outputs.extend(['{"values":[]}'] * 3)
    assert web.post(API + "extract", json=args).json()["ok"]
    core = fields.templates(registry)[0]
    revised = [dict(f, unit="patients") if f["id"] == "n" else f for f in core["fields"]]
    edit = dict(body, name="Updated", fields=revised)
    assert web.post(API + "template", json=edit).json()["version"] == 2
    args["template_version"] = 2
    assert web.post(API + "extract", json=args).json()["not_found"] == 1
    assert [f["id"] for f in json.loads(mock.last_messages[1]["content"].split("\n\n")[0])] == ["n"]
    registry.update_paper(pid, abstract="A new source with 45 participants.")
    assert web.post(API + "extract", json=args).status_code == 409
    updated = abstract_body(registry, config, args)
    assert web.post(API + "extract", json=updated).json()["not_found"] == len(revised)
    assert mock.calls == 3


def test_truncated_invalid_and_failed_checks_stay_retryable(study, config, registry):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    limit = config.llm["max_input_chars"]
    prefix = json.dumps(fields.templates(registry)[0]["fields"], ensure_ascii=False) + "\n\n"
    config.llm["max_input_chars"] = len(prefix) + 32
    mock.outputs.extend(['{"values":[]}', '{"values":[{"field_id":"n","value":"999"}]}',
                         "invalid", "invalid", '{"values":[]}'])
    assert web.post(API + "extract", json=args).json()["partial"]
    config.llm["max_input_chars"] = limit
    assert web.post(API + "extract", json=args).json()["skipped"] == 1
    assert web.post(API + "extract", json=args).status_code == 502
    missing = cell(fields.sheet(registry, config, [pid]))
    assert missing["state"] == "empty" and not missing["checked_sources"]
    assert [r["status"] for r in fields.history(registry, pid, "seer", "n")] == ["failed", "invalid", "partial"]
    assert web.post(API + "extract", json=args).json()["not_found"] == len(fields.LABELS)
    assert mock.calls == 5


def test_batch_undo_preserves_confirmation_and_history_after_merge(study, config, registry):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    second = registry.create_paper(title="Other study", abstract=ABSTRACT)
    mock.outputs.extend([json.dumps({"values": [MANUAL]})] * 2)
    first = web.post(API + "extract", json=args).json()
    batch = first["batch_id"]
    initial = fields.batches(registry, fields.sheet(registry, config, [pid]))[0]
    assert first["not_found"] == len(fields.LABELS) - 1
    assert web.post(API + "extract", json=dict(args, paper_id=second, batch_id=batch)).json()["saved"] == 1
    pending = cell(fields.sheet(registry, config, [pid]))
    checked = {**args, **MANUAL, "version": pending["version"]}
    assert web.post(API + "confirm", json=checked).json()["ok"]
    merged = registry.create_paper(title="Merged study", abstract=ABSTRACT)
    registry.merge_duplicate_paper(second, merged)
    assert cell(fields.sheet(registry, config, [merged]), "cohort")["state"] == "not_found"
    assert f'data-undo="{batch}"' not in web.get(f"/medical-extract?ids={pid}").text
    assert f'data-undo="{batch}"' in web.get(f"/medical-extract?ids={pid},{merged}").text
    undo = dict(csrf=args["csrf"], template_id="seer", batch_id=batch, confirm=True)
    assert web.post(API + "undo", json=dict(undo, confirm=1)).status_code == 400
    assert web.post(API + "undo", json=dict(undo, template_id="clinical")).status_code == 409
    assert web.post(API + "undo", json=dict(undo, last_id=initial["last_id"])).status_code == 409
    assert web.post(API + "undo", json=undo).json()["ok"]
    assert web.post(API + "undo", json=undo).status_code == 409
    assert cell(fields.sheet(registry, config, [pid]))["state"] == "confirmed"
    assert fields.sheet(registry, config, [merged])["counts"]["empty"] == len(fields.LABELS)
    old, = fields.history(registry, merged, "seer", "n")
    assert old["value"] == "51" and old["undone_at"] and old["batch_id"] == batch
    assert registry.query("PRAGMA foreign_key_check") == []
    assert web.post(API + "confirm", json={**args, **MANUAL, "paper_id": merged}).json()["ok"]
    assert mock.calls == 2


def test_failed_envelope_and_stale_preview_do_not_cache_omissions(study, config, registry, monkeypatch):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    assert web.post(API + "extract", json=dict(args, field_ids=["n"])).status_code == 409
    assert not mock.calls
    mock.outputs.extend(['{"values":[],"error":"unavailable"}', '{"result":{"values":[]},"incomplete":',
                         '{"values":[]}'])
    for _ in range(2):
        result = web.post(API + "extract", json=args).json()
        assert result["not_found"] == 0 and cell(fields.sheet(registry, config, [pid]))["last_check"] == "invalid"
    original = mock.create

    def truncated(**kwargs):
        reply = original(**kwargs)
        reply.usage.completion_tokens = kwargs["max_tokens"]
        return reply

    monkeypatch.setattr(mock, "create", truncated)
    result = web.post(API + "extract", json=args).json()
    assert result["partial"] and result["not_found"] == 0 and mock.calls == 3


def test_old_library_values_remain_reviewable_in_read_only_snapshot(study, config, registry):
    _, pid, _, _, body = study
    registry.ensure_schema(fields.SCHEMA.split("CREATE TABLE IF NOT EXISTS medical_extract_checks")[0])
    field = next(f for f in fields.templates(registry)[0]["fields"] if f["id"] == "n")
    registry.execute("""INSERT INTO medical_extract_values
        (paper_id,template_id,template_version,field_id,field_json,value,source,revision,page,quote,exhibit,
         assisted_by,confirmed,updated_at) VALUES(?,'seer',1,'n',?,'53','pdf',?,2,?,'Table 2','old',0,'now')""",
        (pid, json.dumps(field, ensure_ascii=False), body["revision"], QUOTE))
    with sqlite3.connect(":memory:", factory=_LibraryReader) as reader:
        reader.row_factory = sqlite3.Row
        registry.conn.backup(reader)
        reader.execute("PRAGMA query_only=ON")
        view = fields.sheet(reader, config.knowledge_dir, [pid])
        assert cell(view)["state"] == "pending" and fields.batches(reader, view) == []
        assert fields.history(reader, pid, "seer", "n")[0]["value"] == "53"
    calls = []

    def reply(prompt, payload, *args, **kwargs):
        calls.append(payload)
        return SimpleNamespace(data={"values": []}, model="mock", cost_usd=0)

    llm = SimpleNamespace(chat_json=reply)
    args = abstract_body(registry, config, body)
    fields.extract(registry, config, llm, args)
    fields.extract(registry, config, llm, args)
    assert len(calls) == 1 and '"id": "n"' not in calls[0]
    assert cell(fields.sheet(registry, config, [pid]))["value"] == "53"


def test_recheck_never_overwrites_values_and_undo_ignores_later_batches(study, registry, config):
    web, pid, _, mock, body = study
    args = abstract_body(registry, config, body)
    mock.outputs.extend(['{"values":[]}', json.dumps({"values": [MANUAL]}), '{"values":[]}', '{"values":[]}'])
    first = web.post(API + "extract", json=args).json()
    repeat = dict(args, recheck=True)
    later = web.post(API + "extract", json=repeat).json()
    assert later["batch_id"] != first["batch_id"] and later["saved"] == 1
    undo = dict(csrf=args["csrf"], template_id="seer", batch_id=first["batch_id"], confirm=True)
    assert web.post(API + "undo", json=undo).json()["ok"]
    view = fields.sheet(registry, config, [pid])
    assert cell(view)["state"] == "pending" and cell(view, "cohort")["state"] == "not_found"
    assert web.post(API + "extract", json=args).json()["cost"] == 0
    assert web.post(API + "extract", json=repeat).json()["ok"]
    assert '"id": "n"' not in mock.last_messages[1]["content"]
    assert web.post(API + "confirm", json={**args, **MANUAL, "version": cell(view)["version"]}).json()["ok"]
    assert web.post(API + "extract", json=repeat).json()["ok"]
    assert '"id": "n"' not in mock.last_messages[1]["content"] and mock.calls == 4
    assert cell(fields.sheet(registry, config, [pid]))["state"] == "confirmed"
