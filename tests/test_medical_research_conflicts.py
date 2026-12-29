"""Synthetic protocol collisions and per-attempt review accounting."""
import csv
import io
import json
from types import SimpleNamespace

import pytest

from papermap import medical_budget, medical_gaps, medical_research as med, medical_research_export
from papermap.llm import BudgetExceeded
from .test_medical_research import REVIEW
from .test_medical_research_workflow import PASSAGE, TITLE, seed
from .test_web import client


def retrieve(registry, monkeypatch, pid, **values):
    article = med._article(dict(title=TITLE+"0", abstract=PASSAGE, **values))
    monkeypatch.setattr(med, "_fetch", lambda *_: (1, 1, [article], "", ""))
    assert med.search(registry, None, pid, "europe")


@pytest.mark.parametrize("pmid,doi", [("100", "10.1234/b"), ("101", "10.1234/a")])
def test_same_pair_reuses_its_record_inside_a_conflict(registry, config, monkeypatch, pmid, doi):
    pid, ids = seed(registry, monkeypatch, [dict(doi="10.1234/a", abstract=PASSAGE)])
    med.review(registry, pid, ids[0], REVIEW)
    registry.create_paper(status="done", doi=doi, meta_json=json.dumps({"pmid": pmid}))
    for _ in range(3):
        retrieve(registry, monkeypatch, pid, pmid=pmid, doi="https://doi.org/"+doi.upper())

    view = med.overview(registry, pid)
    assert (len(view["records"]), view["duplicates"], view["retrieved"]) == (2, 2, 4)
    first, second = view["records"]
    assert first["origins"] == [1] and second["origins"] == [2, 3, 4]
    assert first["version"] == 1 and first["note"] == REVIEW["note"] and first["state"] == "included"
    assert (second["pmid"], second["doi"], second["state"]) == (pmid, doi, "pending")
    assert [s["added"] for s in view["searches"]] == [1, 1, 0, 0]
    assert view["conflict_groups"] == 1 and view["conflicts"] == 2
    assert all(r["conflict_group"] == first["id"] and "paper_id" not in r
               and not r["suggest"] and not r["enrich"] for r in view["records"])

    both = [first["id"], second["id"]]
    monkeypatch.setattr(med, "_suggest_one", lambda *_: pytest.fail("sent conflicting record"))
    monkeypatch.setattr(med.PubMedSource, "articles", lambda *_: pytest.fail("looked up ambiguous PMID"))
    assert med.suggest(registry, config, None, pid, both)["skipped"] == 2
    assert medical_budget.summary(registry, config)["review"]["used"] == 0
    assert med.enrich(registry, None, pid, both)["conflicts"] == 2

    page = client(config, registry).get(f"/medical-research?plan={pid}").text
    assert 'value="conflict">标识符冲突 · 2' in page and page.count('data-tags="conflict"') == 2
    assert "待核对的标识符冲突组" in page and "/zotero-delivery?ids=" not in page
    assert "待核对的标识符冲突组 · 1" in med.report(view, str)
    data = medical_research_export.export(view, "csv", "all").lstrip("\ufeff")
    rows = list(csv.DictReader(io.StringIO(data)))
    assert [r["conflict_group"] for r in rows] == [str(first["id"])] * 2
    assert rows[1]["origins"] == "2 europe | 3 europe | 4 europe"


def test_partial_identifiers_and_transitive_conflicts_stay_within_each_plan(registry, monkeypatch):
    pid, _ = seed(registry, monkeypatch, [dict(doi="10.1234/a"), dict(doi="10.1234/b")])
    # This pair bridges different records. A PMID alone cannot be assigned to either DOI.
    for _ in range(2):
        retrieve(registry, monkeypatch, pid, pmid="100", doi="10.1234/b")
        retrieve(registry, monkeypatch, pid, pmid="100", doi="")
    paper = registry.create_paper(status="done", doi="10.1234/a")
    other, _ = seed(registry, monkeypatch, [dict(doi="10.1234/a", abstract=PASSAGE)])
    view = med.overview(registry, pid)
    assert len(view["records"]) == 4 and view["duplicates"] == 2
    assert view["conflict_groups"] == 1 and view["conflicts"] == 4
    assert all("paper_id" not in r for r in view["records"])
    separate = med.overview(registry, other)["records"][0]
    assert separate["paper_id"] == paper and separate["suggest"]
    # Coverage looks up just one DOI and still needs the rest of the plan to detect the conflict.
    assert [r["id"] for r in medical_gaps._coverage(registry, [dict(id=paper, doi="10.1234/a")])] == [other]


def test_legacy_collisions_remain_read_only_and_stop_growing(registry, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [dict(doi="10.1234/a")])
    retrieve(registry, monkeypatch, pid, pmid="100", doi="10.1234/b")
    extra = registry.execute("""INSERT INTO med_records(protocol_id,article)
                              SELECT protocol_id,article FROM med_records WHERE id<>?""", (ids[0],)).lastrowid
    med.review(registry, pid, extra, REVIEW)

    def snapshot():
        return [tuple(r) for r in registry.query("SELECT * FROM med_records ORDER BY id")]

    saved = snapshot()
    assert med.overview(registry, pid)["conflict_groups"] == 1
    assert snapshot() == saved
    retrieve(registry, monkeypatch, pid, pmid="100", doi="10.1234/b")
    assert snapshot() == saved
    assert med.overview(registry, pid)["duplicates"] == 1


def test_separate_groups_and_library_conflict_only_allow_safe_submission(registry, config, monkeypatch):
    records = [dict(doi="10.1234/a"), dict(pmid="100", doi="10.1234/b"),
               dict(doi="10.1234/c"), dict(doi="10.1234/c"), dict(doi="10.1234/d"), {}]
    pid, ids = seed(registry, monkeypatch, [dict(r, abstract=PASSAGE) for r in records])
    registry.create_paper(status="done", doi="10.1234/different", meta_json='{"pmid": "104"}')
    view = med.overview(registry, pid)
    assert view["conflict_groups"] == 2 and view["conflicts"] == 5
    assert [r.get("conflict_group") for r in view["records"]] == [ids[0]] * 2 + [ids[2]] * 2 + [None] * 2
    assert view["records"][4]["library_conflict"]
    assert [r["id"] for r in view["records"] if r["suggest"]] == [ids[5]]
    calls = []

    def simulate(llm, plan, article):
        calls.append(article["pmid"])
        return dict(decision="include", quote=PASSAGE, reason="Eligible")

    monkeypatch.setattr(med, "_suggest_one", simulate)
    assert med.suggest(registry, config, None, pid, ids) == dict(updated=1, failed=0, skipped=5, limited=0)
    assert calls == ["105"] and medical_budget.summary(registry, config)["review"]["used"] == 1
    saved = json.loads(registry.one("SELECT article FROM med_records WHERE id=?", (ids[5],))[0])
    assert "suggestion" in saved and not saved.keys() & {"protocol_id", "paper_id", "conflict", "conflict_group"}


def test_failed_first_attempt_consumes_only_one_review(registry, config, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [dict(abstract=PASSAGE)] * 10)
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise BudgetExceeded("synthetic")

    config.raw["tracking"] = {"daily_limits": {"review": 10}}
    with pytest.raises(BudgetExceeded):
        med.suggest(registry, config, SimpleNamespace(chat_json=fail), pid, ids)
    assert len(calls) == medical_budget.summary(registry, config)["review"]["used"] == 1


@pytest.mark.parametrize("size,expected", [(3, ["100"]), (4, ["100", "103"])])
def test_concurrent_review_does_not_spend_remaining_slots(registry, config, monkeypatch, size, expected):
    pid, ids = seed(registry, monkeypatch, [dict(abstract=PASSAGE)] * size)
    config.raw["tracking"] = {"daily_limits": {"review": 2}}
    calls = []

    def simulate(llm, plan, article):
        if not calls:
            for rid in ids[1:3]:
                med.review(registry, pid, rid, REVIEW)
        calls.append(article["pmid"])
        return dict(decision="include", quote=PASSAGE, reason="Eligible")

    monkeypatch.setattr(med, "_suggest_one", simulate)
    assert med.suggest(registry, config, None, pid, ids) == dict(updated=len(expected), failed=0, skipped=2, limited=0)
    assert calls == expected and medical_budget.summary(registry, config)["review"]["used"] == len(expected)


def test_conflict_arriving_during_call_blocks_save_and_next_submission(registry, config, monkeypatch):
    pid, ids = seed(registry, monkeypatch, [dict(doi="10.1234/a", abstract=PASSAGE),
                                            dict(doi="10.1234/b", abstract=PASSAGE)])

    def simulate(llm, plan, article):
        assert article["pmid"] == "100"
        retrieve(registry, monkeypatch, pid, pmid="100", doi="10.1234/b")
        return dict(decision="exclude", quote=PASSAGE, reason="Ineligible")

    monkeypatch.setattr(med, "_suggest_one", simulate)
    assert med.suggest(registry, config, None, pid, ids) == dict(updated=0, failed=0, skipped=2, limited=0)
    assert medical_budget.summary(registry, config)["review"]["used"] == 1
    assert all("suggestion" not in r for r in med.overview(registry, pid)["records"])
