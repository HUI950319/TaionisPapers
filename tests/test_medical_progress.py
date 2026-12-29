"""Retrospective local review of active gaps and current, confirmed results."""
import json

from papermap import evidence, gaps, remote_web
from .test_medical_gaps import entry
from .test_medical_triage import lenses  # noqa: F401
from .test_medical_results import ROW, example  # noqa: F401


def test_focus_contrasts_and_cohort_boundaries(registry):
    from papermap import medical_progress as progress
    common = dict(registry_release="Nov 22", registry_coverage="17", histology="PTC", eligibility="primary")
    items = [entry(**common), entry(2, **common, start_year="2015", end_year="2020", n="500",
                                   model="Cox with IPTW and restricted cubic splines"),
             entry(3, **common, start_year="2020", end_year="2024", modifier="age"),
             entry(4, **common, revision="stale", state="stale"), entry(5, **common, state="pending"),
             entry(6, **common, database="not SEER", endpoint=""), entry(7, **common, paper_id=1)]
    data = progress.compare(registry, items, 1, {})
    rows = {r["row"]["id"]: r for r in data["rows"]}
    assert set(rows) == {1, 2, 3, 6, 7}
    assert data["papers"] == 4
    assert rows[2]["pair"]["possible_duplicate"] and rows[2]["pair"]["window"]["years"] == 5
    assert rows[2]["sample"] == "different"
    assert rows[3]["pair"]["window"]["kind"] == "disjoint" and not rows[3]["pair"]["possible_duplicate"]
    assert rows[6]["pair"] is None and rows[7]["pair"] is None
    assert "endpoint" in rows[6]["unknown"] and "modifier" in rows[3]["different"]
    assert set(rows[2]["methods"]) >= {"Cox", "IPTW", "RCS"}
    assert not progress.methods({"model":"Coxeter partialPSM", "quote":"no Cox model"})
    revised = progress.compare(registry, items, 1, {"modifier":"age"})
    assert revised["matches"] == 1 and revised["formal"] == 1
    assert revised["rows"][0]["row"]["id"] == 3
    assert progress.compare(registry, [items[3]], 0, {})["rows"] == []


def test_open_gaps_use_current_terms_and_correct_organ(config, registry, lenses):
    from papermap import medical_progress as progress
    qid = evidence.create_question(registry, "Which evidence?")
    gid = gaps.add_gap(registry, qid, "Study gap", ["thyroid cancer", "SEER", "registry"])
    registry.execute("""UPDATE track_candidates SET title='Parathyroid cancer SEER registry',
        abstract='',gaps_json=? WHERE id=1""", (json.dumps([gid]),))
    registry.execute("""UPDATE track_candidates SET title='Thyroid cancer SEER',abstract='',
        created_at='2000-01-01' WHERE id=2""")
    data = progress.signals(registry, gid, 0)
    assert [p["id"] for p in data["hits"]] == [2]
    assert progress.signals(registry, gid, 7)["hits"] == []
    registry.execute("UPDATE question_gaps SET terms_json='[\"NCDB\"]' WHERE id=?", (gid,))
    assert progress.signals(registry, gid, 0)["total"] == 3
    if registry.one("SELECT 1 FROM sqlite_master WHERE name='medical_triage_decisions'"):
        assert registry.one("SELECT count(*) FROM medical_triage_decisions")[0] == 0
    registry.execute("UPDATE question_gaps SET status='closed'")
    assert progress.signals(registry, 0, 0)["gaps"] == []


def test_progress_route_and_old_results(example):
    web, pid, path, body, mock = example
    page = "/medical-progress"
    assert web.get(page).status_code == 200
    assert web.get(page, headers={remote_web.HEADER:remote_web.SECRET}).status_code == 403
    assert web.get(page+"?pv=1").status_code == 400
    assert web.get(page+"?days=-1").status_code == 400
    assert web.get(page+"?anchor=9999").status_code == 400
    assert web.post(f"/api/medical-results/{pid}/save",json={**body, **ROW,"confirmed":True}).json()["ok"]
    url = f"{page}?ids={pid}"
    text = web.get(url).text
    assert "HR 0.85" in text and "Study &lt;R&gt;" in text
    custom = web.get(url+"&modifier=Age").text
    assert "Age" in custom and "HR 0.85" in custom
    assert web.get(url+"&anchor=9999").status_code == 400
    assert web.get(url+"&modifier="+"a"*201).status_code == 400
    assert web.get(page+"?gap=1234567").status_code == 400
    path.unlink()
    assert "HR 0.85" not in web.get(url).text
