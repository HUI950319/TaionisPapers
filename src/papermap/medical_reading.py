"""One full-paper vision request, backed by the same versioned crops as the gallery."""
from __future__ import annotations

import html
import json
import re
from datetime import date
from importlib.util import find_spec
from types import SimpleNamespace

import pymupdf
import yaml

from . import exhibit_review, figures, i18n, medical_gallery as gallery, ocr, pdf_exhibits, pdf_tasks, query
from .evidence import document_revision
from .i18n import L
from .kb_writer import atomic_write
from .llm import _parse_json
from .pdf_extract import MAX_PAGES_FOR_LLM
from .skills_runtime import MAX_PAPER_CHARS, output_path

SECTIONS = {
    "summary": ("核心结论", "Key finding"),
    "design": ("研究设计与人群", "Design and population"),
    "results": ("主要结果与不确定性", "Results and uncertainty"),
    "crosscheck": ("正文与图表核对", "Text and exhibit cross-check"),
    "bias": ("偏倚与因果边界", "Bias and causal interpretation"),
    "reproduce": ("复现条件与缺失信息", "Reproducibility"),
    "gaps": ("研究缺口与后续验证", "Research gaps and proposed checks"),
}
NO_CHARTS = L("未找到可用图表，请先到图表库核对识别结果，或使用普通精读。")
LIMIT = L("医学图文精读每篇最多支持 12 张截图、合计 16 MB、80 页和 20 万字符。超出限制，未发送。")
NO_TEXT = L("未能提取正文，请先检查 PDF 或完成文字识别。")
STALE = L("原文或图表已变更，请核对后重新运行医学图文精读。")
INCOMPLETE = L("模型未完整返回各项解读或页码无效，本次未保存。")


def _pages(pdf, cache):
    with pymupdf.open(pdf) as doc:
        if len(doc) > MAX_PAGES_FOR_LLM:
            raise ValueError(LIMIT)
        auto = ocr.scanned_document(doc)
        pages = []
        size = 0
        for page in doc:
            text = ocr.page_text(page, cache, auto).strip()
            size += len(text)
            if size > MAX_PAPER_CHARS:
                raise ValueError(LIMIT)
            pages.append(text)
    if not any(pages):
        raise ValueError(NO_TEXT)
    return pages


def _sources(registry, pid, pdf):
    """Rebuild the complete selection, including additions, deletions and continued tables."""
    rev = document_revision(pdf)
    rows = registry.query(figures.FIGURE_ROWS + " WHERE f.paper_id=? AND s.signature=? ORDER BY f.id", (pid, rev))
    refs = [gallery.figure_ref(row) for row in rows]
    state = registry.one("SELECT paper_id,revision,tables_json FROM paper_exhibits "
                         "WHERE paper_id=? AND revision=? AND version=?", (pid, rev, figures.INDEX_VERSION))
    if not state:
        raise ValueError(STALE)
    tables = json.loads(state["tables_json"])
    refs.extend(gallery.table_ref(state, i, table) for i, table in enumerate(tables))
    if not refs:
        raise ValueError(NO_CHARTS)
    if len(rows) + sum(len(t["parts"]) for t in tables) > 12:
        raise ValueError(LIMIT)
    return gallery._resolve_refs(registry, lambda paper_id: pdf if paper_id == pid else None, refs)


def current(config, registry, pid, key):
    """Check the preferred PDF and the complete gallery without re-extracting on a page view."""
    try:
        pdf = query.pdf_for(config.knowledge_dir, registry, pid)
        if not pdf:
            return False
        figures.ensure_schema(registry)
        return gallery.selection_key(_sources(registry, pid, pdf)) == key
    except (OSError, ValueError):
        return False


def _caption_gaps(pages, sources):
    """Flag likely caption lines, never add unreviewed images or transmit whole page screenshots."""
    indexed = {(s["kind"], exhibit_review._number(s["label"])) for s in sources}
    for number, text in enumerate(pages, 1):
        for line in text.splitlines():
            line = line.strip()
            for kind, pattern in (("f", pdf_exhibits.FIGURE), ("t", pdf_exhibits.TABLE)):
                match = pattern.match(line)
                if not match or not re.match(r"^\s*(?:[|:：]|$)", line[match.end():]):
                    continue
                label = match[1]
                key = (kind, exhibit_review._number(label))
                if key not in indexed:
                    indexed.add(key)
                    yield label, number


def _plain(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 4000:
        raise ValueError(INCOMPLETE)
    text = html.escape(" ".join(value.split()), quote=False)
    # Only the application may generate Markdown links, emphasis, or embedded images.
    return re.sub(r"[\\\[\]*_\x60$#~|]", lambda m: f"&#{ord(m[0])};", text)


def _report(raw, pid, pages, sources, english):
    data, _ = _parse_json(raw)
    items = (data or {}).get("evidence")
    parts = [(s, part) for s in sources for part in s["parts"]]
    if not isinstance(items, list) or len(items) != len(parts):
        raise ValueError(INCOMPLETE)

    def link(page):
        if type(page) is not int or not 1 <= page <= len(pages):
            raise ValueError(INCOMPLETE)
        return f"[PDF p.{page}](/reader/{pid}?page={page})"

    blocks = []
    gaps = [f"{_plain(label)} · {link(page)}" for label, page in _caption_gaps(pages, sources)]
    if gaps:
        warning = "Possible captions without images. Check manually" if english else "疑似有图表标题但未附截图，请核对原页"
        blocks.append(f"> **{warning}**　" + " / ".join(gaps))
    for name, titles in SECTIONS.items():
        section = data.get(name)
        refs = section.get("pages") if isinstance(section, dict) else None
        if not isinstance(refs, list) or not 1 <= len(refs) <= len(pages):
            raise ValueError(INCOMPLETE)
        links = " · ".join(dict.fromkeys(link(page) for page in refs))
        blocks.extend([f"## {titles[int(english)]}", _plain(section.get("text")), links])

    visual, check, preview = (("Visible evidence", "Text check", "View crop") if english
                              else ("图表所见", "对照正文", "查看截图"))
    for i, ((source, part), item) in enumerate(zip(parts, items), 1):
        if not isinstance(item, dict) or type(item.get("image")) is not int or item["image"] != i:
            raise ValueError(INCOMPLETE)
        blocks.extend([
            f"## E{i} · {_plain(source['label'])} · PDF p.{part['page']}",
            f"{link(part['page'])} · [{preview}]({part['url']})",
            f"**{visual}**　{_plain(item.get('observed'))}",
            f"**{check}**　{_plain(item.get('match'))}  {link(item.get('page'))}",
        ])
    return "\n\n".join(blocks)


def run(skill, config, registry, llm, pid, pdf, card):
    rev = document_revision(pdf)
    figures.sync(registry, pid, pdf, revision=rev)
    sources = _sources(registry, pid, pdf)
    key = gallery.selection_key(sources)
    pages = pdf_tasks.run(_pages, pdf, ocr.cache_for(pdf, config.data_dir))
    try:
        # The PDF worker only needs the local cache location, not model settings.
        manifest, images = pdf_tasks.run(gallery._inputs, SimpleNamespace(data_dir=config.data_dir), sources)
    except gallery.GalleryError as exc:
        if str(exc) == gallery.TOO_LARGE:
            raise ValueError(LIMIT) from exc
        raise
    missing = [n for n, page in enumerate(pages, 1) if not page]
    system = f"{skill.body}\nWrite all prose in {i18n.prose_language(config)}. Keep JSON keys unchanged."
    user = (f"Exhibits in attachment order ({len(images)} images):\n{manifest}\n\n"
            "Full PDF text in page order:\n" + "\n\n".join(
                f"=== PDF page {i} ===\n{text or '[No text extracted]'}" for i, text in enumerate(pages, 1)))
    if document_revision(pdf) != rev or not current(config, registry, pid, key):
        raise ValueError(STALE)
    # Some medical installations also enforce a per-day reading limit.
    if find_spec("papermap.medical_budget") is not None:
        from .medical_budget import reserve_read

        reserve_read(registry, config)
    result = llm.chat_text(system, user, purpose=f"skill:{skill.id}", images=images, paper_id=pid, max_tokens=16000)
    english = i18n.family(i18n.content_language(config)) == "en"
    body = _report(result.raw, pid, pages, sources, english)
    front = dict(skill=skill.id, skill_name=skill.name, title=sources[0]["title"], doi=sources[0]["doi"],
                 model=result.model, generated=date.today().isoformat(), source_key=key, revision=rev,
                 pages=len(pages), missing_text=missing, exhibits=len(sources), images=len(images))
    counts = (len(pages), sum(s["kind"] == "f" for s in sources), sum(s["kind"] == "t" for s in sources), len(images))
    scope = (("PDF text · %d pages · %d figures · %d tables · %d crops. Check against the original." if english else
              "PDF 文字共 %d 页 · 已识别 %d 幅图、%d 张表 · 发送 %d 张截图。请对照原文核实。") % counts)
    if missing:
        scope += (" No extracted text on pages " if english else " 以下页未提取到文字 ") + ", ".join(map(str, missing))
    out = output_path(card, skill.id)
    head = yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=10**6).strip()
    with registry.transaction():
        if not current(config, registry, pid, key):
            raise ValueError(STALE)
        atomic_write(out, f"---\n{head}\n---\n\n> {_plain(result.model)} · {scope}\n\n{body}\n")
    return out
