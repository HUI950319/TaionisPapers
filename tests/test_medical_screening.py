"""Medical lens evidence, safe retries and human decisions on an isolated registry."""
import re
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from papermap import medical_screening as medical, remote_web, screening, tracking
from papermap.llm import BudgetExceeded
from papermap.web.app import create_app

from .test_pipeline import make_pipeline
from .test_showjcr import catalog  # noqa: F401 - synthetic database fixture
from .test_web import _token


USE = "We analyzed SEER-Medicare data from 2009 to 2017."
DESIGN = "We conducted a retrospective cohort study."
BACKGROUND = "Background: SEER reports rising incidence."


def prepare(config, registry, monkeypatch, name="SEER", abstracts=(USE + " " + DESIGN,)):
    monkeypatch.setattr(type(config), "model_ready", lambda self: True)
    config.raw["tracking"] = {"screen": {"enabled": True, "auto": False}}
    pipe, _ = make_pipeline(config, registry)
    lid = screening.save_lens(registry, {"kind": "custom", "name": name, "keywords": "survival"})
    for i, abstract in enumerate(abstracts, 1):
        registry.execute("""INSERT INTO track_candidates(id,title,title_key,abstract,created_at,updated_at)
                            VALUES(?,?,?,?,'now','now')""", (i, f"Paper <{i}>", str(i), abstract))
    return pipe, lid


def rank(i=1, **changes):
    return dict({"id": f"C{i}", "score": 0, "reason": "与主题关系弱", "seer_use": "used",
                 "seer_quote": USE, "design": "cohort", "design_quote": DESIGN, "confidence": "high"}, **changes)


def queue(config, registry, lid, tab="all"):
    lens = next(x for x in screening.lenses(registry, config) if x["id"] == lid)
    return medical.queue(registry, lens, tab, 0)


def test_same_call_separates_topic_score_source_and_review(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=(
        USE + " " + DESIGN, BACKGROUND + " " + DESIGN, "", USE + " " + DESIGN, USE + " " + DESIGN))
    ranks = [rank(), rank(2, seer_use="background", seer_quote=BACKGROUND, score=10), rank(3),
             rank(4, seer_use="background"), rank(5, confidence="low", design_quote="invented")]
    call = Mock(return_value=SimpleNamespace(data={"ranks": ranks}))
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    assert screening.score(pipe, lid, [1, 2, 3, 4, 5]) == 5
    assert call.call_count == 1 and "seer_use" in call.call_args.args[0]
    assert not call.call_args.args[2]({"ranks": ranks})
    rows = {c["id"]: c for c in queue(config, registry, lid)["items"]}
    assert rows[1]["score"] == 0 and rows[1]["seer_use"] == "used" and not rows[1]["flags"]
    assert rows[2]["score"] == 10 and rows[2]["seer_use"] == "background" and not rows[2]["flags"]
    assert rows[3]["seer_use"] == rows[3]["design"] == "unknown" and "abstract" in rows[3]["flags"]
    assert "conflict" in rows[4]["flags"]
    assert "low" in rows[5]["flags"] and rows[5]["design"] == "unknown"
    assert {c["id"] for c in queue(config, registry, lid, "review")["items"]} == {3, 4, 5}
    assert all(r["status"] == "new" for r in registry.query("SELECT status FROM track_candidates"))


@pytest.mark.parametrize("name,collect", [("Parathyroid", True), ("甲状腺癌", True), ("General", False)])
def test_other_lenses_do_not_require_seer(config, registry, monkeypatch, name, collect):
    pipe, lid = prepare(config, registry, monkeypatch, name, (DESIGN,))
    call = Mock(return_value=SimpleNamespace(data={"ranks": [rank()]}))
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    screening.score(pipe, lid, [1])
    assert ("design_quote" in call.call_args.args[0]) == collect
    assert "seer_use" not in call.call_args.args[0]
    row = queue(config, registry, lid)["items"][0]
    assert row["state"] == ("clear" if collect else "review")
    assert not row["seer_use"]


def test_failed_batch_is_retryable_not_a_low_rating(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=(USE + " " + DESIGN, ""))
    call = Mock(side_effect=[BudgetExceeded("private details"), SimpleNamespace(data={"ranks": [rank()]})])
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    with pytest.raises(BudgetExceeded):
        screening.score(pipe, lid, [1])
    page = queue(config, registry, lid)
    assert page["counts"]["failed"] == page["counts"]["unscored"] == 1
    assert all(r["score"] is None for r in page["items"])
    assert screening.low_scores(registry, config, lid, 2)["count"] == 0
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    html = client.get(f"/tracking/medical?lens={lid}&tab=failed").text
    assert "private details" not in html and "Paper &lt;1&gt;" in html and call.call_count == 1
    url = "/api/tracking/medical/score"
    body = {"lens": lid, "ids": [1]}
    assert client.post(url, json=body).status_code == 403
    body["csrf"] = _token(client)
    assert client.post(url, json={**body, "ids": [True]}).status_code == 400
    assert client.post(url, json=body).json()["total"] == 1
    for _ in range(200):
        if not screening.status(lid)["running"]:
            break
        time.sleep(.01)
    assert call.call_count == 2 and not screening.status(lid)["running"]
    assert queue(config, registry, lid)["counts"]["failed"] == 0
    assert queue(config, registry, lid, "clear")["items"][0]["score"] == 0


def test_human_override_survives_rescore_and_does_not_dismiss(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch)
    call = Mock(return_value=SimpleNamespace(data={"ranks": [rank()]}))
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    assert client.get("/tracking/medical").status_code == 200
    url = "/api/tracking/medical/review"
    body = {"lens": lid, "candidate": 1, "seer_use": "background", "design": "review", "note": "a < b"}
    assert client.post(url, json=body).status_code == 403
    body["csrf"] = _token(client)
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert client.get("/tracking/medical", headers=remote).status_code == 403
    assert client.post(url, headers=remote, json=body).status_code == 403
    assert client.post(url, json={**body, "sig": "stale"}).status_code == 409
    assert client.post(url, json={**body, "design": "xyz"}).status_code == 400
    assert client.post(url, json=body).json()["ok"]
    call.assert_not_called()
    screening.score(pipe, lid, [1])
    row = queue(config, registry, lid, "reviewed")["items"][0]
    assert row["design"] == "review" and row["seer_use"] == "background" and row["note"] == "a < b"
    assert row["ai"]["design"] == "cohort" and row["ai"]["seer_use"] == "used"
    html = client.get(f"/tracking/medical?lens={lid}&tab=reviewed").text
    assert "a &lt; b" in html
    registry.execute("UPDATE track_candidates SET updated_at='2000-01-01' WHERE id=1")
    tracking.prune(registry)
    assert tuple(registry.one("SELECT status,decided_at FROM track_candidates WHERE id=1")) == ("new", None)
    assert client.post("/api/tracking/medical/score", json={"lens": lid, "ids": [1], "csrf": body["csrf"]}).json()["total"] == 0
    tracking.decide(registry, 1, "later")
    assert client.post(url, json={**body, "design": "unknown"}).json()["ok"]
    assert registry.one("SELECT status FROM track_candidates WHERE id=1")[0] == "later"


def test_legacy_lens_opt_in_and_failed_refresh_preserve_valid_score(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, "General")
    call = Mock(side_effect=[SimpleNamespace(data={"ranks": [rank(score=9)]}),
                             RuntimeError("private details"), SimpleNamespace(data={"ranks": [rank(score=7)]})])
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    screening.score(pipe, lid, [1])
    assert queue(config, registry, lid, "review")["items"][0]["flags"] == ["missing"]
    with pytest.raises(RuntimeError):
        screening.score(pipe, lid, [1], medical=True)
    failed = queue(config, registry, lid, "failed")["items"][0]
    assert failed["score"] == 9 and failed["failure"] == "model"
    screening.score(pipe, lid, [1], medical=True)
    row = queue(config, registry, lid, "clear")["items"][0]
    assert row["score"] == 7 and row["design"] == "cohort" and not row["failure"]
    screening.save_lens(registry, {"kind": "custom", "name": "SEER", "keywords": "new topic"}, lid)
    row = queue(config, registry, lid, "unscored")["items"][0]
    assert row["score"] is None and not row["ai"]


def test_pagination_is_local_and_screening_must_be_enabled(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=[""] * 21)
    call = Mock()
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    config.raw["tracking"]["screen"]["enabled"] = False
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = client.get(f"/tracking/medical?lens={lid}&tab=unscored&offset=20").text
    assert "Paper &lt;1&gt;" in page and "Paper &lt;2&gt;" not in page and 'id="med-score"' not in page
    assert client.post("/api/tracking/medical/score",
                       json={"csrf": _token(client), "lens": lid, "ids": [1]}).status_code == 400
    call.assert_not_called()


def test_full_abstract_quotes_are_checked_and_invented_quotes_are_reviewed():
    paper = {"title": "Survival analysis", "abstract": DESIGN + " " * 900 + USE}
    ai = medical.assess(paper, rank(design="trial"), "seer")
    assert ai["seer_use"] == "used" and ai["seer_quote"] == USE
    assert "conflict" in ai["flags"]
    ai = medical.assess(paper, rank(seer_quote="We used SEER registries."), "seer")
    assert ai["seer_use"] == "unknown" and "source" in ai["flags"]
    ai = medical.assess(paper, rank(design=[], seer_use={}, confidence=None), "seer")
    assert ai["seer_use"] == ai["design"] == "unknown" and "low" in ai["flags"]
    paper["abstract"] = USE + " " + DESIGN
    weak = medical.assess(paper, rank(seer_quote="SEER-Medicare", design_quote="We conducted"), "seer")
    assert set(weak["flags"]) == {"design", "source"}


def test_scoring_batches_complete_abstracts_in_priority_order(config, registry, monkeypatch):
    abstracts = ["Background. " * 1250 + USE + " " + DESIGN + f" P for interaction = 0.0{i}." for i in range(1, 4)]
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=abstracts)
    seen = []

    def respond(system, user, validate, **kwargs):
        ids = [int(i) for i in re.findall(r"^\[C(\d+)\]", user, re.M)]
        assert all(abstracts[i - 1] in user for i in ids)
        seen.append(ids)
        data = {"ranks": [rank(i) for i in ids]}
        assert not validate(data)
        return SimpleNamespace(data=data)

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    lens = screening.lenses(registry, config)[0]
    assert screening.estimate(pipe, 3, lens=lens)["calls"] == 3
    assert screening.score(pipe, lid, [3, 1, 2]) == 3
    assert seen == [[3], [1], [2]]
    rows = queue(config, registry, lid, "clear")["items"]
    assert len(rows) == 3 and all(c["rule"] == "used" for c in rows)
    assert all(c["cues"]["interaction"]["formal"] == f"P for interaction = 0.0{c['id']}" for c in rows)


def test_medical_evidence_only_uses_current_scores_and_preserves_existing_data(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=[USE + " " + DESIGN] * 7)
    lens = screening.lenses(registry, config)[0]
    for i, score in enumerate([6, 9, 10, 8, 10, 8], 1):
        registry.execute("INSERT INTO track_lens_scores VALUES(?,?,?,'original','question',?,'old')",
                         (lid, i, score, lens["sig"] if i != 6 else "stale"))
    medical.review(registry, lens, {"candidate": 3, "seer_use": "unknown", "design": "trial", "note": "kept"})
    with registry.transaction() as db:
        medical.record(db, lid, lens["sig"], {"id": 5, "title": "", "abstract": USE + " " + DESIGN},
                       rank(5), "seer", "old")
    original = registry.query("SELECT * FROM track_lens_scores ORDER BY candidate_id")
    seen = []

    def respond(system, user, validate, **kwargs):
        ids = [int(i) for i in re.findall(r"^\[C(\d+)\]", user, re.M)]
        seen.extend(ids)
        medical.review(registry, lens, {"candidate": 4, "seer_use": "used", "design": "trial", "note": "new"})
        data = {"ranks": [{k: v for k, v in rank(i).items() if k not in {"score", "reason"}} for i in ids]}
        assert not validate(data) and validate({"ranks": data["ranks"] * 2})
        return SimpleNamespace(data=data)

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = client.get(f"/tracking/medical?lens={lid}&tab=all&credibility=missing&min=8").text
    assert 'id="med-fill" data-ids="2,4"' in page
    url = "/api/tracking/medical/score"
    body = {"csrf": _token(client), "lens": lid, "ids": list(range(1, 8)), "only_missing": True}
    assert client.post(url, json={**body, "only_missing": "yes"}).status_code == 400
    assert client.post(url, json=body).json()["total"] == 3
    for _ in range(200):
        if not screening.status(lid)["running"]:
            break
        time.sleep(.01)
    assert seen == [2, 4, 1] and not screening.status(lid)["error"]
    assert registry.query("SELECT * FROM track_lens_scores ORDER BY candidate_id") == original
    assert [r[0] for r in registry.query("SELECT candidate_id FROM track_medical_evidence ORDER BY 1")] == [1, 2, 5]
    assert registry.one("SELECT assessed_at FROM track_medical_evidence WHERE candidate_id=5")[0] == "old"
    assert [r[0] for r in registry.query("SELECT note FROM track_medical_reviews ORDER BY candidate_id")] == ["kept", "new"]
    assert client.post(url, json=body).json()["total"] == 0


def test_screening_daily_cap_covers_scoring_and_evidence_only(config, registry, monkeypatch):
    from papermap import medical_budget

    pipe, lid = prepare(config, registry, monkeypatch, "General", abstracts=[DESIGN] * 3)
    config.raw["tracking"]["daily_limits"] = {"review": 2}
    call = Mock(return_value=SimpleNamespace(data={"ranks": [rank(2), rank(1)]}))
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    assert screening.score(pipe, lid, [2, 1, 3]) == 2
    assert "[C3]" not in call.call_args.args[1]
    assert screening.score(pipe, lid, [2, 1], only_missing=True) == 0
    assert call.call_count == 1 and medical_budget.summary(registry, config)["review"]["used"] == 2
    config.raw["tracking"]["daily_limits"]["review"] = 3
    call.side_effect = RuntimeError("failure")
    with pytest.raises(RuntimeError):
        screening.score(pipe, lid, [2, 1], only_missing=True)
    assert medical_budget.summary(registry, config)["review"]["used"] == 3
    assert queue(config, registry, lid, "failed")["items"][0]["score"] == 0
    assert len(registry.query("SELECT * FROM track_lens_scores")) == 2


def test_missing_evidence_never_rescores_legacy_candidates(config, registry, monkeypatch):
    import hashlib

    pipe, lid = prepare(config, registry, monkeypatch, abstracts=[DESIGN] * 142)
    for name in ("Thyroid", "Parathyroid"):
        screening.save_lens(registry, {"kind": "custom", "name": name, "keywords": "survival"})
    for lens in screening.lenses(registry, config):
        text = f"TOPIC: {lens['name']}\nKEYWORDS: survival"
        sig = hashlib.sha1(("screen_v2\nzh\n" + text).encode()).hexdigest()[:16]
        assert sig == lens["sig"]
        registry.execute("""INSERT INTO track_lens_scores
            SELECT ?, id, id % 11, '原评分', 'question', ?, 'original' FROM track_candidates""", (lens["id"], sig))
    original = registry.query("SELECT * FROM track_lens_scores ORDER BY lens_id,candidate_id")
    assert len(original) == 426
    call = Mock(return_value=SimpleNamespace(data={"ranks": [rank(1, score=10, design_quote="invented")]}))
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    assert screening.score(pipe, lid, [1], only_missing=True) == 1
    assert "Do not score" in call.call_args.args[0] and "LENS:" not in call.call_args.args[1]
    assert registry.query("SELECT * FROM track_lens_scores ORDER BY lens_id,candidate_id") == original
    assert all(lens["pending"] == 0 for lens in screening.lenses(registry, config))
    view = screening.lenses(registry, config)[0]
    row, = medical.queue(registry, view, "all", 0, filters={"credibility": "uncertain"})["items"]
    assert row["id"] == 1 and row["ai"]["design"] == row["ai"]["seer_use"] == "unknown"


def test_medical_page_cannot_replace_a_score_added_during_an_unscored_run(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch)
    lens = screening.lenses(registry, config)[0]

    def respond(*args, **kwargs):
        registry.execute("INSERT INTO track_lens_scores VALUES(?,1,10,'original','question',?,'old')",
                         (lid, lens["sig"]))
        return SimpleNamespace(data={"ranks": [rank()]})

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    config.raw["tracking"]["screen"]["auto"] = True
    screening.start(pipe, lid, 1, medical_ids=[1], wait=True)
    assert registry.one("SELECT score FROM track_lens_scores WHERE candidate_id=1")[0] == 10


@pytest.mark.parametrize("text, tag", [
    ("Subgroup analysis in men, P = .01 and women, P = .06.", "subgroup"),
    ("The interaction term was not significant. Subgroup P = 0.01.", "check"),
    ("Interaction P = .89 and P < .02 in men.", "formal"),
    ("P for interaction < 0.01.", "formal"),
    ("P for interaction was not reported. P = 0.01 in men.", "check"),
    ("分层分析，男性 P < 0.01。", "subgroup"),
    ("交互作用 P 值 = 0.30。", "formal"),
    ("In men, P=.01 and in women, P=.5.", "missing"),
    ("Protein-protein interactions.", "missing"),
])
def test_interaction_requires_its_own_p_value(text, tag):
    hits = medical.rules.cues("", text, medical.PATTERNS)
    assert list(hits["interaction"]) == [tag]
    assert hits["interaction"][tag] in text


def test_multi_dimension_filter_before_pagination_and_escaped_evidence(config, registry, monkeypatch, catalog):
    location = config.raw["tracking"]["showjcr_db"]
    abstract = ("<script>notMarkup</script> " + "Context. " * 110 + USE + " " + DESIGN +
                " We assessed overall survival (OS) using Cox models. P for interaction = .03.")
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=[abstract] * 22 + [DESIGN] * 20)
    config.raw["tracking"]["showjcr_db"] = location
    registry.execute("UPDATE track_candidates SET journal='Sample Clinical',journal_issns='10000001' WHERE id != 22")
    call = Mock()
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    path = (f"/tracking/medical?lens={lid}&tab=all&database=seer&method=cox&design=cohort&objective=prognosis"
            "&endpoint=os&interaction=formal&jcr=Q1&min_if=6.5&cas=1&journal_sort=if_desc")
    page = client.get(path).text
    assert re.findall('id="medical-([0-9]+)"', page) == [str(i) for i in range(21, 1, -1)]
    assert "Area B · Q1 · 4/43" in page and 'interaction=formal&amp;jcr=Q1' in page
    assert "<mark>P for interaction = .03</mark>" in page and "&lt;script&gt;notMarkup" in page
    assert 'id="medical-1"' in client.get(path + "&offset=20").text
    for invalid in ("database=wrong", "min=-1", "min=NaN", "min=12", "credibility=bad", "jcr=Q0"):
        assert client.get("/tracking/medical?" + invalid).status_code == 400
    del config.raw["tracking"]["showjcr_db"]
    assert 'id="medical-1"' not in client.get(path + "&offset=20").text
    call.assert_not_called()


def test_multiple_method_and_source_hits_remain_verbatim():
    abstract = ("NCDB, NHANES, UK Biobank. Methods: Fine–Gray, Cox regression, propensity score matching, "
                "inverse probability of treatment weighting, restricted cubic splines, landmark analysis.")
    hits = medical.rules.cues("", abstract, medical.PATTERNS)
    assert set(hits["database"]) == {"ukb", "ncdb", "nhanes"}
    assert set(hits["method"]) == {"cox", "fine_gray", "psm", "iptw", "rcs", "landmark"}
    assert all(phrase in abstract for phrase in hits["method"].values())
    assert "".join(t for t, _ in medical.rules.marked_abstract(abstract, hits)) == abstract


@pytest.mark.parametrize("text,expected", [
    ("We will analyze data from SEER.", "unknown"),
    ("We did not use SEER data.", "unknown"),
    ("SEER-Medicare", "unknown"),
    ("Previous studies used SEER to estimate incidence.", "background"),
    ("Patients were identified in the Surveillance, Epidemiology, and End Results database.", "used"),
])
def test_source_rule_respects_uncertainty(text, expected):
    assert medical.source_rule("", text)[0] == expected


def test_pruning_while_scoring_does_not_lose_surviving_results(config, registry, monkeypatch):
    pipe, lid = prepare(config, registry, monkeypatch, abstracts=(USE + " " + DESIGN, ""))

    def respond(*args, **kwargs):
        registry.execute("DELETE FROM track_candidates WHERE id=2")
        return SimpleNamespace(data={"ranks": [rank(), rank(2)]})

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    screening.score(pipe, lid, [1, 2])
    assert [r[0] for r in registry.query("SELECT candidate_id FROM track_lens_scores")] == [1]
    assert [r[0] for r in registry.query("SELECT candidate_id FROM track_medical_evidence")] == [1]
