"""Figure gallery (CLAUDE.md §15.9): figures located by their legends, cropped
from the page render (works for vector figures too), explained by a vision model."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

import pymupdf

from .config import Config
from . import exhibit_review as review, exhibit_settings, pdf_tasks
from .evidence import document_revision
from .i18n import L
from .llm import LLMClient
from .pdf_import import staged_file
from .registry import Registry, now_iso

from .pdf_exhibits import extract, find

INDEX_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_exhibits (
    paper_id INTEGER PRIMARY KEY, revision TEXT NOT NULL, version INTEGER NOT NULL, tables_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS figures (
    id INTEGER PRIMARY KEY, paper_id INTEGER NOT NULL, label TEXT NOT NULL, page INTEGER NOT NULL,
    x0 REAL, y0 REAL, x1 REAL, y1 REAL, legend TEXT, explanation TEXT, model TEXT, created_at TEXT,
    UNIQUE (paper_id, label)
);
CREATE TABLE IF NOT EXISTS figure_crops (
 paper_id INTEGER, revision TEXT, label TEXT, page INTEGER, x0 REAL,y0 REAL,x1 REAL,y1 REAL,
 PRIMARY KEY(paper_id,revision,label)
);
CREATE TABLE IF NOT EXISTS figures_state (paper_id INTEGER PRIMARY KEY, signature TEXT);
-- The user's drawing references. Keyed by paper and figure label, so a new PDF version keeps them.
CREATE TABLE IF NOT EXISTS figure_refs (
    paper_id INTEGER NOT NULL, label TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (paper_id, label)
);
-- Plot types the user added (on=1) or removed (on=0) where the legend words got it wrong.
CREATE TABLE IF NOT EXISTS figure_type_edits (
    paper_id INTEGER NOT NULL, label TEXT NOT NULL, kind TEXT NOT NULL, on_ INTEGER NOT NULL,
    PRIMARY KEY (paper_id, label, kind)
);
CREATE TABLE IF NOT EXISTS figure_history (
    id INTEGER PRIMARY KEY, paper_id INTEGER NOT NULL, revision TEXT NOT NULL, label TEXT NOT NULL,
    explanation TEXT, model TEXT, UNIQUE(paper_id, revision, label)
);
CREATE TABLE IF NOT EXISTS medical_figure_readings (
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE, figure_id INTEGER NOT NULL,
    source_key TEXT NOT NULL, explanation TEXT NOT NULL, model TEXT, PRIMARY KEY (paper_id, figure_id)
);
"""


def ensure_schema(registry: Registry) -> None:
    from . import gallery_marks
    registry.ensure_schema(SCHEMA)
    registry.ensure_schema(gallery_marks.SCHEMA)
    registry.ensure_schema(review.SCHEMA)


# Plot types named in figure legends, for filtering the gallery when looking for drawing references.
# Matched on the legend text only (free, no model); a figure can show several types.
FIGURE_TYPES: list[tuple[str, object, re.Pattern]] = [
    (k, L(lbl), re.compile(rx, re.I)) for k, lbl, rx in [
        ("embedding", "UMAP / t-SNE", r"\b(u-?map|t-?sne|tsne|force-directed|phate)\b"),
        ("spatial", "空间分布图", r"\bspatial(ly)?\b|visium|xenium|cosmx|stereo-seq|merfish|slide-seq|\bniche"),
        ("heatmap", "热图", r"heat\s?-?maps?|clustermap|correlation matri"),
        ("dotplot", "气泡 / 点图", r"\bdot\s?-?plots?|bubble\s?(plot|chart)"),
        ("violin", "小提琴 / 箱线图", r"violin|box\s?-?(plots?|and-whisker)|boxplots?|whiskers"),
        ("bar", "柱状图", r"\bbar\s?(plots?|graphs?|charts?)|histograms?"),
        ("volcano", "火山图", r"volcano|ma\s?-?plot"),
        ("enrichment", "通路 / 富集", r"enrichment|\bgsea\b|gene ontology|\bgo terms?|kegg|reactome|hallmark|pathway"),
        ("survival", "生存曲线", r"kaplan|survival (?:curve|plot|probabilit)"),
        ("forest", "森林图", r"forest[\s-]*plot"),
        ("roc", "ROC / 校准", r"\broc\b|\bauc\b|receiver operating|calibration curve|decision curve|nomogram"),
        ("trajectory", "轨迹 / 拟时序", r"trajector|pseudotime|pseudo-time|rna velocity|monocle|lineage"),
        ("network", "网络 / 细胞通讯", r"\bnetwork|ligand|receptor pair|cell-cell (communication|interaction)|cellchat|cellphonedb|circos|chord"),
        ("sankey", "桑基 / 冲积图", r"sankey|alluvial|river plot"),
        ("composition", "细胞比例", r"proportion|composition|abundance|fraction of cells|stacked bar"),
        ("staining", "染色 / 显微图像", r"immunohisto|\bihc\b|immunofluoresc|\bif\b staining|h&e|haematoxylin|hematoxylin|microscop|"
                                       r"confocal|staining|stained|scale bars?|\bimc\b|codex|multiplex(ed)? imag"),
        ("blot", "Western / 凝胶", r"western blot|immunoblot|\bgel\b|\bblots?\b"),
        ("flow", "流式", r"flow cytometr|\bfacs\b|gating"),
        ("schematic", "示意图 / 流程图", r"schemati|overview of (the|our)|workflow|study design|graphical|illustrat|diagram|cartoon|model of"),
        ("genome", "基因组轨道 / 曼哈顿", r"manhattan|locuszoom|genome browser|coverage track|\bigv\b|chromatin accessib|atac-seq track"),
    ]
]


def figure_types(legend: str | None) -> list[str]:
    return list(_types(legend or ""))


@lru_cache(maxsize=8192)
def _types(text: str) -> tuple[str, ...]:
    return tuple(k for k, label, rx in FIGURE_TYPES if rx.search(text)
                 or (k in {"forest", "survival"} and label in text))


TYPE_KEYS = {k for k, _, _ in FIGURE_TYPES}
MAX_NOTE = 2000


def type_edits(registry: Registry) -> dict[tuple[int, str], dict[str, bool]]:
    ensure_schema(registry)
    out: dict[tuple[int, str], dict[str, bool]] = {}
    for r in registry.query("SELECT paper_id, label, kind, on_ FROM figure_type_edits"):
        out.setdefault((r["paper_id"], r["label"]), {})[r["kind"]] = bool(r["on_"])
    return out


def effective_types(legend: str | None, edits: dict[str, bool] | None) -> list[str]:
    """Types from the legend words, corrected by the user's own additions and removals."""
    auto = figure_types(legend)
    edits = edits or {}
    return [k for k, _, _ in FIGURE_TYPES if edits.get(k, k in auto)]


def set_type(registry: Registry, paper_id: int, label: str, kind: str, on: bool, legend: str | None) -> list[str]:
    if kind not in TYPE_KEYS:
        raise ValueError("未知的图型")
    ensure_schema(registry)
    if on == (kind in figure_types(legend)):  # back to what the legend says: no edit needed
        registry.execute("DELETE FROM figure_type_edits WHERE paper_id=? AND label=? AND kind=?", (paper_id, label, kind))
    else:
        registry.execute("INSERT OR REPLACE INTO figure_type_edits VALUES (?,?,?,?)", (paper_id, label, kind, int(on)))
    return effective_types(legend, type_edits(registry).get((paper_id, label)))


def refs(registry: Registry) -> dict[tuple[int, str], str]:
    """(paper_id, label) -> note of every figure the user kept as a reference."""
    ensure_schema(registry)
    return {(r["paper_id"], r["label"]): r["note"] for r in registry.query("SELECT paper_id, label, note FROM figure_refs")}


def set_ref(registry: Registry, paper_id: int, label: str, on: bool, note: str | None = None) -> None:
    ensure_schema(registry)
    if not on:
        registry.execute("DELETE FROM figure_refs WHERE paper_id=? AND label=?", (paper_id, label))
        return
    note = (note or "").strip()[:MAX_NOTE] if note is not None else None
    now = now_iso()
    registry.execute("INSERT INTO figure_refs(paper_id, label, note, created_at, updated_at) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(paper_id, label) DO UPDATE SET note=COALESCE(?, note), updated_at=?",
                     (paper_id, label, note or "", now, now, note, now))


FIGURE_ROWS = "SELECT f.*, s.signature AS revision FROM figures f JOIN figures_state s ON s.paper_id=f.paper_id"
READING_ROWS = ("SELECT f.*, m.source_key AS medical_key, m.explanation AS medical_reading "
                f"FROM ({FIGURE_ROWS}) f LEFT JOIN medical_figure_readings m "
                "ON m.paper_id=f.paper_id AND m.figure_id=f.id")
STALE_FIGURE = "图表已更新，请刷新页面后重新打开。"


_CURRENT = ("SELECT 1 FROM paper_exhibits e JOIN figures_state s ON s.paper_id=e.paper_id "
            "WHERE e.paper_id=? AND e.revision=? AND e.version=? AND s.signature=e.revision")


def sync(registry: Registry, paper_id: int, pdf: Path, *, revision: str | None = None, force: bool = False) -> int:
    ensure_schema(registry)
    revision = revision or document_revision(pdf)
    state = registry.one("SELECT signature FROM figures_state WHERE paper_id=?", (paper_id,))
    key = (paper_id, revision, INDEX_VERSION)
    if not force and registry.one(_CURRENT, key):
        return 0

    # Older libraries stored size and mtime. Upgrade a matching index in place so
    # its figure IDs and saved explanations survive the first visit after updating.
    stat = pdf.stat()
    if not force and state and state["signature"] == f"{stat.st_size}:{stat.st_mtime}":
        sources = registry.query("SELECT sha256 FROM files WHERE paper_id=? AND size=? AND mtime=?",
                                 (paper_id, stat.st_size, stat.st_mtime))
        if not sources or any(row["sha256"] == revision for row in sources):
            updated = registry.execute("UPDATE figures_state SET signature=? WHERE paper_id=? AND signature=?",
                                       (revision, paper_id, state["signature"]))
            if updated.rowcount and registry.one(_CURRENT, key):
                return 0

    opts = exhibit_settings.load(registry)
    args = {k: opts[k] for k in ("engine", "language") if opts[k] != exhibit_settings.DEFAULT[k]}
    detected = pdf_tasks.run(extract, pdf, **args)
    return publish(registry, paper_id, pdf, revision, detected, force=force)


def publish(registry, paper_id, pdf, revision, detected, *, force=True, expected=None, correction=None):
    key = (paper_id, revision, INDEX_VERSION)
    if document_revision(pdf) != revision:  # warm any cold digest before taking the write lock
        raise ValueError(STALE_FIGURE)
    with registry.transaction() as db:
        if document_revision(pdf) != revision:
            raise ValueError(STALE_FIGURE)
        if not force and db.execute(_CURRENT, key).fetchone():
            return 0
        before = review.existing(db, paper_id, revision)
        if expected is not None and review.digest(before) != expected:
            raise ValueError(STALE_FIGURE)
        if correction:
            review.override(db, paper_id, revision, *correction)
        figs, tables = review.merge(db, paper_id, revision, detected, before)
        prior = {item["label"]: item for item in before[0]}
        # A paper can switch between PDFs. Keep its IDs and explanations tied
        # to the version that produced them, including when the reader switches back.
        db.execute("INSERT OR REPLACE INTO figure_history(id,paper_id,revision,label,explanation,model) "
                   "SELECT f.id,f.paper_id,s.signature,f.label,f.explanation,f.model FROM figures f "
                   "JOIN figures_state s ON s.paper_id=f.paper_id WHERE f.paper_id=?", (paper_id,))
        last_id = db.execute("SELECT MAX(COALESCE((SELECT MAX(id) FROM figures),0), "
                             "COALESCE((SELECT MAX(id) FROM figure_history),0))").fetchone()[0]
        previous = {r["label"]: r for r in db.execute("SELECT * FROM figure_history WHERE paper_id=? AND revision=?",
                                                      (paper_id, revision))}
        db.execute("DELETE FROM figures WHERE paper_id=?", (paper_id,))
        for f in figs:
            old = previous.get(f["label"])
            if old is None:
                last_id += 1
            prev = prior.get(f["label"])
            changed = prev and (prev["page"] != f["page"] or prev["rect"] != list(f["rect"]))
            db.execute("INSERT INTO figures(id,paper_id,label,page,x0,y0,x1,y1,legend,explanation,model,created_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (old["id"] if old else last_id, paper_id, f["label"], f["page"], *f["rect"], f["legend"],
                        old["explanation"] if old and not changed else None,
                        old["model"] if old and not changed else None, now_iso()))
        db.execute("INSERT OR REPLACE INTO figures_state VALUES (?,?)", (paper_id, revision))
        db.execute("INSERT OR REPLACE INTO paper_exhibits VALUES (?,?,?,?)",
                   (*key, json.dumps(tables, ensure_ascii=False)))
    return len(figs)


def image(pdf: Path, fig, cache_dir: Path, scale: float = 2.0) -> Path:
    revision = fig["revision"]
    if document_revision(pdf) != revision:
        raise ValueError(STALE_FIGURE)
    bounds = tuple(fig[k] for k in ("page", "x0", "y0", "x1", "y1"))
    rotate = fig["rotate"] if "rotate" in fig.keys() else 0
    crop_key = hashlib.sha256(repr((bounds, rotate)).encode()).hexdigest()[:16]
    out = cache_dir / str(fig["paper_id"]) / revision / f"{fig['id']}-{scale}-{crop_key}.png"
    if out.exists():
        return out
    with pymupdf.open(pdf) as doc:
        clip = pymupdf.Rect(fig["x0"], fig["y0"], fig["x1"], fig["y1"])
        zoom = min(scale, (24_000_000/max(1, clip.get_area()))**.5, 10000/max(1, clip.width, clip.height))
        pix = doc[fig["page"]].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom).prerotate(rotate), alpha=False, clip=clip)
        data = pix.tobytes("png")
    if document_revision(pdf) != revision:
        raise ValueError(STALE_FIGURE)
    with staged_file(out.parent) as tmp:
        tmp.write_bytes(data)
        tmp.replace(out)
    return out


def replace_crop(registry, pdf, fig, page, rect):
    from .evidence import validate_rects
    with pymupdf.open(pdf) as doc:
        if type(page) is not int or not 0 <= page < len(doc):
            raise ValueError("页码无效。")
        bounds = doc[page].rect
        region = validate_rects([rect], bounds.width, bounds.height)[0]
        if min(region[2]-region[0], region[3]-region[1]) < 2:
            raise ValueError("请重新框选图表区域。")
    with registry.transaction() as conn:
        if document_revision(pdf) != fig["revision"]:
            raise ValueError(STALE_FIGURE)
        changed = conn.execute("UPDATE figures SET page=?,x0=?,y0=?,x1=?,y1=?,explanation=NULL,model=NULL WHERE id=? "
                               "AND EXISTS(SELECT 1 FROM figures_state WHERE paper_id=? AND signature=?)",
                               (page,*region,fig["id"],fig["paper_id"],fig["revision"]))
        if not changed.rowcount:
            raise ValueError(STALE_FIGURE)
        conn.execute("INSERT OR REPLACE INTO figure_crops VALUES(?,?,?,?,?,?,?,?)",
                     (fig["paper_id"],fig["revision"],fig["label"],page,*region))


def chat_attachment(registry: Registry, paper_id: int, pdf: Path | None, figure_id: int, revision: str,
                    cache_dir: Path) -> tuple[dict, bytes]:
    """Use the displayed revision of this paper for both pixels and interpretation."""
    if pdf is None or not pdf.is_file():
        raise ValueError("找不到 PDF")
    ensure_schema(registry)
    fig = registry.one(FIGURE_ROWS + " WHERE f.id=? AND f.paper_id=? AND s.signature=?",
                       (figure_id, paper_id, revision))
    if fig is None:
        raise ValueError(STALE_FIGURE)
    png = image(pdf, fig, cache_dir).read_bytes()
    return {"id": fig["id"], "label": fig["label"], "page": fig["page"] + 1, "revision": revision,
            "legend": fig["legend"] or "", "explanation": fig["explanation"] or ""}, png


EXPLAIN = """You are helping a biomedical researcher read one figure from a paper.
You see the figure image and its legend. Explain it in Markdown:
1. **这张图想说明什么**（一句话）
2. **逐个面板**：for each panel (a, b, c…) what is plotted (axes, colours, groups) and what it shows.
3. **关键结论与证据强度**: what the figure supports, and what it does not show (n, statistics, controls missing?).
Use only what is visible in the image and legend; if something is unreadable, say so. Keep gene and software names in English. Write in Simplified Chinese."""


def reading_key(fig) -> str:
    """A new crop or corrected caption can change the source without changing the PDF."""
    source = tuple(fig[k] for k in ("paper_id", "id", "revision", "label", "page", "x0", "y0", "x1", "y1", "legend"))
    return hashlib.sha256(repr(source).encode()).hexdigest()


def _validate_reading(fig, mode: str, key: str | None) -> None:
    if mode not in ("general", "medical"):
        raise ValueError("未知的读图模式。")
    if (mode == "medical" or key is not None) and reading_key(fig) != key:
        raise ValueError(STALE_FIGURE)


def reading(fig, mode: str, key: str | None) -> str:
    _validate_reading(fig, mode, key)
    if mode == "general":
        return fig["explanation"] or ""
    return fig["medical_reading"] if key == fig["medical_key"] else ""


def _check_source(current, pdf: Path | None, key: str | None) -> None:
    if (not current or reading_key(current) != key or not pdf or not pdf.is_file()
            or document_revision(pdf) != current["revision"]):
        raise ValueError(STALE_FIGURE)


def explain(config: Config, registry: Registry, llm: LLMClient, fig, png: bytes, *,
            mode: str = "general", key: str | None = None, pdf: Path | None = None) -> str:
    _validate_reading(fig, mode, key)
    p = registry.get_paper(fig["paper_id"])
    prompt, label = EXPLAIN, fig["label"]
    if mode == "medical":
        from .extract import load_prompt
        from .i18n import prose_language

        _check_source(registry.one(FIGURE_ROWS + " WHERE f.id=?", (fig["id"],)), pdf, key)
        prompt = load_prompt("medical_figure_v1").replace("{language}", prose_language(config))
        label += f" (PDF p.{fig['page'] + 1})"
    user = f"Paper: {p['title']}\nFigure: {label}\nLegend: {fig['legend']}"
    res = llm.chat_text(prompt, user, purpose="figure", paper_id=fig["paper_id"], max_tokens=2500, images=[png])
    if mode == "medical":
        with registry.transaction() as db:
            current = db.execute(FIGURE_ROWS + " WHERE f.id=?", (fig["id"],)).fetchone()
            _check_source(current, pdf, key)
            db.execute("INSERT OR REPLACE INTO medical_figure_readings "
                       "(paper_id,figure_id,source_key,explanation,model) VALUES (?,?,?,?,?)",
                       (fig["paper_id"], fig["id"], key, res.raw, res.model))
        return res.raw
    updated = registry.execute("UPDATE figures SET explanation=?, model=? WHERE id=? AND paper_id=? AND page=? "
                               "AND x0=? AND y0=? AND x1=? AND y1=? AND EXISTS (SELECT 1 FROM figures_state WHERE paper_id=? AND signature=?)",
                               (res.raw, res.model, fig["id"], fig["paper_id"], fig["page"], *(fig[k] for k in ("x0","y0","x1","y1")), fig["paper_id"], fig["revision"]))
    if not updated.rowcount:
        raise ValueError(STALE_FIGURE)
    return res.raw


# ------------------------------------------------------------------ reference board export
def export_board(items: list[dict], pdf_for, cache_dir: Path, base_dir: Path, type_labels: dict[str, str],
                 language: str = "zh-CN") -> Path:
    """Write kept figures as a folder: images/, board.html (print to PDF) and a Markdown page for Obsidian.
    Each item: {"row": figure row with paper fields and revision, "types": [...], "note": str}."""
    import html
    import shutil
    from datetime import datetime

    zh = language.startswith("zh")
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    folder = base_dir / f"{stamp}-{'参考图' if zh else 'reference-figures'}"
    n = 1
    while folder.exists():
        n += 1
        folder = base_dir / f"{stamp}-{n}-{'参考图' if zh else 'reference-figures'}"
    (folder / "images").mkdir(parents=True)
    cards, md = [], [f"# {'参考图' if zh else 'Reference figures'} · {stamp[:10]}", ""]
    for i, it in enumerate(items, 1):
        r = it["row"]
        who = f"{r['first_author'] or '?'} {r['year'] or ''}".strip()
        name = re.sub(r"[^A-Za-z0-9]+", "_", f"{i:02d} {who} {r['label']}").strip("_") + ".png"
        pdf = pdf_for(r["paper_id"])
        img_ok = False
        if pdf is not None:
            try:
                shutil.copyfile(image(pdf, r, cache_dir, 2.0), folder / "images" / name)
                img_ok = True
            except (ValueError, OSError):
                pass  # the PDF changed or is missing: keep the entry without its picture
        types = [type_labels.get(t, t) for t in it["types"]]
        doi = r["doi"] or ""
        legend = " ".join((r["legend"] or "").split())
        short = legend[:700] + ("…" if len(legend) > 700 else "")
        source = f"{who} · {r['journal'] or ''}".rstrip(" ·")
        cards.append(
            "<figure class='card'>"
            + (f"<img src='images/{html.escape(name)}' alt=''>" if img_ok else
               f"<p class='missing'>{'找不到 PDF，未导出图片' if zh else 'PDF not found; picture not exported'}</p>")
            + f"<figcaption><b>{html.escape(r['label'])}</b> · {html.escape(source)}"
            + (f" · <a href='https://doi.org/{html.escape(doi)}'>{html.escape(doi)}</a>" if doi else "")
            + (f"<p class='note'>{html.escape(it['note'])}</p>" if it["note"] else "")
            + ("<p class='types'>" + "".join(f"<span>{html.escape(t)}</span>" for t in types) + "</p>" if types else "")
            + f"<p class='legend'>{html.escape(short)}</p></figcaption></figure>")
        md += [f"## {r['label']} · {who}", ""]
        if img_ok:
            md += [f"![{r['label']}](images/{name})", ""]
        if it["note"]:
            md += [f"**{'为什么收藏' if zh else 'Why'}**：{it['note']}" if zh else f"**Why:** {it['note']}", ""]
        if types:
            md += [("图型：" if zh else "Plot types: ") + ", ".join(types), ""]
        md += [f"{r['title'] or ''} — {source}" + (f" · https://doi.org/{doi}" if doi else ""), "", f"> {short}", ""]
    title = ("参考图" if zh else "Reference figures") + f" · {stamp[:10]}"
    page = f"""<!doctype html><html lang="{'zh' if zh else 'en'}"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
body {{ margin:24px; font:13px/1.5 -apple-system, "PingFang SC", "Helvetica Neue", sans-serif; color:#1b1f27; }}
h1 {{ font-size:20px; margin:0 0 4px; }} .sub {{ color:#6b7280; margin:0 0 18px; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(360px, 1fr)); gap:16px; }}
.card {{ margin:0; padding:10px; border:1px solid #e3e6ec; border-radius:10px; break-inside:avoid; }}
.card img {{ width:100%; border-radius:6px; background:#fff; border:1px solid #eef0f3; }}
figcaption {{ margin-top:8px; }} .note {{ margin:6px 0; font-weight:600; color:#1b54e8; }}
.types span {{ display:inline-block; margin:0 4px 4px 0; padding:0 7px; border-radius:999px; background:#eef2fb; font-size:11px; }}
.legend {{ color:#555b66; font-size:11.5px; margin:4px 0 0; }} .missing {{ color:#b45309; }}
a {{ color:inherit; }}
@media print {{ body {{ margin:10mm; }} .grid {{ grid-template-columns:1fr 1fr; }} }}
</style></head><body>
<h1>{html.escape(title)}</h1><p class="sub">{len(items)} {'张图 · 由 Taionis Papers 导出' if zh else 'figures · exported from Taionis Papers'}</p>
<div class="grid">{''.join(cards)}</div></body></html>"""
    (folder / "board.html").write_text(page, "utf-8")
    (folder / f"{'参考图' if zh else 'reference-figures'}.md").write_text("\n".join(md).rstrip() + "\n", "utf-8")
    return folder
