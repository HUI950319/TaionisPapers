"""Local-day limits for model work, shared by all workers using this library."""
from __future__ import annotations

from datetime import date

KINDS = ("rank", "review", "read")
SCHEMA = """
CREATE TABLE IF NOT EXISTS medical_daily_usage (
    day TEXT NOT NULL, kind TEXT NOT NULL, used INTEGER NOT NULL,
    PRIMARY KEY(day, kind)
);
"""


def limits(config) -> dict:
    raw = (config.raw.get("tracking") or {}).get("daily_limits") or {}
    return {kind: raw.get(kind) for kind in KINDS}


def summary(registry, config) -> dict:
    registry.ensure_schema(SCHEMA)
    rows = registry.query("SELECT kind, used FROM medical_daily_usage WHERE day=?", (date.today().isoformat(),))
    used = {r["kind"]: r["used"] for r in rows}
    return {kind: {"used": used.get(kind, 0), "limit": cap} for kind, cap in limits(config).items()}


def reserve(registry, config, kind: str, n: int) -> int:
    """Count attempts before sending a batch. A failed response still consumes the reservation."""
    if kind not in KINDS or type(n) is not int or n < 0:
        raise ValueError("Invalid daily budget request")
    if not n:
        return 0
    registry.ensure_schema(SCHEMA)
    with registry.transaction() as db:
        day = date.today().isoformat()
        cap = limits(config)[kind]
        if cap is not None:
            if type(cap) is not int or cap < 0:
                raise ValueError("请填写非负整数或留空。")
            row = db.execute("SELECT used FROM medical_daily_usage WHERE day=? AND kind=?", (day, kind)).fetchone()
            n = min(n, max(0, cap - (row["used"] if row else 0)))
        if n:
            db.execute("INSERT INTO medical_daily_usage(day,kind,used) VALUES (?,?,?) "
                       "ON CONFLICT(day,kind) DO UPDATE SET used=used+excluded.used", (day, kind, n))
        return n


def reserve_read(registry, config) -> None:
    if not reserve(registry, config, "read", 1):
        raise ValueError("今日精读已达上限。请明天再试，或在新文献追踪控制中心调整。")
