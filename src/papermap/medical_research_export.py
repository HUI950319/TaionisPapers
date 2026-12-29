"""Local protocol exports. Keep citations separate from decisions and unverified AI suggestions."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from xml.sax.saxutils import escape

from .i18n import L

MEDIA = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ris": "application/x-research-info-systems; charset=utf-8",
    "bib": "application/x-bibtex; charset=utf-8",
}
FIELDS = ("id", "pmid", "doi", "title", "authors", "journal", "year", "journal_issns", "abstract",
          "url", "paper_id", "trial", "library_conflict", "state", "note", "direction", "locator", "quality", "updated_at")
METRICS = ("jcr_year", "impact_factor", "jcr_quartiles", "jcr_categories", "journal_match",
           "cas_year", "cas_area", "cas_zone", "cas_top")


def _rows(view, records):
    catalog = view["catalog"]
    batches = {batch["id"]: batch["source"] for batch in view["searches"]}
    yield ("protocol_id", *FIELDS, "checks", "origins", "pubmed_enrichment", *METRICS,
           "ai_suggestion", "ai_reason", "ai_quote", "ai_model", "ai_created_at", "conflict_group")
    for r in records:
        metrics = r["metrics"] or {}
        jcr, cas = metrics.get("jcr") or {}, metrics.get("cas") or {}
        ai = r.get("suggestion") or {}
        origins = " | ".join(f"{i} {batches[i]}" for i in r["origins"])
        yield (view["plan"]["id"], *(r.get(k) for k in FIELDS), ", ".join(r["checks"]), origins,
               json.dumps(r.get("enrichment", {}), ensure_ascii=False), catalog.year if jcr else "",
               jcr.get("factor"), "/".join(jcr.get("quartiles", [])),
               json.dumps(jcr["categories"], ensure_ascii=False) if jcr else "",
               ("ISSN" if metrics["by_issn"] else "journal_title") if metrics else "",
               catalog.cas_year if cas else "", cas.get("area"), cas.get("zone"), cas.get("top"),
               *(ai.get(k) for k in ("decision", "reason", "quote", "model", "created_at")), r.get("conflict_group"))


def _text(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value) if value is not None else "")


def _csv(rows):
    def safe(value):
        text = _text(value)
        return "'" + text if re.match(r"^[\s\ufeff]*[=+@\-＝＋＠－]", text) else text

    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerows([safe(value) for value in row] for row in rows)
    return "\ufeff" + buf.getvalue()


def _column(n):
    name = ""
    while n:
        n, remainder = divmod(n - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _xlsx(rows):
    """One worksheet, no formulas, macros or external links. Identifiers stay text."""
    buf = io.BytesIO()
    rels = "http://schemas.openxmlformats.org/package/2006/relationships"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    sheet = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    mime = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as book:
        book.writestr("[Content_Types].xml", f"""<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
            <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
            <Default Extension="xml" ContentType="application/xml"/>
            <Override PartName="/xl/workbook.xml" ContentType="{mime}.sheet.main+xml"/>
            <Override PartName="/xl/worksheets/sheet1.xml" ContentType="{mime}.worksheet+xml"/></Types>""")
        book.writestr("_rels/.rels", f"""<Relationships xmlns="{rels}">
            <Relationship Id="rId1" Type="{office}/officeDocument" Target="xl/workbook.xml"/></Relationships>""")
        book.writestr("xl/workbook.xml", f"""<workbook xmlns="{sheet}" xmlns:r="{office}">
            <sheets><sheet name="Research" sheetId="1" r:id="rId1"/></sheets></workbook>""")
        book.writestr("xl/_rels/workbook.xml.rels", f"""<Relationships xmlns="{rels}">
            <Relationship Id="rId1" Type="{office}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>""")
        with book.open("xl/worksheets/sheet1.xml", "w") as out:
            out.write(f"""<worksheet xmlns="{sheet}"><sheetViews><sheetView workbookViewId="0">
                <pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>
                <sheetFormatPr defaultColWidth="20" defaultRowHeight="15"/><sheetData>""".encode())
            for index, row in enumerate(rows, 1):
                out.write(f'<row r="{index}">'.encode())
                for column, value in enumerate(row, 1):
                    cell = _text(value)
                    if len(cell.encode("utf-16-le")) > 65534:
                        raise ValueError(L("单元格超出 Excel 长度限制，请导出 CSV。"))
                    cell = re.sub(r"_(?=x[0-9a-fA-F]{4}_)", "_x005F_", escape(cell))
                    out.write((f'<c r="{_column(column)}{index}" t="inlineStr"><is>'
                               f'<t xml:space="preserve">{cell}</t></is></c>').encode())
                out.write(b"</row>")
            out.write(f'</sheetData><autoFilter ref="A1:{_column(len(row))}{index}"/></worksheet>'.encode())
    return buf.getvalue()


def _bib(value):
    special = {"\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return re.sub(r"[\\{}$&#_%~^]", lambda m: special.get(m[0], "\\" + m[0]), value)


def _citation(record, fmt):
    r = {k: " ".join(_text(record.get(k)).split()) for k in FIELDS}
    authors = [name.strip() for name in r["authors"].split(", ") if name.strip()]
    issns = [s[:4] + "-" + s[4:] for s in r["journal_issns"].split()]
    if fmt == "ris":
        fields = [("TY", "UNPB" if record.get("is_preprint") else "JOUR"), ("TI", r["title"])]
        fields += [("AU", name) for name in authors] + [("SN", s) for s in issns]
        fields += [("JO", r["journal"]), ("PY", r["year"]), ("DO", r["doi"]), ("AB", r["abstract"]),
                   ("DB", "PubMed" if r["pmid"] else ""), ("AN", r["pmid"]), ("UR", r["url"])]
        return "\n".join(f"{tag}  - {value}" for tag, value in fields if value) + "\nER  - \n"
    fields = [("title", r["title"]), ("author", " and ".join(authors)), ("journal", r["journal"]),
              ("year", r["year"]), ("issn", ", ".join(issns)), ("doi", r["doi"]), ("pmid", r["pmid"]),
              ("url", r["url"]), ("abstract", r["abstract"])]
    body = ",\n".join(f"  {key} = {{{_bib(value)}}}" for key, value in fields if value)
    kind = "misc" if record.get("is_preprint") else "article"
    return f"@{kind}{{research{record['id']},\n{body}\n}}\n"


def export(view, fmt, scope):
    records = [r for r in view["records"] if scope == "all" or r["state"] == "included"]
    if fmt in ("ris", "bib"):
        return "\n".join(_citation(r, fmt) for r in records)
    return (_xlsx if fmt == "xlsx" else _csv)(_rows(view, records))
