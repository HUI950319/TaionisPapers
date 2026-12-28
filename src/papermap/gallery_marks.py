"""Personal bookmarks and text annotations, independent of the drawing reference board."""
from __future__ import annotations

import re

from . import medical_gallery as med
from .i18n import L

# Both PDF indexes group continuations by label. A changed crop of the same
# exhibit keeps the user's notes, while another PDF revision cannot inherit them.
SCHEMA = """
CREATE TABLE IF NOT EXISTS gallery_marks (
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    revision TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL,
    favorite INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (paper_id, revision, kind, label)
);
"""
CONFLICT = L("批注已在其他页面修改，请复制当前内容并刷新页面。")
INVALID = L("请检查收藏状态或批注内容，批注最多 4000 字。")


def all_marks(registry):
    registry.ensure_schema(SCHEMA)
    return {(r["paper_id"], r["revision"], r["kind"], r["label"]): r
            for r in registry.query("SELECT * FROM gallery_marks")}


def key(source):
    return source["pid"], source["parts"][0]["crop"]["revision"], source["kind"], source["label"]


def attach(registry, sources):
    marks = all_marks(registry)
    for s in sources:
        s["mark"] = marks.get(key(s))


def update(registry, pipeline, body):
    if ("favorite" in body) == ("note" in body):
        raise med.GalleryError(INVALID)
    if "favorite" in body:
        if type(body["favorite"]) is not bool:
            raise med.GalleryError(INVALID)
    else:
        note = body["note"]
        if (not isinstance(note, str) or len(note) > 4000 or not isinstance(body.get("previous"), str)
                or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", note)):
            raise med.GalleryError(INVALID)
    registry.ensure_schema(SCHEMA)
    refs = [body.get("item")]
    # Warm the PDF digest and ensure index tables exist before the transaction.
    med.resolve(registry, pipeline, refs, minimum=1)
    with registry.transaction() as db:
        source, = med.resolve(registry, pipeline, refs, minimum=1)
        identity = key(source)
        where = " WHERE paper_id=? AND revision=? AND kind=? AND label=?"
        row = db.execute("SELECT favorite,note FROM gallery_marks" + where, identity).fetchone()
        favorite, text = (bool(row["favorite"]), row["note"]) if row else (False, "")
        if "favorite" in body:
            favorite = body["favorite"]
        else:
            if body["previous"] != text:
                raise med.GalleryError(CONFLICT)
            text = note.strip().replace("\r\n", "\n").replace("\r", "\n")
        if favorite or text:
            db.execute("INSERT OR REPLACE INTO gallery_marks (paper_id,revision,kind,label,favorite,note)"
                       " VALUES (?,?,?,?,?,?)", (*identity, favorite, text))
        else:
            db.execute("DELETE FROM gallery_marks" + where, identity)
    return dict(ok=True, favorite=favorite, note=text)
