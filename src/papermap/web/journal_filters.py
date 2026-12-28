"""Shared journal options for local library, tracking and research briefs."""
import math
from urllib.parse import urlencode

from fastapi import HTTPException

from .. import i18n, showjcr

ORDER = ("if_desc", "if_asc", "jcr_asc", "jcr_desc", "cas_asc", "cas_desc")


def page_metrics(name, context, registry, catalog):
    """Resolve abbreviated journals in partial rows without sending meta_json to other views or exports."""
    if name in ("awaiting.html", "trial_tidy.html"):
        ids = [r["id"] for group in context["groups"].values() for r in group]
    elif name == "project.html":
        ids = [r["id"] for r in context["ov"]["papers"]]
    elif name == "resources.html":
        ids = [r["paper_id"] for r in context["items"]]
    elif name == "search.html":
        ids = [g["paper"]["id"] for g in context["groups"]]
    elif name == "review.html":
        ids = [p["id"] for _, papers in context["pending"] for p in papers]
    else:
        return {}
    return {r["id"]: catalog.paper(r) for r in showjcr.paper_rows(registry, ids)}


def options(request, config, registry, *, library=False, clear=False):
    local = not request.state.remote
    catalog = showjcr.load(config) if local else None
    params = request.query_params if local and not clear else {}
    filters = {key: params[key] for key in ("jcr", "cas", "min_if", "journal_sort") if params.get(key)}
    quartile, zone = filters.get("jcr", ""), filters.get("cas", "")
    order = filters.get("journal_sort", "")
    try:
        minimum = float(filters["min_if"]) if "min_if" in filters else None
        if (minimum is not None and (not math.isfinite(minimum) or minimum < 0)
                or quartile not in ("", "Q1", "Q2", "Q3", "Q4") or zone not in ("", "1", "2", "3", "4")
                or order and order not in ORDER):
            raise ValueError
    except ValueError:
        raise HTTPException(400, i18n.translate(i18n.config_language(config), "请检查期刊筛选条件。")) from None
    ids = None
    if filters and catalog:
        ids = catalog.eligible(registry, quartile, zone, minimum, order=order, library=library)
    elif quartile or zone or minimum is not None:
        ids = "[]"  # A missing database must not silently undo a filter.
    configured = (config.raw.get("tracking") or {}).get("showjcr_db")
    return {
        "catalog": catalog,
        "journal_filters": filters,
        "journal_scope": "&" + urlencode(filters) if filters else "",
        "journal_unavailable": local and not catalog and bool(filters or configured),
    }, ids
