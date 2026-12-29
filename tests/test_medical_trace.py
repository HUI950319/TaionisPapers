"""Offline citation tracing and exact, version-specific PDF highlights."""
import html
from urllib.parse import parse_qs, urlsplit

import pymupdf
import pytest
from fastapi.testclient import TestClient

from papermap import evidence, medical_trace as trace, remote_web
from papermap.web.app import create_app

from .conftest import make_pdf
from .test_pipeline import make_pipeline
from .test_web import _token

LOW = "Survival after surgery was higher, P < 0.05."
HIGH = LOW.replace("<", ">")
METHODS = "Adults underwent surgery at 23 centres."
REFERENCE = "1. Yu. Survival after surgery was higher. 10.1111/a"
CLAIM = "Survival after surgery was higher [1-3]."


def add(registry, path, pages, title, doi=None, **meta):
    pid = registry.create_paper(status="done", title=title, doi=doi, meta_json=meta)
    if pages:
        pdf = make_pdf(path, pages)
        registry.upsert_file(evidence.document_revision(pdf), str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, pid)
    return pid


@pytest.fixture
def sample(config, registry, tmp_path):
    citing = add(registry, tmp_path / "report.pdf", ["Introduction\n" + CLAIM + "\nNo difference [4].",
        "References\n" + REFERENCE + "\n[2] Li. Study. PMID: 125\n3. Study. 10.2222/missing"], "<script>Review")
    cited = add(registry, tmp_path / "study.pdf", ["#Survival after surgery\nIntroduction\n" + LOW,
        "Methods\n" + METHODS + "\nResults\n" + HIGH + "\n" + LOW + "\nReferences\n" + REFERENCE,
        "2. More results. " + LOW], "Survival after surgery", "10.1111/a", pmid="123")
    other = add(registry, None, [], "Review of other studies", pmid="125", type="review")
    pipe, mock = make_pipeline(config, registry)
    web = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    return web, citing, cited, other, mock


def query(href):
    params = parse_qs(urlsplit(html.unescape(href)).query)
    return dict(page=int(params["page"][0]), trace=params["trace"][0], revision=params["revision"][0])


def test_chain_and_exact_coordinates(sample, config, registry, tmp_path):
    web, citing, cited, other, mock = sample
    home = web.get("/medical-trace")
    assert home.status_code == 200 and home.headers["cache-control"] == "no-store"
    response = web.get(f"/medical-trace?paper={citing}")
    assert response.status_code == 200 and "&lt;script&gt;Review" in response.text
    assert CLAIM in response.text and REFERENCE in response.text and html.escape(HIGH) in response.text
    view = trace.review(registry, config, citing)
    assert [r["numbers"] for r in view["claims"]] == [[1, 2, 3], [4]]
    assert view["target"]["id"] == cited and view["match"] == "DOI"
    assert [r.section for r in view["hits"]][:2] == ["results", "results"]
    assert {r.page for r in view["hits"]} <= {1, 2} and all("References" not in r.text for r in view["hits"])
    hit = next(r for r in view["hits"] if r.text == LOW and r.page == 2)
    href = hit.href(view["target"])
    assert html.escape(href) in response.text and "Survival" not in href
    body = dict(query(href), csrf=_token(web))
    data = web.post(f"/api/medical-trace/{cited}/locate", json=body).json()
    assert data["ok"] and data["page"] == 1 and data["section"] == "results"
    with pymupdf.open(tmp_path / "study.pdf") as doc:
        assert data["rects"][0] == pytest.approx(list(doc[1].search_for(LOW)[0]), abs=.01)
        assert data["rects"][0][1] > doc[1].search_for(HIGH)[0].y1
    for row in (view["claims"][0]["part"], view["entry"][0]):
        q = query(row.href(view["paper"]))
        assert web.post(f"/api/medical-trace/{citing}/locate", json=dict(q, csrf=body["csrf"])).json()["ok"]
    rev = view["paper"]["pdf_revision"]
    url = f"/medical-trace?paper={citing}&revision={rev}"
    assert "Review of other studies" in web.get(url + "&claim=0&number=2").text
    assert trace.review(registry, config, citing, 0, 2, rev)["target"]["id"] == other
    assert not trace.review(registry, config, citing, 0, 3, rev)["target"]
    assert not trace.review(registry, config, citing, 1, 4, rev)["entry"]
    assert web.get(url + "&claim=0&number=4").status_code == 400
    assert web.get(url + "&claim=-1").status_code == 400
    assert not mock.calls and not registry.one("SELECT 1 FROM cite_runs")
    assert not registry.one("SELECT 1 FROM cite_items")


def test_conflicts_and_background_do_not_become_results(sample, registry, config, tmp_path):
    _, _, cited, _, _ = sample
    p = add(registry, tmp_path / "claims.pdf", ["Survival after surgery was higher [1,2,3,4,5,6].\nReferences\n"
        "1. Yu. 10.1111/a PMID: 125\n2. Yu. 10.1111/a\n2. Different. PMID: 125\n"
        "3. Yu. 10.1111/a 10.2222/b\n4. Yu. Survival after surgery. 10.5555/missing\n"
        "5. Yu. Survival after surgery. J Clin. 2024.\n6. Li. PMID: 555"], "Another report")
    add(registry, tmp_path / "review.pdf", ["#Survival after surgery\nIntroduction\n" + LOW + "\nReferences\n" + REFERENCE],
        "Survival review", pmid="555", type="review")
    rev = evidence.document_revision(tmp_path / "claims.pdf")
    for label in (1, 2, 3, 4):
        view = trace.review(registry, config, p, 0, label, rev)
        assert not view["target"] and view["warning"] and not view["hits"]
    assert trace.review(registry, config, p, 0, 5, rev)["target"]["id"] == cited
    review = trace.review(registry, config, p, 0, 6, rev)
    assert review["secondary"] and not review["primary_hits"]
    assert review["hits"] and all(r.section in ("intro", "unknown") for r in review["hits"])
    add(registry, None, [], "Survival after surgery")
    assert not trace.review(registry, config, p, 0, 5, rev)["target"]


def test_desktop_csrf_and_document_replacement(sample, registry, config, tmp_path):
    web, citing, cited, _, mock = sample
    view = trace.review(registry, config, citing)
    body = dict(query(view["hits"][0].href(view["target"])), csrf=_token(web))
    endpoint = f"/api/medical-trace/{cited}/locate"
    remote = {remote_web.HEADER: remote_web.SECRET}
    for url in ("/medical-trace", f"/medical-trace?paper={citing}"):
        assert web.get(url, headers=remote).status_code == 403
    assert web.get(f"/medical-trace?paper={citing}&pv=4").status_code == 400
    assert web.post(endpoint, json=body, headers=remote).status_code == 403
    assert web.post(endpoint, json=dict(body, csrf="bad")).status_code == 403
    assert web.post(endpoint + "?pv=3", json=body).status_code == 400
    for bad in (dict(page=True), dict(page=99), dict(trace="x0"), dict(trace="r1"), dict(trace="q1.1.a"),
                dict(trace="x"+"9"*100), dict(revision="bad"), dict(page=1)):
        response = web.post(endpoint, json={**body, **bad})
        assert response.status_code in (400, 409) and "rects" not in response.json()
    with (tmp_path / "study.pdf").open("ab") as file:
        file.write(b"\n%changed")
    assert web.post(endpoint, json=body).status_code == 409
    assert web.get(f"/medical-trace?paper={citing}&claim=1&revision=old").status_code == 409
    assert not mock.calls


def test_stored_methods_results_extraction_and_risk(sample, registry, tmp_path):
    web, _, pid, _, mock = sample
    rev = evidence.document_revision(tmp_path / "study.pdf")
    params = dict(revision=rev, csrf=_token(web))
    url = f"/api/medical-results/{pid}/save"
    row = {**params, "quote":LOW, "page":2, "endpoint":"P", "methods_page":2, "methods_quote":METHODS}
    save = web.post(url, json=row).json()
    page = web.get(f"/medical-results?ids={pid}").text
    locate = f"/api/medical-trace/{pid}/locate"
    for kind, section in (("r", "results"), ("m", "methods")):
        token = f"{kind}{save['id']}.{save['version']}"
        assert "trace=" + token in page
        data = web.post(locate, json=dict(params, page=2, trace=token)).json()
        assert data["ok"] and data["section"] == section and data["page"] == 1
    web.post(url, json={**row, "id":save["id"], "version":save["version"], "quote":HIGH})
    assert web.post(locate, json=dict(params, page=2, trace=token)).status_code == 409
    value = dict(params, template_id="seer", template_version=1, field_id="n", value="1",
                 source="pdf", paper_id=pid, page=2, quote=REFERENCE, version=0, confirm=True)
    result = web.post("/api/medical-extract/confirm", json=value)
    assert result.status_code == 200
    vid = registry.one("SELECT id FROM medical_extract_values")[0]
    assert f"trace=x{vid}" in web.get(f"/medical-extract?ids={pid}").text
    loc = web.post(locate, json=dict(params, page=2, trace=f"x{vid}")).json()
    assert loc["section"] == "references" and "参考文献" in loc["warning"]
    assert web.post(locate, json=dict(params, page=1, trace=f"x{vid}")).status_code == 409
    assert not mock.calls


def test_duplicate_quote_and_rotated_multiline(tmp_path):
    pdf = make_pdf(tmp_path / "duplicate.pdf", ["Results\n" + LOW + "\n" + LOW, "Introduction\n" + HIGH,
                   "Results\nSurvival after surgery\nwas higher, P < 0.05.\nReferences", REFERENCE])
    with pytest.raises(ValueError):
        trace._highlight(pdf, 1, LOW, "")
    with pytest.raises(ValueError):
        trace._highlight(pdf, 1, HIGH, "")
    assert len(trace._highlight(pdf, 3, LOW, "")["rects"]) == 2
    assert trace._highlight(pdf, 4, REFERENCE, "")["section"] == "references"
    assert trace.warning("results", CLAIM) and not trace.warning("results", LOW)
    with pymupdf.open(pdf) as doc:
        doc[1].set_rotation(90)
        doc.save(tmp_path / "rotated.pdf")
    target = tmp_path / "rotated.pdf"
    hit = trace._highlight(target, 2, HIGH, "")
    assert hit["section"] == "intro" and hit["warning"]
    with pymupdf.open(target) as doc:
        assert hit["rects"][0] == pytest.approx(list(doc[1].search_for(HIGH)[0] * doc[1].rotation_matrix), abs=.01)


def test_entry_continued_on_next_page_and_adjacent_markers():
    pages = ["Introduction\nPatients had surgery. [1] Recurrence was rare [2].\nReferences\n1. Smith. Study.",
             "10.1234/source\n[2] Yu. Other study. PMID: 321"]
    claims, refs, partial = trace._parse(pages)
    assert not partial and [r["numbers"] for r in claims] == [[1], [2]]
    assert [r["part"].text for r in claims] == ["Patients had surgery. [1]", "Recurrence was rare [2]."]
    assert [r.page for r in refs[1][0]] == [1, 2]
    assert "10.1234/source" in refs[1][0][1].text
    for entry in refs.values():
        for part in entry[0]:
            text = " ".join(pages[part.page - 1].split())
            assert text[part.pos:part.pos + len(part.text)] == part.text


def test_no_heading_or_structured_abstract_does_not_supply_results():
    hits = trace._passages(["Abstract\nBackground: " + LOW + "\nMethods: " + LOW + "\nResults: " + LOW +
                            "\nConclusions: " + HIGH + "\n1. Yu. " + LOW + " 10.1234/source"], CLAIM)
    assert hits and all(p.section == "abstract" for p in hits)
    assert not trace._passages(["Results\n1. Yu. " + LOW + " 10.1234/source"], CLAIM)
    claims, refs, _ = trace._parse(["Results\n中文研究［1，3–4］。\n参考文献：1. Smith. 10.2222/a"])
    assert [r["numbers"] for r in claims] == [[1, 3, 4]]
    assert refs[1][0][0].text == "1. Smith. 10.2222/a"


def test_scanned_missing_and_unreadable_files(config, registry, tmp_path):
    pid = add(registry, tmp_path / "scan.pdf", [""], "Scan only")
    view = trace.review(registry, config, pid)
    assert view["partial"] and not view["claims"] and view["warning"]
    (tmp_path / "scan.pdf").write_bytes(b"broken")
    assert trace.review(registry, config, pid)["warning"] == trace.UNREADABLE
    (tmp_path / "scan.pdf").unlink()
    assert trace.review(registry, config, pid)["warning"] and not trace.review(registry, config, pid)["claims"]
