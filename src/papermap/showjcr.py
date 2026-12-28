"""Optional, read-only journal metrics for library papers and literature tracking. No network or data exports."""
from __future__ import annotations

import json
import math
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
    return " ".join(str(name or "").casefold().split())


def _factor(value):
    if value == "<0.1":
        return 0  # Only the lower bound is guaranteed.
    try:
        value = float(value)
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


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


# Avoid bringing long abstracts and reference lists into journal filters and list views.
PAPER_META = """CASE WHEN json_valid(meta_json) THEN
        json_object('journal',json_extract(meta_json,'$.journal'),'type',json_extract(meta_json,'$.type'),
                    'journal_issns',json_extract(meta_json,'$.journal_issns'),'issn',json_extract(meta_json,'$.issn'),
                    'ISSN',json_extract(meta_json,'$.ISSN'),'eissn',json_extract(meta_json,'$.eissn'))
        END AS meta_json"""


def paper_rows(registry, ids=None):
    sql = f"SELECT id, journal, {PAPER_META} FROM papers"
    if ids is None:
        return registry.query(sql + " ORDER BY id DESC")
    return registry.query(sql + " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)) if ids else []


class Catalog:
    """Index the most recent separate-category JCR and CAS tables once per database revision."""

    def __init__(self, db):
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.year = max(int(t[-4:]) for t in tables if re.fullmatch(r"JCR20[0-9]{2}", t))
        self.cas_year = max((int(t[-4:]) for t in tables if re.fullmatch(r"FQBJCR20[0-9]{2}", t)), default=None)
        self.history = {}
        for table in sorted(tables):
            if not re.fullmatch(r"JCR20[0-9]{2}", table) or int(table[-4:]) >= self.year:
                continue
            year = int(table[-4:])
            rows = db.execute(f"SELECT * FROM {table}")
            if not {"Journal", "ISSN", f"IF({year})"} <= {col[0] for col in rows.description}:
                continue
            index = self.history[year] = {}
            for row in rows:
                data = {key.lower(): row[key] for key in row.keys()}
                _index(index, {"name": row["Journal"], "ids": issns(row["ISSN"], data.get("eissn")),
                               "factor": row[f"IF({year})"]})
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
            number = _factor(factor)
            _index(self.jcr, {"name": row["Journal"], "ids": issns(row["ISSN"], row["EISSN"]),
                              "factor": factor if number is not None else None, "value": number,
                              "band": sum(number >= cutoff for cutoff in (3, 5, 10)) if number is not None else None,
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

    def factors(self, metrics):
        """Historical IF only. Legacy multi-category rows do not attribute a quartile to each field."""
        journal = metrics["jcr"] or metrics["cas"]
        values = []
        for year, index in self.history.items():
            previous = _match(index, journal["ids"], journal["name"])
            if previous and _factor(previous["factor"]) is not None:
                values.append((year, previous["factor"]))
        if metrics["jcr"] and journal["factor"] is not None:
            values.append((self.year, journal["factor"]))
        return values

    def paper(self, row):
        """Also accepts partial bibliographic rows, such as search results."""
        data = dict(row)
        meta = data.get("meta_json") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        if not isinstance(meta, dict):
            meta = {}
        title = data.get("journal") or meta.get("journal") or ""
        ids = issns(data.get("journal_issns"))
        if not meta.get("journal") or _title(title) == _title(meta["journal"]):
            ids = issns(ids, meta.get("journal_issns"), meta.get("issn"), meta.get("ISSN"), meta.get("eissn"))
        preprint = data.get("is_preprint") or meta.get("type") in ("posted-content", "preprint")
        return self.lookup({"journal": title, "journal_issns": ids, "is_preprint": preprint})

    def annotate(self, items):
        for item in items:
            item["metrics"] = self.lookup(item)

    def eligible(self, registry, quartile, zone, minimum, *, order="", library=False):
        """Return matching IDs before paging. Break ties by newest ID and always put missing metrics last."""
        if library:
            rows = paper_rows(registry)
        else:
            rows = registry.query("SELECT id,journal,journal_issns,is_preprint FROM track_candidates ORDER BY id DESC")
        selected, missing = [], []
        metric, _, direction = order.partition("_")
        for row in rows:
            metrics = (self.paper(row) if library else self.lookup(row)) or {}
            jcr, cas = metrics.get("jcr") or {}, metrics.get("cas") or {}
            quartiles = jcr.get("quartiles") or []
            if quartile and quartile not in quartiles:
                continue
            if zone and cas.get("zone") != zone:
                continue
            factor = jcr.get("value")
            if minimum is not None and (factor is None or factor < minimum):
                continue
            value = {"if": factor, "jcr": quartiles[0] if quartiles else None, "cas": cas.get("zone") or None}.get(metric)
            if value is None:
                missing.append(row["id"])
            else:
                selected.append((row["id"], value))
        selected.sort(key=lambda pair: pair[1], reverse=direction == "desc")
        return json.dumps([key for key, _ in selected] + missing)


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
