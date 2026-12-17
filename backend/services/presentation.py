"""Consistent, professional presentation of Maximo data in chat answers.

Every deterministic answer uses the same building blocks:
  * record_card  – one record: bold title + Field | Value table
  * records_table – many records: one row per record
  * count_answer  – a single figure with the filter it was computed with
  * describe_where – an OSLC where clause in plain words
Values are normalised once here: ISO timestamps -> "30 Mar 2021 15:00",
numbers -> thousands separators, booleans -> Yes/No, empty -> "—".
"""

import re
from datetime import datetime

from backend.services.answer_formatter import markdown_table

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$")
_MONEY_FIELDS = re.compile(r"(cost|price|amount|total|value)$", re.I)


def fmt_date(value):
    """ISO date/timestamp -> '30 Mar 2021' or '30 Mar 2021 15:00' (others unchanged)."""
    text = str(value or "").strip()
    if not _ISO.match(text):
        return value
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return value
    if len(text) == 10 or (parsed.hour, parsed.minute) == (0, 0):
        return f"{parsed:%d %b %Y}"
    return f"{parsed:%d %b %Y %H:%M}"


def fmt_value(value, field=""):
    if value is None or value == "" or value == "None":
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        if _MONEY_FIELDS.search(field or "") and isinstance(value, float):
            return f"{value:,.2f}"
        if isinstance(value, float) and not value.is_integer():
            return f"{value:,.2f}"
        return f"{int(value):,}"
    if isinstance(value, str):
        return fmt_date(value)
    return str(value)


def record_card(title, rows, subtitle=None, note=None):
    """rows: [(label, value)] – empty values are dropped, duplicate labels kept once."""
    seen, clean = set(), []
    for label, value in rows:
        if value in (None, "", "None") or label.lower() in seen:
            continue
        seen.add(label.lower())
        clean.append([label, fmt_value(value, label.replace(" ", "").lower())])
    lines = [f"**{title}**"]
    if subtitle:
        lines.append(f"_{subtitle}_")
    lines.extend(["", markdown_table(["Field", "Value"], clean)])
    if note:
        lines.extend(["", note])
    return "\n".join(lines)


def record_cells(records, columns):
    """Formatted cell text for each record (shared by tables and "Show more" pages)."""
    rows = []
    for record in records:
        row = []
        for _header, source in columns:
            value = source(record) if callable(source) else record.get(source)
            row.append(fmt_value(value, "" if callable(source) else source))
        rows.append(row)
    return rows


def records_table(records, columns, right_align=(), drop_empty=True):
    """columns: [(header, field | callable(record))]. Columns empty in every row are dropped.

    Pass drop_empty=False when more rows can be loaded later, so the columns stay fixed.
    """
    rows = record_cells(records, columns)
    headers = [header for header, _ in columns]
    if drop_empty and rows:
        keep = [i for i in range(len(headers)) if any(row[i] != "—" for row in rows)]
        right_align = tuple(keep.index(i) for i in right_align if i in keep)
        headers = [headers[i] for i in keep]
        rows = [[row[i] for i in keep] for row in rows]
    return markdown_table(headers, rows, right_align=right_align)


def _status(record):
    return record.get("status_description") or record.get("status")


# Columns shown when listing records of each object structure.
LIST_COLUMNS = {
    "MXAPIWO": ("Work orders", [
        ("Work order", "wonum"), ("Description", "description"), ("Status", _status),
        ("Priority", "wopriority"), ("Type", "worktype"), ("Site", "siteid"),
        ("Asset", "assetnum"), ("Location", "location"), ("Reported", "reportdate"),
    ]),
    "MXAPIASSET": ("Assets", [
        ("Asset", "assetnum"), ("Description", "description"), ("Status", _status),
        ("Site", "siteid"), ("Location", "location"), ("Type", "assettype"),
    ]),
    "MXAPIPO": ("Purchase orders", [
        ("PO", "ponum"), ("Description", "description"), ("Status", _status), ("Vendor", "vendor"),
        ("Site", "siteid"), ("Total", "totalcost"), ("Ordered", "orderdate"),
    ]),
    "MXAPIPR": ("Purchase requisitions", [
        ("PR", "prnum"), ("Description", "description"), ("Status", _status),
        ("Requested by", "requestedby"), ("Site", "siteid"), ("Total", "totalcost"),
    ]),
    "MXAPISR": ("Service requests", [
        ("SR", "ticketid"), ("Description", "description"), ("Status", _status),
        ("Reported by", "reportedby"), ("Priority", "reportedpriority"), ("Site", "siteid"),
        ("Reported", "reportdate"),
    ]),
    "MXAPICONTRACT": ("Contracts", [
        ("Contract", "contractnum"), ("Description", "description"), ("Type", "contracttype"),
        ("Status", _status), ("Vendor", "vendor"), ("Start", "startdate"), ("End", "enddate"),
        ("Total", "totalcost"),
    ]),
    "MXAPIITEM": ("Items", [
        ("Item", "itemnum"), ("Description", "description"), ("Status", _status),
        ("Type", "itemtype"), ("Commodity", "commodity"),
    ]),
    "MXAPILOCATIONS": ("Locations", [
        ("Location", "location"), ("Description", "description"), ("Status", _status),
        ("Type", "type"), ("Site", "siteid"),
    ]),
    "MXAPIPERSON": ("People", [
        ("Person", "personid"), ("Name", "displayname"), ("Status", _status),
        ("Title", "title"), ("Phone", "primaryphone"), ("Email", "primaryemail"),
    ]),
    "MXAPIPM": ("PMs", [
        ("PM", "pmnum"), ("Description", "description"), ("Status", _status), ("Asset", "assetnum"),
        ("Location", "location"), ("Site", "siteid"),
        ("Frequency", lambda r: f"{fmt_value(r.get('frequency'))} {r.get('frequnit') or ''}".strip()
         if r.get("frequency") else None),
        ("Next due", "nextdate"),
    ]),
    "MXAPITOOLINV": ("Tools", [
        ("Tool", "itemnum"), ("Description", "description"), ("Status", _status),
        ("Site", "siteid"), ("Location", "location"),
    ]),
    "MXAPIKPIMAIN": ("KPIs", [
        ("KPI", "kpiname"), ("Description", "description"), ("Value", "kpivalue"),
        ("Target", "target"), ("Status", _status), ("Last calculated", "lastkpidate"),
    ]),
    "MXAPISITE": ("Sites", [
        ("Site", "siteid"), ("Description", "description"), ("Organization", "orgid"), ("Active", "active"),
    ]),
}


def list_answer(object_name, records, total=None, where=None, select=None, order_by=None, filter_text=None):
    """Heading, filter line, table and a "Show more" button when more records exist."""
    from backend.services.load_more import more_line

    title, columns = LIST_COLUMNS.get(object_name, (
        object_name.replace("MXAPI", "").title() + " records",
        [("Record", lambda r: next((v for k, v in r.items()
                                    if k.endswith("num") or k.endswith("id") and isinstance(v, str)), None)),
         ("Description", "description"), ("Status", _status), ("Site", "siteid")],
    ))
    found = f"{total:,} found" if total is not None else f"{len(records):,} shown"
    has_more = total is not None and total > len(records) and object_name in LIST_COLUMNS
    lines = [f"**{title}** — {found}", "", f"_Filter: {filter_text or describe_where(where)}._", "",
             records_table(records, columns, drop_empty=not has_more)]
    if has_more:
        lines.extend(["", more_line(f"list:{object_name}", object_name, where, len(records), total,
                                    select=select, order_by=order_by)])
    else:
        note = shown_note(len(records), total)
        if note:
            lines.extend(["", note])
    return "\n".join(lines)


def shown_note(shown, total):
    if total is None or total <= shown:
        return ""
    return f"_Showing {shown:,} of {total:,}. Narrow the request (site, status, asset…) or ask to download the full list._"


_WHERE_WORDS = (
    (r'status!="COMP" and status!="CLOSE" and status!="CAN" and istask=0', "open (not completed, closed or cancelled; tasks excluded)"),
    (r'status!="COMP" and status!="CLOSE" and status!="CAN"', "open (not completed, closed or cancelled)"),
    (r'status!="RESOLVED" and status!="CLOSED" and status!="CANCELLED"', "open (not resolved, closed or cancelled)"),
    (r'status!="CAN" and status!="CLOSE" and status!="COMP"', "open (not completed, closed or cancelled)"),
    (r'\bistask=0\b', "tasks excluded"),
)
_FIELD_NAMES = {
    "siteid": "site", "wopriority": "priority", "worktype": "work type", "assetnum": "asset",
    "location": "location", "status": "status", "contracttype": "contract type", "istask": "task",
    "itemnum": "item", "parent": "parent", "vendor": "vendor", "ownergroup": "owner group",
}


def describe_where(where):
    """Turn an OSLC where clause into short plain words for the answer footer."""
    if not where:
        return "no filter (all records)"
    text = where
    for pattern, words in _WHERE_WORDS:
        text = re.sub(pattern, words, text)
    parts = []
    for clause in re.split(r"\s+and\s+", text):
        match = re.match(r'^(\w+)\s*(!=|=|>=|<=|<|>| in )\s*(.+)$', clause.strip())
        if not match:
            parts.append(clause.strip())
            continue
        field, op, value = match.groups()
        name = _FIELD_NAMES.get(field, field)
        value = value.strip().strip('"').replace('"', "")
        if value.startswith("%") and value.endswith("%"):
            parts.append(f"{name} contains {value.strip('%')}")
        elif op.strip() == "in":
            parts.append(f"{name} in {value.strip('[]').replace(',', ', ')}")
        else:
            parts.append(f"{name} {'≠' if op == '!=' else op} {value}")
    return " · ".join(parts)


_SINGULAR = {"people": "person", "PMs": "PM", "preventive maintenance": "preventive maintenance"}


def _singular(noun):
    if noun in _SINGULAR:
        return _SINGULAR[noun]
    words = noun.split()
    last = words[-1]
    if last.endswith("ies"):
        last = last[:-3] + "y"
    elif last.endswith("s"):
        last = last[:-1]
    return " ".join(words[:-1] + [last])


def count_answer(noun, total, where, filter_text=None):
    if total is None:
        return f"Maximo could not count the {noun} right now."
    return "\n".join([
        f"**{total:,} {noun if total != 1 else _singular(noun)}**",
        "",
        f"_Filter: {filter_text or describe_where(where)}._",
    ])


def list_select(object_name, select):
    """Widen a narrowed select so list tables still have their standard columns."""
    if not select or select.strip() == "*" or object_name not in LIST_COLUMNS:
        return select
    fields = [f.strip() for f in select.split(",") if f.strip()]
    wanted = [source for _header, source in LIST_COLUMNS[object_name][1] if isinstance(source, str)]
    wanted.append("status")  # status_description comes back with it
    if object_name == "MXAPIPM":
        wanted += ["frequency", "frequnit"]
    for field in wanted:
        if field not in fields:
            fields.append(field)
    return ",".join(fields)


# ------------------------------------------------------- write actions

ACTION_TITLES = {
    "create_work_order": "Create work order",
    "update_work_order": "Update work order",
    "change_work_order_status": "Change work order status",
    "add_work_log": "Add work log",
    "assign_labor": "Assign labor",
    "create_asset": "Create asset",
    "update_asset": "Update asset",
    "change_asset_status": "Change asset status",
    "create_pm": "Create PM",
    "update_pm": "Update PM",
    "create_tool": "Create tool",
    "change_tool_status": "Change tool status",
    "create_contract": "Create contract",
    "create_sr": "Create service request",
    "create_pr": "Create purchase requisition",
    "create_po": "Create purchase order",
    "create_purchase_order": "Create purchase order",
    "approve_work_order": "Approve work order",
    "route_workflow": "Route workflow",
    "choose_workflow_option": "Workflow choice",
    "approve_po": "Approve purchase order",
    "change_po_status": "Change PO status",
    "change_pr_status": "Change PR status",
    "report_labor": "Report labour",
    "record_material": "Record material used",
    "record_meter_reading": "Enter meter reading",
    "record_failure_report": "Record failure codes",
}
ARGUMENT_LABELS = {
    "hours": "Hours", "craft": "Craft", "quantity": "Quantity", "storeloc": "Storeroom",
    "metername": "Meter", "reading": "New reading", "problem": "Problem", "cause": "Cause",
    "remedy": "Remedy", "failurecode": "Failure class", "complete": "Complete the work order",
    "wonum": "Work order", "status": "New status", "text": "Log text", "description": "Description",
    "siteid": "Site", "assetnum": "Asset", "location": "Location", "wopriority": "Priority",
    "priority": "Priority", "itemnum": "Item / tool", "ponum": "Purchase order", "prnum": "Purchase requisition",
    "vendor": "Vendor", "laborcode": "Labor", "pmnum": "PM", "frequency": "Frequency",
    "frequnit": "Frequency unit", "contractnum": "Contract", "contracttype": "Contract type",
    "reportedby": "Reported by", "requestedby": "Requested by", "parent": "Parent asset",
    "startdate": "Start date", "enddate": "End date", "orgid": "Organization", "itemsetid": "Item set",
    "jpnum": "Job plan", "memo": "Memo",
}


def _argument_rows(arguments):
    rows = []
    for key, value in (arguments or {}).items():
        if key == "fields" and isinstance(value, dict):
            rows += [(f"Set {ARGUMENT_LABELS.get(k, k)}", v) for k, v in value.items()]
        else:
            rows.append((ARGUMENT_LABELS.get(key, key), value))
    return rows


def action_title(tool):
    return ACTION_TITLES.get(tool, tool.replace("_", " ").capitalize())


def action_confirmation(plan):
    """Ask the user to approve a write action, in plain words instead of raw JSON."""
    return "\n".join([
        record_card(f"Please confirm: {action_title(plan.get('tool', ''))}",
                    _argument_rows(plan.get("arguments"))),
        "",
        "Nothing has been changed in Maximo yet. Reply **YES** to go ahead, or **cancel** to stop.",
    ])


def action_done(tool, rows, note=None):
    return record_card(f"✅ {action_title(tool)} – done", rows, note=note)


def action_failed(tool, detail):
    return "\n".join([f"⚠️ **{action_title(tool)} – not completed**", "", str(detail).strip()])
