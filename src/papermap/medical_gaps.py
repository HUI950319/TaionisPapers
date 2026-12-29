"""Research questions from reviewed results. Absence here never establishes novelty."""
from __future__ import annotations

import json

from . import medical_research as research, medical_results as results, seer_analysis as seer
from .i18n import L


BOUNDARY = L("仅分析所选论文中已确认且匹配当前 PDF 的结果。未录入不代表文献未报告，也不能据此判断选题新颖性。")
STEPS = {
    "formal": L("核对检验方法、效应尺度和混杂控制，再判断是否需要独立验证。"),
    "check": L("原句与检验字段未能唯一对应，回查统计方法、表注和补充材料。"),
    "subgroup": L("核对是否正式检验组间差异。亚组内的 P 值不能证明治疗效应不同。"),
    "missing": L("先核实治疗对照和修饰因素，再补查原文及同类研究。"),
}
SEER_NOTE = L("逐项核对目标 SEER 发布版的变量字典、覆盖年代、缺失及各层事件数，再判断能否验证。")
COHORT = ("registry_release", "registry_coverage", "start_year", "end_year", "cancer_site",
          "histology", "eligibility", "n")


def _coverage(registry, papers):
    """Follow unambiguous library identifiers back to their plans without assuming study inclusion."""
    if not papers or not registry.one("SELECT 1 FROM sqlite_master WHERE name='med_records'"):
        return []
    rows = registry.query("""SELECT protocol_id, json_extract(article,'$.doi') AS doi,
        json_extract(article,'$.pmid') AS pmid, json_extract(article,'$.enrichment.status') AS status
        FROM med_records WHERE json_valid(article) AND (
          json_extract(article,'$.doi') IN (SELECT value FROM json_each(?)) OR
          json_extract(article,'$.pmid') IN (SELECT value FROM json_each(?)))""",
        tuple(json.dumps([p[key] for p in papers if p.get(key)]) for key in ("doi", "pmid")))
    records = [dict(r, enrichment={"status": r["status"]}) for r in rows]
    research.link_papers(registry, records)
    selected = {p["id"] for p in papers}
    plans = {r["protocol_id"] for r in records if r.get("paper_id") in selected}
    if not plans:
        return []
    return registry.query("""SELECT p.id,p.title,count(*) AS total,
        sum(coalesce(json_extract(r.review,'$.state'),'pending') IN ('pending','fulltext','unavailable')) AS pending,
        (SELECT count(*) FROM med_searches s WHERE s.protocol_id=p.id AND s.total IS NULL) AS failures
        FROM med_protocols p JOIN med_records r ON p.id=r.protocol_id
        WHERE p.id IN (SELECT value FROM json_each(?)) GROUP BY p.id ORDER BY p.id DESC""",
        (json.dumps(sorted(plans)),))


def build(registry, items, audit, *, modifier="", tr=str):
    """Keep summaries on the same exact comparison groups as the SEER audit."""
    groups, proposals, seen = [], [], set()
    counts = dict.fromkeys(seer.TESTS, 0)
    modifier = " ".join(modifier.split())
    for g in audit["groups"]:
        rows = [d["row"] for d in g["rows"]]
        first = rows[0]
        for k in counts:
            counts[k] += g["counts"][k]
        status = next(k for k in ("formal", "check", "subgroup", "missing") if g["counts"][k])
        is_seer = seer.seer_source(first)
        fields = (*seer.AUDIT, *COHORT) if is_seer else seer.AUDIT
        missing = [k for k in fields if any(not seer._key(r.get(k, "")) for r in rows)]
        title = g["topic"] or " · ".join(first[k] for k in ("cancer_site", "exposure", "endpoint") if first[k])
        group = dict(g, title=title, status=status, step=STEPS[status], seer=is_seer, missing=missing,
                     papers=len({r["paper_id"] for r in rows}))
        groups.append(group)
        if seer._key(modifier) and seer._key(first["modifier"]) == seer._key(modifier):
            seen.add(seer.comparison_key(first))

    # Only vary the user-specified modifier. Never invent a treatment, control or cohort.
    if seer._key(modifier):
        for g in groups:
            row = g["first"]
            key = seer.comparison_key(row)
            if key in seen or not all(seer._key(row[k]) for k in ("exposure", "reference", "endpoint")):
                continue
            seen.add(key)
            proposals.append(dict(topic=seer._topic(dict(row, modifier=modifier)), base=row))
    papers = [item["paper"] for item in items if any(r["state"] == "confirmed" for r in item["rows"])]
    data = dict(groups=groups, counts=counts, proposals=proposals, modifier=modifier, boundary=BOUNDARY,
                plans=_coverage(registry, papers), seer_note=SEER_NOTE, papers=len(papers), pairs=audit["total"])
    data["markdown"] = _markdown(data, tr)
    return data


def _markdown(data, tr):
    md = research._md
    labels = {**results.FIELDS, **results.COHORT_FIELDS}
    lines = ["# " + tr("选题与证据缺口"), "", tr(BOUNDARY), "",
             f"{tr('论文')} · {data['papers']}   /   {tr('SEER 跨论文结果配对')} · {data['pairs']}",
             tr("同一队列可有多个结果，时间交集不能确认患者重复。")]
    for plan in data["plans"]:
        lines += ["", f"- {tr('关联方案')} #{plan['id']} · {md(plan['title'])} · "
                  f"{tr('待复核或缺全文')} {plan['pending']}/{plan['total']} · {tr('失败批次')} {plan['failures']}"]
    for g in data["groups"]:
        lines += ["", "## " + md(g["title"]), "", tr(g["step"])]
        if g["seer"]:
            lines += [tr(SEER_NOTE)]
        if g["missing"]:
            lines += [tr("至少一行待补核") + " · " + " / ".join(tr(labels[k]) for k in g["missing"])]
        for item in g["rows"]:
            r = item["row"]
            numbers = [tr(labels[k]) + " " + md(r[k]) for k in ("effect", "ci95", "subgroup_p", "interaction_p")
                       if r.get(k) and (k != "interaction_p" or item["test"] == "formal")]
            lines += ["", f"- P{r['number']} · R{r['id']} · PDF {r['page']} · " + tr(seer.TESTS[item["test"]])
                      + (" · " + " · ".join(numbers) if numbers else ""), "  > " + md(r["quote"])]
    if data["proposals"]:
        lines += ["", "## " + tr("待补检的组合"), "", tr("仅按录入文字匹配，先核对同义词和分层定义。")]
        for p in data["proposals"]:
            lines.append(f"- {md(p['topic'])} · {tr('比较来源')} R{p['base']['id']}")
    return "\n".join(lines) + "\n"
