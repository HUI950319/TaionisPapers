"""No network or model services: scheduled checks, manual first runs and shared daily caps."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import yaml

from papermap import medical_budget, remote_web, skills_runtime, tracking
from papermap.registry import Registry, now_iso
from .test_awaiting_pdf import candidate
from .test_paper_talk import desk  # noqa: F401
from .test_pipeline import make_pipeline
from .test_pubmed_windows import Fixture
from .test_web import _token, client


def test_schedule_default_local_time_and_missed_days(config, registry):
    tracking.ensure_schema(registry)
    now = datetime(2026, 4, 3, 7, 59)

    def last_ran(t):
        tracking._state(registry, "last_run", t.astimezone(timezone.utc).isoformat())

    assert tracking.due(registry, config, now=now)
    last_ran(now - timedelta(hours=19))
    assert not tracking.due(registry, config, now=now)
    last_ran(now - timedelta(hours=21))
    assert tracking.due(registry, config, now=now)
    config.raw["tracking"] = {"daily_time": "08:00"}
    assert not tracking.due(registry, config, now=now)
    assert tracking.due(registry, config, now=now + timedelta(minutes=1))
    last_ran(now - timedelta(days=3))
    assert tracking.due(registry, config, now=now)
    last_ran(now)
    assert not tracking.due(registry, config, now=now + timedelta(minutes=1))
    assert tracking.next_check(registry, config, now=now) == datetime(2026, 4, 4, 8)


def test_scheduled_day_claim_is_shared_across_connections(config, registry, monkeypatch):
    config.raw["tracking"] = {"daily_time": "00:00", "model_rank": False, "digest": False, "translate": False}
    pipe, _ = make_pipeline(config, registry)
    calls = []
    monkeypatch.setattr(tracking, "sources", lambda p: calls.append(1) or {})
    assert tracking.run(pipe, scheduled=True)["ok"]
    other = Registry(config.db_path)
    try:
        tracking.ensure_schema(other)
        tracking._state(other, "last_run", "")  # simulated interruption after the durable claim
        assert not tracking._claim_check(other, config)
        assert tracking.run(pipe, scheduled=True)["skipped"]
        assert calls == [1]
    finally:
        other.close()


def test_scheduler_ticks_minutes_without_accelerating_other_jobs(config, registry, monkeypatch):
    from papermap import clips, digest, medical_brief
    from papermap.squad import evaluate

    pipe, _ = make_pipeline(config, registry)
    config.raw["tracking"] = {"daily_time": "08:00"}
    clock, events = [0], []
    stop = SimpleNamespace(is_set=lambda: clock[0] >= 245, wait=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(tracking, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(tracking, "maybe_migrate_wanted", lambda p: None)
    monkeypatch.setattr(tracking, "due", lambda db, cfg: clock[0] == 120)
    monkeypatch.setattr(tracking, "run", lambda p, scheduled: events.append(("tracking", clock[0], scheduled)))
    for module, key in ((clips, "maybe_auto_digest"), (digest, "maybe_auto"), (medical_brief, "maybe_archive"),
                        (medical_brief, "maybe_check"), (evaluate, "maybe_auto")):
        monkeypatch.setattr(module, key, lambda p, job=key: events.append((job, clock[0])))
    tracking.run_scheduler(pipe, stop)
    assert len(events) == 6 and events[-1] == ("tracking", 120, True)
    assert events[2:4] == [("maybe_archive", 60), ("maybe_check", 60)]


def test_budget_is_atomic_and_resets_on_local_date(config, registry, monkeypatch):
    reserve = medical_budget.reserve
    assert reserve(registry, config, "rank", 54) == 54
    config.raw["tracking"] = {"daily_limits": {"rank": 55, "review": 7, "read": 0}}
    other = Registry(config.db_path)
    try:
        with ThreadPoolExecutor(8) as pool:
            used = list(pool.map(lambda i: reserve(other if i % 2 else registry, config, "review", 2), range(12)))
        assert sum(used) == 7 and max(used) == 2
        assert reserve(registry, config, "rank", 3) == 1
        assert reserve(other, config, "read", 1) == 0
        assert medical_budget.summary(other, config)["review"] == {"used": 7, "limit": 7}
        tomorrow = date.today() + timedelta(days=1)
        monkeypatch.setattr(medical_budget, "date", type("Day", (), {"today": lambda: tomorrow}))
        assert reserve(other, config, "review", 9) == 7
        assert medical_budget.summary(registry, config)["rank"]["used"] == 0
    finally:
        other.close()


def test_saved_control_is_local_only_and_preserves_existing_settings(config, registry):
    config.raw["tracking"] = {"enabled": False, "translate": False, "per_query": 37}
    web = client(config, registry)
    path = "/api/tracking/control"
    remote = {remote_web.HEADER: remote_web.SECRET}
    limits = {"rank": 0, "review": 6, "read": None}
    body = dict(csrf=_token(web), daily_time="07:30", daily_limits=limits)
    assert web.post(path, json={}).status_code == 403
    assert web.post(path, json=body, headers=remote).status_code == 403
    for bad in ("7:30", "24:00", "07:60", 900):
        assert web.post(path, json={**body, "daily_time": bad}).status_code == 400
    for bad in (-1, False, 3.6, "10"):
        assert web.post(path, json={**body, "daily_limits": dict(limits, rank=bad)}).status_code == 400
    assert web.post(path, json=body).json()["ok"]
    saved = yaml.safe_load(config.path.read_text(encoding="utf-8"))["tracking"]
    assert saved["daily_time"] == "07:30" and saved["daily_limits"] == limits
    assert not saved["enabled"] and saved["per_query"] == 37
    page = web.get("/tracking").text
    assert 'id="tr-control"' in page and "自动检查已关闭" in page and "还没有运行" in page
    assert 'id="tr-control"' not in web.get("/tracking", headers=remote).text
    assert web.post(path, json={**body, "daily_time": ""}).json()["ok"]
    assert "daily_time" not in config.raw["tracking"] and "daily_since" not in config.raw["tracking"]


def test_first_watch_does_not_advance_global_clock_or_check_other_subscriptions(config, registry, monkeypatch):
    web = client(config, registry)
    first = tracking.add_query_watch(registry, "A", "tumor[tiab]", kind="pubmed")
    tracking.add_query_watch(registry, "B", "SEER[tiab]", kind="pubmed")
    source = Fixture(3)
    monkeypatch.setattr(tracking, "sources", lambda p: {"pubmed": source})
    monkeypatch.setattr(registry, "start_worker", lambda fn, name: (fn(), True)[1])
    path = "/api/tracking/run"
    body = {"csrf": _token(web), "watch_id": first}
    assert web.post(path, json=body, headers={remote_web.HEADER: remote_web.SECRET}).status_code == 403
    assert web.post(path, json={**body, "force": True}).status_code == 400
    assert web.post(path, json=body).json()["ok"]
    assert not web.post(path, json=body).json()["ok"]
    assert len(source.searched) == 1 and "tumor" in source.searched[0]
    assert not tracking._state(registry, "last_run") and not registry.query("SELECT * FROM llm_calls")
    assert tracking.counts(registry) == {"new": 3}
    assert len(registry.query("SELECT * FROM track_cursors")) == 1


def test_failure_count_resets_after_recovery(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    wid = tracking.add_query_watch(registry, "A", "tumor[tiab]", kind="pubmed")
    source = Fixture(1)
    source.stop = "1"
    monkeypatch.setattr(tracking, "sources", lambda p: {"pubmed": source})
    assert tracking.run(pipe, watch_id=wid)["errors"]
    assert tracking.run(pipe, retry_source="pubmed")["errors"]
    cursor = tracking.watches(registry)[0]["sources"][0]
    assert cursor["failures"] == 2 and cursor["last_success"] is None
    source.stop = None
    assert not tracking.run(pipe, retry_source="pubmed")["errors"]
    cursor = tracking.watches(registry)[0]["sources"][0]
    assert not cursor["failures"] and cursor["last_success"] == date.today().isoformat()


def test_rank_cap_counts_attempts_and_preserves_untouched_articles(config, registry, monkeypatch):
    config.raw["tracking"] = {"daily_limits": {"rank": 1}, "digest": False, "translate": False}
    pipe, comp = make_pipeline(config, registry)
    monkeypatch.setattr(type(config), "model_ready", lambda self: True)
    monkeypatch.setattr(tracking, "sources", lambda p: {})
    old, new = (candidate(registry, title=x) for x in ("Old", "New"))
    registry.execute("UPDATE track_candidates SET updated_at='2000-01-01', score=1 WHERE id=?", (old,))
    registry.execute("UPDATE track_candidates SET abstract=? WHERE id=?", ("x" * 1300 + "FINAL WORDS", new))
    assert tracking.run(pipe)["ranked"] == 1
    assert "FINAL WORDS" in comp.last_messages[-1]["content"]
    assert tracking.run(pipe)["ranked"] == 0
    assert tracking.counts(registry) == {"new": 2}
    row = registry.one("SELECT * FROM track_candidates WHERE id=?", (old,))
    assert row["score"] == 1 and row["model_score"] is None
    assert registry.one("SELECT model_score FROM track_candidates WHERE id=?", (new,))[0] == 8
    assert medical_budget.summary(registry, config)["rank"]["used"] == 1


def test_failed_model_attempt_counts_once_and_does_not_change_a_score(config, registry, monkeypatch):
    config.raw["tracking"] = {"daily_limits": {"rank": 1}}
    pipe, _ = make_pipeline(config, registry)
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("failed")

    monkeypatch.setattr(pipe.llm, "chat_json", fail)
    tracking.sync_watches(registry)
    cid = candidate(registry)
    with pytest.raises(RuntimeError, match="failed"):
        tracking.model_rank(pipe.llm, registry)
    assert tracking.model_rank(pipe.llm, registry) == 0 and calls == [1]
    row = registry.one("SELECT status,score,model_score FROM track_candidates WHERE id=?", (cid,))
    assert tuple(row) == ("new", 5, None)


def test_one_read_limit_covers_skill_card_and_squad(desk, config, registry):
    config.raw["tracking"] = {"daily_limits": {"read": 1}}
    assert desk.do("deep", text="深读这篇论文")["ok"]
    assert medical_budget.summary(registry, config)["read"]["used"] == 0
    assert desk.do("card", card=desk.get()["cards"][-1]["id"], op="start")["ok"]
    desk.settle()
    assert medical_budget.summary(registry, config)["read"]["used"] == 1
    assert desk.do("deep")["ok"]
    assert not desk.do("card", card=desk.get()["cards"][-1]["id"], op="start")["ok"]
    response = desk.web.post("/api/squads/start", json=dict(csrf=desk.csrf, template="deep", paper_id=desk.pid))
    assert "今日精读已达上限" in response.json()["message"]
    with pytest.raises(ValueError, match="今日精读已达上限"):
        skills_runtime.run(skills_runtime.require_skill(config, "papermap-close-reading"), config, registry,
                           desk.pipe.llm, desk.pid, *desk.pipe._paper_files(desk.pid))


def test_priorities_use_existing_scores_without_model_calls(config, registry):
    config.raw["tracking"] = {"translate": False, "daily_picks": 5}
    web = client(config, registry)
    for n in range(8):
        cid = candidate(registry, title=f"Record {n}")
        registry.execute("UPDATE track_candidates SET score=?,created_at=? WHERE id=?", (10 + n, now_iso(), cid))
    page = web.get("/tracking").text
    assert page.count("data-priority=") == 5 and "今日优先阅读" in page
    assert not registry.query("SELECT * FROM llm_calls")
    assert "data-priority=" not in web.get("/tracking?origin=pmid").text
