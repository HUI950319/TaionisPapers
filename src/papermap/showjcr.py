"""Optional, read-only journal metrics for literature tracking. No network or data exports."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path


def issns(*values) -> str:
    """Canonical, deduplicated print/electronic IDs for a journal, including ISSN-L."""
    numbers = set()
    for value in values:
        for item in value if isinstance(value, (tuple, list)) else [value]:
            if isinstance(item, str):
                numbers.update(match.replace("-", "").upper() for match in
                               re.findall(r"(?<!\w)\d{4}-?\d{3}[\dXx](?!\w)", item))
    return " ".join(sorted(numbers))


def _title(name):
    return " ".join((name or "").casefold().split())


def _index(index, record):
    for key in [*record["ids"].split(), _title(record["name"])]:
        if key:
            # Never pick a journal arbitrarily when a key is shared.
            index[key] = record if key not in index else None


def _match(index, ids, title):
    if not ids:
        return index.get(_title(title))
    matches = [index[i] for i in ids.split() if i in index]
    if matches and all(m is matches[0] for m in matches):
        return matches[0]
    return None


class Catalog:
    """Index the most recent separate-category JCR and CAS tables once per database revision."""

    def __init__(self, db):
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.year = max(int(t[-4:]) for t in tables if re.fullmatch(r"JCR20[0-9]{2}", t))
        self.cas_year = max((int(t[-4:]) for t in tables if re.fullmatch(r"FQBJCR20[0-9]{2}", t)), default=None)
        self.jcr, self.cas = {}, {}
        rows = db.execute(f"SELECT * FROM JCR{self.year}")
        columns = {column[0] for column in rows.description}
        indices = sorted(int(c[9:]) for c in columns if re.fullmatch(r"Category_[0-9]+", c))
        if not indices:  # Legacy combined categories cannot safely be assigned the same quartile.
            raise ValueError("Unsupported ShowJCR layout")
        for row in rows:
            categories = []
            for n in indices:
                name = row[f"Category_{n}"]
                if not name:
                    continue
                q = row[f"IF Quartile({self.year})_{n}"]
                rank = row[f"IF Rank({self.year})_{n}"]
                categories.append((name, q if q in ("Q1", "Q2", "Q3", "Q4") else "", rank or ""))
            factor = row[f"IF({self.year})"]
            _index(self.jcr, {"name": row["Journal"], "ids": issns(row["ISSN"], row["EISSN"]),
                              "factor": None if factor in ("", "N/A") else factor,
                              "categories": categories, "quartiles": sorted({q for _, q, _ in categories if q})})
        if self.cas_year:
            for row in db.execute(f"SELECT * FROM FQBJCR{self.cas_year}"):
                match = re.match(r"^([1-4])\b", str(row["大类分区"]))
                _index(self.cas, {"name": row["Journal"], "ids": issns(row["ISSN/EISSN"]),
                                  "area": row["大类"], "zone": match[1] if match else "", "top": row["Top"] == "是"})

    def lookup(self, item):
        if item["is_preprint"]:
            return None
        ids, name = item["journal_issns"], item["journal"]
        jcr = _match(self.jcr, ids, name)
        # The tables may list different ISSNs for a journal. Bridge only via a verified record.
        if not jcr and any(key in self.jcr for key in (ids.split() if ids else [_title(name)])):
            return None  # conflicting identifiers must not fall through to a partial CAS match
        cas = _match(self.cas, jcr["ids"] if jcr and jcr["ids"] else ids, name)
        if not jcr and not cas:
            return None
        return {"jcr": jcr, "cas": cas, "by_issn": bool(ids)}

    def annotate(self, items):
        for item in items:
            item["metrics"] = self.lookup(item)

    def eligible(self, registry, quartile, zone, minimum):
        """Filter before ranking and pagination. Never load candidate titles or abstracts."""
        selected = []
        rows = registry.query("SELECT id, journal, journal_issns, is_preprint FROM track_candidates WHERE is_preprint=0")
        for row in rows:
            metrics = self.lookup(row)
            if not metrics:
                continue
            jcr, cas = metrics["jcr"], metrics["cas"]
            if quartile and (not jcr or quartile not in jcr["quartiles"]):
                continue
            if zone and (not cas or cas["zone"] != zone):
                continue
            if minimum is not None:
                factor = jcr and jcr["factor"]
                if factor == "<0.1":
                    factor = 0  # only the lower bound is guaranteed
                if not isinstance(factor, (float, int)) or factor < minimum:
                    continue
            selected.append(row["id"])
        return json.dumps(selected)


@lru_cache(maxsize=1)
def _load(path, mtime_ns, size):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return Catalog(db)


def load(config):
    location = (config.raw.get("tracking") or {}).get("showjcr_db")
    if not location:
        return None
    try:
        path = Path(location).expanduser().resolve(strict=True)
        stat = path.stat()
        return _load(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, sqlite3.Error, IndexError, TypeError, ValueError, AttributeError):
        # A missing, outdated or partially synced catalogue must not prevent opening the inbox.
        return None
