"""Business rules applied by the gateway MCP server before risky actions.

Rules return findings as (severity, message) where severity is:
  "block" – the action should not go ahead as-is
  "warn"  – allowed, but a person should look first
  "info"  – context only

Enforcement is opt-in: set ENFORCE_BUSINESS_RULES=true to make the gateway
refuse write actions that have "block" findings. Otherwise findings are only
reported. PO_APPROVAL_LIMIT (e.g. 10000) adds a two-level approval rule.
"""

import logging
import os
from datetime import datetime, timedelta

from backend.services.answer_formatter import markdown_table
from backend.services.use_cases import OPEN_WO_WHERE, _date
from maximo_service import get_asset, get_object, get_purchase_order

logger = logging.getLogger(__name__)

BLOCK, WARN, INFO = "block", "warn", "info"
_ICON = {BLOCK: "⛔ Block", WARN: "⚠️ Warn", INFO: "ℹ️ Info"}
INACTIVE_ASSET_STATUSES = {"DECOMMISSIONED", "NOT READY", "BROKEN"}
DUPLICATE_LOOKBACK_DAYS = 7


def _env_flag(name, default="false"):
    return (os.getenv(name, default).split() or [default])[0].lower() in ("true", "1", "yes")


def enforcement_enabled() -> bool:
    return _env_flag("ENFORCE_BUSINESS_RULES")


def po_approval_limit() -> float | None:
    raw = (os.getenv("PO_APPROVAL_LIMIT", "").split() or [""])[0]
    try:
        return float(raw) if raw else None
    except ValueError:
        logger.warning("Ignoring invalid PO_APPROVAL_LIMIT=%r", raw)
        return None


def _q(value) -> str:
    return str(value).replace('"', "")


# ---------------------------------------------------------------- PO approval

def check_po_record(po: dict) -> list[tuple[str, str]]:
    """Rules for approving one PO record (already fetched from Maximo)."""

    findings = []
    status = (po.get("status") or "").upper()
    total = po.get("totalcost")
    if status and status != "WAPPR":
        findings.append((BLOCK, f"PO is in status {status}, not waiting for approval (WAPPR)."))
    if not po.get("vendor"):
        findings.append((BLOCK, "PO has no vendor."))
    if total in (None, "") or float(total or 0) <= 0:
        findings.append((BLOCK, "PO total is 0 – check its lines before approving."))
    limit = po_approval_limit()
    if limit is not None and total and float(total) > limit:
        findings.append((WARN, f"PO total {float(total):,.2f} is above the approval limit "
                               f"{limit:,.2f} – needs second-level approval."))
    return findings


def check_po_approval(ponum: str) -> list[tuple[str, str]]:
    rows = get_purchase_order(
        ponum, select="ponum,status,vendor,totalcost,siteid"
    ).get("member", [])
    if not rows:
        return [(BLOCK, f"PO {ponum} was not found.")]
    return check_po_record(rows[0])


# ------------------------------------------------------- work order creation

def check_work_order_request(assetnum=None, worktype=None, priority=None,
                             description=None, today=None) -> list[tuple[str, str]]:
    """Rules for raising a new work order."""

    findings = []
    worktype = (worktype or "").upper() or None
    today = today or datetime.utcnow().date()

    if not description or len(description.strip()) < 10:
        findings.append((WARN, "Description is missing or very short – planners need more detail."))
    if worktype == "EM" and str(priority or "") not in ("1",):
        findings.append((WARN, "Emergency (EM) work is normally priority 1."))

    if assetnum:
        asset_q = f'assetnum="{_q(assetnum)}"'
        try:
            rows = get_asset(assetnum, select="assetnum,status").get("member", [])
        except Exception as error:  # noqa: BLE001
            rows = None
            findings.append((INFO, f"Could not check the asset: {error}"))
        if rows == []:
            findings.append((BLOCK, f"Asset {assetnum} does not exist in Maximo."))
        elif rows and (rows[0].get("status") or "").upper() in INACTIVE_ASSET_STATUSES:
            findings.append((WARN, f"Asset {assetnum} is {rows[0]['status']}."))

        since = f"{(today - timedelta(days=DUPLICATE_LOOKBACK_DAYS)).isoformat()}T00:00:00"
        where = f'{OPEN_WO_WHERE} and {asset_q} and reportdate>="{since}"'
        if worktype:
            where += f' and worktype="{_q(worktype)}"'
        try:
            dupes = get_object(
                "MXAPIWO", where=where, select="wonum,description,reportdate,status",
                order_by="-reportdate", page_size=5,
            ).get("member", [])
        except Exception as error:  # noqa: BLE001
            dupes = []
            findings.append((INFO, f"Could not check for duplicates: {error}"))
        for wo in dupes:
            findings.append((WARN, f"Possible duplicate: open WO {wo.get('wonum')} ({wo.get('status')}, "
                                   f"reported {_date(wo.get('reportdate'))}): {wo.get('description') or ''}"))
    return findings


# ------------------------------------------------------------------- output

def has_blockers(findings) -> bool:
    return any(severity == BLOCK for severity, _ in findings)


def format_findings(title: str, findings) -> str:
    if not findings:
        return f"**{title}**\n\n✅ All business rules passed."
    verdict = "⛔ Blocked" if has_blockers(findings) else "⚠️ Allowed with warnings"
    if all(severity == INFO for severity, _ in findings):
        verdict = "✅ Passed (with notes)"
    return "\n".join([
        f"**{title}** – {verdict}",
        "",
        markdown_table(["Rule result", "Detail"], [[_ICON[s], m] for s, m in findings]),
    ])


def validate_po_approval(ponum: str) -> str:
    return format_findings(f"Approval check: PO {ponum}", check_po_approval(ponum))


def validate_work_order(assetnum=None, worktype=None, priority=None, description=None) -> str:
    return format_findings(
        "Work order check" + (f" for asset {assetnum}" if assetnum else ""),
        check_work_order_request(assetnum, worktype, priority, description),
    )
