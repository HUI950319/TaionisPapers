"""A matrix visit only reads the selected rows and revision-matched local gallery indexes."""
import json
import re
from pathlib import Path

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

from papermap import figures, medical_gallery, medical_matrix, medical_results, seer_analysis


def _result(rid, pid=7, revision="abc", confirmed=True, page=2, **values):
    fields = dict.fromkeys(medical_results.FIELDS, "")
    fields.update(endpoint="DSS", effect="HR 0.8", ci95="0.7–0.9")
    quote = values.pop("quote", "Observed HR 0.8 (95% CI 0.7–0.9)")
    fields.update(values)
    entry = dict(id=rid, paper_id=pid, version=1, revision=revision, page=page, confirmed=confirmed,
                 quote=quote, fields_json=json.dumps(fields), updated_at="today", assisted_by="")
    return medical_results.result_row(entry, "abc")


def _item(rows, pid=7, revision="abc"):
    return dict(paper=dict(id=pid, title=f"Paper {pid}", year=2025, first_author="Author", metrics=None),
                rows=rows, revision=revision)


def _index(registry):
    figures.ensure_schema(registry)
    registry.execute("INSERT INTO figures_state VALUES (7,'abc')")
    for fid, label, page in [(21, "Fig. 1", 0), (22, "Fig. 10", 1), (23, "Fig. 1a", 3)]:
        registry.execute("INSERT INTO figures(id,paper_id,label,page,x0,y0,x1,y1,legend) "
                         "VALUES(?,7,?,?,0,0,200,100,'Caption')", (fid, label, page))
    tables = [dict(label="Table 1", parts=[]), dict(label="Table 2", legend="Outcomes",
              parts=[dict(page=n, rect=[10, 20, 300, 400]) for n in (0, 1)])]
    registry.execute("INSERT INTO paper_exhibits VALUES(7,'abc',?,?)", (figures.INDEX_VERSION, json.dumps(tables)))
    return tables


def test_counts_only_classify_confirmed_rows_and_keep_copies_separate(registry):
    before = registry.query("SELECT name FROM sqlite_master ORDER BY name")
    formal = dict(quote="P for interaction = 0.23", modifier="Age", interaction_p="0.23")
    first = _item([_result(10, **formal), _result(11, subgroup="Older", subgroup_p="<0.05"),
                   _result(12, interaction_p="0.05", modifier="Age"), _result(13),
                   _result(14, confirmed=False, **formal), _result(15, revision="old", **formal)])
    matrix = medical_matrix.build(registry, [first, _item([], pid=11), _item([], pid=12, revision="")])
    assert matrix["counts"] == {"confirmed": 4, "pending": 1, "stale": 1}
    assert matrix["confirmed_papers"] == 1
    assert matrix["tests"] == {"formal": 1, "subgroup": 1, "check": 1, "missing": 1}
    assert [r["test"] for r in matrix["rows"]] == ["formal", "subgroup", "check", "missing", "", ""]
    assert [p["copies"] for p in matrix["papers"]] == [[2], [1], []]
    assert before == registry.query("SELECT name FROM sqlite_master ORDER BY name")


def test_exact_label_and_page_hint_are_distinct_with_native_gallery_references(registry):
    tables = _index(registry)
    records = [_result(1, exhibit="Figure 1"), _result(2, exhibit="表 2"),
               _result(3, exhibit="Fig. 1b"), _result(4, exhibit="Fig. 1", revision="old")]
    a, b, c, stale, other = medical_matrix.build(registry, [
        _item(records), _item([_result(5, pid=8, exhibit="Fig. 1")], pid=8)])["rows"]
    fig = registry.one(figures.FIGURE_ROWS + " WHERE f.id=21")
    assert a["named"]["ref"] == medical_gallery.figure_ref(fig)
    assert a["named"]["parts"] == [(1, "/api/figure/21.png?revision=abc")]
    assert [g["label"] for g in a["nearby"]] == ["Fig. 10", "Table 2"]
    assert b["named"]["ref"] == medical_gallery.table_ref(fig, 1, tables[1])
    assert b["named"]["parts"][1] == (2, "/api/tables/7/1/1.png?revision=abc")
    assert [g["label"] for g in b["nearby"]] == ["Fig. 10"]
    assert not c["named"] and len(c["nearby"]) == 2
    assert all(not row["named"] and not row["nearby"] for row in [stale, other])


def test_stale_index_and_ambiguous_labels_do_not_create_associations(registry):
    _index(registry)
    split_number = _item([_result(2, exhibit="Fig. 1 0", page=9)])
    assert not medical_matrix.build(registry, [split_number])["rows"][0]["named"]
    records = [_item([_result(1, exhibit="Figure 1", page=9)])]
    registry.execute("UPDATE figures SET label='Figure 1' WHERE id=22")
    assert not medical_matrix.build(registry, records)["rows"][0]["named"]
    registry.execute("UPDATE paper_exhibits SET version=0")
    records = [_item([_result(1, exhibit="Table 2")])]
    row = medical_matrix.build(registry, records)["rows"][0]
    assert not row["named"] and len(row["nearby"]) == 1
    registry.execute("UPDATE figures_state SET signature='other'")
    row = medical_matrix.build(registry, records)["rows"][0]
    assert not row["named"] and not row["nearby"]


def test_bad_saved_table_index_does_not_block_other_results(registry):
    _index(registry)
    for bad in ["[", "{}", '[{"label":"Table 2","parts":[{}]}]']:
        registry.execute("UPDATE paper_exhibits SET tables_json=?", (bad,))
        row = medical_matrix.build(registry, [_item([_result(3, exhibit="Table 2")])])["rows"][0]
        assert not row["named"] and [g["label"] for g in row["nearby"]] == ["Fig. 10"]


def test_matrix_render_hides_drafts_and_never_links_a_stale_page(registry):
    _index(registry)
    items = [_item([_result(6, quote="Quoted <script>alert()</script>", methods_quote="Methods", methods_page=1),
                    _result(7, confirmed=False), _result(8, page=98, revision="old", methods_page=99,
                                                      methods_quote="Old methods")])]
    base = "{% block content %}{% endblock %}{% block scripts %}{% endblock %}"
    stubs = {"base.html": base, "_medical_gaps.html": "", "_medical_transfer.html": ""}
    templates = Path(medical_matrix.__file__).parent / "web/templates"
    env = Environment(loader=ChoiceLoader([DictLoader(stubs), FileSystemLoader(templates)]), autoescape=True)
    template = env.get_template("medical_matrix.html")
    context = dict(matrix=medical_matrix.build(registry, items), ids="7", _=str,
                   fields=medical_results.FIELDS, labels={**medical_results.FIELDS, **medical_results.COHORT_FIELDS},
                   states=medical_results.STATES, test_labels=seer_analysis.TESTS)
    html = template.render(**context, request={"state": {"remote": False}})
    assert 'href="/reader/7?page=2"' in html and 'href="/reader/7?page=1"' in html
    assert "/reader/7?page=98" not in html and "/reader/7?page=99" not in html and "Old methods" in html
    assert "&lt;script&gt;" in html and "<script>alert()" not in html
    assert re.findall(r'id="matrix-result-(\d+)"[^>]* hidden>', html) == ["7", "8"]
    assert 'href="/medical-results?ids=7#med-result-6"' in html
    assert "matrix-result-" not in template.render(**context, request={"state": {"remote": True}})
