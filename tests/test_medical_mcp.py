"""Exercise local medical scopes over the actual MCP transport."""
import asyncio
import json

from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from papermap.web import mcp_api
from papermap.web.app import create_app

from .test_mcp_api import BASE, call, local_http
from .test_medical_brief import paper
from .test_medical_triage import lenses  # noqa: F401
from .test_pipeline import make_pipeline
from .test_web import _token


def test_separate_consent(config, registry):
    pipe, _ = make_pipeline(config, registry)
    token = mcp_api.rotate_token(registry)
    url = "/api/extensions/medical-mcp-token/"
    with TestClient(create_app(config, registry, pipe), base_url=BASE, client=("127.0.0.1", 53211)) as c:
        assert c.post(url+"rotate", json={}).status_code == 403
        body = {"csrf": _token(c)}
        assert c.post(url+"rotate", json=body, headers={"Origin": "https://example.org"}).status_code == 403
        assert "TAIONIS_MEDICAL_MCP_TOKEN" in c.get("/settings?section=extensions").text
        res = c.post(url+"rotate", json=body)
        assert res.headers["cache-control"] == "no-store"
        key = res.json()["token"]
        assert key.startswith("pm_med_") and key != token
        assert key not in c.post("/api/extensions/list", json=body).text
        assert c.post(url+"revoke", json=body).is_success
        assert c.post("/mcp", headers={"Authorization": "Bearer "+key}).status_code == 401
        assert mcp_api.token_enabled(registry)


def test_scope_and_readonly(config, registry, lenses):
    from papermap.web import medical_mcp
    pid = paper(registry)
    original = mcp_api.rotate_token(registry)
    token = medical_mcp.rotate_token(registry)
    async def check():
        async with local_http(config, registry) as http:
            # App startup initializes other subsystems. Measure the MCP calls only.
            snapshot = list(registry.conn.iterdump())
            for bearer in (original, token):
                http.headers["Authorization"] = "Bearer " + bearer
                async with streamable_http_client(BASE+"/mcp", http_client=http) as (r,w,_):
                    async with ClientSession(r,w) as s:
                        info = await s.initialize()
                        tools = (await s.list_tools()).tools
                        names = {t.name for t in tools}
                        assert all(t.annotations.readOnlyHint for t in tools)
                        if bearer == original:
                            assert "medical_overview" not in names and "list_papers" in names
                            continue
                        assert info.serverInfo.name == "Taionis Medical"
                        assert names == {"medical_overview","medical_screening_queue","medical_triage_queue",
                                         "medical_evidence_matrix","medical_extract_templates","medical_extracted_fields",
                                         "medical_brief"}
                        data = await call(s, "medical_overview")
                        assert data["lenses"][0]["missing"] == 1
                        assert data["lenses"][1]["missing"] == 6
                        assert data["lenses"][0]["url"].startswith(BASE)
                        a = lenses[0]["id"]
                        review = await call(s, "medical_screening_queue", lens_id=a, tab="all")
                        assert review["counts"]["all"] == 6
                        triage = await call(s, "medical_triage_queue", lens_id=a, source="library")
                        assert triage["items"][0]["id"] == pid
                        assert (await call(s, "medical_evidence_matrix", paper_ids=[pid]))["papers"][0]["results"] == []
                        assert (await call(s, "medical_extract_templates"))["templates"]
                        fields = await call(s,"medical_extracted_fields",paper_ids=[pid])
                        assert fields["counts"]["empty"] > 0
                        summary = await call(s, "medical_brief", period="2024-Q2")
                        assert summary["start"] == "2024-04-01" and summary["end"] == "2024-06-30"
                        for res in (data,review,triage,fields,summary):
                            clean = json.dumps(res)
                            assert bearer not in clean and "config.yaml" not in clean and "revision" not in clean
                        assert (await s.call_tool("medical_extracted_fields",{"paper_ids":[pid]*20})).isError
                        assert (await s.call_tool("medical_brief",{"period":"2024-Q5"})).isError
                        assert (await s.call_tool("medical_screening_queue",{"lens_id":99999})).isError
            assert snapshot == list(registry.conn.iterdump())
    asyncio.run(check())
