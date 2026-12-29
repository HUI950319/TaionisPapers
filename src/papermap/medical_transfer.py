"""Portable handoff of confirmed findings. No files, paths or code from the user's workspace."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from importlib import resources

from . import doi, medical_gaps as gaps_module, medical_results as results, paper_meta, seer_analysis as seer
from .medical_research_export import _csv, _text

EMPTY = "请先核对并确认至少一条当前 PDF 的结果。"
CANDIDATES = "paper-pac/0-工作文件/0.2-文献候选.csv"
# paper-pac SOP 1.3, section 4 of the post-report checks. Scoring requires separate review.
COLUMNS = ("分类", "第一作者", "年份", "题名", "期刊", "PMID", "DOI", "JCR 分区", "影响因子", "相关性 R",
           "综合分", "是否奠基类", "来源报告", "核实结果", "建议用途")
LABELS = {
    **results.FIELDS, **results.COHORT_FIELDS,
    "paper_id": "本地论文编号", "id": "本地结果编号 R", "state": "核对状态",
    "title": "题名", "journal": "期刊", "doi": "DOI", "pmid": "PMID",
    "jcr_year": "JCR 年份", "impact_factor": "影响因子", "jcr_quartiles": "JCR 分区",
    "jcr_categories": "JCR 学科记录（JSON）", "jcr_match": "期刊匹配方式",
    "page": "结果所在 PDF 页码（从 1 起）", "quote": "结果引文",
    "methods_page": "方法所在 PDF 页码（从 1 起）", "methods_quote": "方法引文",
    "revision": "当前 PDF 的 SHA-256", "version": "结果记录版本", "updated_at": "结果更新时间",
    "assisted_by": "辅助提取模型",
    **{k + "_source": f"{results.COHORT_FIELDS[k]}的出处" for k in results.CODE_FIELDS},
}


def _confirmed(items):
    current = []
    for number, item in enumerate(items, 1):
        rows = [r for r in item["rows"] if r["state"] == "confirmed" and r["confirmed"] and item["revision"]
                and r["revision"] == item["revision"] and r["paper_id"] == item["paper"]["id"]]
        if rows:
            current.append({"paper": item["paper"], "number": number, "rows": rows})
    if not current:
        raise ValueError(EMPTY)
    return current


def _one_line(value):
    # Control characters in a title must never introduce another RIS field or Markdown block.
    return " ".join(_text(value).split())


def _references(items):
    candidates, citations = [COLUMNS], []
    notes = ["# 阅读笔记", "", "P 为所选论文顺序，R 为结果编号。用 paper_id 对照本地论文，引文按 PDF 页码定位。"]
    for item in items:
        p, rows = item["paper"], item["rows"]
        meta = paper_meta.values(p)
        source = f"P{item['number']} · paper_id {p['id']}"
        authors = meta["authors"].splitlines()
        jcr = (p["metrics"] or {}).get("jcr") or {}
        candidates.append(("待分类", p.get("first_author") or (authors[0] if authors else ""), meta["year"],
                           meta["title"], meta["journal"], p["pmid"], p["doi"], "/".join(jcr.get("quartiles", [])),
                           jcr.get("factor"), "", "", "", f"Taionis Papers {source}", "已确认结果引文，题录待核",
                           "对照研究设计及结局定义"))
        tags = ["Taionis Papers"]
        if any(seer.seer_source(r) for r in rows):
            tags.append("SEER")
        if any(seer.interaction(r) == "formal" for r in rows):
            tags.append("正式交互检验")
        kind = {"posted-content": "UNPB", "proceedings-article": "CPAPER", "dissertation": "THES",
                "book-chapter": "CHAP", "book": "BOOK", "other": "GEN"}.get(meta["type"], "JOUR")
        pmid = p["pmid"] if re.fullmatch(r"[0-9]+", str(p["pmid"] or "")) else ""
        fields = [("TY", kind), ("TI", meta["title"]), *(("AU", a) for a in authors),
                  ("JO", meta["journal"]), ("PY", meta["year"]), ("DO", doi.normalize(p["doi"])),
                  ("DB", "PubMed" if pmid else ""), ("AN", pmid), *(("KW", t) for t in tags)]
        notes += ["", f"## {source}", "", "    " + _one_line(meta["title"]),
                  f"    DOI {_one_line(p['doi']) or '—'} · PMID {_one_line(p['pmid']) or '—'}",
                  "    " + " · ".join(tags)]
        for row in rows:
            ref = f"{source} · R{row['id']} · PDF {row['page']}"
            fields.append(("N1", f"{ref} · {seer.TESTS[seer.interaction(row)]}"))
            notes += ["", f"### {ref}", "", "    " + _one_line(row["quote"])]
            if row["methods_page"]:
                notes += ["", f"方法 · PDF {row['methods_page']}", "", "    " + _one_line(row["methods_quote"])]
        citations.extend(f"{tag}  - {_one_line(value)}" for tag, value in fields if value)
        citations.extend(("ER  - ", ""))
    return {CANDIDATES: _csv(candidates), "zotero.ris": "\n".join(citations), "reading-notes.md": "\n".join(notes) + "\n"}


def _audit(items):
    yield ("paper_id", "id", "page", "methods_page", "interaction_status", "missing_fields", "manual_codes",
           "next_check")
    for item in items:
        for row in item["rows"]:
            status = seer.interaction(row)
            keys = (*seer.AUDIT, *gaps_module.COHORT) if seer.seer_source(row) else seer.AUDIT
            missing = [k for k in (*keys, "methods_quote") if not seer._key(row.get(k, ""))]
            manual = [k for k in results.CODE_FIELDS if row[k + "_source"] == "manual"]
            yield (row["paper_id"], row["id"], row["page"], row["methods_page"], status, " | ".join(missing),
                   " | ".join(manual), gaps_module.STEPS[status])


def _plan(groups):
    lines = ["# 研究设计草案", "", str(gaps_module.BOUNDARY), "",
             "先选定一个问题，再逐行比较研究对象、参照方向和终点。以下每组保留各篇研究及模型的出处。"]
    for number, group in enumerate(groups, 1):
        first = group["rows"][0]["row"]
        lines += ["", f"## 候选问题 {number}", ""]
        if all(seer._key(first[k]) for k in ("exposure", "reference", "modifier", "endpoint")):
            lines += ["    相对参照组 " + _one_line(first["reference"]) + "，" + _one_line(first["exposure"])
                      + " 与 " + _one_line(first["endpoint"]) + " 的关联是否随 " + _one_line(first["modifier"]) + " 变化？", ""]
        else:
            lines += ["先补核暴露、参照组、效应修饰因素和结局，再确定具体问题。", ""]
        for detail in group["rows"]:
            row = detail["row"]
            lines += [f"    P{row['number']} · R{row['id']} · PDF {row['page']} · {seer.TESTS[detail['test']]}"]
            for keys in (("database", "cohort", "start_year", "end_year"), ("exposure", "reference", "modifier"),
                         ("endpoint", "time_zero", "effect_scale", "model")):
                lines.append("    " + " · ".join(f"{LABELS[k]} {_one_line(row[k]) or '待核'}" for k in keys))
            lines.append("")
        lines.extend(gaps_module.STEPS[status] for status in dict.fromkeys(d["test"] for d in group["rows"]))
        if group.get("seer"):
            lines.append(str(gaps_module.SEER_NOTE))
    lines += ["", "## 分析前的决定", "",
              "1. 回查纳排、诊断时段、治疗顺序和起算点。先检查登记覆盖及重复患者风险，分开处理不同模型。",
              "2. 预先指定参照组、修饰变量编码、目标尺度、时点、竞争事件、调整集和缺失处理。分开记录正式交互检验与亚组内 P 值。",
              "3. 用独立数据字典核实跨年代编码及可用性。未经验证的字段不映射为本研究变量。", "",
              "## 本地 R 包接口备查", "",
              "- SEER 研究可按癌种和发布版选择列定义。例如 seerR::seer_thyroid_select_2026(data) 适用甲状腺 2026 导出格式。"
              "核对 seerR::seer_fmt_outcome(data) 的 time、DSS、OS 和 event 编码，以及 seerR::seer_view(data, notes) 的队列说明。",
              "- RegR::get_inter(data, exposure_names, adj_var, surv) 中，按研究方案明确暴露与修饰变量列。"
              "surv 取 TRUE 对应 Cox，FALSE 对应 Fine–Gray，二分类结局传结局列名。注意多水平数值变量的默认切分。",
              "- 对绝对风险尺度另查 RegR::get_inter_abs 的时间参数 sur_time 和区间方法 ci_method。"
              "以上接口只供设计核对，实际参数以本地安装版本为准。不可把文献结果表作为患者数据传入。"]
    return "\n".join(lines) + "\n"


def package(items, catalog, gaps, pairs_csv):
    """Build the ZIP from a single selection and its current gap and pair reports."""
    current = _confirmed(items)
    # A revised result keeps its id. Check row versions and PDF hashes too.
    def snapshot(row):
        return row["paper_id"], row["id"], row["version"], row["revision"]

    expected = {snapshot(row) for item in current for row in item["rows"]}
    if {snapshot(d["row"]) for group in gaps["groups"] for d in group["rows"]} != expected:
        raise results.Conflict("结果已在别处修改，请刷新后再核对。")
    evidence = results.to_csv(current, catalog)
    rows = csv.reader(io.StringIO(evidence.lstrip("\ufeff")))
    header = next(rows)
    data = resources.files("papermap.prompts")
    files = {
        "README.md": data.joinpath("medical_transfer_readme.md").read_text("utf-8"),
        "evidence.csv": _csv([header, *rows]),
        "dictionary.csv": _csv([("field", "label"), *((k, LABELS[k]) for k in header)]),
        "overlap.csv": _csv(csv.reader(io.StringIO(pairs_csv.lstrip("\ufeff")))),
        "methods-audit.csv": _csv(_audit(current)),
        "research-plan.md": _plan(gaps["groups"]),
        "research-gaps.md": gaps["markdown"],
        "RStudio-check.R": data.joinpath("medical_transfer.R").read_text("utf-8"),
        "codex-task.md": data.joinpath("medical_transfer_task.md").read_text("utf-8"),
        **_references(current),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buf.getvalue()
