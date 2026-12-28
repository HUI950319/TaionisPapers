"""Unified gallery uses the existing local indexes, never the paired table endpoints."""
import json

import pytest

from papermap import figures, projects, remote_web

from .test_reader import client
from .test_web import _token


@pytest.fixture
def gallery(config, registry, pdfs):
    web, _, _ = client(config, registry, pdfs)
    figures.ensure_schema(registry)
    registry.execute("UPDATE papers SET first_author='Wang', year=2023, title='Outcomes' WHERE id=1")
    registry.execute("DELETE FROM figures")
    registry.execute("INSERT OR REPLACE INTO figures_state VALUES (1, 'rev')")
    registry.execute("INSERT INTO figures(paper_id,label,page,x0,y0,x1,y1,legend,created_at) "
                     "VALUES (1,'Fig. 1',2,10,350,400,550,'Fig. 1. Kaplan-Meier survival','now')")
    tables = [{"label": "Table 1", "legend": "Table 1. Patients",
               "parts": [{"page": 0, "rect": [10, 20, 300, 500]}]},
              {"label": "Table 2", "legend": "Table 2. Outcomes by cohort",
               "parts": [{"page": p, "rect": [10, 580, 450, 700]} for p in (2, 3)]}]
    registry.execute("INSERT OR REPLACE INTO paper_exhibits VALUES (1,'rev',?,?)",
                     (figures.INDEX_VERSION, json.dumps(tables)))
    return web


def test_gallery_interleaves_pages_and_keeps_exports(gallery):
    page = gallery.get("/gallery")
    assert page.status_code == 200
    html = page.text
    assert html.count('class="fig-card"') == 1 and html.count('class="tbl-card"') == 2
    assert html.index('class="tbl-card"') < html.index('class="fig-card"') < html.rindex('class="tbl-card"')
    assert 'data-count="3"' in html and 'p. 3–4' in html
    assert 'href="/gallery" title="图表库"' in html
    assert 'href="/tables" title=' not in html and 'href="/figures" title=' not in html
    assert '/api/tables/1/1/1.csv?revision=rev' in html and 'data-fig=' in html
    assert 'class="tbl-card"' not in gallery.get("/figures").text
    assert 'class="fig-card"' not in gallery.get("/tables").text
    assert 'class="tbl-card"' not in gallery.get("/gallery?tab=figures").text
    assert 'class="fig-card"' not in gallery.get("/gallery?tab=tables").text


def test_gallery_filters_apply_to_each_item_and_preserve_table_index(gallery, registry):
    page = gallery.get("/gallery?q=cohort&view=list").text
    assert page.count('class="tbl-card"') == 1 and 'class="fig-card"' not in page
    assert '/api/tables/1/1/1.png?revision=rev' in page and '/api/tables/1/0/0.png' not in page
    assert 'data-view="list"' in page
    by_number = gallery.get("/gallery?q=Table+2").text
    assert by_number.count('class="tbl-card"') == 1 and '/api/tables/1/1/0.png' in by_number
    assert 'class="tbl-card"' not in gallery.get("/gallery?q=Table+3").text
    assert 'class="fig-card"' in gallery.get("/gallery?q=图1").text
    assert 'class="tbl-card"' not in gallery.get("/gallery?q=Figure+1").text
    assert 'data-count="3"' in gallery.get("/gallery?q=Wang&year=2023").text
    assert 'data-count="3"' in gallery.get("/gallery?q=Outcomes").text
    for query in ("year=2024", "scope=star", "scope=p:999", "q=missing"):
        html = gallery.get("/gallery?" + query).text
        assert 'class="tbl-card"' not in html and 'class="fig-card"' not in html
    project = projects.create(registry, "Study")
    projects.link(registry, project, "paper", "1")
    assert 'data-count="3"' in gallery.get(f"/gallery?scope=p:{project}").text
    registry.execute("UPDATE paper_exhibits SET revision='old'")
    assert 'class="tbl-card"' not in gallery.get("/gallery").text


def test_tables_stay_local_and_figure_links_still_work(gallery):
    headers = {remote_web.HEADER: remote_web.SECRET}
    for path in ("/gallery", "/gallery?tab=figures", "/tables", "/api/tables/1/0/0.png?revision=rev"):
        assert gallery.get(path, headers=headers).status_code == 403
    phone = gallery.get("/figures", headers=headers)
    assert phone.status_code == 200 and 'data-fig=' in phone.text
    assert 'href="/gallery"' not in phone.text and '/api/tables/' not in phone.text


def test_table_only_papers_paginate_without_splitting_groups(gallery, registry):
    tables = registry.one("SELECT tables_json FROM paper_exhibits WHERE paper_id=1")[0]
    for pid in range(2, 22):
        registry.execute("INSERT INTO papers(id,title,year,status,created_at,updated_at) "
                         "VALUES (?, 'Outcomes', 2023, 'done', 'now', 'now')", (pid,))
        registry.execute("INSERT INTO figures_state VALUES (?, 'rev')", (pid,))
        registry.execute("INSERT INTO paper_exhibits VALUES (?, 'rev', ?, ?)", (pid, figures.INDEX_VERSION, tables))
    page = gallery.get("/gallery?view=list&q=Outcomes").text
    assert page.count('class="tbl-card"') == 40 and 'class="fig-card"' not in page
    assert 'data-count="43"' in page and 'offset=20' in page
    last = gallery.get("/gallery?view=list&q=Outcomes&offset=20").text
    assert last.count('class="tbl-card"') == 2 and last.count('class="fig-card"') == 1
    assert 'data-view="list"' in last


def test_reference_board_uses_gallery_filters(gallery, registry):
    figures.set_ref(registry, 1, "Fig. 1", True, "Palette")
    html = gallery.get("/gallery?tab=refs&q=Wang&year=2023").text
    assert "Palette" in html and "data-export-board" in html and 'class="tbl-card"' not in html
    data = dict(csrf=_token(gallery), gallery=True, reveal=False, q="Wang", year=2023)
    url = "/api/figures/refs/export"
    assert gallery.post(url, json=data).json()["count"] == 1
    assert not gallery.post(url, json=dict(data, year=2024)).json()["ok"]
    assert not gallery.post(url, json=dict(data, paper=2)).json()["ok"]
