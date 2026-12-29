"""One visible row per paper; no writes to tracking or screening data."""
from papermap import medical_triage, projects
from .test_medical_triage import REMOTE, lenses, make_choices, original, save  # noqa: F401
from .test_web import _token, client

PAGE = "/medical-workspace"
API = "/api/medical-workspace/project"


def test_intersection_and_pending(config, registry, lenses):
    a, b = lenses
    for i in (1, 3, 5):
        registry.execute("""INSERT INTO track_lens_scores(lens_id,candidate_id,score,reason,sig,scored_at)
            VALUES(?,?,8,'why',?,'today')""", (b["id"], i, b["sig"] if i != 5 else "obsolete"))
    save(registry, a, make_choices([3]))
    web = client(config, registry)
    before = original(registry)
    both = f"?lens={a['id']}&lens={b['id']}"
    page = web.get(PAGE + both).text
    assert page.count('data-paper="3"') == 1 and 'data-paper="5"' not in page
    assert 'data-paper="3"' in web.get(PAGE + both + "&mode=pending").text
    save(registry, b, make_choices([3], "exclude"))
    assert 'data-paper="3"' not in web.get(PAGE + both + "&mode=pending").text
    assert 'data-paper="3"' in web.get(PAGE + both + "&mode=missing").text
    assert 'data-paper="1"' not in web.get(PAGE + "?mode=overlap").text
    assert 'data-paper="1"' in web.get(PAGE + "?mode=high").text
    assert "Thyroid <script>" not in web.get(PAGE).text
    assert web.get(PAGE + "?lens=9999").status_code == 400
    assert web.get(PAGE + "?mode=bogus").status_code == 400
    assert web.get(PAGE, headers=REMOTE).status_code == 403
    assert original(registry) == before


def test_bind_and_unbind_does_not_change_scoring(config, registry, lenses):
    web = client(config, registry)
    a, b = lenses
    pid = projects.create(registry, "Project A")
    before = original(registry)
    body = dict(csrf=_token(web), lens=a["id"], sig=a["sig"], old=0, project=pid, confirm=True)
    assert web.post(API, json=body, headers=REMOTE).status_code == 403
    assert web.post(API, json=dict(body, csrf="bad")).status_code == 403
    assert web.post(API, json=dict(body, project=9999)).status_code == 409
    assert web.post(API, json=body).json()["ok"]
    assert web.post(API, json=body).status_code == 409
    assert 'data-paper="3"' in web.get(PAGE + f"?project={pid}").text
    assert 'data-paper="1"' not in web.get(PAGE + f"?project={pid}").text
    assert web.post(API, json=dict(body, old=pid, project=0)).json()["ok"]
    assert 'data-paper="3"' not in web.get(PAGE + f"?project={pid}").text
    assert medical_triage.lenses(registry, config) == [a, b]
    assert original(registry) == before


def test_library_fulltext_filter(config, registry, lenses, monkeypatch):
    from papermap import query, skills_runtime
    web = client(config, registry)
    paper = registry.create_paper(title="My paper", status="done")
    card = config.knowledge_dir / "record.md"
    card.parent.mkdir(parents=True, exist_ok=True)
    registry.execute("UPDATE papers SET kb_path='record.md' WHERE id=?", (paper,))
    monkeypatch.setattr(query, "pdf_for", lambda *args: card.with_suffix(".pdf"))
    url = PAGE + "?source=library&mode=unread"
    assert 'My paper' in web.get(url).text
    skills_runtime.output_path(card, "medical-close-reading").write_text("Read", encoding="utf-8")
    assert 'My paper' not in web.get(url).text


def test_day_filter_respects_offsets_at_both_boundaries(config, registry, lenses):
    from datetime import datetime, timedelta, timezone
    from papermap import medical_today, medical_workspace
    start, stop = map(datetime.fromisoformat, medical_today.day_bounds())
    east = timezone(timedelta(hours=8))
    west = timezone(timedelta(hours=-7))
    stamps = [(start - timedelta(seconds=1)).astimezone(east), start.astimezone(west),
              (stop - timedelta(seconds=1)).astimezone(east), stop.astimezone(west)]
    for i, stamp in enumerate(stamps, 1):
        registry.execute("UPDATE track_candidates SET created_at=? WHERE id=?", (stamp.isoformat(), i))
    assert medical_today.dashboard(registry, config)[0]["today"] == 2
    assert [r["id"] for r in medical_today.reading_list(registry, lenses)] == [3]
    views, _ = medical_workspace.context(registry, config)
    items = medical_workspace.board(registry, config, views, "candidates", "today", set(), 0, "", 0)["items"]
    assert {r["id"] for r in items} == {2, 3}
