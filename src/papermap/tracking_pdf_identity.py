"""Local identity checks for automatically retrieved PubMed full texts."""

from __future__ import annotations

import re
from pathlib import Path

from . import doi, pdf_tasks
from .medical_research import _title_key
from .pdf_extract import read_info

_REFERENCES = re.compile(r"^\s*(?:references|bibliography|literature cited)\b", re.I | re.M)
_BODY = re.compile(r"^\s*(?:abstract|summary|introduction|background|methods|results|discussion)\b", re.I | re.M)
_PMID = re.compile(r"\bPMID\s*[:：]?\s*(\d+)\b", re.I)
_ID_LINE = re.compile(r"^\s*(?:doi\b|(?:https?://)?(?:dx\.)?doi\.org/|10\.\d{4,9}/|PMCID\b|PMID\b)", re.I)
_PUBLISHED = re.compile(r"^\s*published\s*:?\s*\d{1,2}\s+[a-z]+\s+(?:19|20)\d{2}\b", re.I | re.M)
_FOOTER_DOI = re.compile(r"^\s*doi\s*[:：]?\s*(10\.\d{4,9}/\S+)\s*$", re.I | re.M)


def _visible_title(title: str, header: str) -> bool:
    # Require consecutive complete lines. A correction or commentary can quote the entire title.
    expected = _title_key({"title": title or ""})
    if not expected:
        return False
    lines = [_title_key({"title": line}) for line in header.splitlines() if line.strip()]
    for start in range(len(lines)):
        text = ""
        for line in lines[start:]:
            text += line
            if text == expected:
                return True
            if not expected.startswith(text):
                break
    return False


def check(path: Path, title: str, expected_doi: str | None, pmid: str) -> str:
    """Return a reason to withhold this PDF, or an empty string when both checks agree.

    Never use the download URL, generated filename, metadata title or citations as proof.
    Scans and uncertain layouts stay with the user for a manual decision.
    """
    try:
        info = pdf_tasks.run(read_info, path)
    except (OSError, RuntimeError):
        return "unverified"
    if info.error or info.is_supplement or not info.first_pages:
        return "unverified"
    first = _REFERENCES.split(info.first_pages[0], 1)[0]
    header = _BODY.split(first[:4000], 1)[0]
    if not _visible_title(title, header):
        return "title"
    claims = [line for line in [*header.splitlines(), info.info.get("subject", "")] if _ID_LINE.match(line)]
    pmids = {p for line in claims for p in _PMID.findall(line)}
    # Metadata (including XMP) and any unambiguous first-page DOI must agree.
    dois = set(doi.from_pdf_metadata({}, info.xmp))
    dois.update(hit.doi for hit in doi.from_pages(["\n".join(claims)]) if not hit.ref_like)
    # Some publishers repeat a standalone DOI beside a publication date below the abstract.
    footer = first[-2000:]
    if _PUBLISHED.search(footer):
        labels = [d for raw in _FOOTER_DOI.findall(footer) if (d := doi.normalize(raw))]
        if len(labels) >= 2:
            dois.update(labels)
    expected = doi.normalize(expected_doi)
    if pmids - {str(pmid)} or (expected and dois - {expected}) or len(dois) > 1:
        return "identifier"
    if (expected_doi and not expected) or not (expected in dois or str(pmid) in pmids):
        return "unverified"
    return ""
