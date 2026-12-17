"""Rule-based maintenance recommendation engine served by the gateway MCP server.

Each rule looks at live Maximo evidence for an asset (work-order history, PMs,
open jobs) and, when it fires, produces a recommendation with a priority and
the evidence behind it, so a supervisor can see *why* it was suggested.
Thresholds are deliberately simple and kept together in ``RULES`` so they can
be tuned per site.
"""

import logging
from datetime import date, datetime, timedelta

from backend.services.answer_formatter import markdown_table
from backend.services.use_cases import OPEN_WO_WHERE, _date
from maximo_service import get_asset, get_object, get_object_count, group_count

logger = logging.getLogger(__name__)

RULES = {
    "repeat_failure_count": 3,      # corrective WOs in the window that count as "repeat failures"
    "window_days": 365,
    "stale_open_days": 90,          # open WOs older than this are "stale"
    "emergency_share_pct": 30,      # EM share of corrective work that suggests reactive maintenance
}

_PRIORITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}


def _day(d: date) -> str:
    return f"{d.isoformat()}T00:00:00"


def _q(value: str) -> str:
    return str(value).replace('"', "")


def _count(object_name, where):
    try:
        return get_object_count(object_name, where=where)
    except Exception as error:  # noqa: BLE001
        logger.warning("Recommendation evidence %s failed: %s", object_name, error)
        return None


def gather_asset_evidence(assetnum: str, today: date | None = None) -> dict:
    """Collect the live Maximo facts the rules need for one asset."""

    today = today or datetime.utcnow().date()
    asset_q = f'assetnum="{_q(assetnum)}"'
    since = _day(today - timedelta(days=RULES["window_days"]))
    stale_before = _day(today - timedelta(days=RULES["stale_open_days"]))

    evidence = {
        "assetnum": assetnum,
        "open_wos": _count("MXAPIWO", f"{OPEN_WO_WHERE} and {asset_q}"),
        "stale_open_wos": _count("MXAPIWO", f'{OPEN_WO_WHERE} and {asset_q} and reportdate<"{stale_before}"'),
        "waiting_material": _count("MXAPIWO", f'{OPEN_WO_WHERE} and {asset_q} and status="WMATL"'),
        "corrective_recent": _count(
            "MXAPIWO", f'istask=0 and {asset_q} and worktype in ["CM","EM"] and reportdate>="{since}"'
        ),
        "emergency_recent": _count(
            "MXAPIWO", f'istask=0 and {asset_q} and worktype="EM" and reportdate>="{since}"'
        ),
        "corrective_all_time": _count("MXAPIWO", f'istask=0 and {asset_q} and worktype in ["CM","EM"]'),
        "active_pms": _count("MXAPIPM", f'{asset_q} and status="ACTIVE"'),
        "overdue_pms": [],
        "top_failure_codes": [],
    }
    try:
        evidence["overdue_pms"] = get_object(
            "MXAPIPM",
            where=f'{asset_q} and status="ACTIVE" and nextdate<"{_day(today)}"',
            select="pmnum,description,nextdate",
            order_by="+nextdate",
            page_size=5,
        ).get("member", [])
    except Exception as error:  # noqa: BLE001
        logger.warning("Overdue PM lookup failed: %s", error)
    try:
        evidence["top_failure_codes"] = group_count(
            "MXAPIWO", "failurecode", where=f"istask=0 and {asset_q}", limit=3
        )
    except Exception as error:  # noqa: BLE001
        logger.warning("Failure code lookup failed: %s", error)
    return evidence


def evaluate_rules(evidence: dict) -> list[dict]:
    """Turn evidence into recommendations: [{priority, action, why}]."""

    recs = []
    window = RULES["window_days"]
    corrective = evidence.get("corrective_recent") or 0
    emergency = evidence.get("emergency_recent") or 0
    active_pms = evidence.get("active_pms")

    if corrective >= RULES["repeat_failure_count"]:
        recs.append({
            "priority": "High",
            "action": "Run a root-cause analysis on repeat failures",
            "why": f"{corrective:,} corrective/emergency work orders in the last {window} days.",
        })
    if corrective and active_pms == 0:
        recs.append({
            "priority": "High",
            "action": "Create a preventive maintenance (PM) plan for this asset",
            "why": f"It has corrective work ({corrective:,} in {window} days) but no active PM.",
        })
    all_time = evidence.get("corrective_all_time") or 0
    if not corrective and active_pms == 0 and all_time >= RULES["repeat_failure_count"]:
        recs.append({
            "priority": "Medium",
            "action": "Consider a preventive maintenance (PM) plan for this asset",
            "why": f"{all_time:,} corrective/emergency work orders on record and no active PM "
                   f"(none in the last {window} days).",
        })
    if corrective and emergency * 100 >= RULES["emergency_share_pct"] * corrective:
        recs.append({
            "priority": "Medium",
            "action": "Shift from reactive to planned work (review PM frequency and inspections)",
            "why": f"{emergency:,} of {corrective:,} corrective jobs ({100 * emergency / corrective:.0f}%) were emergencies.",
        })
    for pm in evidence.get("overdue_pms") or []:
        recs.append({
            "priority": "High",
            "action": f"Schedule overdue PM {pm.get('pmnum')}",
            "why": f"Due {_date(pm.get('nextdate'))}: {pm.get('description') or 'no description'}.",
        })
    if not evidence.get("overdue_pms") and evidence.get("overdue_pm_count"):
        recs.append({
            "priority": "High",
            "action": f"Schedule {evidence['overdue_pm_count']:,} overdue PM(s)",
            "why": "Active PMs on this asset are past their next due date.",
        })
    if evidence.get("waiting_material"):
        recs.append({
            "priority": "Medium",
            "action": "Expedite parts for work orders waiting on material",
            "why": f"{evidence['waiting_material']:,} open work order(s) are in WMATL status.",
        })
    if evidence.get("stale_open_wos"):
        recs.append({
            "priority": "Low",
            "action": "Review stale open work orders (close, cancel or reschedule)",
            "why": f"{evidence['stale_open_wos']:,} open work order(s) were reported more than "
                   f"{RULES['stale_open_days']} days ago.",
        })
    codes = [code for code, _ in evidence.get("top_failure_codes") or []]
    if codes and corrective >= RULES["repeat_failure_count"]:
        recs.append({
            "priority": "Medium",
            "action": f"Focus the root-cause analysis on failure class {codes[0]}",
            "why": "Most frequent failure codes: " + ", ".join(
                f"{code} ({count:,})" for code, count in evidence["top_failure_codes"]
            ) + ".",
        })

    recs.sort(key=lambda r: _PRIORITY_ORDER[r["priority"]])
    return recs


def recommend_asset_actions(assetnum: str) -> str:
    """Recommended maintenance actions for one asset, with the evidence for each."""

    assetnum = (assetnum or "").strip().upper()
    if not assetnum:
        return "Please give an asset number, e.g. `recommend actions for asset 11430`."
    try:
        asset_rows = get_asset(assetnum, select="assetnum,description,status,siteid").get("member", [])
    except Exception as error:  # noqa: BLE001
        return f"Could not look up asset {assetnum} in Maximo: {error}"
    if not asset_rows:
        return f"Asset {assetnum} was not found in Maximo."
    asset = asset_rows[0]

    evidence = gather_asset_evidence(assetnum)
    recs = evaluate_rules(evidence)

    def fmt(value):
        return "Unavailable" if value is None else f"{value:,}"

    lines = [
        f"**Recommendations: {assetnum} – {asset.get('description') or ''}**".rstrip(" –"),
        f"_Site {asset.get('siteid') or '—'} · status {asset.get('status') or '—'}_",
        "",
    ]
    if recs:
        lines.append(markdown_table(
            ["#", "Priority", "Recommended action", "Why"],
            [[i, r["priority"], r["action"], r["why"]] for i, r in enumerate(recs, start=1)],
            right_align=(0,),
        ))
    else:
        lines.append("✅ No action needed: no rule fired for this asset.")

    lines.extend([
        "",
        "**Evidence**",
        "",
        markdown_table(["Measure", "Value"], [
            ["Open work orders", fmt(evidence["open_wos"])],
            [f"Corrective + emergency WOs (last {RULES['window_days']} days)", fmt(evidence["corrective_recent"])],
            [f"Emergency WOs (last {RULES['window_days']} days)", fmt(evidence["emergency_recent"])],
            ["Corrective + emergency WOs (all time)", fmt(evidence["corrective_all_time"])],
            ["Active PMs", fmt(evidence["active_pms"])],
            ["Overdue PMs (shown up to 5)", fmt(len(evidence["overdue_pms"]))],
        ], right_align=(1,)),
        "",
        "_Rule-based recommendations from live Maximo data; thresholds are in "
        "backend/services/recommendations.py (RULES)._",
    ])
    return "\n".join(lines)


def recommend_maintenance_priorities(limit: int = 5, today: date | None = None) -> str:
    """Fleet view: assets with the most recent corrective work and what to do first."""

    today = today or datetime.utcnow().date()
    since = _day(today - timedelta(days=RULES["window_days"]))
    try:
        top = group_count(
            "MXAPIWO", "assetnum",
            where=f'istask=0 and worktype in ["CM","EM"] and reportdate>="{since}"',
            limit=limit,
        )
    except Exception as error:  # noqa: BLE001
        return f"Could not rank assets from Maximo: {error}"
    if not top:
        return f"No corrective work was reported in the last {RULES['window_days']} days."

    rows = []
    for rank, (assetnum, corrective) in enumerate(top, start=1):
        asset_q = f'assetnum="{_q(assetnum)}"'
        active_pms = _count("MXAPIPM", f'{asset_q} and status="ACTIVE"')
        overdue = _count("MXAPIPM", f'{asset_q} and status="ACTIVE" and nextdate<"{_day(today)}"')
        recs = evaluate_rules({
            "corrective_recent": corrective,
            "emergency_recent": _count("MXAPIWO", f'istask=0 and {asset_q} and worktype="EM" and reportdate>="{since}"'),
            "active_pms": active_pms,
            "overdue_pm_count": overdue,
        })
        rows.append([
            rank, assetnum, f"{corrective:,}",
            "—" if active_pms is None else active_pms,
            "—" if overdue is None else overdue,
            recs[0]["action"] if recs else "Monitor",
        ])

    return "\n".join([
        f"**Maintenance priorities** (top {limit} assets by corrective work, last {RULES['window_days']} days)",
        "",
        markdown_table(
            ["Rank", "Asset", "Corrective WOs", "Active PMs", "Overdue PMs", "First recommended action"],
            rows, right_align=(0, 2, 3, 4),
        ),
        "",
        "_Ask `recommend actions for asset <number>` for the full evidence on one asset._",
    ])
