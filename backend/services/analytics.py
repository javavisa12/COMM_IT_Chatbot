"""Custom analytics served by the gateway MCP server (and the chatbot).

Every figure here is computed by Maximo itself (counts and server-side
group-by), so these reports stay fast even on large databases.
"""

import logging
from collections import Counter
from datetime import date, datetime, timedelta

from backend.services.answer_formatter import markdown_table
from backend.services.use_cases import (
    KPI_FOOTNOTE,
    OPEN_WO_WHERE,
    _fmt_count,
    maintenance_kpi_table,
)
from maximo_service import get_object_count, group_count

logger = logging.getLogger(__name__)

CORRECTIVE_WHERE = 'istask=0 and worktype in ["CM","EM"]'

# (label, min age in days, max age in days or None)
BACKLOG_BUCKETS = (
    ("0–7 days", 0, 7),
    ("8–30 days", 8, 30),
    ("31–90 days", 31, 90),
    ("91–365 days", 91, 365),
    ("Over 1 year", 366, None),
)


def _day(d: date) -> str:
    return f"{d.isoformat()}T00:00:00"


def _safe_count(object_name, where):
    try:
        return get_object_count(object_name, where=where)
    except Exception as error:  # noqa: BLE001 - one failed figure must not hide the rest
        logger.warning("Analytics count %s failed: %s", object_name, error)
        return None


def _pct(part, whole):
    if part is None or not whole:
        return "—"
    return f"{100 * part / whole:.0f}%"


def top_assets_table(counts, count_label, limit=10, entity="Asset"):
    counts = counts if isinstance(counts, Counter) else Counter(dict(counts))
    return markdown_table(
        ["Rank", entity, count_label],
        [[rank, asset, f"{total:,}"]
         for rank, (asset, total) in enumerate(counts.most_common(limit), start=1)],
        right_align=(0, 2),
    )


def maintenance_dashboard(today: date | None = None) -> str:
    """Maintenance KPIs plus top assets by work orders and by PMs, as tables."""

    today = today or datetime.utcnow().date()
    lines = [
        "**Maintenance Dashboard**",
        f"_As of {today:%d %b %Y}_",
        "",
        maintenance_kpi_table(),
        "",
        KPI_FOOTNOTE,
    ]
    sections = (
        ("Top 10 assets by work orders", "(all time, all statuses)", "MXAPIWO", "Work orders"),
        ("Top 10 assets by PM count", "(all PM records)", "MXAPIPM", "PMs"),
    )
    for title, scope, object_name, label in sections:
        try:
            counts = group_count(object_name, "assetnum", limit=10)
        except Exception as error:  # noqa: BLE001
            logger.warning("Dashboard %s failed: %s", title, error)
            lines.extend(["", f"_{title}: unavailable (Maximo query failed)._"])
            continue
        if counts:
            lines.extend(["", f"**{title}** {scope}", "", top_assets_table(counts, label)])
    return "\n".join(lines)


def work_order_backlog_aging(today: date | None = None) -> str:
    """Open work orders bucketed by how long ago they were reported."""

    today = today or datetime.utcnow().date()
    total = _safe_count("MXAPIWO", OPEN_WO_WHERE)
    rows, counted = [], 0
    for label, min_days, max_days in BACKLOG_BUCKETS:
        where = OPEN_WO_WHERE
        # Reported on or before (today - min_days) and after (today - max_days - 1).
        where += f' and reportdate<"{_day(today - timedelta(days=min_days - 1))}"' if min_days else ""
        if max_days is not None:
            where += f' and reportdate>="{_day(today - timedelta(days=max_days))}"'
        count = _safe_count("MXAPIWO", where)
        counted = None if count is None or counted is None else counted + count
        rows.append([label, _fmt_count(count), _pct(count, total)])
    if total is not None and counted is not None and total > counted:
        rows.append(["No report date", _fmt_count(total - counted), _pct(total - counted, total)])

    lines = [
        "**Work Order Backlog Aging**",
        f"_As of {today:%d %b %Y} · {_fmt_count(total)} open work orders_",
        "",
        markdown_table(["Age (since reported)", "Open WOs", "Share"], rows, right_align=(1, 2)),
        "",
        KPI_FOOTNOTE,
    ]
    return "\n".join(lines)


def pm_compliance(today: date | None = None) -> str:
    """How many active PMs are on schedule, overdue, or due soon."""

    today = today or datetime.utcnow().date()
    active = _safe_count("MXAPIPM", 'status="ACTIVE"')
    overdue = _safe_count("MXAPIPM", f'status="ACTIVE" and nextdate<"{_day(today)}"')
    due_week = _safe_count(
        "MXAPIPM",
        f'status="ACTIVE" and nextdate>="{_day(today)}" '
        f'and nextdate<"{_day(today + timedelta(days=8))}"',
    )
    on_schedule = None if active is None or overdue is None else active - overdue

    rows = [
        ["Active PMs", _fmt_count(active), "100%" if active else "—"],
        ["On schedule", _fmt_count(on_schedule), _pct(on_schedule, active)],
        ["Overdue", _fmt_count(overdue), _pct(overdue, active)],
        ["Due in the next 7 days", _fmt_count(due_week), _pct(due_week, active)],
    ]
    lines = [
        "**PM Compliance**",
        f"_As of {today:%d %b %Y}_",
        "",
        markdown_table(["Measure", "PMs", "Share"], rows, right_align=(1, 2)),
        "",
        "_Overdue = active PM whose next due date is before today._",
    ]
    return "\n".join(lines)


def top_assets_by_corrective_work(days: int = 365, limit: int = 10, today: date | None = None) -> str:
    """Assets with the most corrective/emergency work orders in the last N days."""

    today = today or datetime.utcnow().date()
    where = CORRECTIVE_WHERE + f' and reportdate>="{_day(today - timedelta(days=days))}"'
    counts = group_count("MXAPIWO", "assetnum", where=where, limit=limit)
    if not counts:
        return f"No corrective or emergency work orders were reported in the last {days} days."
    return "\n".join([
        f"**Top {limit} assets by corrective work** (CM + EM, last {days} days)",
        "",
        top_assets_table(counts, "Corrective WOs", limit=limit),
    ])


# ------------------------------------------------------------------ rankings

RANKINGS = {
    # key: (object, group column, entity label, count label, scope note)
    "asset_work_orders": ("MXAPIWO", "assetnum", "Asset", "Work orders", "all work orders, all statuses"),
    "asset_pms": ("MXAPIPM", "assetnum", "Asset", "PMs", "all PM records"),
    "site_work_orders": ("MXAPIWO", "siteid", "Site", "Work orders", "all work orders, all statuses"),
    "site_assets": ("MXAPIASSET", "siteid", "Site", "Assets", "all assets"),
    "vendor_contracts": ("MXAPICONTRACT", "vendor", "Vendor", "Contracts", "all contracts"),
}


def ranking_answer(key: str, limit: int = 10) -> str:
    """'Which X has the most Y' – top N from Maximo's own group-by."""

    object_name, column, entity, count_label, scope = RANKINGS[key]
    noun = count_label if count_label[:2].isupper() else count_label.lower()  # keep "PMs"
    try:
        counts = group_count(object_name, column, limit=limit)
    except Exception as error:  # noqa: BLE001
        return f"Maximo could not rank {entity.lower()}s by {noun}: {error}"
    if not counts:
        return f"No {noun} were found."
    top_value, top_count = counts[0]
    ties = [value for value, count in counts if count == top_count]
    lead = (f"**{top_value}** has the most {noun} ({top_count:,})." if len(ties) == 1
            else f"**{len(ties)} {entity.lower()}s are tied** for the most {noun} "
                 f"({top_count:,} each): {', '.join(ties[:5])}{'…' if len(ties) > 5 else ''}.")
    return "\n".join([
        f"**Top {len(counts)} {entity.lower()}s by {noun}**",
        "",
        lead,
        "",
        top_assets_table(counts, count_label, limit=limit, entity=entity),
        "",
        f"_Counted by Maximo across {scope}._",
    ])


def status_breakdown(object_name="MXAPIWO", label="Work orders") -> str:
    try:
        total = get_object_count(object_name)
        groups = group_count(object_name, "status", limit=30)
    except Exception as error:  # noqa: BLE001
        return f"Maximo could not break {label.lower()} down by status: {error}"
    rows = [[status, f"{count:,}", _pct(count, total)] for status, count in groups]
    counted = sum(count for _, count in groups)
    if total and total > counted:
        rows.append(["(no status)", f"{total - counted:,}", _pct(total - counted, total)])
    return "\n".join([
        f"**{label} by status** — {_fmt_count(total)} in total",
        "",
        markdown_table(["Status", "Count", "Share"], rows, right_align=(1, 2)),
        "",
        "_All records, including completed, closed and cancelled ones._",
    ])


def compare_sites(object_name, label, sites) -> str:
    rows = []
    counts = {}
    for site in sites:
        counts[site] = _safe_count(object_name, f'siteid="{site}"')
        rows.append([site, _fmt_count(counts[site])])
    lines = [f"**{label} by site: {' vs '.join(sites)}**", "",
             markdown_table(["Site", label], rows, right_align=(1,))]
    known = [c for c in counts.values() if c is not None]
    if len(known) == 2:
        (a, ca), (b, cb) = counts.items()
        if ca == cb:
            lines.extend(["", f"Both sites have {ca:,} {label.lower()}."])
        else:
            more, less = (a, b) if ca > cb else (b, a)
            lines.extend(["", f"**{more}** has {abs(ca - cb):,} more {label.lower()} than {less}."])
    return "\n".join(lines)


# ---------------------------------------------------------------- hotspots

def maintenance_hotspots(candidates: int = 15, limit: int = 10) -> str:
    """Locations needing attention: open WOs weighted by priority-1 and emergency work."""

    try:
        open_by_location = group_count("MXAPIWO", "location", where=OPEN_WO_WHERE, limit=candidates)
    except Exception as error:  # noqa: BLE001
        return f"Maximo could not rank locations: {error}"
    if not open_by_location:
        return "There are no open work orders, so there are no hotspots."
    scored = []
    for location, open_count in open_by_location:
        loc_where = f'{OPEN_WO_WHERE} and location="{location}"'
        p1 = _safe_count("MXAPIWO", loc_where + " and wopriority=1") or 0
        em = _safe_count("MXAPIWO", loc_where + ' and worktype="EM"') or 0
        scored.append((open_count + 5 * p1 + 3 * em, location, open_count, p1, em))
    scored.sort(reverse=True)
    rows = [[rank, loc, f"{score:,}", f"{open_count:,}", f"{p1:,}", f"{em:,}"]
            for rank, (score, loc, open_count, p1, em) in enumerate(scored[:limit], start=1)]
    top = scored[0]
    return "\n".join([
        "**Maintenance hotspots** (locations with the heaviest open workload)",
        "",
        f"Highest attention: **{top[1]}** – {top[2]:,} open work orders, {top[3]:,} priority 1, {top[4]:,} emergency.",
        "",
        markdown_table(["Rank", "Location", "Score", "Open WOs", "Priority 1", "Emergency"], rows,
                       right_align=(0, 2, 3, 4, 5)),
        "",
        f"_Score = open + 5 × priority 1 + 3 × emergency. Ranked among the {candidates} locations "
        "with the most open work orders. Open = not completed, closed or cancelled; tasks excluded._",
    ])


# ------------------------------------------------------------------ trend

def monthly_work_order_trend(months: int = 12, today: date | None = None) -> str:
    """Work orders reported per month for the last N months (tasks excluded)."""

    today = today or datetime.utcnow().date()
    starts = []
    first = date(today.year, today.month, 1)
    for i in range(months - 1, -1, -1):
        y, m = divmod(first.year * 12 + first.month - 1 - i, 12)
        starts.append(date(y, m + 1, 1))
    rows, counts = [], []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else date(start.year + (start.month == 12), start.month % 12 + 1, 1)
        count = _safe_count("MXAPIWO", f'istask=0 and reportdate>="{_day(start)}" and reportdate<"{_day(end)}"')
        counts.append(count)
        label = f"{start:%b %Y}" + (" (to date)" if start == first else "")
        rows.append([label, _fmt_count(count)])
    complete = [c for c in counts[:-1] if c is not None]
    trend = "—"
    if len(complete) >= 6:
        recent, earlier = sum(complete[-3:]), sum(complete[-6:-3])
        if earlier == recent:
            trend = "Stable"
        elif earlier == 0:
            trend = "Increasing"
        else:
            change = 100 * (recent - earlier) / earlier
            trend = ("Increasing" if change > 10 else "Decreasing" if change < -10 else "Stable") + f" ({change:+.0f}%)"
    return "\n".join([
        f"**Work orders reported per month** (last {months} months)",
        "",
        markdown_table(["Month", "Work orders"], rows, right_align=(1,)),
        "",
        f"**Trend:** {trend} – last 3 complete months vs the 3 before.",
        "",
        "_Task sub-work-orders excluded. The current month is partial._",
    ])


# ---------------------------------------------------------------- asset 360

def asset_360(assetnum: str) -> str:
    """One-page view of an asset: details, workload, PMs and recommended actions."""

    from backend.services import recommendations
    from backend.services.presentation import record_card
    from maximo_service import get_asset

    assetnum = (assetnum or "").strip().upper()
    try:
        rows = get_asset(assetnum, select="assetnum,description,status,siteid,location,parent,"
                                         "assettype,manufacturer,serialnum,installdate").get("member", [])
    except Exception as error:  # noqa: BLE001
        return f"Maximo could not return asset {assetnum}: {error}"
    if not rows:
        return f"Asset **{assetnum}** was not found in Maximo."
    asset = rows[0]
    asset_q = f'assetnum="{assetnum}"'
    evidence = recommendations.gather_asset_evidence(assetnum)
    open_em = _safe_count("MXAPIWO", f'{OPEN_WO_WHERE} and {asset_q} and worktype="EM"')
    done = _safe_count("MXAPIWO", f'istask=0 and {asset_q} and status in ["COMP","CLOSE"]')
    recs = recommendations.evaluate_rules(evidence)
    attention = recs[0]["priority"] if recs else "None"

    lines = [
        record_card(f"Asset 360: {assetnum}", [
            ("Description", asset.get("description")), ("Status", asset.get("status")),
            ("Site", asset.get("siteid")), ("Location", asset.get("location")),
            ("Parent asset", asset.get("parent")), ("Type", asset.get("assettype")),
            ("Manufacturer", asset.get("manufacturer")), ("Serial number", asset.get("serialnum")),
            ("Installed", asset.get("installdate")),
        ]),
        "",
        "**Maintenance overview**",
        "",
        markdown_table(["Measure", "Value"], [
            ["Open work orders", _fmt_count(evidence["open_wos"])],
            ["Open emergency work orders", _fmt_count(open_em)],
            ["Waiting on material", _fmt_count(evidence["waiting_material"])],
            ["Completed / closed work orders", _fmt_count(done)],
            [f"Corrective + emergency (last {recommendations.RULES['window_days']} days)",
             _fmt_count(evidence["corrective_recent"])],
            ["Active PMs", _fmt_count(evidence["active_pms"])],
            ["Overdue PMs", _fmt_count(len(evidence["overdue_pms"]))],
        ], right_align=(1,)),
        "",
        f"**Attention level:** {attention}",
    ]
    if recs:
        lines.extend(["", markdown_table(["Priority", "Recommended action", "Why"],
                                         [[r["priority"], r["action"], r["why"]] for r in recs[:4]])])
    lines.extend(["", KPI_FOOTNOTE])
    return "\n".join(lines)
