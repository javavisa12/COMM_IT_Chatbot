"""Approval predictions for pending POs and PRs, served by the gateway MCP server.

The estimate is transparent rather than a black box. It combines:
  * history – how often similar documents (same vendor / requester) were
    approved, and how long approval usually took (APPR records only, since
    statusdate on APPR is the approval date);
  * business rules – blockers such as a zero total or a missing vendor;
  * size – whether the amount is unusually large compared with approved ones.
Maximo demo data rarely rejects anything, so the score mostly reflects the
rule findings and the amount; the explanation lists every factor used.
"""

import logging
import statistics
from datetime import datetime, timezone

from backend.services.answer_formatter import markdown_table
from backend.services import business_rules
from maximo_service import get_object

logger = logging.getLogger(__name__)

APPROVED = {"APPR", "CLOSE", "INPRG", "COMP"}
REJECTED = {"CAN"}
HISTORY_PAGES = 5  # up to 500 historical records

DOC_TYPES = {
    "PO": {
        "object": "MXAPIPO", "id": "ponum", "party": "vendor", "party_label": "Vendor",
        "start": "orderdate",
        "select": "ponum,status,vendor,totalcost,orderdate,statusdate,siteid,description",
    },
    "PR": {
        "object": "MXAPIPR", "id": "prnum", "party": "requestedby", "party_label": "Requester",
        "start": "issuedate",
        "select": "prnum,status,vendor,requestedby,totalcost,issuedate,statusdate,siteid,description",
    },
}


def _parse(ts):
    try:
        return datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None


def _fetch_history(cfg) -> list[dict]:
    statuses = ",".join(f'"{s}"' for s in sorted(APPROVED | REJECTED))
    rows = []
    for page in range(1, HISTORY_PAGES + 1):
        batch = get_object(
            cfg["object"], where=f"status in [{statuses}]", select=cfg["select"],
            page_size=100, page_number=page,
        ).get("member", [])
        rows.extend(batch)
        if len(batch) < 100:
            break
    return rows


def _approval_days(record, cfg):
    if (record.get("status") or "").upper() != "APPR":
        return None
    start, end = _parse(record.get(cfg["start"])), _parse(record.get("statusdate"))
    if not start or not end or end < start:
        return None
    return (end - start).total_seconds() / 86400


def _rate(approved, rejected, prior_rate, weight=2):
    """Smoothed approval rate, pulled toward the overall rate when data is thin."""
    return (approved + prior_rate * weight) / (approved + rejected + weight)


def score_document(record: dict, history: list[dict], doc_type: str, now=None) -> dict:
    cfg = DOC_TYPES[doc_type]
    now = now or datetime.now(timezone.utc)

    def outcome(r):
        s = (r.get("status") or "").upper()
        return "approved" if s in APPROVED else "rejected" if s in REJECTED else None

    approved = sum(outcome(r) == "approved" for r in history)
    rejected = sum(outcome(r) == "rejected" for r in history)
    overall = _rate(approved, rejected, 0.5) if history else 0.5

    party = record.get(cfg["party"])
    same_party = [r for r in history if party and r.get(cfg["party"]) == party]
    p_app = sum(outcome(r) == "approved" for r in same_party)
    p_rej = sum(outcome(r) == "rejected" for r in same_party)
    score = _rate(p_app, p_rej, overall)

    factors = [
        ["Overall history", f"{approved:,} approved / {rejected:,} cancelled", f"base {overall:.0%}"],
        [f"{cfg['party_label']} {party or '—'}",
         f"{p_app:,} approved / {p_rej:,} cancelled" if same_party else "no history",
         f"→ {score:.0%}"],
    ]

    amounts = sorted(float(r["totalcost"]) for r in history
                     if outcome(r) == "approved" and r.get("totalcost") not in (None, ""))
    total = float(record.get("totalcost") or 0)
    if amounts and total > 0:
        p90 = amounts[min(len(amounts) - 1, int(0.9 * len(amounts)))]
        if total > p90:
            score -= 0.15
            factors.append(["Amount", f"{total:,.2f} is above 90% of approved ones ({p90:,.2f})", "−15 pts"])
        else:
            factors.append(["Amount", f"{total:,.2f} is within the usual range (90th pct {p90:,.2f})", "no change"])

    findings = business_rules.check_po_record(record) if doc_type == "PO" else []
    if doc_type == "PR":
        if total <= 0:
            findings.append((business_rules.BLOCK, "PR total is 0 – check its lines before approving."))
        if (record.get("status") or "").upper() != "WAPPR":
            findings.append((business_rules.BLOCK, f"PR is in status {record.get('status')}, not WAPPR."))
    for severity, message in findings:
        penalty = {"block": 0.40, "warn": 0.10}.get(severity, 0)
        score -= penalty
        factors.append(["Business rule", message, f"−{penalty * 100:.0f} pts" if penalty else "note"])

    score = max(0.02, min(0.98, score))
    if any(severity == business_rules.BLOCK for severity, _ in findings):
        # A blocker means it cannot be approved as it stands, whatever the history says.
        if score > 0.25:
            factors.append(["Blocker", "Cannot be approved until the blocker is fixed", "capped at 25%"])
        score = min(score, 0.25)
    band = "High" if score >= 0.75 else "Medium" if score >= 0.45 else "Low"

    durations = [d for d in (_approval_days(r, cfg) for r in history) if d is not None]
    typical = statistics.median(durations) if durations else None
    waiting_since = _parse(record.get("statusdate"))
    if waiting_since and waiting_since.tzinfo is None:
        waiting_since = waiting_since.replace(tzinfo=timezone.utc)
    waiting_days = (now - waiting_since).days if waiting_since else None

    return {
        "likelihood": score, "band": band, "factors": factors, "findings": findings,
        "typical_days": typical, "waiting_days": waiting_days, "history_size": len(history),
    }


def _fmt_days(days):
    if days is None:
        return "unknown"
    if days < 1:
        return "under 1 day"
    return f"{days:,.0f} days"


def predict_approval(doc_type: str, number: str) -> str:
    """Likelihood and expected timing of approval for a pending PO or PR."""

    doc_type = (doc_type or "").upper()
    if doc_type not in DOC_TYPES:
        return "Approval predictions are available for POs and PRs."
    cfg = DOC_TYPES[doc_type]
    number = str(number or "").strip()
    try:
        rows = get_object(
            cfg["object"], where=f'{cfg["id"]}="{number.replace(chr(34), "")}"',
            select=cfg["select"], page_size=1,
        ).get("member", [])
        if not rows:
            return f"{doc_type} {number} was not found in Maximo."
        record = rows[0]
        history = [r for r in _fetch_history(cfg) if r.get(cfg["id"]) != number]
    except Exception as error:  # noqa: BLE001
        return f"Could not read {doc_type} data from Maximo: {error}"

    status = (record.get("status") or "").upper()
    if status != "WAPPR":
        return (
            f"**{doc_type} {number}** is not waiting for approval: its status is "
            f"**{status or 'unknown'}** (since {str(record.get('statusdate') or '')[:10] or 'unknown date'}), "
            "so there is nothing to predict.\n\n"
            f"Ask `predict pending {doc_type} approvals` to see the ones still waiting."
        )
    result = score_document(record, history, doc_type)
    lines = [
        f"**Approval prediction: {doc_type} {number}**",
        f"_{record.get('description') or 'No description'} · site {record.get('siteid') or '—'} · "
        f"status {status or '—'}_",
        "",
        markdown_table(["Prediction", "Value"], [
            ["Likelihood of approval", f"{result['band']} ({result['likelihood']:.0%})"],
            ["Typical time to approve", _fmt_days(result["typical_days"])],
            ["Waiting so far", _fmt_days(result["waiting_days"])],
        ]),
    ]
    if (result["typical_days"] is not None
            and result["waiting_days"] is not None
            and result["waiting_days"] > max(7, 3 * result["typical_days"])):
        lines.extend(["", "⏰ This is waiting far longer than usual – it looks stalled. "
                          "Chase the approver or check the approval workflow."])
    lines.extend([
        "",
        "**How this was estimated**",
        "",
        markdown_table(["Factor", "Evidence", "Effect"], result["factors"]),
        "",
        f"_Estimate from {result['history_size']:,} decided {doc_type}s in Maximo plus business rules. "
        "It is guidance, not a decision._",
    ])
    return "\n".join(lines)


def predict_pending_approvals(doc_type: str = "PO", limit: int = 10) -> str:
    """Rank everything waiting for approval by predicted likelihood."""

    doc_type = (doc_type or "PO").upper()
    if doc_type not in DOC_TYPES:
        return "Approval predictions are available for POs and PRs."
    cfg = DOC_TYPES[doc_type]
    try:
        pending = get_object(
            cfg["object"], where='status="WAPPR"', select=cfg["select"], page_size=100,
        ).get("member", [])
        history = _fetch_history(cfg) if pending else []
    except Exception as error:  # noqa: BLE001
        return f"Could not read {doc_type} data from Maximo: {error}"
    if not pending:
        return f"No {doc_type}s are waiting for approval."

    scored = sorted(
        ((r, score_document(r, history, doc_type)) for r in pending),
        key=lambda item: item[1]["likelihood"],
    )
    rows = []
    for record, result in scored[:limit]:
        issues = [m for s, m in result["findings"] if s != "info"]
        rows.append([
            record.get(cfg["id"]), record.get(cfg["party"]) or "—",
            f"{float(record.get('totalcost') or 0):,.2f}",
            f"{result['band']} ({result['likelihood']:.0%})",
            _fmt_days(result["waiting_days"]),
            "; ".join(issues) or "—",
        ])
    return "\n".join([
        f"**Pending {doc_type} approvals – predicted** (least likely first)",
        "",
        markdown_table(
            [doc_type, cfg["party_label"], "Total", "Likelihood", "Waiting", "Issues to fix"],
            rows, right_align=(2,),
        ),
        "",
        f"_Showing {len(rows)} of {len(pending)}. Ask `predict approval for {doc_type} <number>` "
        "for the full explanation._",
    ])
