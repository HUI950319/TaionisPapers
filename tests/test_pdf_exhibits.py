"""Synthetic layout regressions. No article files or network access required."""
import pymupdf

from papermap import figures


def test_parallel_figures_and_split_captions(tmp_path):
    pdf = tmp_path / "two.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=600, height=800)
        for x in (40, 325):
            p.draw_rect((x, 110, x + 235, 365))
        p.insert_text((40, 385), "Figure 1. Survival.", fontsize=9)
        p.insert_text((325, 385), "Figure 2. Forest plot.", fontsize=9)
        doc.save(pdf)
    left, right = figures.find(pdf)
    assert left["legend"] == "Figure 1. Survival." and right["legend"] == "Figure 2. Forest plot."
    assert left["rect"][2] < 300 < right["rect"][0]
    assert left["rect"][0] <= 40 and right["rect"][2] >= 560


def test_opposite_column_and_supplement(tmp_path):
    pdf = tmp_path / "column.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=600, height=800)
        p.draw_rect((40, 100, 265, 370))
        p.insert_textbox((320, 50, 560, 380), "Discussion in unrelated column. " * 33, fontsize=8)
        p.insert_text((40, 390), "Figure S1. Supplement.", fontsize=9)
        p.insert_text((40, 410), "Figure 2 shows the results in the text.", fontsize=9)
        doc.save(pdf)
    fig, = figures.find(pdf)
    assert fig["label"] == "Fig. S1"
    assert 265 <= fig["rect"][2] < 320


def test_previous_page_uses_only_lower_panel(tmp_path):
    pdf = tmp_path / "previous.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page(width=600, height=800)
        p.insert_text((40, 100), "Methods and background.")
        p.draw_rect((50, 410, 550, 730))
        doc.new_page().insert_text((60, 54), "Figure 1. Overall survival.", fontsize=9)
        doc.save(pdf)
    fig, = figures.find(pdf)
    assert fig["page"] == 0 and 380 < fig["rect"][1] <= 410
    assert 730 <= fig["rect"][3] < 750


def test_supplement_with_parentheses_and_tiled_image(tmp_path):
    pdf = tmp_path / "supp.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((60, 100), "Supplementary Figure 1 (eFigure 1). A contents listing.")
        p = doc.new_page()
        for y in (80, 200):
            p.draw_rect((60, y, 450, y + 115))
        p.insert_text((60, 340), "Supplementary Figure 1 (eFigure 1). Kaplan-Meier curves.")
        doc.save(pdf)
    fig, = figures.find(pdf)
    assert fig["page"] == 1 and fig["rect"][1] <= 80 and fig["rect"][3] >= 315
    assert "Kaplan-Meier" in fig["legend"]


def test_table_segments_and_roman_numerals(tmp_path):
    from papermap.pdf_exhibits import extract

    pdf = tmp_path / "grid.pdf"
    with pymupdf.open() as doc:
        for i, label in enumerate(("Table II. Effects", "Table II Continued", "Table S1. Baseline")):
            p = doc.new_page()
            p.insert_text((50, 85), label)
            for x in (50, 150, 250):
                p.draw_line((x, 100), (x, 190))
            for y in (100, 130, 160, 190):
                p.draw_line((50, y), (250, y))
            for j in range(3):
                p.insert_text((60, 119 + j*30), "Group")
                p.insert_text((160, 119 + j*30), str(i+j))
        p = doc.new_page()
        p.insert_text((50, 180), "Table 1 shows the estimates.")
        p.insert_text((50, 200), "Table 3. A contents entry.")
        doc.save(pdf)
    figs, tables = extract(pdf)
    assert not figs and [t["label"] for t in tables] == ["Table II", "Table S1"]
    assert [t["page"] for t in tables[0]["parts"]] == [0, 1]
    x0, y0, x1, y1 = tables[0]["parts"][0]["rect"]
    assert x0 <= 50 and 85 < y0 <= 100 and 250 <= x1 < 300 and 190 <= y1 < 210


def test_unchanged_pdf_with_old_empty_index_gets_repaired_once(tmp_path, registry, monkeypatch):
    from papermap.evidence import document_revision
    from .test_figures import figure_pdf
    pdf = figure_pdf(tmp_path / "empty.pdf")
    figures.ensure_schema(registry)
    registry.execute("INSERT INTO figures_state VALUES (?,?)", (1, document_revision(pdf)))
    assert figures.sync(registry, 1, pdf) == 1
    assert registry.one("SELECT label FROM figures WHERE paper_id=1")[0] == "Fig. 1"
    monkeypatch.setattr(figures.pdf_tasks, "run", lambda *a: 1/0)
    assert figures.sync(registry, 1, pdf) == 0


def test_table_library_png_draft_and_revision_guard(config, registry, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from papermap.evidence import document_revision
    from papermap.web.app import create_app
    from .test_pipeline import make_pipeline
    from .test_figures import figure_pdf

    pdf = figure_pdf(tmp_path / "article.pdf")
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdf)
    pdf = tmp_path / "table.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((50, 84), "Table 1. Characteristics")
        for x in (50, 200, 350):
            p.draw_line((x, 100), (x, 220))
        for y in (100, 130, 160, 190, 220):
            p.draw_line((50, y), (350, y))
        for i, (a, b) in enumerate([("Arm", "Number"), ("First", "123"), ("Second", "456"), ("Third", "789")]):
            p.insert_text((60, 119+i*30), a)
            p.insert_text((210, 119+i*30), b)
        doc.save(pdf)
    monkeypatch.setattr(pipe, "pdf_for", lambda _: pdf)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    assert "Characteristics" in client.get("/tables?paper=1").text
    rev = document_revision(pdf)
    path = "/api/tables/1/0/0"
    assert client.get(path + ".png?revision=" + rev).content.startswith(b"\x89PNG")
    assert client.get(path + ".png?revision=old").status_code == 409
    assert client.get("/api/tables/1/-1/0.png?revision=" + rev).status_code == 404
    assert "123" in client.get(path + ".csv?revision=" + rev).text
    assert "Table 1" in client.get("/tables").text
    assert "Table 1" not in client.get("/tables?q=nomatch").text
    figure_pdf(tmp_path / "changed.pdf").replace(pdf)
    assert client.get(path + ".png?revision=" + rev).status_code == 409
    assert client.get(path + ".csv?revision=" + rev).status_code == 409


def test_previous_manual_crop_reference_and_explanation_survive_detector_change(tmp_path, registry, monkeypatch):
    from .test_figures import figure_pdf

    pdf = figure_pdf(tmp_path / "original.pdf")
    figures.sync(registry, 1, pdf)
    before = registry.one(figures.FIGURE_ROWS)
    figures.replace_crop(registry, pdf, before, 0, [63, 125, 450, 383])
    figures.set_ref(registry, 1, before["label"], True, "Review this plot")
    registry.execute("UPDATE figures SET explanation='keep' WHERE id=?", (before["id"],))
    registry.execute("UPDATE paper_exhibits SET version=-1")
    monkeypatch.setattr(figures, "extract", lambda path: ([], []))
    figures.sync(registry, 1, pdf)
    saved = registry.one("SELECT id,x0,y0,x1,y1,explanation FROM figures")
    assert tuple(saved) == (before["id"], 63, 125, 450, 383, "keep")
    assert figures.refs(registry)[1, before["label"]] == "Review this plot"


def test_scanned_page_ocr_only_for_image_only_pages(tmp_path, monkeypatch):
    from papermap import pdf_exhibits as exhibits

    pdf = tmp_path / "scans.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 600, 850), False)
        pix.clear_with(255)
        p.insert_image(p.rect, pixmap=pix, keep_proportion=False)
        doc.new_page().insert_text((30, 60), "Ordinary text.")
        doc.save(pdf)
    calls = []
    def scan(page):
        calls.append(page.number)
        return ([exhibits.Line(pymupdf.Rect(50, 320, 415, 330), "Figure 1. Survival", 9, 0),
                 exhibits.Line(pymupdf.Rect(50, 430, 250, 445), "Table 1. Cohort", 9, 1)],
                [pymupdf.Rect(50, 65, 520, 314)], [pymupdf.Rect(50, 460, 520, 750)])
    monkeypatch.setattr(exhibits, "_scan", scan)
    found, tables = exhibits.extract(pdf)
    assert calls == [0]
    assert found[0]["page"] == 0 and found[0]["rect"][3] < 320
    assert tables[0]["parts"][0]["ocr"] is True
    monkeypatch.setattr(exhibits, "_scan", lambda _: ([], [], []))
    assert exhibits.extract(pdf) == ([], [])


def test_table_grid_respects_grouped_headers_and_separates_numeric_cells(tmp_path, monkeypatch):
    from papermap.pdf_exhibits import draft_rows

    pdf = tmp_path / "grouped.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        for x in (40, 140, 240, 340, 440, 540):
            p.draw_line((x, 130 if x in (240, 440) else 100), (x, 220))
        for y in (100, 130, 160, 190, 220):
            p.draw_line((140 if y == 130 else 40, y), (540, y))
        p.insert_text((50, 140), "Group")
        p.insert_text((208, 119), "Unweighted cohort")
        p.insert_text((415, 119), "Adjusted")
        for y, row in [(150, ["", "HR", "P", "HR", "P"]),
                       (180, ["Young", "2.14", "0.030", "1.21", "0.31"]),
                       (210, ["Older", "0.82", "<0.001", "0.90", "0.46"])]:
            for j, value in enumerate(row):
                p.insert_text((50+100*j, y), value)
        doc.save(pdf)
    def unexpected(*args, **kwargs):
        raise AssertionError("Complete ruling should not use model-inferred columns")
    monkeypatch.setattr(pymupdf.Page, "find_tables", unexpected)
    rows = draft_rows(pdf, dict(page=0, rect=[36, 96, 544, 224]))
    assert rows[0] == ["Group", "Unweighted cohort", "", "Adjusted", ""]
    assert rows[1] == ["", "HR", "P", "HR", "P"]
    assert rows[3] == ["Older", "0.82", "<0.001", "0.90", "0.46"]


def test_sparse_scan_has_no_layout_region_but_ink_above_label(tmp_path, monkeypatch):
    from papermap import pdf_exhibits as ex

    pdf = tmp_path / "sparse.pdf"
    with pymupdf.open() as src, pymupdf.open() as doc:
        p = src.new_page(width=600, height=800)
        p.draw_rect((60, 100, 535, 325))
        p.draw_polyline([(70, 110), (240, 110), (240, 270), (450, 270)])
        p.insert_text((60, 350), "Figure 1. Survival.")
        doc.new_page(width=600, height=800).insert_image(p.rect, pixmap=p.get_pixmap())
        doc.save(pdf)
    label = ex.Line(pymupdf.Rect(60, 340, 185, 353), "Figure 1. Survival.", 12, 0)
    monkeypatch.setattr(ex, "_scan", lambda _: ([label], [], []))
    fig, = ex.find(pdf)
    assert 92 < fig["rect"][1] <= 100 and 325 <= fig["rect"][3] < 340
    prose = ex.Line(pymupdf.Rect(30, 35, 500, 47), "Discussion paragraph", 11, 1)
    monkeypatch.setattr(ex, "_scan", lambda _: ([prose, label], [], []))
    assert ex.find(pdf) == []
