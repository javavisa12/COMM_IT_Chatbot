"""Implement the six Maximo MCP Assistant scenarios without bloating routers.py."""

import logging
import re
from datetime import datetime, timezone

import requests

from backend.services.answer_formatter import markdown_table
from backend.services.load_more import more_line, register_table
from backend.services.presentation import records_table
from maximo_service import (
    MaximoConfigurationError,
    get_asset,
    get_object,
    get_object_count,
)

logger = logging.getLogger(__name__)

# One definition of "open work order" for every KPI (dashboard, digest, brief):
# not completed / closed / cancelled, and not a task sub-work-order (tasks
# belong to a parent WO and would otherwise be counted twice).
OPEN_WO_WHERE = 'status!="COMP" and status!="CLOSE" and status!="CAN" and istask=0'

MAINTENANCE_KPIS = (
    ("Assets (total)", "MXAPIASSET", None),
    ("Assets operating", "MXAPIASSET", 'status="OPERATING"'),
    ("Open work orders", "MXAPIWO", OPEN_WO_WHERE),
    ("Open priority 1 work orders", "MXAPIWO", OPEN_WO_WHERE + " and wopriority=1"),
    ("Open emergency work orders", "MXAPIWO", OPEN_WO_WHERE + ' and worktype="EM"'),
    ("Active PMs", "MXAPIPM", 'status="ACTIVE"'),
)

KPI_FOOTNOTE = (
    "_Open = not completed, closed or cancelled. "
    "Task sub-work-orders are not counted separately._"
)


def get_maintenance_kpis(kpis=MAINTENANCE_KPIS):
    """Return [(label, count or None)]; None means that Maximo query failed."""

    results = []
    for label, object_name, where in kpis:
        try:
            results.append((label, get_object_count(object_name, where=where)))
        except Exception as error:  # noqa: BLE001 - one failed KPI must not hide the rest
            logger.warning("KPI %s query failed: %s", label, error)
            results.append((label, None))
    return results


def maintenance_kpi_table(kpis=MAINTENANCE_KPIS):
    """Markdown KPI table plus a warning line when any query failed."""

    results = get_maintenance_kpis(kpis)
    lines = [markdown_table(
        ["KPI", "Count"],
        [[label, _fmt_count(count)] for label, count in results],
        right_align=(1,),
    )]
    failed = sum(count is None for _, count in results)
    if failed:
        lines.extend(["", f"⚠️ {failed} of {len(results)} Maximo queries failed, so some figures are missing."])
    return "\n".join(lines)


def format_daily_maintenance_digest():
    """Plain-text digest for Teams, using the same KPI definitions as the dashboard."""

    lines = ["Maintenance Digest", ""]
    for label, count in get_maintenance_kpis():
        lines.append(f"{label}: {_fmt_count(count)}")
    lines.extend(["", "Open = not completed, closed or cancelled; task sub-work-orders excluded."])
    return "\n".join(lines)


def _overdue_days(pm):
    return _days_overdue(pm.get("nextdate"), datetime.now(timezone.utc).date())


BRIEF_TABLES = {
    "brief:overdue_pms": ([
        ("PM", "pmnum"), ("Asset", "assetnum"), ("Site", "siteid"), ("Due date", "nextdate"),
        ("Days overdue", _overdue_days), ("Description", "description"),
    ], (4,)),
    "brief:emergency": ([
        ("Work order", "wonum"), ("Status", "status"), ("Asset", "assetnum"), ("Site", "siteid"),
        ("Priority", "wopriority"), ("Description", "description"),
    ], (4,)),
    "brief:unassigned": ([
        ("Work order", "wonum"), ("Status", "status"), ("Site", "siteid"),
        ("Priority", "wopriority"), ("Description", "description"),
    ], (3,)),
    "asset:work_orders": ([
        ("Work order", "wonum"), ("Status", "status"), ("Type", "worktype"), ("Priority", "wopriority"),
        ("Reported", "reportdate"), ("Finished", "actfinish"), ("Description", "description"),
    ], (3,)),
    "approvals:po": ([
        ("PO", "ponum"), ("Vendor", "vendor"), ("Site", "siteid"), ("Description", "description"),
    ], ()),
    "approvals:pr": ([
        ("PR", "prnum"), ("Requested by", "requestedby"), ("Site", "siteid"), ("Description", "description"),
    ], ()),
}
for _name, (_columns, _right) in BRIEF_TABLES.items():
    register_table(_name, _columns, _right)


def _table_with_more(name, rows, object_name, where, total, select=None, order_by=None):
    """Table plus 'Showing X of Y · Show more' when Maximo has more rows than shown."""
    columns, right_align = BRIEF_TABLES[name]
    has_more = total is not None and total > len(rows)
    lines = [records_table(rows, columns, right_align=right_align, drop_empty=not has_more)]
    if has_more:
        lines.extend(["", more_line(name, object_name, where, len(rows), total,
                                    select=select, order_by=order_by)])
    return lines


def supervisor_morning_brief_requested(question: str) -> bool:
    text = (question or "").lower()
    return any(
        phrase in text
        for phrase in (
            "morning brief",
            "supervisor brief",
            "supervisor morning brief",
            "daily maintenance brief",
            "daily brief",
            "overdue pm",
            "overdue pms",
            "unassigned jobs",
            "unassigned work orders",
        )
    )


def _brief_section(object_name, where, select=None, order_by=None, sample_size=5):
    """Return (total, rows, error) for one brief section.

    On failure total/rows are None so the brief never shows a misleading 0.
    """

    try:
        total = get_object_count(object_name, where=where)
        rows = []
        if select:
            rows = get_object(
                object_name,
                where=where,
                page_size=sample_size,
                select=select,
                order_by=order_by,
            ).get("member", [])
        return total, rows, None
    except Exception as error:  # noqa: BLE001 - one failed section must not hide the rest
        logger.warning("Morning brief: %s query failed: %s", object_name, error)
        return None, [], error


def _fmt_count(total):
    return "Unavailable" if total is None else f"{total:,}"


def _date(value):
    """Maximo ISO timestamp -> 'YYYY-MM-DD' (None stays None)."""
    return str(value)[:10] if value else None


def _qty(value):
    """Show 623.0 as 623 and 2.5 as 2.5."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return f"{number:,.0f}" if number.is_integer() else f"{number:,.2f}"


def _days_overdue(value, today):
    try:
        due = datetime.fromisoformat(str(value)[:10]).date()
    except (TypeError, ValueError):
        return None
    return f"{(today - due).days:,}"


def _shown_note(shown, total):
    """'Showing 5 of 3,184.' when the table is a sample of a larger set."""
    if total is None or shown >= total:
        return []
    return ["", f"_Showing {shown} of {total:,}._"]


def get_supervisor_morning_brief() -> str:
    """Summarize overdue PMs, open emergency work, unassigned jobs, and pending approvals."""

    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00+00:00")
    open_statuses = 'status in ["WAPPR","APPR","WSCH"]'

    overdue_where = f'status="ACTIVE" and nextdate<"{today_iso}"'
    overdue_select = "pmnum,description,assetnum,location,siteid,nextdate"
    overdue_total, overdue_rows, _ = _brief_section(
        "MXAPIPM", overdue_where, select=overdue_select,
        order_by="+nextdate",  # most overdue first
    )
    em_where = OPEN_WO_WHERE + ' and worktype="EM"'
    em_select = "wonum,description,status,assetnum,siteid,wopriority"
    emergency_total, em_rows, _ = _brief_section("MXAPIWO", em_where, select=em_select)
    # owner!="*" means "owner is empty" in Maximo OSLC; counted server-side so
    # the number is exact rather than a filtered sample.
    unassigned_where = f'{open_statuses} and istask=0 and owner!="*" and ownergroup!="*"'
    unassigned_select = "wonum,description,status,siteid,wopriority"
    unassigned_total, unassigned_rows, _ = _brief_section("MXAPIWO", unassigned_where, select=unassigned_select)
    po_wappr, _, _ = _brief_section("MXAPIPO", 'status="WAPPR"')
    pr_wappr, _, _ = _brief_section("MXAPIPR", 'status="WAPPR"')

    today = datetime.now(timezone.utc).date()
    lines = [
        "**Supervisor Morning Brief**",
        f"_As of {today:%d %b %Y}_",
        "",
        markdown_table(
            ["Indicator", "Count"],
            [
                ["Overdue active PMs", _fmt_count(overdue_total)],
                ["Open emergency work orders", _fmt_count(emergency_total)],
                ["Unassigned open jobs (no owner or owner group)", _fmt_count(unassigned_total)],
                ["POs awaiting approval", _fmt_count(po_wappr)],
                ["PRs awaiting approval", _fmt_count(pr_wappr)],
            ],
            right_align=(1,),
        ),
        "",
        KPI_FOOTNOTE,
    ]

    failed = sum(
        value is None
        for value in (overdue_total, emergency_total, unassigned_total, po_wappr, pr_wappr)
    )
    if failed:
        lines.extend([
            "",
            f"⚠️ {failed} of 5 Maximo queries failed, so this brief is incomplete. "
            "Check the Maximo connection and try again.",
        ])

    if overdue_rows:
        lines.extend(["", "**Most overdue PMs**", ""])
        lines.extend(_table_with_more("brief:overdue_pms", overdue_rows, "MXAPIPM", overdue_where,
                                      overdue_total, select=overdue_select, order_by="+nextdate"))

    if em_rows:
        lines.extend(["", "**Open emergency work orders**", ""])
        lines.extend(_table_with_more("brief:emergency", em_rows, "MXAPIWO", em_where,
                                      emergency_total, select=em_select))

    if unassigned_rows:
        lines.extend(["", "**Unassigned jobs**", ""])
        lines.extend(_table_with_more("brief:unassigned", unassigned_rows, "MXAPIWO", unassigned_where,
                                      unassigned_total, select=unassigned_select))

    return "\n".join(lines)


# Words that can sit between a keyword ("asset", "item", "for" ...) and the
# actual record ID, e.g. "asset history for pump P-100". Never treated as IDs.
_ID_FILLER_WORDS = {
    "a", "an", "the", "this", "that", "my", "our", "all", "any",
    "for", "of", "on", "in", "at", "to", "with", "about", "regarding",
    "asset", "assets", "item", "items", "part", "parts", "number", "no", "id",
    "history", "histories", "work", "record", "records", "detail", "details",
    "last", "time", "recent", "previous", "past", "done", "was", "is", "are",
    "what", "show", "me", "get", "give", "check", "list", "please", "order", "orders",
    "stock", "balance", "balances", "reorder", "reorders", "inventory", "bin",
    "storeroom", "storerooms", "available", "availability", "level", "levels",
    "pump", "motor", "equipment",
}
# Words whose following token is a site/storeroom name, not the record ID.
_ID_SCOPE_WORDS = {"site", "storeroom", "location", "bin"}


def _pick_record_id(text: str) -> str | None:
    """Pick the most ID-like token from text.

    Prefers the first token containing a digit (11430, P-100, 0-1234); falls
    back to the first token that is not a filler word (e.g. "PUMPA").
    """

    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9._-]*", text)
    candidates = []
    skip_next = False
    for token in tokens:
        token = token.rstrip("._-")
        lowered = token.lower()
        if skip_next:
            skip_next = False
            continue
        if lowered in _ID_SCOPE_WORDS:
            skip_next = True
            continue
        if lowered in _ID_FILLER_WORDS:
            continue
        candidates.append(token)

    for token in candidates:
        if any(ch.isdigit() for ch in token):
            return token
    return candidates[0] if candidates else None


def asset_history_requested(question: str) -> str | None:
    """Return an asset number when the user asks for recent work / history on an asset."""

    text = (question or "").strip()
    if not re.search(
        r"\b(last\s+time|history|recent\s+work|what\s+was\s+done|previous\s+work|past\s+work|work\s+history)\b"
        r"|\bwork\s*orders?\s+(?:for|on|of|against)\s+(?:the\s+)?asset\b",
        text,
        re.IGNORECASE,
    ):
        return None

    match = re.search(r"\basset\b(.*)", text, re.IGNORECASE | re.S)
    if not match:
        return None
    return _pick_record_id(match.group(1))


def get_asset_work_history(assetnum: str) -> str:
    """Return asset summary plus recent work orders done on that asset."""

    try:
        asset_res = get_asset(assetnum)
        members = asset_res.get("member", [])
        if not members:
            return f"Asset {assetnum} was not found in Maximo."
        asset = members[0]

        wo_where = f'assetnum="{assetnum}"'
        wo_select = "wonum,description,status,worktype,wopriority,reportdate,actfinish,siteid"
        wo_res = get_object(
            "MXAPIWO",
            where=wo_where,
            page_size=10,
            select=wo_select,
            order_by="-reportdate",
        )
        wos = wo_res.get("member", [])
        try:
            wo_total = get_object_count("MXAPIWO", where=wo_where)
        except Exception:  # noqa: BLE001 - history is still useful without the total
            wo_total = None
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except requests.RequestException as error:
        return f"Unable to fetch asset history from Maximo: {error}"

    title = f"**Asset History: {assetnum}**"
    if asset.get("description"):
        title = f"**Asset History: {assetnum} – {asset.get('description')}**"
    lines = [
        title,
        "",
        markdown_table(
            ["Asset", "Description", "Status", "Site", "Location"],
            [[assetnum, asset.get("description"), asset.get("status"),
              asset.get("siteid"), asset.get("location")]],
        ),
        "",
    ]
    if not wos:
        lines.append("No work orders were found for this asset.")
        return "\n".join(lines)

    lines.extend([f"**Recent work orders** (newest reported first)", ""])
    lines.extend(_table_with_more("asset:work_orders", wos, "MXAPIWO", wo_where, wo_total,
                                  select=wo_select, order_by="-reportdate"))
    return "\n".join(lines)


def storeroom_check_requested(question: str) -> str | None:
    """Return item number/search term if the user asks about stock balance or reorders."""

    text = (question or "").strip()
    if not re.search(
        r"\b(storeroom|stock\s+balance|stock\s+balances|reorder|reorders|in\s+stock|inventory\s+balance|bin\s+balance)\b",
        text,
        re.IGNORECASE,
    ):
        return None

    match = re.search(r"\b(?:for|of|item|part)\b(.*)", text, re.IGNORECASE | re.S)
    if match:
        candidate = _pick_record_id(match.group(1))
        if candidate:
            return candidate
    return "*"


def get_storeroom_check_answer(item_term: str) -> str:
    """Check storeroom inventory balances and open PR/PO reorders."""

    specific_item = bool(item_term and item_term != "*")
    where_clause = f'itemnum="{item_term}"' if specific_item else None
    open_status = 'status in ["WAPPR","APPR"]'
    # Only show reorders that contain this part (verified against MAS 9 OSLC).
    pr_where = f'{open_status} and prline.itemnum="{item_term}"' if specific_item else open_status
    po_where = f'{open_status} and poline.itemnum="{item_term}"' if specific_item else open_status
    try:
        inv_res = get_object(
            "MXAPIINVENTORY",
            where=where_clause,
            page_size=15,
            select="itemnum,location,siteid,curbaltotal,minlevel,reorder,binnum,status",
        )
        inv_rows = inv_res.get("member", [])

        bal_res = get_object(
            "MXAPIINVBAL",
            where=where_clause,
            page_size=15,
            select="itemnum,location,siteid,curbal,binnum",
        )
        bal_rows = bal_res.get("member", [])

        pr_res = get_object(
            "MXAPIPR",
            where=pr_where,
            page_size=10,
            select="prnum,description,status,siteid,requestedby",
        )
        po_res = get_object(
            "MXAPIPO",
            where=po_where,
            page_size=10,
            select="ponum,description,status,vendor,siteid",
        )
        pr_total = get_object_count("MXAPIPR", where=pr_where)
        po_total = get_object_count("MXAPIPO", where=po_where)
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except requests.RequestException as error:
        return f"Unable to complete storeroom check: {error}"

    lines = [
        f"**Storeroom Check{f': {item_term}' if specific_item else ' – all items'}**",
        "",
    ]
    if bal_rows:
        lines.extend(["**Current bin balances**", ""])
        lines.append(markdown_table(
            ["Item", "Storeroom", "Site", "Bin", "Balance"],
            [
                [row.get("itemnum"), row.get("location"), row.get("siteid"),
                 row.get("binnum"), _qty(row.get("curbal"))]
                for row in bal_rows[:10]
            ],
            right_align=(4,),
        ))
    elif inv_rows:
        lines.extend(["**Inventory records**", ""])
        lines.append(markdown_table(
            ["Item", "Storeroom", "Site", "Total balance", "Min level", "Reorder point"],
            [
                [row.get("itemnum"), row.get("location"), row.get("siteid"),
                 _qty(row.get("curbaltotal")), _qty(row.get("minlevel")), _qty(row.get("reorder"))]
                for row in inv_rows[:10]
            ],
            right_align=(3, 4, 5),
        ))
    else:
        lines.append("No storeroom balance records were found in Maximo for this item.")

    pr_rows = pr_res.get("member", [])
    po_rows = po_res.get("member", [])
    scope = " for this part" if specific_item else ""
    lines.extend([
        "",
        f"**Open requisitions and orders{scope}:** "
        f"{_fmt_count(pr_total)} PR(s), {_fmt_count(po_total)} PO(s)",
    ])
    order_rows = [
        ["PR", pr.get("prnum"), pr.get("status"), pr.get("requestedby"), pr.get("siteid"), pr.get("description")]
        for pr in pr_rows[:5]
    ] + [
        ["PO", po.get("ponum"), po.get("status"), po.get("vendor"), po.get("siteid"), po.get("description")]
        for po in po_rows[:5]
    ]
    if order_rows:
        lines.append("")
        lines.append(markdown_table(
            ["Type", "Number", "Status", "Vendor / requested by", "Site", "Description"],
            order_rows,
        ))
        shown_pr, shown_po = min(len(pr_rows), 5), min(len(po_rows), 5)
        if (pr_total or 0) > shown_pr or (po_total or 0) > shown_po:
            lines.extend(["", f"_Showing {shown_pr} PR(s) and {shown_po} PO(s)._"])
    return "\n".join(lines)


def manuals_plus_maximo_requested(question: str, has_session_files: bool) -> bool:
    """True when uploaded manuals/docs should be combined with live Maximo data."""

    if not has_session_files:
        return False
    return bool(
        re.search(
            r"\b(manual|manuals|oem|procedure|procedures|sop|document|uploaded|pdf|guide|handbook)\b",
            question or "",
            re.IGNORECASE,
        )
    )


def format_pending_po_approvals(records, limit=25):
    """Markdown table for POs waiting for approval (used by MCP tools)."""

    if not records:
        return "No POs are waiting for approval."
    shown = records[:limit]
    lines = [f"**Purchase orders waiting for approval** — {len(records):,}", ""]
    lines.extend(_table_with_more("approvals:po", shown, "MXAPIPO", 'status="WAPPR"', len(records),
                                  select="ponum,vendor,status,siteid,description"))
    return "\n".join(lines)


def format_pending_pr_approvals(records, limit=25):
    """Markdown table for PRs waiting for approval (used by MCP tools)."""

    if not records:
        return "No PRs are waiting for approval."
    shown = records[:limit]
    lines = [f"**Purchase requisitions waiting for approval** — {len(records):,}", ""]
    lines.extend(_table_with_more("approvals:pr", shown, "MXAPIPR", 'status="WAPPR"', len(records),
                                  select="prnum,requestedby,status,siteid,description"))
    return "\n".join(lines)

