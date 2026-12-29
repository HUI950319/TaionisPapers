"""Automatic open-copy downloads must match the selected PubMed paper before publication."""

import json
import shutil
import threading
from pathlib import Path

import pytest

from papermap import id_import, missing_pdfs, tracking

from .conftest import OWN_DOI, OWN_TITLE, make_pdf
from .test_awaiting_pdf import candidate
from .test_pipeline import make_pipeline
from .test_tracking import take_via_page
from .test_trial import setup
from .test_web import _token


def _candidate(registry, urls=("https://x/a.pdf",), **kw):
    cid = candidate(registry, doi=OWN_DOI, pmid="123456", **kw)
    registry.execute("UPDATE track_candidates SET oa_urls_json=? WHERE id=?", (json.dumps(urls), cid))
    return cid


@pytest.mark.parametrize("footer, match", [
    (f"doi: {OWN_DOI}\nORIGINAL RESEARCH\npublished: 14 March 2022\ndoi: {OWN_DOI}", True),
    (f"doi: {OWN_DOI}\nCOPYRIGHT\nPUBLISHED 16 October 2023\nDOI {OWN_DOI}", True),
    (f"doi: {OWN_DOI}\nCOPYRIGHT\nPUBLISHED 16 October 2023\nDOI 10.1234/other", False),
    (f"doi: {OWN_DOI}\nORIGINAL RESEARCH\ndoi: {OWN_DOI}", False),
    (f"References\ndoi: {OWN_DOI}\npublished: 14 March 2022\ndoi: {OWN_DOI}", False),
])
def test_repeated_publisher_footer_before_references(tmp_path, footer, match):
    from papermap.tracking_pdf_identity import check

    path = make_pdf(tmp_path / "footer.pdf", [f"#{OWN_TITLE}\nAbstract\nPaper body.\n{footer}"])
    assert (not check(path, OWN_TITLE, OWN_DOI, "123456")) == match


@pytest.mark.parametrize("text", [
    f"#{OWN_TITLE}\nDOI: 10.1234/different\nReferences\nhttps://doi.org/{OWN_DOI}",
    f"#Different article on liver cancer\nDOI: {OWN_DOI}\nReferences\n{OWN_TITLE}",
    f"#{OWN_TITLE}\nDOI: {OWN_DOI}\nPMID: 123457",
    f"#{OWN_TITLE}\nDOI: {OWN_DOI}\nDOI: 10.1234/different",
    f"#{OWN_TITLE}\nReferences\nDOI: {OWN_DOI}\nPMID: 123456",
    f"#{OWN_TITLE}\n1. Smith et al. (2019) doi: {OWN_DOI}",
    f"#{OWN_TITLE}\nAbstract\nOther reports cite PMID: 123456.",
    f"#{OWN_TITLE}\nRelated article DOI: {OWN_DOI}",
    f"#{OWN_TITLE}\nPMCID: PMC123456",
    f"#{OWN_TITLE}\nPMCID: PMC88888 PMID: 999999\nDOI: {OWN_DOI}",
    f"Supplementary Information\n{OWN_TITLE}\nDOI: {OWN_DOI}",
    "",
    None,
])
def test_untrusted_pdf_keeps_candidate_out_of_inbox_and_library(config, registry, tmp_path, monkeypatch, text):
    pipe, comp = make_pipeline(config, registry)
    cid = _candidate(registry, status="later")
    src = tmp_path / "source.pdf"
    if text is None:
        src.write_bytes(b"%PDF- broken")
    else:
        make_pdf(src, [text], title_meta=OWN_TITLE)
    downloads = []

    def copy(url, folder, name):
        downloads.append(folder / name)
        return shutil.copyfile(src, folder / name)

    monkeypatch.setattr(tracking, "_download", copy)
    monkeypatch.setattr(tracking, "_import_then_sync", lambda *_: None)
    result = tracking.take_in(pipe, cid, "trial")
    assert not result["ok"] and result["manual"] and "PDF" in result["message"]
    assert not result.get("awaiting") and not result.get("downloaded")
    assert not pipe.take_in_paths and not comp.calls and not registry.list_papers()
    row = registry.one("SELECT * FROM track_candidates WHERE id=?", (cid,))
    assert row["status"] == "later" and row["paper_id"] is None and row["dest"] == "library"
    assert src.exists() and downloads and not any(path.exists() for path in downloads)
    assert all(not path.is_relative_to(config.imported_dir) for path in downloads)
    assert tracking.migrate_wanted(pipe) == 0


@pytest.mark.parametrize("dest", ["trial", "library"])
def test_next_verified_copy_only_reaches_requested_destination(config, registry, tmp_path, monkeypatch, dest):
    pipe, _ = make_pipeline(config, registry)
    cid = _candidate(registry, ("https://x/wrong", "https://x/right"))
    wrong = make_pdf(tmp_path / "other.pdf", [f"#{OWN_TITLE}\nDOI: 10.1234/other"])
    right = make_pdf(tmp_path / "right.pdf", [
        "SPATIAL TRANSCRIP-\nTOMICS reveals fibroblast\nniches in liver cancer.\n"
        f"https://doi.org/{OWN_DOI.upper()}.\nAbstract\nText",
        "References\nPMID: 654321\nDOI: 10.1234/unrelated",
    ])
    existing = config.imported_dir / (OWN_DOI.replace("/", "_") + ".pdf")
    existing.write_bytes(b"keep me")
    downloaded = []
    called = threading.Event()

    def copy(url, folder, name):
        downloaded.append(url)
        return shutil.copyfile(right if url.endswith("right") else wrong, folder / name)

    monkeypatch.setattr(tracking, "_download", copy)
    monkeypatch.setattr(tracking, "_import_then_sync", lambda *_: called.set())
    result = tracking.take_in(pipe, cid, dest)
    assert result["ok"] and result["downloaded"] and result["url"] == "https://x/right"
    assert called.wait(2) and downloaded == ["https://x/wrong", "https://x/right"]
    (path, target), = pipe.take_in_paths.items()
    assert target == (cid, dest) and Path(path).parent == config.imported_dir
    assert Path(path).read_bytes() == right.read_bytes() and existing.read_bytes() == b"keep me"
    assert len(list(config.imported_dir.iterdir())) == 2


def test_printed_pmid_can_verify_a_record_without_doi(config, registry, tmp_path, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    cid = _candidate(registry)
    registry.execute("UPDATE track_candidates SET doi=NULL WHERE id=?", (cid,))
    src = make_pdf(tmp_path / "right.pdf", [f"#{OWN_TITLE}\nPMID: 123456"])
    monkeypatch.setattr(tracking, "_download", lambda url, folder, name: shutil.copyfile(src, folder / name))
    monkeypatch.setattr(tracking, "_import_then_sync", lambda *_: None)
    assert tracking.take_in(pipe, cid)["downloaded"]


def test_background_rejection_keeps_source_file_and_card(config, registry, pdfs, monkeypatch):
    client, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    cid = _candidate(registry)
    src = pdfs["refs_only"]
    monkeypatch.setattr(tracking, "_download", lambda *args: src)
    result = take_via_page(client, _token(client), cid, "trial")
    assert not result["ok"] and result["manual"] and src.exists()
    assert registry.one("SELECT status FROM track_candidates WHERE id=?", (cid,))["status"] == "new"
    assert tracking.migrate_wanted(pipe) == 0 and not registry.list_papers() and not comp.calls


def test_known_conflict_stops_before_writes_lookups_and_old_migration(config, registry, monkeypatch):
    from papermap import medical_identity

    pipe, _ = make_pipeline(config, registry)
    cid = _candidate(registry, status="wanted")
    monkeypatch.setattr(medical_identity, "blocked", lambda reg, i: i == cid)
    monkeypatch.setattr(tracking, "expand_urls", lambda _: pytest.fail("unexpected lookup"))
    before = dict(registry.one("SELECT * FROM track_candidates WHERE id=?", (cid,)))
    for take in (tracking.take_in, tracking.take_in_background):
        result = take(pipe, cid, "trial")
        assert not result["ok"] and result["manual"] and "PubMed" in result["message"]
    assert tracking.migrate_wanted(pipe) == 0
    assert dict(registry.one("SELECT * FROM track_candidates WHERE id=?", (cid,))) == before
    assert not registry.list_papers()


def test_identifier_import_does_not_claim_pdf_pending_after_conflict(config, registry, pdfs, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    monkeypatch.setattr(id_import, "resolve", lambda *_: {
        "doi": OWN_DOI, "title": OWN_TITLE, "oa_urls": ["https://x/other.pdf"]})
    monkeypatch.setattr(tracking, "_download", lambda *args: pdfs["refs_only"])
    monkeypatch.setattr(tracking, "_import_then_sync", lambda *_: None)
    result = id_import.add_one(pipe, "pmid", "123456")
    assert result["status"] == "error" and "PDF" in result["message"]
    assert tracking.migrate_wanted(pipe) == 0 and not registry.list_papers()


def test_pasted_pmid_does_not_reuse_a_different_pmid_with_same_doi(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    cid = _candidate(registry)
    before = dict(registry.one("SELECT * FROM track_candidates WHERE id=?", (cid,)))
    monkeypatch.setattr(id_import, "resolve", lambda *_: {
        "doi": OWN_DOI, "pmid": "456789", "title": OWN_TITLE, "oa_urls": ["https://x/other.pdf"]})
    monkeypatch.setattr(tracking, "_download", lambda *a: pytest.fail("unexpected download"))
    assert id_import.add_one(pipe, "pmid", "456789")["status"] == "error"
    assert dict(registry.one("SELECT * FROM track_candidates WHERE id=?", (cid,))) == before


def test_changed_record_invalidates_an_in_progress_download(config, registry, pdfs, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    cid = _candidate(registry)

    def download(url, folder, name):
        registry.execute("UPDATE track_candidates SET doi='10.1234/different' WHERE id=?", (cid,))
        return shutil.copyfile(pdfs["paper"], folder / name)

    monkeypatch.setattr(tracking, "_download", download)
    monkeypatch.setattr(tracking, "_import_then_sync", lambda *_: None)
    result = tracking.take_in(pipe, cid)
    assert not result["ok"] and result["reason"] == "candidate"
    assert not pipe.take_in_paths and not list(config.imported_dir.iterdir())


def test_automatic_recheck_skips_an_unverified_pdf(config, registry, pdfs, monkeypatch):
    pipe, comp = make_pipeline(config, registry)
    pid = tracking.await_pdf(pipe, _candidate(registry), "trial")
    monkeypatch.setattr(missing_pdfs, "_pubmed_urls", lambda *_: {"123456": ["https://x/other"]})
    monkeypatch.setattr(missing_pdfs, "_openalex_urls", lambda *_: [])
    monkeypatch.setattr(tracking, "_download", lambda *a, **kw: pdfs["refs_only"])
    monkeypatch.setattr(pipe, "attach_pdf", lambda *a: pytest.fail("unexpected attachment"))
    status = missing_pdfs.Recheck(pipe).start(wait=True)
    assert status["found"] == [] and registry.get_paper(pid)["status"] == "awaiting_pdf"
    assert pdfs["refs_only"].exists() and not comp.calls
