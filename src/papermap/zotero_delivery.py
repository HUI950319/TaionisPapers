"""Explicit, metadata-only delivery to Zotero Desktop's selected personal collection."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
import unicodedata

import httpx

from . import doi, paper_meta
from .i18n import L

LIMIT = 32
API = "/api/users/0"
OFFLINE = L("请启动 Zotero 桌面端，并启用本地 API。")
TIMEOUT = L("Zotero 本地查询超时，请等文库空闲后重新预览。")
TARGET = L("请在 Zotero 个人文库中选中一个可写且路径唯一的分类。")
STALE = L("预览已失效，或题录、分类、查重结果已改变。请重新预览。")
INVALID = L("题录不完整或包含本地路径，请先检查论文元数据。")
STATES = {
    "new": L("待新增"), "exists": L("文库已有，跳过"), "batch": L("本批重复，跳过"),
    "conflict": L("标识符冲突，跳过"), "saved": L("已回读并核对分类"),
    "uncertain": L("写入结果待核实，请在 Zotero 中检查，勿重复发送。"),
    "misfiled": L("找到题录，但目标分类不符，请手动核查。"),
}
# Only unresolved writes need a local guard. A lost HTTP response must never
# make the next preview look like permission to create the same item again.
PENDING = """
CREATE TABLE IF NOT EXISTS zotero_delivery_pending (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    doi TEXT, pmid TEXT, title_key TEXT NOT NULL
);
"""


class Problem(ValueError):
    pass


def _client():
    return httpx.Client(base_url="http://127.0.0.1:23119", trust_env=False, follow_redirects=False, timeout=12,
                        headers={"Zotero-API-Version": "3", "X-Zotero-Connector-API-Version": "3.1"})


def _text(value):
    if not isinstance(value, (str, int, type(None))):
        raise Problem(INVALID)
    text = " ".join(str(value or "").split())
    if re.search(r"(?i)file:/{1,3}|\b[a-z]:[\\/]|\\\\|(?:^|\s)(?:~|\.{1,2})?/[^/\s]+/|\.pdf$", text):
        raise Problem(INVALID)
    return text


def _title(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value or "").casefold() if c.isalnum())


def _item(row):
    """Whitelist citation fields. Never forward raw metadata, file locations or notes."""
    values = paper_meta.values(row)
    meta = json.loads(row["meta_json"] or "{}")
    kind = {"book": "book", "book-chapter": "bookSection", "proceedings-article": "conferencePaper",
            "posted-content": "preprint", "dissertation": "thesis", "other": "document"}.get(values["type"], "journalArticle")
    item = {"itemType": kind, "title": _text(values["title"]), "creators": []}
    if not _title(item["title"]):
        raise Problem(INVALID)
    for author in meta.get("authors") or json.loads(row["authors_json"] or "[]"):
        if not isinstance(author, dict) or not author.get("family"):
            name = author.get("name") if isinstance(author, dict) else author
            if name:
                item["creators"].append({"creatorType": "author", "lastName": _text(name), "fieldMode": 1})
        else:
            item["creators"].append({"creatorType": "author", "lastName": _text(author["family"]),
                                     "firstName": _text(author.get("given"))})
    fields = {"date": values["year"], "DOI": doi.normalize(values["doi"])}
    if kind == "journalArticle":
        fields.update(publicationTitle=values["journal"], volume=meta.get("volume"),
                      issue=meta.get("issue"), pages=meta.get("page"))
    if (values["doi"] and not fields["DOI"]) or (values["pmid"] and not re.fullmatch(r"[0-9]+", values["pmid"])):
        raise Problem(INVALID)
    if values["pmid"]:
        fields["extra"] = "PMID: " + values["pmid"]
    item.update({k: _text(v) for k, v in fields.items() if v})
    return item


def papers(registry, ids):
    if (not isinstance(ids, list) or not 1 <= len(ids) <= LIMIT
            or any(type(pid) is not int or not 0 < pid < 2**63 for pid in ids) or len(set(ids)) != len(ids)):
        raise Problem("请选择 1 至 32 篇论文。")
    rows = registry.query("SELECT id, title, year, journal, authors_json, doi, meta_json, NULL AS abstract FROM papers "
                          f"WHERE status!='ignored' AND id IN ({','.join('?' * len(ids))})", tuple(ids))
    if len(rows) != len(ids):
        raise Problem(STALE)
    try:
        by_id = {r["id"]: _item(r) for r in rows}
    except (TypeError, ValueError, AttributeError):
        raise Problem(INVALID) from None
    return {pid: by_id[pid] for pid in ids}


def _json(response):
    if response.status_code != 200:
        raise Problem(OFFLINE)
    try:
        return response.json()
    except ValueError:
        raise Problem(OFFLINE) from None


def _pages(client, resource, **params):
    # Large libraries can take longer than 12 seconds to search by title.
    # Keep the short connection and Connector write timeouts.
    timeout = httpx.Timeout(12, read=60) if resource == "/items/top" else client.timeout
    start = 0
    while True:
        r = client.get(API + resource, params={**params, "limit": 500, "start": start}, timeout=timeout)
        rows = _json(r)
        total = r.headers.get("Total-Results", "")
        if not isinstance(rows, list) or not total.isdigit() or (not rows and start < int(total)):
            raise Problem(OFFLINE)
        if not start:
            expected = (total, r.headers.get("Last-Modified-Version"))
        if expected != (total, r.headers.get("Last-Modified-Version")) or start + len(rows) > int(total):
            raise Problem(STALE)
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("key"), str)
                    or not row["key"] or not isinstance(row.get("data"), dict)):
                raise Problem(OFFLINE)
            yield row["key"], row["data"]
        start += len(rows)
        if start == int(total):
            return


def _selected(client):
    # Connector collection IDs are local integers, not the API's 8-character keys.
    data = _json(client.post("/connector/getSelectedCollection", json={}))
    if (not isinstance(data, dict) or data.get("libraryID") != 1 or data.get("libraryEditable") is not True
            or data.get("editable") is not True or type(data.get("id")) is not int
            or not isinstance(data.get("targets"), list)):
        raise Problem(TARGET)
    path = []
    for node in data["targets"]:
        if (not isinstance(node, dict) or type(node.get("level")) is not int or not 0 <= node["level"] <= len(path)
                or not isinstance(node.get("name"), str) or not isinstance(node.get("id"), str)):
            raise Problem(TARGET)
        level = node["level"]
        path[level:] = [node]
        if node["id"] == f"C{data['id']}":
            if path[0]["id"] == "L1" and node["name"] == data.get("name"):
                return data["id"], [n["name"] for n in path]
            break
    raise Problem(TARGET)


def _target(client):
    ping = client.get("/connector/ping")
    if ping.status_code != 200 or "Zotero is running" not in ping.text:
        raise Problem(OFFLINE)
    # A successful local API read is also required before any Connector write.
    collections = dict(_pages(client, "/collections"))
    cid, path = _selected(client)
    parent = None
    for name in path[1:]:
        matches = [key for key, data in collections.items()
                   if data.get("name") == name and (data.get("parentCollection") or None) == parent]
        if len(matches) != 1:
            raise Problem(TARGET)
        parent = matches[0]
    if not parent:
        raise Problem(TARGET)
    return {"id": cid, "path": path, "key": parent}


def _identity(item):
    extra = str(item.get("extra") or "")
    fallback = re.search(r"(?im)^DOI:[ \t]*(\S+)", extra)
    pmid = re.search(r"(?im)^PMID:[ \t]*(\d+)\b", extra)
    return (doi.normalize(str(item.get("DOI") or (fallback[1] if fallback else ""))) or "",
            str(item.get("PMID") or item.get("pmid") or (pmid[1] if pmid else "")),
            _title(str(item.get("title") or "")))


def _match(a, b):
    for field, x, y in zip(("DOI", "PMID", "title"), a, b):
        if x and x == y:
            return field
    return ""


def _lookup(client, item):
    identity = _identity(item)
    # Search identifiers in all metadata fields, including Extra, and allow
    # punctuation/spacing differences in titles. Always verify candidates locally.
    words = sorted(re.findall(r"[^\W_]+", item["title"]), key=len, reverse=True)
    queries = [(x, "fields") for x in identity[:2] if x]
    queries.append((" ".join(words[:3]), "titleCreatorYear"))
    found = {}
    for query, mode in queries:
        for key, data in _pages(client, "/items/top", q=query, qmode=mode,
                                itemType=["-note", "-attachment", "-annotation"]):
            if data.get("itemType") in ("note", "attachment", "annotation"):
                continue
            other = _identity(data)
            reason = _match(identity, other)
            if reason:
                found[key] = (reason, other, data.get("collections", []))
    return found


def _plan(client, registry, items):
    target = _target(client)
    pending = registry.query("SELECT paper_id, doi, pmid, title_key FROM zotero_delivery_pending")
    rows, seen = [], []
    for pid, item in items.items():
        identity = _identity(item)
        state, reason, key = "new", "", ""
        matches = _lookup(client, item)
        if matches:
            key, (reason, other, _) = next(iter(matches.items()))
            conflict = any(x and y and x != y for x, y in zip(identity[:2], other[:2]))
            state = "conflict" if conflict or len(matches) > 1 else "exists"
        elif any(pid == r["paper_id"] or _match(identity, (r["doi"], r["pmid"], r["title_key"])) for r in pending):
            state = "uncertain"
        elif any(_match(identity, old) for old in seen):
            state = "batch"
        seen.append(identity)
        rows.append({"id": pid, "state": state, "reason": reason, "key": key, "item": item})
    return {"target": target, "rows": rows}


class Delivery:
    """Preview tickets are single-use, short-lived and bound to server-side metadata."""

    def __init__(self, registry):
        self.registry = registry
        self.lock = threading.Lock()
        self.previews = {}

    def preview(self, ids):
        with self.lock, _client() as client:
            self.registry.ensure_schema(PENDING)
            plan = _plan(client, self.registry, papers(self.registry, ids))
            token = ""
            if any(r["state"] == "new" for r in plan["rows"]):
                token = secrets.token_urlsafe(32)
                if len(self.previews) >= 32:
                    self.previews.pop(next(iter(self.previews)))
                self.previews[token] = time.monotonic() + 600, ids, plan
            return {**plan, "token": token}

    def confirm(self, ids, token, confirmed):
        with self.lock:
            if confirmed is not True or not isinstance(token, str):
                raise Problem(STALE)
            prior = self.previews.pop(token, None)
            if not prior or prior[0] < time.monotonic() or ids != prior[1]:
                raise Problem(STALE)
            with _client() as client:
                items = papers(self.registry, ids)
                if items != {r["id"]: r["item"] for r in prior[2]["rows"]}:
                    raise Problem(STALE)
                plan = _plan(client, self.registry, items)
                target = plan["target"]
                if plan != prior[2] or _selected(client) != (target["id"], target["path"]):
                    raise Problem(STALE)
                new = [r for r in plan["rows"] if r["state"] == "new"]
                with self.registry.transaction() as db:
                    if papers(self.registry, ids) != items:
                        raise Problem(STALE)
                    for row in new:
                        reserved = db.execute("INSERT OR IGNORE INTO zotero_delivery_pending VALUES (?,?,?,?)",
                                              (row["id"], *_identity(row["item"])))
                        if not reserved.rowcount:
                            raise Problem(STALE)
                payload = {"sessionID": secrets.token_hex(16),
                           "items": [dict(row["item"], id=i) for i, row in enumerate(new, 1)]}
                try:
                    client.post("/connector/saveItems", json=payload)
                except httpx.HTTPError:
                    pass  # A timeout might follow a successful write. Never resend.
                for row in new:
                    row["state"] = "uncertain"
                    try:
                        matches = _lookup(client, row["item"])
                    except (httpx.HTTPError, Problem):
                        continue
                    if len(matches) != 1:
                        continue
                    key, (_, actual, collections) = next(iter(matches.items()))
                    if any(x and x != y for x, y in zip(_identity(row["item"]), actual)):
                        continue
                    row["key"] = key
                    if not isinstance(collections, list) or target["key"] not in collections:
                        row["state"] = "misfiled"
                        continue
                    row["state"] = "saved"
                    self.registry.execute("DELETE FROM zotero_delivery_pending WHERE paper_id=?", (row["id"],))
                return plan
