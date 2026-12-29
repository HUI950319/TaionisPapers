"""Daily research and paused screening, on local fixtures only."""
import time
from datetime import datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from papermap import gaps, screening, tracking
from papermap.web.app import create_app

from .test_screening_fairness import _auto, _scores
from .test_web import _token


def wait_for(lens):
    for _ in range(250):
        if not screening.status(lens)["running"]:
            return
        time.sleep(.02)
    pytest.fail("lens worker did not finish")


def test_gap_disease_and_procedure_boundaries():
    terms = ["thyroid cancer", "thyroid carcinoma", "thyroidectomy"]
    assert gaps.matched_terms("Parathyroid cancer. PARATHYROID carcinoma, parathyroidectomy.", terms) == []
    assert gaps.matched_terms("para-thyroid carcinoma / parathyroidectomy", terms) == []
    assert gaps.matched_terms("Thyroid cancers, thyroid carcinomas, hemithyroidectomy", terms) == terms
    assert gaps.matched_terms("parathyroid cancer and thyroid cancer", terms) == terms[:1]
    assert gaps.matched_terms("甲状旁腺癌、甲状腺癌患者", ["甲状腺癌", "甲状旁腺癌"]) == ["甲状腺癌", "甲状旁腺癌"]
    assert gaps.matched_terms("SEER-Medicare and fibroblasts", ["SEER", "fibroblast"]) == ["SEER", "fibroblast"]
    text = "parathyroid carcinoma "*80 + " thyroid carcinoma only"
    assert "only" in gaps._best_snippet(text, ["thyroid carcinoma"], 20)


def test_gap_threshold_excludes_substrings_without_hiding_mixed_cases(config, registry, monkeypatch):
    pipe, _ = _auto(config, registry, monkeypatch)
    from papermap import evidence
    qid = evidence.create_question(registry, "甲状腺癌？")
    gid = gaps.add_gap(registry, qid, "treatment", ["thyroid carcinoma", "SEER"])
    assert tracking._gap_matches(registry, "parathyroid carcinoma in SEER") == []
    assert tracking._gap_matches(registry, "thyroid carcinoma in SEER") == [gid]
    assert tracking._gap_matches(registry, "SEER thyroid carcinoma and parathyroid carcinoma") == [gid]
    monkeypatch.setattr(gaps.search, "search", lambda *a, **kw: [
        dict(kind="page", page=0, body="SEER parathyroid carcinoma")])
    assert gaps.score_paper(registry, 1, ["thyroid carcinoma", "SEER"]) is None
    mixed = ["thyroid carcinoma", "SEER", "subgroup analysis"]
    assert gaps.wrong_organ(mixed, mixed[1:], ["Para-thyroid carcinoma in SEER, subgroup analysis"])
    assert not gaps.wrong_organ(mixed, mixed, ["thyroid carcinoma and parathyroid carcinoma"])
    assert not gaps.wrong_organ(mixed + ["parathyroid"], mixed[1:], ["parathyroid carcinoma"])
    assert gaps.matched_terms("overseer, overseer database", ["SEER", "SEER database"]) == []
    assert "parathyroid" in gaps.matched_terms("hyperparathyroidism", ["parathyroid"])


def test_recover_overload_only_missing_other_lens_progresses(config, registry, monkeypatch):
    pipe, (a, b) = _auto(config, registry, monkeypatch, cap=None, lenses=2, papers=4)
    original = pipe.llm.chat_json
    calls = []

    def respond(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 1:
            raise RuntimeError("server_is_overloaded")
        return original(*args, **kwargs)

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    with pytest.raises(ValueError, match="server_is_overloaded"):
        screening.after_run(pipe, {4})
    assert _scores(registry) == {(b, i) for i in range(1, 5)}
    assert screening.resume_due(pipe, now=time.time()) == 0
    registry.execute("UPDATE track_candidates SET status='later' WHERE id=1")
    lens = screening.lenses(registry, config)[0]
    registry.execute("INSERT INTO track_lens_scores VALUES (?,2,8,'original','',?,'then')", (a,lens["sig"]))
    from papermap.registry import Registry
    from .test_pipeline import make_pipeline
    reopened = Registry(config.db_path)
    try:
        pipe2, _ = make_pipeline(config, reopened)
        monkeypatch.setattr(pipe2.llm, "chat_json", respond)
        assert screening.resume_due(pipe2, now=time.time()+400) == 1
        wait_for(a)
        assert screening.resume_due(pipe2, now=time.time()+900) == 0
        assert len(calls) == 3 and "[C1]" not in calls[-1] and "[C2]" not in calls[-1]
        assert (a, 3) in _scores(registry) and (a, 4) in _scores(registry)
        assert registry.one("SELECT scored_at FROM track_lens_scores WHERE lens_id=? AND candidate_id=2", (a,))[0] == "then"
    finally:
        reopened.close()


def test_overload_retry_bounded_and_opt_out(config, registry, monkeypatch):
    pipe, (a,) = _auto(config, registry, monkeypatch, cap=None, lenses=1, papers=1)
    call = Mock(side_effect=RuntimeError("server_is_overloaded"))
    monkeypatch.setattr(pipe.llm, "chat_json", call)
    with pytest.raises(ValueError):
        screening.after_run(pipe, {1})
    config.raw["tracking"]["screen"]["auto"] = False
    assert screening.resume_due(pipe, now=time.time()+2000) == 0
    config.raw["tracking"]["screen"]["auto"] = True
    for _ in range(2):
        assert screening.resume_due(pipe, now=time.time()+2000) == 1
        wait_for(a)
    assert screening.resume_due(pipe, now=time.time()+3000) == 0
    assert call.call_count == 3
    assert not _scores(registry)


def test_home_counts_preview_and_resume_are_local(config, registry, monkeypatch):
    pipe, (a,b) = _auto(config, registry, monkeypatch, cap=None, lenses=2, papers=4)
    now = datetime.now().astimezone().isoformat()
    registry.execute("UPDATE track_candidates SET created_at=?", (now,))
    assert screening.score(pipe, a, [1,2,3,4]) == 4
    assert screening.score(pipe, b, [1,2]) == 2
    monkeypatch.setattr(tracking, "run", Mock(side_effect=AssertionError("must not search")))
    with TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765") as c:
        token = _token(c)
        assert c.get("/today").status_code == 200
        assert '/today' in c.get('/').text
        status = c.get("/api/today").json()
        assert (status["today"], status["total"], status["complete"], status["missing"]) == (4,4,2,2)
        assert status["scored"] == 6
        assert len(_scores(registry)) == 6
        data = {"token": status["token"]}
        assert c.post("/api/today/resume", json=data).status_code == 403
        data["csrf"] = token
        assert c.post("/api/today/resume", json={**data, "token":"old"}).status_code == 409
        assert c.post("/api/today/resume", json=data).json()["started"] == 2
        wait_for(b)
        assert c.post("/api/today/resume", json=data).status_code == 409
        finished = c.get("/api/today").json()
        assert finished["complete"] == 4 and not finished["missing"]
        assert len(_scores(registry)) == 8
        tracking.run.assert_not_called()


def test_shutdown_between_lenses_preserves_queue_and_skips_prior_scores(config, registry, monkeypatch):
    pipe, (a, b) = _auto(config, registry, monkeypatch, cap=None, lenses=2, papers=5)
    original = screening.start

    def interrupt(pipeline, lid, *args, **kwargs):
        if lid == b:
            raise SystemExit
        return original(pipeline, lid, *args, **kwargs)

    with monkeypatch.context() as p:
        p.setattr(screening, "start", interrupt)
        with pytest.raises(SystemExit):
            screening.after_run(pipe, {4, 5})
    assert _scores(registry) == {(a, i) for i in range(1, 6)}
    assert registry.one("SELECT state FROM track_screen_jobs WHERE lens_id=?", (b,))[0] == "queued"
    # Simulate process loss after committing the first two rows of a batch.
    registry.execute("UPDATE track_screen_jobs SET state='running' WHERE lens_id=?", (b,))
    assert screening.score(pipe, b, [1, 2]) == 2
    spy = Mock(wraps=pipe.llm.chat_json)
    monkeypatch.setattr(pipe.llm, "chat_json", spy)
    assert screening.resume_due(pipe) == 1
    wait_for(b)
    assert len(_scores(registry)) == 10
    assert spy.call_count == 1 and "[C1]" not in spy.call_args.args[1] and "[C2]" not in spy.call_args.args[1]
    assert screening.resume_due(pipe) == 0


def test_pause_survives_timer_and_manual_resume_skips_completed_batch(config, registry, monkeypatch):
    pipe, (a,) = _auto(config, registry, monkeypatch, cap=None, lenses=1, papers=4)
    monkeypatch.setattr(screening, "BATCH", 2)
    original = pipe.llm.chat_json

    def pause(*args, **kwargs):
        screening.pause(registry, a)
        return original(*args, **kwargs)

    with monkeypatch.context() as p:
        p.setattr(pipe.llm, "chat_json", pause)
        assert screening.after_run(pipe, {1, 2, 3, 4}) == 2
    assert screening.resume_due(pipe, now=time.time()+86400) == 0
    assert screening.after_run(pipe, {1, 2, 3, 4}) == 0
    from papermap import medical_today
    summary, plan = medical_today.dashboard(registry, config)
    assert summary["lenses"][0]["phase"] == "paused"
    assert screening.resume_plan(pipe, plan) == 2
    wait_for(a)
    assert len(_scores(registry)) == 4
    assert not registry.one("SELECT * FROM track_screen_jobs")
