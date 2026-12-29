"""Exercise the two-step HTTP flow without contacting Zotero or opening a library."""
import json

import httpx
import pytest

from papermap import remote_web, zotero_delivery as zd

from .test_web import _token, client


class Desktop:
    def __init__(self):
        self.requests, self.writes, self.items = [], [], []
        self.ping, self.readable = "Zotero is running", True
        self.save = "ok"
        self.selection = dict(libraryID=1, id=73, name="Study", editable=True, libraryEditable=True, targets=[
            dict(id="L1", name="My Library", level=0), dict(id="C49", name="Oncology", level=1),
            dict(id="C73", name="Study", level=2), dict(id="C82", name="Study", level=1)])
        self.collections = [
            dict(key="STUDY001", data=dict(name="Study", parentCollection=False)),
            dict(key="PARENT01", data=dict(name="Oncology", parentCollection=False)),
            dict(key="STUDY002", data=dict(name="Study", parentCollection="PARENT01"))]

    def request(self, req):
        self.requests.append(req)
        assert str(req.url).startswith("http://127.0.0.1:23119/")
        path = req.url.path
        if path == "/connector/ping":
            return httpx.Response(200, text="<body>" + self.ping + "</body>")
        if path == "/connector/getSelectedCollection":
            assert json.loads(req.content) == {}
            return httpx.Response(200, json=self.selection)
        if path == "/connector/saveItems":
            self.writes.append(json.loads(req.content))
            if self.save != "missing":
                for i, data in enumerate(self.writes[-1]["items"]):
                    target = "STUDY001" if self.save == "elsewhere" else "STUDY002"
                    self.items.append(dict(key=f"REC0000{i}", data=dict(data, collections=[target])))
            if self.save in ("timeout", "missing"):
                raise httpx.ReadTimeout("lost response")
            return httpx.Response(201)
        assert req.method == "GET"
        if not self.readable:
            return httpx.Response(403)
        if path == "/api/users/0/collections":
            records = self.collections
        else:
            assert path == "/api/users/0/items/top"
            q = req.url.params["q"].casefold().split()
            records = [i for i in self.items if all(w in json.dumps(i["data"], ensure_ascii=False).casefold() for w in q)]
        start = int(req.url.params["start"])
        return httpx.Response(200, json=records[start:start + 2], headers={"Total-Results": str(len(records))})


@pytest.fixture
def desktop(monkeypatch):
    desktop = Desktop()
    # Block real HTTP even if the implementation changes which client it uses.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: desktop.request(request))
    return desktop


@pytest.fixture
def app(config, registry, desktop):
    registry.create_paper(title="Study of survival", year=2026, doi="10.1234/demo", journal="J Test",
                          kb_path="private/folder/notes.md", abstract="not for delivery",
                          meta_json={"pmid": "12345678", "authors": [{"given": "Jane", "family": "Doe"}],
                                     "path": "C:/private/secret.pdf", "volume": "5"})
    registry.create_paper(title="Another study", meta_json={"pmid": "23456789"})
    registry.create_paper(title="儿童·护理研究")
    c = client(config, registry)
    return c, {"csrf": _token(c), "ids": [1, 2, 3]}


def test_local_only_no_automatic_calls_and_explicit_consent(app, desktop):
    c, body = app
    page = c.get("/zotero-delivery?ids=1,3")
    assert page.status_code == 200 and "Study of survival" in page.text and "Another study" not in page.text
    assert "Study of survival" not in c.get("/zotero-delivery?q=Another").text
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert c.get("/zotero-delivery", headers=remote).status_code == 403
    for endpoint in ("/api/zotero-delivery/preview", "/api/zotero-delivery/confirm"):
        assert c.post(endpoint, json=body, headers=remote).status_code == 403
        assert c.post(endpoint, json={"ids": [1]}).status_code == 403
    for ids in ([], [True], [1, 1], ["1"], [2**63]):
        assert c.post("/api/zotero-delivery/preview", json={**body, "ids": ids}).status_code == 400
    assert c.post("/api/zotero-delivery/preview", json={**body, "ids": [1, 99]}).status_code == 409
    assert not desktop.requests
    plan = c.post("/api/zotero-delivery/preview", json=body).json()
    assert plan["target"]["key"] == "STUDY002" and plan["token"]
    assert not desktop.writes
    for value in (False, 1, "yes"):
        denied = c.post("/api/zotero-delivery/confirm", json={**body, "token": plan["token"], "confirmed": value})
        assert denied.status_code == 409 and not desktop.writes


def test_metadata_only_readback_and_idempotency(app, desktop, registry):
    c, body = app
    desktop.items.extend([dict(key="MATCH002", data={"extra": "PMID: 23456789", "title": "Unrelated heading"}),
                          dict(key="MATCH003", data={"title": "儿童 护理研究!"})])
    plan = c.post("/api/zotero-delivery/preview", json=body).json()
    assert [x["reason"] for x in plan["rows"]] == ["", "PMID", "title"]
    approval = {**body, "token": plan["token"], "confirmed": True, "items": [{"title": "forged"}]}
    result = c.post("/api/zotero-delivery/confirm", json=approval).json()
    assert [r["state"] for r in result["rows"]] == ["saved", "exists", "exists"]
    assert result["rows"][0]["key"] == "REC00000"
    payload, = desktop.writes
    record, = payload["items"]
    assert record == {"itemType": "journalArticle", "title": "Study of survival", "DOI": "10.1234/demo",
                      "publicationTitle": "J Test", "date": "2026", "extra": "PMID: 12345678",
                      "volume": "5", "id": 1, "creators": [{"creatorType": "author", "firstName": "Jane", "lastName": "Doe"}]}
    assert "private" not in json.dumps(plan) and "not for delivery" not in json.dumps(plan)
    assert c.post("/api/zotero-delivery/confirm", json=approval).status_code == 409
    again = c.post("/api/zotero-delivery/preview", json=body).json()
    assert again["rows"][0]["reason"] == "DOI" and not again["token"]
    assert len(desktop.writes) == 1 and not registry.query("SELECT * FROM zotero_delivery_pending")


@pytest.mark.parametrize("change", ["target", "metadata", "added", "ids", "readonly", "api", "ping", "group", "ambiguous"])
def test_recheck_before_write(app, registry, desktop, change):
    c, body = app
    plan = c.post("/api/zotero-delivery/preview", json=body).json()
    if change == "target":
        desktop.selection.update(id=82)
    elif change == "metadata":
        registry.update_paper(1, title="Changed title")
    elif change == "added":
        desktop.items.append(dict(key="EXISTING", data={"DOI": "https://doi.org/10.1234/DEMO"}))
    elif change == "ids":
        body["ids"] = [3]
    elif change == "readonly":
        desktop.selection.update(editable=False)
    elif change == "group":
        desktop.selection.update(libraryID=2)
    elif change == "ambiguous":
        desktop.collections.append(dict(key="OTHER000", data={"name": "Study", "parentCollection": "PARENT01"}))
    elif change == "api":
        desktop.readable = False
    else:
        desktop.ping = "Not Zotero"
    denied = c.post("/api/zotero-delivery/confirm", json={**body, "token": plan["token"], "confirmed": True})
    assert denied.status_code in (400, 409) and not desktop.writes


@pytest.mark.parametrize("save,expected", [("timeout", "saved"), ("missing", "uncertain"), ("elsewhere", "misfiled")])
def test_timeout_and_wrong_collection_never_trigger_a_repeat(app, registry, desktop, save, expected):
    desktop.save = save
    service = zd.Delivery(registry)
    plan = service.preview([1])
    assert service.confirm([1], plan["token"], True)["rows"][0]["state"] == expected
    assert not zd.Delivery(registry).preview([1])["token"]
    assert len(desktop.writes) == 1


def test_repeated_input_and_conflicts(app, desktop, registry):
    registry.create_paper(title="ANOTHER-study!")
    desktop.items.append(dict(key="OTHER000", data={"DOI": "10.1234/demo", "extra": "PMID: 22222222"}))
    rows = zd.Delivery(registry).preview([1, 2, 4])["rows"]
    assert [r["state"] for r in rows] == ["conflict", "new", "batch"]
    registry.update_paper(2, title="C:/private/secret.pdf")
    with pytest.raises(zd.Problem):
        zd.Delivery(registry).preview([2])


def test_extra_doi_and_an_expired_preview(app, desktop, registry):
    desktop.items.append(dict(key="EXTRA001", data={"extra": "DOI: 10.1234/DEMO", "title": "Alternative"}))
    service = zd.Delivery(registry)
    preview = service.preview([1, 2])
    assert preview["rows"][0]["reason"] == "DOI"
    token = preview["token"]
    service.previews[token] = (0, *service.previews[token][1:])
    with pytest.raises(zd.Problem):
        service.confirm([1, 2], token, True)


def test_slow_library_search_extends_only_read_timeout(app, desktop):
    c, body = app
    body = {**body, "ids": [1]}
    preview = c.post("/api/zotero-delivery/preview", json=body).json()
    assert preview["ok"] and not desktop.writes
    response = c.post("/api/zotero-delivery/confirm",
                      json={**body, "token": preview["token"], "confirmed": True})
    assert response.json()["rows"][0]["state"] == "saved" and len(desktop.writes) == 1
    lookups = [r for r in desktop.requests if r.url.path.endswith("/items/top")]
    assert {r.url.params["qmode"] for r in lookups} == {"fields", "titleCreatorYear"}
    for request in desktop.requests:
        limits = request.extensions["timeout"]
        assert limits["read"] == (60 if request in lookups else 12)
        assert limits["connect"] == limits["write"] == 12


def test_lookup_timeout_reports_slow_query_and_blocks_delivery(app, desktop, monkeypatch):
    c, body = app
    body = {**body, "ids": [1]}
    preview = c.post("/api/zotero-delivery/preview", json=body).json()
    original = desktop.request

    def slow_title(request):
        if request.url.params.get("qmode") == "titleCreatorYear":
            raise httpx.ReadTimeout("slow search")
        return original(request)

    monkeypatch.setattr(desktop, "request", slow_title)
    for path, data in [("preview", body), ("confirm", {**body, "token": preview["token"], "confirmed": True})]:
        response = c.post("/api/zotero-delivery/" + path, json=data)
        assert response.status_code == 504 and "超时" in response.json()["message"]
        assert "token" not in response.json() and not desktop.writes
    assert not desktop.writes
