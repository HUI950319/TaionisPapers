import csv
import io

import httpx
import pytest

from papermap import pmc_exhibits as pmc

DOI = "10.1234/demo.2024.001"
VERSION = "PMC444.2"
XML = f"""<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
<article-id pub-id-type="doi">{DOI}</article-id>
<article-id pub-id-type="pmcid-ver">{VERSION}</article-id></article-meta></front>
<body><fig><label>Figure 1</label><caption>Survival.</caption><graphic xlink:href="g1.jpg"/></fig>
<table-wrap><label>Table 1</label><caption>Regression</caption>
<table><thead><tr><th rowspan="2">Arm</th><th colspan="2">Adjusted</th></tr>
<tr><th>HR</th><th>P</th></tr></thead><tbody>
<tr><td>=1+2</td><td>1.0</td><td>&lt;0.01</td></tr>
<tr><td colspan="3">Notes</td></tr></tbody></table>
<table-wrap-foot>Source</table-wrap-foot></table-wrap></body></article>""".encode()


def test_match_metadata_and_expand_headers():
    data = pmc.parse(XML, DOI, VERSION, {"g1.jpg"})
    assert data["figures"][0]["file"] == "g1.jpg"
    table, = data["tables"]
    assert table["rows"] == [["Arm", "Adjusted", "Adjusted"], ["Arm", "HR", "P"],
                             ["=1+2", "1.0", "<0.01"], ["Notes", "", ""]]
    assert table["foot"] == "Source"
    rows = list(csv.reader(io.StringIO(pmc.csv_bytes(table["rows"]).decode("utf-8-sig"))))
    assert rows[2] == ["'=1+2", "1.0", "<0.01"]


def test_fail_closed_on_wrong_paper_bad_graphic_or_invalid_spans():
    for replacement in (XML.replace(DOI.encode(), b"10.1/other"), XML.replace(b"444.2", b"444.3"),
                        b'<!ENTITY x "x">' + XML):
        with pytest.raises(ValueError):
            pmc.parse(replacement, DOI, VERSION, set())
    unsafe = XML.replace(b'g1.jpg', b'../g1.jpg').replace(b'colspan="2"', b'colspan="90000"')
    data = pmc.parse(unsafe, DOI, VERSION, {"../g1.jpg"})
    assert not data["figures"][0]["file"]
    assert not data["tables"][0]["rows"]


def test_only_resolved_pmc_version_is_used():
    def mock(req):
        if "idconv" in req.url.path:
            return httpx.Response(200, json={"records":[{"doi": DOI, "pmcid":"PMC444"}]})
        if req.url.path == "/":
            keys = ["PMC444.1/PMC444.1.xml", "PMC444.2/PMC444.2.xml", "PMC444.1/g1.jpg"]
            return httpx.Response(200, text="<ListBucketResult>" + "".join(f"<Key>{k}</Key>" for k in keys) + "</ListBucketResult>")
        assert req.url.path == "/PMC444.2/PMC444.2.xml"
        return httpx.Response(200, content=XML)
    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        data = pmc.fetch(DOI, client)
    assert data["version"] == VERSION and not data["figures"][0]["file"]


def test_opt_in_pmc_and_stale_version(config, registry, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from papermap.web.app import create_app
    from .test_web import _token
    from .test_pipeline import make_pipeline
    from .test_figures import figure_pdf

    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(figure_pdf(tmp_path / "article.pdf"))
    registry.execute("UPDATE papers SET doi=? WHERE id=1", (DOI,))
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    called = []
    def fetch(doi, client):
        called.append(doi)
        return pmc.parse(XML, DOI, VERSION, {"g1.jpg"})
    monkeypatch.setattr(pmc, "fetch", fetch)
    assert "g1.jpg" not in client.get("/tables?paper=1").text
    assert not called
    assert client.post("/api/tables/1/pmc", json={}).status_code == 403
    response = client.post("/api/tables/1/pmc", json={"csrf": _token(client)})
    assert response.json()["ok"] and called == [DOI]
    page = client.get("/tables?paper=1").text
    assert "g1.jpg" in page and "Adjusted" in page and "Source" in page
    url = "/api/tables/1/pmc/0.csv?version="
    assert client.get(url + "PMC444.1").status_code == 409
    assert "Adjusted" in client.get(url + VERSION).text
    registry.execute("UPDATE papers SET doi='10.1234/other' WHERE id=1")
    assert client.get(url + VERSION).status_code == 409
