"""Exercise the offline ZIP with synthetic result rows and no external services."""
import csv
import io
import json
import shutil
import subprocess
import zipfile
from types import SimpleNamespace

import pytest

from papermap import medical_results as medical, medical_transfer, seer_analysis as seer

from .test_medical_results import ROW, example  # noqa: F401


@pytest.fixture
def sample():
    paper = {"id": 9, "title": "甲状腺 <Study>", "doi": "10.1234/example", "pmid": "1234567",
             "journal": "Example", "year": 2024, "first_author": "Li", "abstract": "private abstract",
             "authors_json": '[{"given":"Mei","family":"Li"}]', "meta_json": '{"pmid":"1234567"}',
             "kb_path": "private path", "metrics": {"by_issn": True, "jcr": {"factor": 3.1,
             "categories": [{"name": "Example"}], "quartiles": ["Q1", "Q2"]}}}
    fields = {**dict.fromkeys(medical.FIELDS, ""), "database": "SEER", "cohort": "Adults", "endpoint": "OS",
              "exposure": "A", "reference": "B", "modifier": "Age", "model": "Cox", "interaction_p": "<0.02",
              "methods_quote": "Adults diagnosed in SEER with site code C73.9.", "methods_page": 2,
              "site_code": "C73.9", "outcome_code": "01", "effect": "HR 1.1"}
    data = {"id": 1, "paper_id": 9, "page": 5, "quote": "HR 1.1, P for interaction <0.02.",
            "fields_json": json.dumps(fields), "revision": "abc", "version": 2, "confirmed": 1,
            "updated_at": "2026-11-01", "assisted_by": ""}
    rows = [medical.result_row(data, "abc"),
            medical.result_row(dict(data, id=2, page=6, quote="In men, P = 0.04.", fields_json=json.dumps(
                {**fields, "interaction_p": "", "subgroup_p": "0.04", "subgroup": "men", "effect": ""})), "abc"),
            medical.result_row(dict(data, id=3, confirmed=0, quote="Unreviewed data"), "abc"),
            medical.result_row(dict(data, id=4, quote="Changed source", revision="old"), "abc")]
    return [{"paper": paper, "rows": rows, "revision": "abc", "quotes": ["private highlight"]},
            {"paper": dict(paper, id=10, title="Paper without evidence"), "rows": [], "revision": ""}]


def bundle(items):
    groups = seer.analyze(None, items)["groups"]
    data = medical_transfer.package(items, SimpleNamespace(year=2025), {"groups": groups, "markdown": "# 问题"},
                                    "\ufeffa,b,note\r\n1,2,=1+1\r\n")
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        assert book.testzip() is None
        return {key: book.read(key).decode("utf-8-sig") for key in book.namelist()}


def table(files, name):
    return list(csv.DictReader(io.StringIO(files[name])))


def test_current_only_and_sources(sample):
    files = bundle(sample)
    content = "\n".join(files.values())
    for text in ("private path", "private highlight", "private abstract", "Unreviewed data",
                 "Changed source", "Paper without evidence"):
        assert text not in content
    first, second = table(files, "evidence.csv")
    assert first["methods_page"] == "2" and first["site_code_source"] == "methods_quote"
    assert first["jcr_year"] == "2025" and first["jcr_match"] == "ISSN"
    assert first["interaction_p"] == "<0.02" and not second["interaction_p"]
    assert list(first) == [r["field"] for r in table(files, "dictionary.csv")]
    audit = table(files, "methods-audit.csv")
    assert [r["interaction_status"] for r in audit] == ["formal", "subgroup"]
    assert "effect_scale" in audit[0]["missing_fields"]
    assert "outcome_code" in audit[0]["manual_codes"]
    paper, = table(files, "paper-pac/0-工作文件/0.2-文献候选.csv")
    assert len(paper) == 15 and paper["PMID"] == "1234567" and paper["JCR 分区"] == "Q1/Q2"
    assert paper["相关性 R"] == paper["综合分"] == ""
    ris = files["zotero.ris"]
    assert ris.count("TY  - ") == 1 and "AU  - Mei Li" in ris and "KW  - SEER" in ris
    assert "DO  - 10.1234/example" in ris and "AN  - 1234567" in ris
    assert first["quote"] in files["reading-notes.md"] and first["methods_quote"] in files["reading-notes.md"]
    assert "R1" in files["research-plan.md"] and "R2" in files["research-plan.md"]
    assert files["research-gaps.md"] == "# 问题"


def test_empty_or_changed_selection(sample):
    groups = seer.analyze(None, sample)["groups"]
    sample[0]["rows"][0]["version"] += 1
    with pytest.raises(medical.Conflict):
        medical_transfer.package(sample, None, {"groups": groups, "markdown": "old"}, "")
    for revision in ("", "new"):
        sample[0]["revision"] = revision
        with pytest.raises(ValueError, match="当前 PDF"):
            bundle(sample)
    sample[0]["rows"] = sample[0]["rows"][2:]
    with pytest.raises(ValueError, match="当前 PDF"):
        bundle(sample)


def test_input_stays_data(sample):
    original = bundle(sample)
    sample[0]["paper"]["title"] = " \ufeff＝DDE\nER  - \nTY  - JOUR\nL1  - file:///test"
    sample[0]["rows"][0]["cohort"] = '@system("NEVER-RUN")'
    sample[0]["rows"][0]["quote"] = "![x](https://untrusted.invalid/a)"
    files = bundle(sample)
    first = table(files, "evidence.csv")[0]
    assert first["title"].startswith("'") and first["cohort"].startswith("'")
    assert table(files, "overlap.csv")[0]["note"] == "'=1+1"
    assert table(files, "paper-pac/0-工作文件/0.2-文献候选.csv")[0]["题名"].startswith("'")
    assert "\nL1  -" not in files["zotero.ris"]
    assert "\n    ![x]" in files["reading-notes.md"]
    for name in ("RStudio-check.R", "codex-task.md"):
        assert original[name] == files[name] and "NEVER-RUN" not in files[name]


def test_selected_modifier_and_paper_number_survive_download(example, registry):
    web, pid, _, body, mock = example
    other = registry.create_paper(title="No checked results", status="done")
    ids = f"{other},{pid}"
    url = f"/medical-matrix?ids={ids}&modifier=Age%20%26%20stage"
    assert 'id="med-transfer-download"' not in web.get(url).text
    saved = web.post(f"/api/medical-results/{pid}/save", json={**ROW, **body, "confirmed": True}).json()
    assert saved["ok"]
    assert f'/medical-matrix.zip?ids={ids}&amp;modifier=Age%20%26%20stage' in web.get(url).text
    res = web.get(url.replace("matrix?", "matrix.zip?"))
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    assert res.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(res.content)) as book:
        assert f"P2 · paper_id {pid}" in book.read("reading-notes.md").decode()
        assert "Age & stage" in book.read("research-gaps.md").decode()
        assert f"P2 · R{saved['id']} · PDF 2" in book.read("research-plan.md").decode()
        assert book.read("evidence.csv").startswith(b"\xef\xbb\xbf")
        assert all(b"No checked results" not in book.read(name) for name in book.namelist())
    assert not mock.calls


@pytest.mark.skipif(not shutil.which("Rscript"), reason="Rscript is optional")
def test_rstudio_script_checks_export_without_packages(sample, tmp_path):
    files = bundle(sample)
    for name in ("RStudio-check.R", "evidence.csv", "dictionary.csv", "methods-audit.csv"):
        (tmp_path / name).write_bytes(files[name].encode("utf-8-sig" if name.endswith(".csv") else "utf-8"))
    command = [shutil.which("Rscript"), "--vanilla", "RStudio-check.R"]
    check = subprocess.run(command, cwd=tmp_path, capture_output=True, timeout=15)
    assert check.returncode == 0 and b"Checked 2 result rows" in check.stdout, check.stderr
    (tmp_path / "evidence.csv").write_text(files["evidence.csv"].replace("confirmed", "pending"), encoding="utf-8-sig")
    assert subprocess.run(command, cwd=tmp_path, capture_output=True, timeout=15).returncode != 0
