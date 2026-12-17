"""Work-order lifecycle answers: workflow inbox, status history, next steps.

Maximo work orders move through internal statuses
    WAPPR -> APPR -> (WSCH / WMATL) -> INPRG -> COMP -> CLOSE   (or CAN)
Sites add synonyms (on this system WPCOND = APPR), so everything here works on
the internal value from the WOSTATUS domain.

When a work order is inside a Maximo workflow (e.g. process GB_WO), the
workflow owns the approval: it must be routed (accept / reject the active
assignment), not approved by a status change, or the assignment is left
stranded in someone's inbox.
"""

from urllib.parse import quote

import maximo_service as ms
from backend.services.presentation import fmt_date, record_card, records_table


def say_link(label, message):
    """A chat button that sends `message` (frontend turns #say- links into buttons)."""
    return f"[{label}](#say-{quote(message, safe='')})"


def _wo_ref(wonum, siteid):
    return f"WO {wonum} at {siteid}" if siteid else f"WO {wonum}"


# ------------------------------------------------------------------- inbox

FINISHED = {"COMP", "CLOSE", "CAN"}


def _choices(assignment):
    actions = assignment.get("wfaction") or []
    positive = [a.get("instruction") for a in actions if a.get("ispositive")]
    negative = [a.get("instruction") for a in actions if not a.get("ispositive")]
    parts = []
    if positive:
        parts.append(f"Accept → {positive[0]}")
    if negative:
        parts.append(f"Reject → {negative[0]}")
    return " · ".join(parts) or "—"


def workflow_inbox() -> str:
    try:
        assignments = ms.get_active_wf_assignments()
    except Exception as error:
        return f"⚠️ Could not read the workflow inbox from Maximo: {error}"
    if not assignments:
        return "**Workflow inbox** — nothing is waiting. No active workflow assignments."

    # Work-order details in one query.
    wo_ids = sorted({a["ownerid"] for a in assignments if a.get("ownertable") == "WORKORDER" and a.get("ownerid")})
    work_orders = {}
    if wo_ids:
        where = f"workorderid in [{','.join(str(int(i)) for i in wo_ids)}]"
        for wo in ms.get_object("MXAPIWO", where=where, select="workorderid,wonum,siteid,status,description",
                                page_size=100).get("member", []):
            work_orders[wo.get("workorderid")] = wo

    rows, stranded, by_step = [], 0, {}
    for a in sorted(assignments, key=lambda x: x.get("startdate") or ""):
        key = (a.get("ownertable"), a.get("ownerid"), a.get("nodeid"))
        if key in by_step:  # several people/copies for the same step: one row
            by_step[key]["copies"] += 1
            continue
        wo = work_orders.get(a.get("ownerid")) if a.get("ownertable") == "WORKORDER" else None
        status = (wo or {}).get("status")
        note = ""
        if wo and ms.internal_wo_status(status) in FINISHED:
            note = f"⚠️ Record is already {status} – assignment looks stranded"
            stranded += 1
        record = f"WO {wo['wonum']}" if wo else (a.get("ownerdescription") or f"{a.get('ownertable')} {a.get('ownerid')}")
        row = {
            "record": record, "site": (wo or {}).get("siteid"), "description": (wo or {}).get("description"),
            "status": ms.wo_status_label(status) if status else None, "process": a.get("processname"),
            "task": a.get("description"), "assignee": a.get("assigncode"), "since": a.get("startdate"),
            "choices": _choices(a), "note": note, "copies": 1,
            "action": say_link("Route", f"route WO {wo['wonum']} at {wo['siteid']}") if wo else "",
        }
        by_step[key] = row
        rows.append(row)
    for row in rows:
        if row["copies"] > 1:
            extra = f"{row['copies']} assignments for this step"
            row["note"] = f"{row['note']}; {extra}" if row["note"] else extra

    columns = [("Record", "record"), ("Site", "site"), ("Description", "description"), ("Status", "status"),
               ("Process", "process"), ("Task", "task"), ("Assigned to", "assignee"), ("Waiting since", "since"),
               ("Choices", "choices"), ("Note", "note"), ("", "action")]
    steps = len(rows)
    lines = [f"**Workflow inbox** — {steps} item{'s' if steps != 1 else ''} waiting "
             f"({len(assignments)} active assignment{'s' if len(assignments) != 1 else ''})", "",
             records_table(rows, columns), ""]
    if stranded:
        lines += [f"⚠️ **{stranded}** assignment{'s are' if stranded != 1 else ' is'} on work orders that are already "
                  "finished. That usually means the status was changed outside the workflow. Route them to tidy the "
                  "inbox, or stop the workflow in Maximo.", ""]
    lines.append("_Say **route WO <number>** to accept the current step, or **reject WO <number>** to send it back. "
                 "Add **memo …** to leave a comment._")
    return "\n".join(lines)


# ---------------------------------------------------------- status history

def work_order_status_history(wonum: str, siteid: str = "") -> str:
    try:
        record, rows, problem = ms.get_wo_status_history(wonum, siteid or None)
    except Exception as error:
        return f"⚠️ Could not read the status history from Maximo: {error}"
    if problem:
        return problem
    current = record.get("status")
    title = f"Status history – work order {record['wonum']} ({record.get('siteid')})"
    lines = [f"**{title}**", f"_{record.get('description') or ''}_".replace("__", ""), ""]
    if not rows:
        lines.append(f"No status changes are recorded. Current status: {ms.wo_status_label(current)}.")
        return "\n".join(line for line in lines if line is not None)

    table_rows = [{"when": r.get("changedate"), "status": ms.wo_status_label(r.get("status")),
                   "by": r.get("changeby"), "memo": r.get("memo")} for r in rows]
    lines.append(records_table(table_rows, [("Changed", "when"), ("Status", "status"), ("By", "by"),
                                            ("Memo", "memo")]))
    approvals = [r for r in rows if ms.internal_wo_status(r.get("status")) == "APPR"]
    summary = []
    if approvals:
        last = approvals[-1]
        summary.append(f"Approved by **{last.get('changeby')}** on {fmt_date(last.get('changedate'))}.")
    else:
        summary.append("No approval (APPR) step is recorded.")
    summary.append(f"Current status: **{ms.wo_status_label(current)}**.")
    lines += ["", " ".join(summary)]
    return "\n".join(lines)


# --------------------------------------------------------------- next steps

def _next_actions(internal, wonum, siteid):
    ref = f"{wonum} at {siteid}"
    approve = ("Approve", f"approve work order {ref}")
    cancel = ("Cancel", f"cancel work order {wonum}")
    return {
        "WAPPR": [approve, cancel],
        "WSCH": [approve, ("Start work (INPRG)", f"set work order {wonum} to INPRG"), cancel],
        "WMATL": [approve, cancel],
        "APPR": [("Start work (INPRG)", f"set work order {wonum} to INPRG"),
                 ("Waiting on material", f"set work order {wonum} to WMATL"), cancel],
        "INPRG": [("Complete", f"complete work order {wonum}")],
        "COMP": [("Close", f"close work order {wonum}")],
    }.get(internal, [])


def work_order_next_steps(wonum: str, siteid: str = "") -> str:
    try:
        record, problem = ms.find_work_order(wonum, siteid or None)
        assignments = [] if problem else ms.work_order_assignments(record)
    except Exception as error:
        return f"⚠️ Could not read work order {wonum} from Maximo: {error}"
    if problem:
        return problem

    status = record.get("status")
    internal = ms.internal_wo_status(status)
    rows = [("Work order", record.get("wonum")), ("Description", record.get("description")),
            ("Site", record.get("siteid")), ("Status", ms.wo_status_label(status))]
    if internal != (status or "").upper():
        rows.append(("Counts as", ms.wo_status_label(internal)))
    if assignments:
        a = assignments[0]
        rows += [("Workflow", a.get("processname")), ("Current task", a.get("description")),
                 ("Assigned to", a.get("assigncode")), ("Choices", _choices(a))]
    lines = [record_card(f"Work order {record['wonum']} – what can be done next", rows), ""]

    ref = f"{record['wonum']} at {record['siteid']}"
    if assignments:
        lines += ["This work order is **in a workflow**, so the workflow decides the next step. "
                  "Route it rather than changing the status:", "",
                  f"{say_link('Accept (route)', f'route WO {ref}')} {say_link('Reject', f'reject WO {ref}')}"]
        if internal in FINISHED:
            lines += ["", f"⚠️ The work order is already {status}, so this assignment looks stranded."]
        return "\n".join(lines)

    actions = _next_actions(internal, record["wonum"], record["siteid"])
    if not actions:
        lines.append(f"**{ms.wo_status_label(status)}** is a final status – no further status changes are possible.")
        return "\n".join(lines)
    lines.append("Next steps: " + " ".join(say_link(label, message) for label, message in actions))
    return "\n".join(lines)
