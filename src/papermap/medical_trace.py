"""Read-only tracing of numbered PDF citations and literal medical quotations."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache

import pymupdf

from . import citecheck, doi, evidence, evidence_capture, medical_extract, medical_research, pdf_tasks, reference_match
from .i18n import L
from .medical_results import Conflict

MAX_PAGES, MAX_CHARS, MAX_CLAIMS = 200, 1_000_000, 800
UNREADABLE = L("无法读取这篇论文的 PDF。")
CHANGED = L("PDF 已经改变，请重新核对原文。")
RELOAD = L("请刷新页面后重试。")
UNPLACED = L("未能在指定页唯一定位原句，请人工核对。")
SECTIONS = {
    "unknown": L("题名或章节未明"), "intro": L("引言或背景"), "abstract": L("摘要"),
    "methods": L("方法"), "results": L("结果"), "discussion": L("讨论或结论"),
    "references": L("参考文献"),
}
RISKS = {
    "references": L("位于参考文献区，请查看被引论文的原始数据。"),
    "intro": L("位于引言或背景，可能转述其他研究。"),
    "abstract": L("位于摘要，请对照正文方法和结果。"),
    "discussion": L("位于讨论或结论，可能含有作者解释或他人结果。"),
    "unknown": L("可能是题名或未识别章节，请核对段落来源。"),
}
_HEADS = {
    "abstract": r"abstract|summary|摘要",
    "intro": r"introduction|background|rationale|引言|前言|背景|绪论|緒論",
    "methods": r"(?:(?:materials?|patients?|subjects?) (?:and|&) )?methods?|methodology|"
               r"study design|statistical analysis|(?:材料与|材料與|对象与|對象與|研究)?方法",
    "results": r"results?|findings|outcomes|研究结果|研究結果|结果|結果",
    "discussion": r"discussion|conclusions?|discussion and conclusions?|limitations|讨论|討論|结论|結論",
    "references": r"references?|bibliography|works cited|literature cited|参考文献|參考文獻|引用文献|literaturverzeichnis",
}
_HEADING = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?\s+)?(?:" +
                      "|".join(f"(?P<{k}>{v})" for k, v in _HEADS.items()) + r")(?:\.?$|\s*[:：])", re.I)
_ENTRY = re.compile(r"^(?:\[(\d{1,4})\]|(\d{1,4})[.)、](?!\d)|\((\d{1,4})\)|(\d{1,3})(?=\s+[^\W\d_]))")
_PMID = re.compile(r"\b(?:PMID\s*[:：]?\s*|pubmed\.ncbi\.nlm\.nih\.gov/)([1-9]\d{0,15})\b", re.I)
_MARKER = re.compile(r"\[\s*(\d{1,4}(?:\s*[-–,]\s*\d{1,4})*)\s*\]|\(\s*(\d{1,3}(?:\s*[-–,]\s*\d{1,3})*)\s*\)")
_PUNCT = str.maketrans("［］（），—−", "[](),--")
_REVIEW = re.compile(r"\b(?:review|meta[- ]?analysis|guidelines?|consensus)\b|综述|綜述|荟萃分析|薈萃分析|指南|共识|共識", re.I)


def _clean(text):
    return " ".join(text.split())


def warning(section, quote):
    if section in RISKS:
        return RISKS[section]
    if _MARKER.search(quote.translate(_PUNCT)):
        return L("原句含编号，可能引用了其他研究。")
    return ""


@dataclass(frozen=True)
class Part:
    page: int  # one-based in the worksheet and in every reader URL
    pos: int   # offset after collapsing whitespace only
    text: str
    section: str

    def href(self, paper):
        # Keep the passage out of request logs and browser history.
        digest = _digest(self.page, self.pos, self.text)
        return (f"/reader/{paper['id']}?page={self.page}&trace=q{self.pos}.{len(self.text)}.{digest}"
                f"&revision={paper['pdf_revision']}")


def _digest(page, pos, text):
    return hashlib.sha256(f"{page}:{pos}:{text}".encode()).hexdigest()[:20]


@lru_cache(maxsize=3)
def _pages(path, revision):
    """Cache only bounded native text by document version, never matches or decisions."""
    with pymupdf.open(path) as doc:
        if not doc.is_pdf or doc.needs_pass:
            raise OSError(UNREADABLE)
        pages, remaining = [], MAX_CHARS
        for i in range(min(len(doc), MAX_PAGES)):
            text = doc[i].get_text()
            remaining -= len(text)
            if remaining < 0:
                break  # never match a truncated reference or sentence
            pages.append(text)
        if evidence.document_revision(path) != revision:
            raise Conflict(CHANGED)
        return tuple(pages), len(pages) < len(doc) or any(not p.strip() for p in pages)


def _blocks(pages):
    """Split at section and entry boundaries even when references start mid-page."""
    section, label = "unknown", None
    for number, page in enumerate(pages, 1):
        pos, start, lines = 0, 0, []
        for raw in page.splitlines():
            line = _clean(raw)
            if not line:
                continue
            line_pos = pos
            pos += len(line) + 1
            head = _HEADING.match(line)
            if section == "references" and head and head.lastgroup != section:
                head = None
            marker = _ENTRY.match(line.translate(_PUNCT))
            # A numbered bibliographic line may follow the body without a heading.
            if section != "references" and marker and not (doi.DOI_RE.search(line) or _PMID.search(line)):
                marker = None
            if head or marker:
                if lines:
                    yield Part(number, start, " ".join(lines), section), label
                    lines = []
                if head:
                    # Inline labels in a structured abstract are not full-text results.
                    if section != "abstract" or head.lastgroup == "references" or head.end() == len(line):
                        section = head.lastgroup
                    content = line[head.end():].lstrip()
                    line_pos += len(line) - len(content)
                    line = content
                    marker = _ENTRY.match(line.translate(_PUNCT)) if section == "references" else None
                if marker:
                    section = "references"
                    label = int(next(v for v in marker.groups() if v))
            if not lines:
                start = line_pos
            if line:
                lines.append(line)
        if lines:
            yield Part(number, start, " ".join(lines), section), label


def _sentences(part):
    # Keep a numeric marker immediately following punctuation with the preceding sentence.
    start = 0
    line = part.text.translate(_PUNCT)
    for boundary in citecheck.SENT_SPLIT.finditer(line):
        if boundary.start() < start:
            continue
        end, at = boundary.span()
        while match := _MARKER.match(line, at):
            end = match.end()
            at = end + 1 if line[end:end + 1] == " " else end
        if end > start:
            yield Part(part.page, part.pos + start, part.text[start:end], part.section)
        start = at
    if start < len(part.text):
        yield Part(part.page, part.pos + start, part.text[start:], part.section)


def _parse(pages):
    refs, statements, incomplete = {}, [], False
    for part, label in _blocks(pages):
        if part.section == "references":
            if label:
                entries = refs.setdefault(label, [])
                if _ENTRY.match(part.text.translate(_PUNCT)) or not entries:
                    entries.append([])
                entries[-1].append(part)
            continue
        for sentence in _sentences(part):
            line = sentence.text.translate(_PUNCT)
            if len(line) > 3000 or len(statements) >= MAX_CLAIMS:
                incomplete |= bool(_MARKER.search(line))
                continue
            numbers = {}
            for match in _MARKER.finditer(line):
                group = citecheck._expand(match[1] or match[2])
                if not group:
                    incomplete = True
                for n in group:
                    if n > 0:
                        numbers[n] = None
                if len(numbers) > 60:
                    incomplete = True
                    break
            if numbers and _MARKER.sub("", line).strip(" .,:;"):
                statements.append(dict(part=sentence, numbers=list(numbers)[:60]))
    return statements, refs, incomplete


def _resolve(registry, entry):
    """A conflicting identifier can never fall back to an approximate title."""
    ids = {doi.normalize(d) for d in doi.DOI_RE.findall(entry)}
    pmids = set(_PMID.findall(entry))
    if len(ids) > 1 or len(pmids) > 1:
        return None, "", L("标识符冲突，请人工核对。")
    if ids or pmids:
        record = dict(doi=next(iter(ids), ""), pmid=next(iter(pmids), ""))
        medical_research.link_papers(registry, [record])
        if record["conflict"]:
            return None, "", L("标识符冲突，请人工核对。")
        pid = record.get("paper_id")
        match = ""
        if pid:
            # Show only identifiers actually present on both sides.
            row = registry.get_paper(pid)
            match = " + ".join(k.upper() for k, v in (("doi", row["doi"]),
                                 ("pmid", json.loads(row["meta_json"] or "{}").get("pmid"))) if record[k] and v)
    elif len(entry) <= 2000 and not re.search(r"\b(?:doi|pmid)\b|10\.\d{4,9}/", entry, re.I):
        found, ambiguous = reference_match.resolve(registry, [entry])
        if ambiguous:
            return None, "", L("多个题名匹配，未自动关联")
        pid = found[entry]
        match = L("仅题名匹配，请核对作者和年份。")
        if pid:
            title = reference_match._key(registry.get_paper(pid)["title"])
            if len(title) < 12 or title not in reference_match._key(entry):
                pid = None
    else:
        pid, match = None, ""
    return pid, match, None if pid else L("未在库中找到唯一匹配的文献。")


def _terms(line):
    words = evidence_capture._tokens(_MARKER.sub("", line.translate(_PUNCT)))
    return {w for w in words if w not in citecheck._STOP and not w[0].isdigit()}


def _passages(pages, claim):
    """Lexical leads, not verdicts. Keep background visible but separate."""
    words = _terms(claim)
    ranked = []
    for part, _ in _blocks(pages):
        if part.section == "references":
            break
        for row in _sentences(part):
            if not 8 <= len(row.text) <= 1200:
                continue
            overlap = len(words & _terms(row.text))
            if overlap >= 2:
                ranked.append((row.section in ("methods", "results"), overlap, row))
    return [row for _, _, row in sorted(ranked, key=lambda r: r[:2], reverse=True)[:5]]


def _read(registry, config, paper, path):
    revision = paper["pdf_revision"]
    try:
        pages, partial = pdf_tasks.run(_pages, path, revision)
    except (OSError, RuntimeError, pymupdf.FileDataError):
        return None, False
    _check(registry, config, paper["id"], revision)
    return pages, partial


def _check(registry, config, pid, revision):
    if medical_extract._paper(registry, config, pid)[0]["pdf_revision"] != revision:
        raise Conflict(CHANGED)


def review(registry, config, pid, claim=0, number=None, revision=None):
    paper, path, _ = medical_extract._paper(registry, config, pid)
    if revision is not None and revision != paper["pdf_revision"]:
        raise Conflict(CHANGED)
    view = dict(paper=paper, claims=[], number=None, entry=[], target=None, hits=[], match="",
                warning="", secondary=False, primary_hits=False, partial=False, claim=claim)
    if not path:
        view["warning"] = L("这篇论文现在没有 PDF。")
        return view
    pages, partial = _read(registry, config, paper, path)
    if pages is None:
        view["warning"] = UNREADABLE
        return view
    claims, refs, clipped = _parse(pages)
    view.update(claims=claims, partial=partial or clipped)
    if not claims:
        view["warning"] = L("未识别到带编号的引用原句，请在 PDF 中核对。")
        return view
    if not 0 <= claim < len(claims):
        raise ValueError(RELOAD)
    selected = claims[claim]
    if number is None:
        number = selected["numbers"][0]
    if number not in selected["numbers"]:
        raise ValueError(RELOAD)
    view["number"] = number
    entries = refs.get(number)
    if not entries or len(entries) > 1:
        view["warning"] = L("参考文献编号重复") if entries else L("正文引文缺少书目条目")
        return view
    view["entry"] = entries[0]
    entry = " ".join(r.text for r in entries[0])
    target, view["match"], view["warning"] = _resolve(registry, entry)
    if not target:
        return view
    if target == pid:
        view["warning"] = L("条目指向当前论文，请核对编号。")
        return view
    article, source, _ = medical_extract._paper(registry, config, target)
    view["target"] = article
    kind = json.loads(registry.get_paper(target)["meta_json"] or "{}").get("type")
    view["secondary"] = kind == "review" or bool(_REVIEW.search(article["title"]))
    if not source:
        view["warning"] = L("这篇论文现在没有 PDF。")
    elif article["pdf_revision"] == paper["pdf_revision"]:
        view["warning"] = L("两条题录使用同一份 PDF，请核对文件。")
    else:
        source_pages, partial = _read(registry, config, article, source)
        if source_pages is None:
            view["warning"] = UNREADABLE
            return view
        view["partial"] |= partial
        view["hits"] = _passages(source_pages, selected["part"].text)
        view["primary_hits"] = any(p.section in ("methods", "results") for p in view["hits"])
    _check(registry, config, pid, paper["pdf_revision"])
    return view


def _saved(registry, pid, token, revision, page):
    if m := re.fullmatch(r"x([1-9]\d{0,18})", token):
        key = int(m[1])
        if key < 2**63 and medical_extract._exists(registry, "medical_extract_values"):
            row = registry.one("""SELECT quote FROM medical_extract_values
                WHERE id=? AND paper_id=? AND source='pdf' AND revision=? AND page=?""", (key, pid, revision, page))
            if row and not (medical_extract._exists(registry, "medical_extract_checks") and registry.one(
                    "SELECT 1 FROM medical_extract_checks WHERE value_id=? AND undone_at IS NOT NULL", (key,))):
                return row["quote"]
    elif m := re.fullmatch(r"([rm])([1-9]\d{0,18})\.([1-9]\d{0,18})", token):
        key, version = int(m[2]), int(m[3])
        if max(key, version) < 2**63 and medical_extract._exists(registry, "medical_results"):
            row = registry.one("""SELECT * FROM medical_results
                WHERE id=? AND paper_id=? AND revision=? AND version=?""", (key, pid, revision, version))
            if row and m[1] == "r" and row["page"] == page:
                return row["quote"]
            if row and m[1] == "m":
                fields = json.loads(row["fields_json"])
                if fields.get("methods_page") == page:
                    return fields.get("methods_quote", "")
    else:
        raise ValueError(RELOAD)
    raise Conflict(RELOAD)


def _rects(page, start, end, text):
    # Glyph offsets preserve signs, decimals, original case, and partial words.
    # Joining normalized lines should reproduce the text seen by extraction exactly.
    blocks = page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
    letters, rects = [], []
    for block in blocks:
        for line in block.get("lines", []):
            box = pymupdf.Rect()
            gap = True
            for span in line["spans"]:
                for char in span["chars"]:
                    c = char["c"]
                    if c.isspace():
                        gap = True
                        continue
                    if gap and letters:
                        letters.append(" ")
                    gap = False
                    if start <= len(letters) < end:
                        box |= pymupdf.Rect(char["bbox"])
                    letters.append(c)
            if not box.is_empty:
                rects.append(list(box * page.rotation_matrix))
    if "".join(letters) != text or not rects:
        raise ValueError(UNPLACED)
    return evidence.validate_rects(rects, page.rect.width, page.rect.height)


def _highlight(path, number, quote, token):
    with pymupdf.open(path) as doc:
        if not doc.is_pdf or doc.needs_pass or not 1 <= number <= len(doc):
            raise ValueError(UNPLACED)
        page = doc[number - 1]
        raw = page.get_text()
        text = _clean(raw)
        if token:
            m = re.fullmatch(r"q(\d{1,8})\.(\d{1,7})\.([0-9a-f]{20})", token)
            if not m:
                raise ValueError(UNPLACED)
            at, size = int(m[1]), int(m[2])
            quote = text[at:at + size]
            if not quote or len(quote) != size or _digest(number, at, quote) != m[3]:
                raise ValueError(UNPLACED)
        else:
            at = text.find(quote)
            if not quote or at < 0 or text.find(quote, at + 1) >= 0:
                raise ValueError(UNPLACED)
        rects = _rects(page, at, at + len(quote), text)
        # Consult preceding headings, including a references heading on an earlier page.
        first = max(0, number - MAX_PAGES)
        pages = (doc[i].get_text() if i < number - 1 else raw for i in range(first, number))
        section = "unknown"
        for part, _ in _blocks(pages):
            if part.page == number - first and part.pos < at + len(quote) and part.pos + len(part.text) > at:
                section = part.section
                if section == "references":
                    break
        return dict(page=number - 1, rects=rects, section=section, warning=warning(section, quote))


def locate(registry, config, pid, body):
    page, token, revision = body.get("page"), body.get("trace"), body.get("revision")
    if (type(page) is not int or not 1 <= page <= 100000 or not isinstance(token, str)
            or not 1 <= len(token) <= 50 or not isinstance(revision, str)):
        raise ValueError(RELOAD)
    paper, path, _ = medical_extract._paper(registry, config, pid)
    if not path or revision != paper["pdf_revision"]:
        raise Conflict(CHANGED)
    direct = token.startswith("q")
    quote = "" if direct else _saved(registry, pid, token, revision, page)
    result = pdf_tasks.run(_highlight, path, page, quote, token if direct else "")
    _check(registry, config, pid, revision)
    if not direct:
        _saved(registry, pid, token, revision, page)
    return dict(result, revision=revision, back=f"/?id={pid}", source="native")
