"""The custom tools the gateway MCP server adds on top of IBM's Maximo MCP tools.

One registry, used by:
  * mcp_server.py – registers each function as an MCP tool, so any agent
    (this chatbot, Teams / Copilot Studio, Claude) gets them over MCP;
  * maximo_mcp_client.py – the in-process fallback (MCP_PROVIDER=hybrid),
    so the chatbot behaves the same when the gateway process is not used.

Each tool returns Markdown (tables) that reads well in a chat UI and is easy
for another LLM agent to quote. Tool names, docstrings and type hints become
the MCP tool schema, so keep them accurate.
"""

from backend.services import analytics, approval_predictions, business_rules, recommendations, wo_lifecycle
from backend.services.use_cases import (
    get_asset_work_history,
    get_storeroom_check_answer,
    get_supervisor_morning_brief,
)


# ---------------------------------------------------------- custom analytics

def maintenance_dashboard() -> str:
    """Maintenance KPIs (assets, open/P1/emergency work orders, active PMs) and top assets by work orders and PMs."""
    return analytics.maintenance_dashboard()


def work_order_backlog_aging() -> str:
    """Open work orders grouped by age since reported (0–7 days … over 1 year)."""
    return analytics.work_order_backlog_aging()


def pm_compliance() -> str:
    """Active PMs on schedule vs overdue, and PMs due in the next 7 days."""
    return analytics.pm_compliance()


def top_assets_by_corrective_work(days: int = 365, limit: int = 10) -> str:
    """Assets with the most corrective (CM) and emergency (EM) work orders in the last N days."""
    return analytics.top_assets_by_corrective_work(days=int(days), limit=max(1, min(int(limit), 50)))


def supervisor_morning_brief() -> str:
    """Supervisor morning brief: KPIs, most overdue PMs, open emergency work orders and unassigned jobs."""
    return get_supervisor_morning_brief()


def asset_history(assetnum: str) -> str:
    """Asset details and its recent work-order history."""
    return get_asset_work_history(assetnum)


def storeroom_check(itemnum: str) -> str:
    """Storeroom balances for an item plus its open purchase requisitions and purchase orders."""
    return get_storeroom_check_answer(itemnum)


# ------------------------------------------------- AI recommendation engine

def recommend_asset_actions(assetnum: str) -> str:
    """Recommended maintenance actions for one asset, each with priority and the Maximo evidence behind it."""
    return recommendations.recommend_asset_actions(assetnum)


def recommend_maintenance_priorities(limit: int = 5) -> str:
    """Which assets to focus on first (most corrective work in the last year) and the first action for each."""
    return recommendations.recommend_maintenance_priorities(limit=max(1, min(int(limit), 20)))


# ----------------------------------------------------- approval predictions

def predict_po_approval(ponum: str) -> str:
    """Likelihood and expected timing of approval for a purchase order, with the factors used."""
    return approval_predictions.predict_approval("PO", ponum)


def predict_pr_approval(prnum: str) -> str:
    """Likelihood and expected timing of approval for a purchase requisition, with the factors used."""
    return approval_predictions.predict_approval("PR", prnum)


def predict_pending_approvals(doc_type: str = "PO", limit: int = 10) -> str:
    """Rank POs or PRs waiting for approval (doc_type "PO" or "PR") by predicted likelihood, least likely first."""
    return approval_predictions.predict_pending_approvals(doc_type, limit=max(1, min(int(limit), 50)))


# ----------------------------------------------------------- business logic

def validate_po_approval(ponum: str) -> str:
    """Check a PO against the approval business rules (status, vendor, zero total, approval limit)."""
    return business_rules.validate_po_approval(ponum)


def validate_work_order(
    assetnum: str = "",
    worktype: str = "",
    priority: str = "",
    description: str = "",
) -> str:
    """Check a proposed work order before creating it: asset exists and is active, EM priority, description, possible duplicates."""
    return business_rules.validate_work_order(
        assetnum or None, worktype or None, priority or None, description or None
    )


# ------------------------------------------------- work-order lifecycle

def workflow_inbox() -> str:
    """Active Maximo workflow assignments (the inbox of the Maximo user the gateway signs in as), with stranded ones flagged."""
    return wo_lifecycle.workflow_inbox()


def work_order_status_history(wonum: str, siteid: str = "") -> str:
    """Status changes of a work order (who approved / completed / closed it, and when)."""
    return wo_lifecycle.work_order_status_history(wonum, siteid)


def work_order_next_steps(wonum: str, siteid: str = "") -> str:
    """A work order's current status, workflow state and the allowed next actions."""
    return wo_lifecycle.work_order_next_steps(wonum, siteid)


GATEWAY_TOOLS = (
    workflow_inbox,
    work_order_status_history,
    work_order_next_steps,
    maintenance_dashboard,
    work_order_backlog_aging,
    pm_compliance,
    top_assets_by_corrective_work,
    supervisor_morning_brief,
    asset_history,
    storeroom_check,
    recommend_asset_actions,
    recommend_maintenance_priorities,
    predict_po_approval,
    predict_pr_approval,
    predict_pending_approvals,
    validate_po_approval,
    validate_work_order,
)

GATEWAY_TOOL_HANDLERS = {
    tool.__name__: (lambda fn: lambda args: fn(**(args or {})))(tool)
    for tool in GATEWAY_TOOLS
}


# ------------------------------------------------ chat question -> gateway tool

import re  # noqa: E402

_DOC_NUMBER = {
    "PO": re.compile(r"\b(?:po|purchase\s+order)\s*(?:number|no\.?|#)?\s*:?\s*([A-Za-z0-9][\w-]*)", re.I),
    "PR": re.compile(r"\b(?:pr|purchase\s+requisition|requisition)\s*(?:number|no\.?|#)?\s*:?\s*([A-Za-z0-9][\w-]*)", re.I),
}
_ASSET_NUMBER = re.compile(r"\basset\s*(?:number|no\.?|#)?\s*:?\s*([A-Za-z0-9][\w-]*)", re.I)
_PREDICT_WORDS = ("predict", "prediction", "likely", "likelihood", "chance", "be approved", "get approved", "forecast")
_RECOMMEND_WORDS = ("recommend", "suggest", "what should we", "what should i", "focus on", "priorities")


def _doc_number(doc_type, text):
    for match in _DOC_NUMBER[doc_type].finditer(text):
        if any(ch.isdigit() for ch in match.group(1)):
            return match.group(1)
    return None


def _asset_number(text):
    match = _ASSET_NUMBER.search(text)
    if match and any(ch.isdigit() for ch in match.group(1)):
        return match.group(1).upper()
    return None


_WO_NUMBER = re.compile(r"\b(?:work\s*order|wo)\b\s*(?:number\s+|no\.?\s*|#\s*)?((?=[\w.-]*\d)[A-Za-z0-9][\w.-]*)", re.I)
_SITE = re.compile(r"\b(?:at|in|site)\s+(?:site\s+)?([A-Z][A-Z0-9]{1,7})\b")
_INBOX = re.compile(r"\binbox\b|\bworkflow\s+(?:assignments?|tasks?|queue)\b|\bmy\s+(?:assignments|approvals\s+tasks)\b"
                    r"|\b(?:pending|active|open|stuck|stranded)\s+workflows?\b|\bwhat(?:'s| is)\s+waiting\s+for\s+me\b", re.I)
_HISTORY = re.compile(r"\bstatus\s+(?:history|changes|log)\b|\bwho\s+(?:approved|closed|completed|cancell?ed|started)\b"
                      r"|\bwhen\s+was\b.*\b(?:approved|closed|completed|cancell?ed|started)\b", re.I)
_NEXT = re.compile(r"\bnext\s+steps?\b|\bwhat\s+can\s+(?:i|we)\s+do\b|\bwhat(?:'s| is)\s+next\b"
                   r"|\blifecycle\b|\bwhere\s+is\b.*\bin\s+(?:the\s+)?(?:process|workflow)\b", re.I)


def _wo_args(text):
    match = _WO_NUMBER.search(text)
    if not match:
        return None
    args = {"wonum": match.group(1).upper()}
    site = _SITE.search(text[match.end():])
    if site:
        args["siteid"] = site.group(1)
    return args


def match_gateway_request(question: str):
    """Map a chat question to (tool_name, arguments) for a gateway tool, or None."""

    text = (question or "").strip()
    lower = text.lower()
    if not lower:
        return None

    if _INBOX.search(text):
        return "workflow_inbox", {}
    if _HISTORY.search(text) and _wo_args(text):
        return "work_order_status_history", _wo_args(text)
    if _NEXT.search(text) and _wo_args(text):
        return "work_order_next_steps", _wo_args(text)

    if any(word in lower for word in _PREDICT_WORDS) and "approv" in lower or "approval prediction" in lower:
        for doc_type in ("PO", "PR"):
            number = _doc_number(doc_type, text)
            if number:
                return f"predict_{doc_type.lower()}_approval", {f"{doc_type.lower()}num": number}
        doc_type = "PR" if re.search(r"\bprs?\b|requisition", lower) else "PO"
        return "predict_pending_approvals", {"doc_type": doc_type}

    if re.search(r"\b(?:validate|check)\b.*\b(?:po|purchase order)\b.*\b(?:rules?|approv)", lower) \
            or re.search(r"\bcan (?:i|we) approve\b", lower):
        number = _doc_number("PO", text)
        if number:
            return "validate_po_approval", {"ponum": number}

    if any(word in lower for word in _RECOMMEND_WORDS) and (
        "maint" in lower or "asset" in lower or "recommend" in lower
    ):
        assetnum = _asset_number(text)
        if assetnum:
            return "recommend_asset_actions", {"assetnum": assetnum}
        return "recommend_maintenance_priorities", {}

    if "backlog" in lower and ("aging" in lower or "ageing" in lower or "age" in lower or "old" in lower):
        return "work_order_backlog_aging", {}
    if "pm compliance" in lower or "pm schedule compliance" in lower or "preventive maintenance compliance" in lower:
        return "pm_compliance", {}
    if any(phrase in lower for phrase in ("bad actor", "repeat failure", "most corrective", "most failures",
                                           "corrective work")):
        return "top_assets_by_corrective_work", {}
    return None
