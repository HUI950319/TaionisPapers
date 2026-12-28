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
