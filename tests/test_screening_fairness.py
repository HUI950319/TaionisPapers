"""Automatic lens selection in a temporary library, with a synthetic model and clock."""
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from papermap import medical_budget, medical_screening, screening
from papermap.registry import Registry

from .test_medical_screening import DESIGN, prepare
from .test_pipeline import make_pipeline


def _auto(config, registry, monkeypatch, *, cap=2, lenses=3, papers=0):
    pipe, first = prepare(config, registry, monkeypatch, abstracts=[DESIGN] * papers)
    config.raw["tracking"]["screen"]["auto"] = True
    config.raw["tracking"]["daily_limits"] = {"review": cap}
    ids = [first] + [screening.save_lens(registry, {"kind": "custom", "name": name, "keywords": "survival"})
                     for name in ("Thyroid", "Parathyroid")[:lenses - 1]]
    return pipe, ids


def _discover(registry, monkeypatch, day, n=3):
    today = date(2026, 11, 1) + timedelta(days=day)
    monkeypatch.setattr(medical_budget, "date", SimpleNamespace(today=lambda: today))
    ids = set()
    for i in range(n):
        key = f"{day}-{i}"
        ids.add(registry.execute("""INSERT INTO track_candidates(title,title_key,abstract,created_at,updated_at)
            VALUES(?,?,?,?,?)""", (f"Study {key}", key, DESIGN, today.isoformat(), today.isoformat())).lastrowid)
    return ids


def _scores(registry):
    return {(r[0], r[1]) for r in registry.query("SELECT lens_id,candidate_id FROM track_lens_scores")}


def test_small_daily_limit_rotates_after_reopening_and_advances_backlog(config, registry, monkeypatch):
    _, (a, b, c) = _auto(config, registry, monkeypatch)
    for day, expected in enumerate(({a, b}, {c, a}, {b, c})):
        db = Registry(config.db_path)
        try:
            pipe, _ = make_pipeline(config, db)
            fresh = _discover(db, monkeypatch, day)
            before = _scores(db)
            assert screening.after_run(pipe, fresh) == 2
            added = _scores(db) - before
            assert {lid for lid, _ in added} == expected
            if day:
                assert any(cid in fresh for _, cid in added)
                assert any(cid not in fresh for _, cid in added)
            assert medical_budget.summary(db, config)["review"]["used"] == 2
            assert screening.after_run(pipe, fresh) == 0
            assert all(screening.status(lid).get("limited") for lid in (a, b, c))
        finally:
            db.close()
    assert [sum(view == lid for view, _ in _scores(registry)) for lid in (a, b, c)] == [2, 2, 2]


def test_round_robin_remainder_and_shared_budget_keep_per_lens_batches(config, registry, monkeypatch):
    pipe, (a, b, c) = _auto(config, registry, monkeypatch, cap=10)
    for day, expected in enumerate(([3, 3, 2], [3, 2, 3], [2, 3, 3])):
        fresh = _discover(registry, monkeypatch, day, n=10)
        assert medical_budget.reserve(registry, config, "review", 2) == 2
        before = _scores(registry)
        assert screening.after_run(pipe, fresh) == 8
        added = _scores(registry) - before
        assert [sum(view == lid for view, _ in added) for lid in (a, b, c)] == expected
        assert medical_budget.summary(registry, config)["review"]["used"] == 10
        assert registry.one("SELECT count(*) FROM llm_calls WHERE purpose='tracking_screen'")[0] == 3 * (day + 1)


def test_reviewed_and_scored_pairs_use_no_turns_and_keep_their_data(config, registry, monkeypatch):
    pipe, (a, b, c) = _auto(config, registry, monkeypatch, cap=3, papers=4)
    lens = screening.lenses(registry, config)[0]
    registry.execute("""INSERT INTO track_lens_scores VALUES(?,1,8,'original','question',?,'old')""",
                     (a, lens["sig"]))
    medical_screening.review(registry, lens, {"candidate": 2, "seer_use": "used", "design": "trial", "note": "keep"})
    registry.execute("UPDATE track_candidates SET status='later' WHERE id=3")
    registry.execute("UPDATE track_candidates SET status='dismissed' WHERE id=4")
    assert screening.after_run(pipe, {1, 2, 3, 4}) == 3
    assert _scores(registry) == {(a, 1), (b, 1), (b, 2), (c, 2)}
    assert tuple(registry.one("SELECT reason,scored_at FROM track_lens_scores WHERE lens_id=?", (a,))) == ("original", "old")
    assert registry.one("SELECT note FROM track_medical_reviews")[0] == "keep"
    assert not screening.status(a).get("limited") and screening.status(c).get("limited")


def test_failed_lens_does_not_cancel_another_lens_turn(config, registry, monkeypatch):
    pipe, (a, b, c) = _auto(config, registry, monkeypatch, papers=3)

    original = pipe.llm.chat_json
    calls = []

    def fail(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 1:
            raise RuntimeError("synthetic failure")
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pipe.llm, "chat_json", fail)
        with pytest.raises(ValueError, match="synthetic failure"):
            screening.after_run(pipe, {1, 2, 3})
    assert medical_budget.summary(registry, config)["review"]["used"] == 2
    assert len(calls) == 2
    assert screening.after_run(pipe, {1, 2, 3}) == 0
    assert _scores(registry) == {(b, 3)}


def test_unlimited_advances_backlog_on_busy_days_and_skips_human_reviews(config, registry, monkeypatch):
    pipe, (lid,) = _auto(config, registry, monkeypatch, cap=None, lenses=1, papers=38)
    lens = screening.get(registry, lid)
    medical_screening.review(registry, lens, {"candidate": 38, "seer_use": "used", "design": "trial"})
    assert screening.after_run(pipe, {37, 38}) == 31
    assert _scores(registry) == {(lid, 37)} | {(lid, i) for i in range(1, 31)}
    assert screening.after_run(pipe, set()) == 6
    assert _scores(registry) == {(lid, i) for i in range(1, 38)}
    assert not screening.status(lid).get("limited")


def test_disabled_or_zero_spends_no_slots(config, registry, monkeypatch):
    pipe, (a, b, c) = _auto(config, registry, monkeypatch, cap=0, papers=3)
    assert screening.after_run(pipe, {1, 2, 3}) == 0
    assert all(screening.status(lid).get("limited") for lid in (a, b, c))
    config.raw["tracking"]["daily_limits"]["review"] = 1
    for enabled, auto in [(False, True), (True, False)]:
        config.raw["tracking"]["screen"].update(enabled=enabled, auto=auto)
        assert screening.after_run(pipe, {1, 2, 3}) == 0
    assert not _scores(registry) and medical_budget.summary(registry, config)["review"]["used"] == 0
    config.raw["tracking"]["screen"].update(enabled=True, auto=True)
    assert screening.after_run(pipe, {1, 2, 3}) == 1
    assert _scores(registry) == {(a, 3)}


def test_one_slot_can_alternate_oldest_and_fresh_even_for_one_lens(config, registry, monkeypatch):
    pipe, (lid,) = _auto(config, registry, monkeypatch, cap=1, lenses=1)
    for day, cid in enumerate([3, 1, 9, 2]):
        fresh = _discover(registry, monkeypatch, day)
        before = _scores(registry)
        assert screening.after_run(pipe, fresh) == 1
        assert _scores(registry) - before == {(lid, cid)}


def test_large_daily_allowance_bounds_backlog_and_skips_concurrent_decisions(config, registry, monkeypatch):
    pipe, (lid,) = _auto(config, registry, monkeypatch, cap=10000, lenses=1, papers=35)
    registry.execute("UPDATE track_candidates SET abstract=?", ("A" * 1500,))
    original = pipe.llm.chat_json
    lens = screening.get(registry, lid)

    def respond(*args, **kwargs):
        if not _scores(registry):
            medical_screening.review(registry, lens, {"candidate": 1, "seer_use": "used", "design": "trial"})
            medical_screening.review(registry, lens, {"candidate": 16, "seer_use": "used", "design": "trial"})
            registry.execute("UPDATE track_candidates SET status='later' WHERE id=17")
        return original(*args, **kwargs)

    monkeypatch.setattr(pipe.llm, "chat_json", respond)
    assert screening.after_run(pipe, set()) == 27
    assert _scores(registry) == {(lid, i) for i in range(1, 31) if i not in (1, 16, 17)}
    # Paper 1 was sent. Papers 16 and 17 were excluded before the second call.
    assert medical_budget.summary(registry, config)["review"]["used"] == 28
    assert registry.one("SELECT count(*) FROM llm_calls WHERE purpose='tracking_screen'")[0] == 2
    assert not screening.status(lid).get("limited")


def test_enabling_auto_shares_a_finite_first_round(config, registry, monkeypatch):
    pipe, views = _auto(config, registry, monkeypatch, papers=33)
    _discover(registry, monkeypatch, 0, n=0)
    screening.start_round(pipe)
    for _ in range(200):
        if not any(screening.status(lid)["running"] for lid in views):
            break
        time.sleep(.01)
    assert all(not screening.status(lid)["running"] and screening.status(lid).get("limited") for lid in views)
    assert _scores(registry) == {(views[0], 33), (views[1], 33)}
    before = _scores(registry)
    assert screening.after_run(pipe, _discover(registry, monkeypatch, 1)) == 2
    assert {lid for lid, _ in _scores(registry) - before} == {views[2], views[0]}
