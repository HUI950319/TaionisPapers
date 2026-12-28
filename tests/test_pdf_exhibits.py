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
