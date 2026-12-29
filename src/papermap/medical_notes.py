"""Portable Markdown notes and RIS for one saved manuscript version, without external writes."""
from __future__ import annotations

import html
import io
import re
import zipfile

from . import medical_manuscript as ms, medical_results, medical_transfer, paper_meta


def _literal(value):
    """Keep untrusted titles, quotations and imported text out of Markdown syntax."""
    text = html.escape(" ".join(str(value or "").split()), quote=False)
    return re.sub(r"([\\\[\]!*_\x60#|~$^])", r"\\\1", text)


def _line(line, labels):
    parts = []
    start = 0
    # Never treat text in a Zotero field as a local result identifier.
    for mark in re.finditer(r"\[\[([RZ])([1-9][0-9]*)\]\]", line):
        part = line[start:mark.start()]
        parts.append(_literal(part) + (" " if part.endswith((" ", "\t")) else ""))
        kind, rid = mark.groups()
        if kind == "R":
            parts.append(f"[R{rid}](evidence/R{rid}.md)")
        else:
            parts.append(_literal(labels.get(mark.group(), mark.group())))
        start = mark.end()
        if line[start:start+1].isspace():
            parts.append(" ")
    parts.append(_literal(line[start:]))
    return "".join(parts)


def export(config, registry, draft, version, tr):
    ms._require(draft > 0 and version > 0)
    state = ms.load(registry, draft, version)
    refs = state["refs"]
    ms._verified(config, registry, refs)
    main = ["# " + _literal(state["title"]), "", f"v{version}"]
    for section, label in ms.SECTIONS.items():
        text = state["sections"][section]
        if text.strip():
            main.extend(["", "## " + tr(label), ""])
            main.extend(_line(line, state["zotero"]) + "  " for line in text.splitlines())
    citations = {rid: [] for rid in refs}
    for key, rid, line in ms.claims(state["sections"]):
        section, index, _ = key.split("-")
        vote = state["reviews"].get(key, {}).get("vote", "pending")
        citations[rid].append(f"- {tr(ms.SECTIONS[section])} · {int(index)+1} · {tr(ms.VERDICTS[vote])}")
    out = io.BytesIO()
    papers = {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manuscript.md", "\n".join(main) + "\n")
        for rid, ref in refs.items():
            pid = ref["paper_id"]
            if pid not in papers:
                paper = dict(registry.get_paper(pid))
                paper.update(pmid=paper_meta.values(paper)["pmid"], metrics=None)
                papers[pid] = dict(paper=paper, rows=[], number=len(papers)+1)
            row = registry.one("SELECT * FROM medical_results WHERE id=? AND paper_id=? AND version=?",
                               (int(rid), pid, ref["version"]))
            if not row or not row["confirmed"] or row["revision"] != ref["revision"]:
                raise ms.Conflict(ms.STALE)
            papers[pid]["rows"].append(medical_results.result_row(row, ref["revision"]))
            lines = [f"# R{rid} · {_literal(ref['title'])}", "",
                     f"[{_literal(state['title'])} · v{version}](../manuscript.md)", "",
                     f"DOI {_literal(ref['doi']) or '—'} · PMID {papers[pid]['paper']['pmid'] or '—'}",
                     "", f"R{rid} · v{ref['version']} · PDF {ref['page']} · {_literal(ref['endpoint'])}",
                     "", "> " + _literal(ref["quote"])]
            if ref.get("methods_quote"):
                lines.extend(["", f"{tr('方法')} · PDF {ref['methods_page']}", "", "> " + _literal(ref["methods_quote"])])
            lines.extend(["", "## " + tr("引文核对记录"), "", *citations[rid]])
            bundle.writestr(f"evidence/R{rid}.md", "\n".join(lines) + "\n")
        if papers:
            bundle.writestr("zotero.ris", medical_transfer._references(list(papers.values()))["zotero.ris"])
    return out.getvalue()
