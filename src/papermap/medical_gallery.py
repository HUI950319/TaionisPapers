"""Clinical caption filters and revision-bound, user-initiated gallery readings."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from . import figures, i18n
from .evidence import document_revision
from .extract import load_prompt
from .i18n import L
from .registry import now_iso

# A caption supplies a retrieval hint, never proof of a particular analysis.
RULES = {
    "flow": (L("纳入流程"), r"flow\s*(?:chart|diagram)|(?:cohort|patient|participant|study) selection|纳入流程|筛选流程|入组流程"),
    "baseline": (L("基线特征"), r"\bbaseline\b|(?:clinical|demographic|patient|cohort|clinicopathologic\w*) characteristics|characteristics of (?:the )?(?:patients|participants|cohort)|基线|临床病理特征|一般资料"),
    "survival": (L("生存曲线"), r"kaplan.{0,3}meier|survival (?:curve|plot)|生存曲线"),
    "forest": (L("森林图"), r"forest\s*plot|森林图"),
    "cox": (L("Cox 回归"), r"\bcox\b|proportional hazards? (?:regression|model)|比例风险模型"),
    "regression": (L("回归分析"), r"\bregression\b|multivaria(?:ble|te) analys|回归分析|回归模型|多因素分析"),
    "subgroup": (L("亚组分析"), r"sub[- ]?group|stratified (?:by|analys)|亚组|分层分析"),
    "interaction": (L("交互作用"), r"\binteractions?\b|effect modification|交互作用|交互效应|效应修饰"),
    "iptw": (L("逆概率加权"), r"\b(?:s?iptw|ipw)\b|inverse probability.{0,36}weight|逆概率加权|逆概率治疗加权"),
    "psm": (L("倾向评分匹配"), r"\bpsm\b|propensity[- ]score[- ]match|倾向(?:性)?评?分匹配"),
    "rcs": (L("限制性立方样条"), r"\brcs\b|restricted cubic spline|限制性立方样条"),
    "incidence": (L("累积发生 / 死亡"), r"cumulative (?:incidence|mortality)|累[积计](?:发生|死亡)"),
    "competing": (L("竞争风险"), r"competing risks?|fine.{0,4}gray|竞争风险"),
    "cause": (L("死因分析"), r"causes? of death|cause-specific mortality|deaths? from|死因|特异性死亡"),
    "trend": (L("趋势分析"), r"\btrends?\b|joinpoint|annual percent(?:age)? change|变化趋势|趋势分析"),
    "prediction": (L("预测模型"), r"nomogram|prediction model|risk score|列线图|预测模型|风险评分"),
    "roc": (L("ROC / 校准"), r"\b(?:roc|auc|auroc)\b|receiver operating|calibration curve|校准曲线"),
    "dca": (L("决策曲线"), r"\bdca\b|decision curve|决策曲线"),
}
LABELS = {key: label for key, (label, _) in RULES.items()}
LABELS["other"] = L("其他图表")


def categories(legend, types=None):
    text = unicodedata.normalize("NFKC", legend or "").casefold()
    found = [key for key, (_, pattern) in RULES.items() if re.search(pattern, text)]
    if "cox" in found and "regression" in found and "logistic" not in text:
        found.remove("regression")
    if types is not None:
        # Figure types include the user's manual corrections.
        for key in ("survival", "forest"):
            if key in types and key not in found:
                found.append(key)
            if key not in types and key in found:
                found.remove(key)
    return found or ["other"]


def figure_ref(row):
    return f"f:{row['paper_id']}:{row['id']}:{figures.reading_key(row)}"


def table_ref(row, index, table):
    payload = json.dumps([row["revision"], table], sort_keys=True).encode()
    return f"t:{row['paper_id']}:{index}:{hashlib.sha256(payload).hexdigest()}"


SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_gallery_readings (
    id INTEGER PRIMARY KEY, selection TEXT NOT NULL, source_key TEXT NOT NULL, language TEXT NOT NULL,
    model TEXT NOT NULL, answer TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(selection, language)
);
"""
INVALID = L("请勾选 2 至 6 张不同的图表。")
STALE = L("所选图表或原文已变化，请返回图表库清空并重新选择。")
INVALID_ANSWER = L("模型未完整引用所选图表，未保存本次解读。")
TOO_LARGE = L("所选图表超过 12 页或图片过大，请减少选择后重试。")


class GalleryError(ValueError):
    pass


def _parse(ref):
    if not isinstance(ref, str) or not re.fullmatch(r"[ft]:[1-9]\d{0,18}:(?:0|[1-9]\d{0,18}):[a-f0-9]{64}", ref):
        raise GalleryError(INVALID)
    kind, pid, num, _ = ref.split(":")
    if max(int(pid), int(num)) >= 2**63:
        raise GalleryError(INVALID)
    return kind, int(pid), int(num)


def resolve(registry, pipeline, refs, *, minimum=2):
    """Resolve only server-indexed page crops. Never accept paths, images or captions from clients."""
    if not isinstance(refs, list) or not minimum <= len(refs) <= 6:
        raise GalleryError(INVALID)
    return _resolve_refs(registry, pipeline.pdf_for, refs)


def _resolve_refs(registry, pdf_for, refs):
    keys = [_parse(ref) for ref in refs]
    if len(set(keys)) != len(keys):
        raise GalleryError(INVALID)
    figures.ensure_schema(registry)
    sources = []
    papers = {}
    for ref, (kind, pid, num) in zip(refs, keys):
        if pid not in papers:
            paper = registry.get_paper(pid)
            if not paper or paper["status"] == "ignored":
                raise GalleryError(STALE)
            pdf = pdf_for(pid)
            if not pdf or not pdf.is_file():
                raise GalleryError(STALE)
            papers[pid] = (paper, pdf, document_revision(pdf))
        paper, pdf, rev = papers[pid]
        if kind == "f":
            row = registry.one(figures.FIGURE_ROWS + " WHERE f.id=? AND f.paper_id=?", (num, pid))
            if not row or row["revision"] != rev or figure_ref(row) != ref:
                raise GalleryError(STALE)
            label, legend = row["label"], row["legend"]
            parts = [dict(page=row["page"]+1, crop=dict(row), url=f"/api/figure/{num}.png?revision={rev}")]
        else:
            row = registry.one("SELECT paper_id,revision,tables_json FROM paper_exhibits e "
                               "JOIN figures_state s USING(paper_id) WHERE paper_id=? AND e.revision=? "
                               "AND s.signature=e.revision AND e.version=?", (pid, rev, figures.INDEX_VERSION))
            tables = json.loads(row["tables_json"]) if row else []
            if num >= len(tables) or table_ref(row, num, tables[num]) != ref:
                raise GalleryError(STALE)
            table = tables[num]
            label, legend = table["label"], table["legend"]
            parts = []
            for i, part in enumerate(table["parts"]):
                name = f"paper-{pid}-table-{num+1}-p{part['page']+1}"
                crop = dict(id=name, paper_id=pid, page=part["page"], revision=rev, rotate=part.get("rotate", 0),
                            **dict(zip(("x0", "y0", "x1", "y1"), part["rect"])))
                parts.append(dict(page=part["page"]+1, crop=crop,
                                  url=f"/api/tables/{pid}/{num}/{i}.png?revision={rev}"))
            if not parts:
                raise GalleryError(STALE)
        sources.append(dict(ref=ref, pid=pid, pdf=pdf, kind=kind, label=label, legend=legend or "",
                            title=paper["title"], author=paper["first_author"], year=paper["year"],
                            doi=paper["doi"], parts=parts))
    return sources


def selection_key(sources):
    # Metadata is part of the model's evidence too. Do not reuse a reading after a correction.
    meta = [[s[k] for k in ("ref", "title", "author", "year", "doi")] for s in sources]
    return hashlib.sha256(json.dumps(meta).encode()).hexdigest()


def recent(registry):
    registry.ensure_schema(SCHEMA)
    history = []
    for row in registry.query("SELECT id, selection, created_at FROM medical_gallery_readings ORDER BY id DESC LIMIT 8"):
        refs = json.loads(row["selection"])
        ids = dict.fromkeys(_parse(ref)[1] for ref in refs)
        papers = [registry.one("SELECT first_author,year FROM papers WHERE id=? AND status!='ignored'", (pid,))
                  for pid in ids]
        if all(papers):
            names = [f"{p['first_author'] or '?'} {p['year'] or ''}" for p in papers]
            history.append(dict(id=row["id"], names=" × ".join(names), count=len(refs),
                                date=row["created_at"][:10], cross=len(ids)>1))
    return history


def comparison(registry, pipeline, refs, language, reading=0, *, minimum=2):
    registry.ensure_schema(SCHEMA)
    if reading:
        saved = registry.one("SELECT * FROM medical_gallery_readings WHERE id=?", (reading,)) if 0 < reading < 2**63 else None
        if not saved:
            raise GalleryError(STALE)
        refs = json.loads(saved["selection"])
    else:
        saved = registry.one("SELECT * FROM medical_gallery_readings WHERE selection=? AND language=?",
                             (json.dumps(refs), language))
    sources = resolve(registry, pipeline, refs, minimum=minimum)
    key = selection_key(sources)
    if saved and saved["source_key"] != key:
        if reading:
            raise GalleryError(STALE)
        saved = None
    return dict(sources=sources, refs=refs, source_key=key, saved=saved,
                answer=json.loads(saved["answer"]) if saved else None,
                cross=len({s["pid"] for s in sources}) > 1)


def _answer(raw, sources):
    """Require source coverage and actual cross-paper references; prose remains untrusted plain text."""
    from .llm import _parse_json

    data, _ = _parse_json(raw)
    findings = (data or {}).get("findings")
    if not isinstance(findings, list) or len(findings) != len(sources):
        raise GalleryError(INVALID_ANSWER)

    def text(item):
        value = item.get("text") if isinstance(item, dict) else None
        if not isinstance(value, str) or not 0 < len(value.strip()) <= 2500:
            raise GalleryError(INVALID_ANSWER)
        return value.strip()

    observations = []
    for number, item in enumerate(findings, 1):
        observations.append(text(item))
        if type(item.get("source")) is not int or item["source"] != number:
            raise GalleryError(INVALID_ANSWER)
    result = {"findings": observations}
    for name in ("synthesis", "limits"):
        entry = data.get(name)
        statement = text(entry)
        ids = entry.get("sources")
        if (not isinstance(ids, list) or not ids or
                any(type(n) is not int or not 1 <= n <= len(sources) for n in ids) or len(set(ids)) != len(ids)):
            raise GalleryError(INVALID_ANSWER)
        if name == "synthesis" and (len(ids) < 2 or
                {sources[n-1]["pid"] for n in ids} != {s["pid"] for s in sources}):
            raise GalleryError(INVALID_ANSWER)
        result[name] = dict(text=statement, sources=ids)
    return result


def crop_images(config, sources):
    if sum(len(s["parts"]) for s in sources) > 12:
        raise GalleryError(TOO_LARGE)
    images = []
    size = 0
    for s in sources:
        for part in s["parts"]:
            crop = part["crop"]
            span = max(crop["x1"] - crop["x0"], crop["y1"] - crop["y0"])
            if span <= 0:
                raise GalleryError(STALE)
            table = s["kind"] == "t"
            folder = config.data_dir / "cache" / ("tables" if table else "figures")
            scale = min(2.5 if table else 2.0, 1800 / span)
            png = figures.image(s["pdf"], crop, folder, scale)
            size += png.stat().st_size
            if size > 16 * 1024 * 1024:
                raise GalleryError(TOO_LARGE)
            images.append(png.read_bytes())
    return images


def _inputs(config, sources):
    images = crop_images(config, sources)
    manifest, papers = [], {}
    index = 0
    for number, s in enumerate(sources, 1):
        item = dict(source=number, paper=papers.setdefault(s["pid"], len(papers)+1),
                    title=(s["title"] or "")[:600], label=s["label"], caption=s["legend"][:3000], images=[])
        for part in s["parts"]:
            index += 1
            item["images"].append(dict(image=index, pdf_page=part["page"]))
        manifest.append(item)
    return json.dumps(manifest, ensure_ascii=False), images


def generate(config, registry, pipeline, refs, key):
    language = i18n.content_language(config)
    view = comparison(registry, pipeline, refs, language)
    if view["source_key"] != key:
        raise GalleryError(STALE)
    if view["saved"]:
        return view["saved"]["id"]
    sources = view["sources"]
    prompt = load_prompt("medical_gallery_v1").replace("{language}", i18n.prose_language(config))
    prompt += ("\nCompare across papers." if view["cross"] else "\nRead exhibits from the same paper together.")
    user, images = _inputs(config, sources)
    if selection_key(resolve(registry, pipeline, refs)) != key:
        raise GalleryError(STALE)
    result = pipeline.llm.chat_text(prompt, user, purpose="gallery_reading", images=images,
                                    paper_id=None if view["cross"] else sources[0]["pid"], max_tokens=3200)
    answer = _answer(result.raw, sources)
    # Never associate a response with a different PDF, recrop, or corrected caption.
    with registry.transaction() as db:
        if selection_key(resolve(registry, pipeline, refs)) != key:
            raise GalleryError(STALE)
        db.execute("INSERT INTO medical_gallery_readings(selection,source_key,language,model,answer,created_at) "
                   "VALUES (?,?,?,?,?,?) ON CONFLICT(selection,language) DO UPDATE SET "
                   "source_key=excluded.source_key,model=excluded.model,answer=excluded.answer,created_at=excluded.created_at",
                   (json.dumps(refs), key, language, result.model, json.dumps(answer, ensure_ascii=False), now_iso()))
        return db.execute("SELECT id FROM medical_gallery_readings WHERE selection=? AND language=?",
                          (json.dumps(refs), language)).fetchone()[0]
