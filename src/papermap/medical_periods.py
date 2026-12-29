"""Calendar windows and paired, source-linked evidence for local medical briefs."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

from . import digest, evidence, query
from .i18n import L

LABELS = {"day": L("医学日报"), "week": L("医学周报"), "month": L("医学月报"),
          "quarter": L("医学季报"), "year": L("医学年报")}
KINDS = {"support": L("与既有证据同向"), "challenge": L("挑战既有证据"), "review": L("需核对原文或立场")}
CHECKS = {"cohort": L("队列 / 人群"), "exposure": L("暴露 / 干预"), "reference": L("参照组"),
          "endpoint": L("结局 / 时间点"), "time_zero": L("随访起点")}
NOTE = L("按同一研究问题、同一维度匹配不同论文。方向取自证据笔记的立场。定位原句不代表研究可比或支持具体论断。")


def key(kind, day):
    return {"day": day.isoformat(), "week": digest.week_key(day), "month": day.isoformat()[:7],
            "quarter": f"{day.year:04}-Q{(day.month-1)//3+1}", "year": f"{day.year:04}"}[kind]


def calendar(period, today):
    if period == "rolling":
        return "week", today - timedelta(days=6), today
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", period):
        start = end = date.fromisoformat(period)
        kind = "day"
    elif re.fullmatch(r"[0-9]{4}(?:-Q[1-4])?", period):
        kind = "year" if len(period) == 4 else "quarter"
        quarter = int(period[-1]) if kind == "quarter" else 1
        start = date(int(period[:4]), (quarter-1)*3+1, 1)
        end = (date(start.year, quarter*3+1, 1) - timedelta(days=1)
               if kind == "quarter" and quarter < 4 else date(start.year, 12, 31))
    else:
        kind = "month" if re.fullmatch(r"[0-9]{4}-[0-9]{2}", period) else "week"
        first, after = digest.period_range(kind, period)
        start, end = first.date(), after.date()-timedelta(days=1)
    if start > today:
        raise ValueError("Future period")
    return kind, start, end


def bounds(start, end):
    # Convert both midnights independently. Local days need not last 24 hours.
    return tuple(datetime.combine(day, datetime.min.time()).astimezone(timezone.utc).isoformat(timespec="seconds")
                 for day in (start, end + timedelta(days=1)))


def describe(period, today):
    kind, start, stop = calendar(period, today)
    end = min(today, stop)
    before = start - timedelta(days=1)
    if period == "rolling":
        compare_start = before - timedelta(days=6)
    else:
        _, compare_start, _ = calendar(key(kind, before), today)
    return dict(kind=kind, heading=LABELS[kind], partial=stop > today,
                tabs=[(key(k, today), title) for k, title in LABELS.items()],
                previous=key(kind, before), current=digest.week_key(today),
                following=key(kind, end + timedelta(days=1)) if end < today else "",
                comparison={"start": compare_start.isoformat(), "end": before.isoformat()},
                comparison_bounds=bounds(compare_start, before))


def revision(registry, root, pid):
    if root is not None:
        try:
            path = query.pdf_for(root, registry, pid)
            if path:
                return evidence.document_revision(path)
        except (OSError, ValueError):
            pass
    return ""


def _flat(text):
    return " ".join(text.split())


def evidence_pairs(registry, root, window):
    """One earlier, distinct paper per new entry, no inference from topic scores."""
    recent = registry.query("""
        SELECT e.*,q.title AS question,p.title AS paper,
               (SELECT o.id FROM evidence_entries o JOIN papers op ON op.id=o.paper_id
                WHERE o.question_id=e.question_id AND o.dimension=e.dimension AND o.paper_id<>e.paper_id
                  AND op.status!='ignored' AND o.created_at<? ORDER BY o.created_at DESC,o.id DESC LIMIT 1) prior
        FROM evidence_entries e JOIN evidence_questions q ON q.id=e.question_id
        JOIN papers p ON p.id=e.paper_id WHERE q.status='active' AND p.status!='ignored'
          AND e.created_at>=? AND e.created_at<? AND prior IS NOT NULL
        ORDER BY e.created_at DESC,e.id DESC LIMIT 12""", (window[0], *window))
    if not recent:
        return []
    has_index = registry.one("SELECT 1 FROM sqlite_master WHERE name='search_index'")
    result_columns = {r[1] for r in registry.query("PRAGMA table_info(medical_results)")}
    has_rows = {"revision", "confirmed", "page", "quote", "fields_json"} <= result_columns
    revisions = {}

    def side(row):
        pid, page = row["paper_id"], row["page"]
        if pid not in revisions:
            revisions[pid] = revision(registry, root, pid)
        current = bool(revisions[pid]) and revisions[pid] == row["revision"]
        quote = _flat(row["quote"])
        located = bool(current and quote and row["source"] == "native" and has_index and any(
            quote in _flat(r["body"]) for r in registry.query(
                "SELECT body FROM search_index WHERE paper_id=? AND kind='page' AND page=?", (pid, page))))
        # Do not borrow fields from a different outcome merely because it is on the same page.
        linked = []
        if located and has_rows:
            linked = [r for r in registry.query("""SELECT id,quote,fields_json FROM medical_results
                WHERE paper_id=? AND page=? AND confirmed=1 AND revision=?""",
                (pid, page+1, revisions[pid])) if _flat(r["quote"]) == quote]
        fields = json.loads(linked[0]["fields_json"]) if len(linked) == 1 else {}
        return dict(id=row["id"], pid=pid, title=row["paper"], quote=row["quote"], page=page+1, located=located,
                    date=datetime.fromisoformat(row["created_at"]).astimezone().date().isoformat(),
                    url=evidence.anchor_path(row), stance=evidence.STANCES.get(row["stance"], evidence.STANCES["pending"]),
                    result=linked[0]["id"] if len(linked) == 1 else None, fields=fields)

    pairs = []
    for row in recent:
        earlier = registry.one("""SELECT o.*,p.title AS paper FROM evidence_entries o JOIN papers p ON p.id=o.paper_id
            WHERE o.id=? AND p.status!='ignored'""", (row["prior"],))
        if not earlier:
            continue
        old, new = side(earlier), side(row)
        kind = "review"
        if old["located"] and new["located"] and {row["stance"], earlier["stance"]} <= {"supports", "opposes"}:
            kind = "support" if row["stance"] == earlier["stance"] else "challenge"
        checks = []
        for k, label in CHECKS.items():
            a, b = old["fields"].get(k, ""), new["fields"].get(k, "")
            state = L("信息不足") if not (a and b) else L("文本一致") if a == b else L("需比对")
            checks.append({"label": label, "old": a, "new": b, "state": state})
        pairs.append(dict(qid=row["question_id"], question=row["question"], kind=kind, label=KINDS[kind],
                          dimension=evidence.DIMENSIONS.get(row["dimension"], row["dimension"]),
                          old=old, new=new, checks=checks))
    return pairs


def opportunities(registry, window):
    return [dict(row) for row in registry.query("""
        SELECT g.id,g.text,q.id AS qid,q.title FROM question_gaps g JOIN evidence_questions q ON q.id=g.question_id
        WHERE g.status='open' AND q.status='active' AND g.created_at>=? AND g.created_at<?
        ORDER BY g.created_at DESC,g.id DESC LIMIT 12""", window)]


def markdown(data, tr, plain):
    c = data["comparison"]
    lines = ["", "## " + tr("与前一期比较"), "",
             f"{c['start']} – {c['end']} · {tr('全部候选')} {c['total']} → {data['total']} · "
             f"{tr('高分候选')} {c['high']} → {data['high']}"]
    if data["partial"]:
        lines.append(tr("本期尚未结束，前期为完整周期。"))
    for topic in data["topics"][:-1]:
        if topic["lenses"]:
            lines.append(f"- {tr(topic['label'])} · {tr('高分候选')} {c['topics'][topic['key']]} → {topic['high']}")
    lines += ["", "## " + tr("新旧证据对照"), "", tr(NOTE)]
    for p in data["pairs"]:
        lines += ["", f"### {tr(p['label'])} · {plain(p['question'])} · {tr(p['dimension'])}"]
        for name, item in [(L("前期摘录"), p["old"]), (L("本期摘录"), p["new"])]:
            state = L("已定位原句") if item["located"] else L("需核对原文")
            lines += [f"- {tr(name)} · {item['date']} · P{item['pid']} · {plain(item['title'])} · "
                      f"PDF {item['page']} · {tr(item['stance'])} · {tr(state)}", "  " + plain(item["quote"])]
        for check in p["checks"]:
            lines.append(f"- {tr(check['label'])} · {plain(check['old']) or '—'} / "
                         f"{plain(check['new']) or '—'} · {tr(check['state'])}")
    if not data["pairs"]:
        lines.append(tr("本期暂无可配对的跨文献摘录。"))
    lines += ["", "## " + tr("新增研究机会"), ""]
    for gap in data["opportunities"]:
        lines.append(f"- {plain(gap['title'])} · {plain(gap['text'])}")
    if not data["opportunities"]:
        lines.append(tr("本期暂无新增且仍开放的证据缺口。"))
    return lines
