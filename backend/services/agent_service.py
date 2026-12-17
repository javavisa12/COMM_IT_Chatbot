import re


def _normalize_status(status_text: str) -> str:
    status_text = status_text.strip().lower()

    status_map = {
        "in progress": "INPRG",
        "inprogress": "INPRG",
        "inprg": "INPRG",

        "complete": "COMP",
        "completed": "COMP",
        "comp": "COMP",

        "close": "CLOSE",
        "closed": "CLOSE",

        "cancel": "CAN",
        "cancelled": "CAN",
        "canceled": "CAN",

        "waiting approval": "WAPPR",
        "wappr": "WAPPR",

        "approved": "APPR",
        "appr": "APPR"
    }

    return status_map.get(
        status_text,
        status_text.upper()
    )


# --------------------------------------------------
# Small helpers for the create-* commands
# --------------------------------------------------

def _pull(text: str, pattern: str):
    """
    Find `pattern` in text (case-insensitive).
    Returns (group(1) or None, text with the matched part removed).
    """
    match = re.search(pattern, text, re.I)

    if not match:
        return None, text

    remaining = text[:match.start()] + " " + text[match.end():]

    return match.group(1), remaining


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text)
    return text.strip(" ,.-")


def _pull_site(text: str, default: str = "BEDFORD"):
    """Pull 'site X' / 'in bedford' from text. Returns (siteid, text)."""

    site, text = _pull(text, r"\b(?:(?:in|at)\s+)?site\s+(\w+)")

    if not site:
        site, text = _pull(text, r"\b(?:in|at)\s+(bedford)\b")

    return (site.upper() if site else default), text



# "create a new asset called X", "can you add tool X", "new pm ..." etc.
_POLITE = (
    r"(?:(?:please|kindly|can\s+you|could\s+you|would\s+you|"
    r"i\s+(?:want|need|would\s+like)\s+to|let'?s)\s+)*"
)
_CREATE = (
    r"\s*" + _POLITE +
    r"(?:(?:create|add|make)\s+(?:an?\s+)?(?:new\s+)?|new\s+)"
)
_CALLED = r"(?:\s+(?:called|named))?"


DEFAULT_SITE = "BEDFORD"


def _site_from_text(text, known_sites=None):
    """Site named in the request ("at NASHUA", "site TEXAS"), else the default site."""
    known = {site.upper() for site in (known_sites or ())}
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]{1,7}", text or ""):
        if token.upper() in known:
            return token.upper()
    match = re.search(r"\b(?:at|in)\s+site\s+([A-Za-z][A-Za-z0-9]{1,7})\b|\bsite\s+([A-Za-z][A-Za-z0-9]{1,7})\b",
                      text or "", re.I)
    if match:
        return (match.group(1) or match.group(2)).upper()
    return DEFAULT_SITE


def _explicit_site(text, known_sites=None):
    """True when the request names a site (the default site is not assumed)."""
    site = _site_from_text(text, known_sites)
    return site != DEFAULT_SITE or bool(re.search(rf"\b{re.escape(DEFAULT_SITE)}\b", text or "", re.I))


def _memo_from_text(text):
    """'... memo checked by Bob' / 'with comment "ok"' -> the memo text."""
    match = re.search(r"\b(?:memo|comment|note|reason)\b\s*[:=-]?\s*(.+)$", text or "", re.I)
    if not match:
        return ""
    return match.group(1).strip().strip("\"'“”").strip()[:250]


_FT_ID = r"((?=[\w.-]*\d)[A-Za-z0-9][\w.-]*)"
_FT_WO = re.compile(r"\b(?:work\s*order|wo)\b\s*(?:number\s+|no\.?\s*|#\s*)?" + _FT_ID, re.I)
_FT_ASSET = re.compile(r"\basset\b\s*(?:number\s+|no\.?\s*|#\s*)?" + _FT_ID, re.I)
_FT_NUM = r"(\d+(?:\.\d+)?)"
_FT_HOURS = re.compile(_FT_NUM + r"\s*(?:h|hrs?|hours?)\b", re.I)
_FT_VERBS = {"ENTER", "RECORD", "LOG", "ADD", "UPDATE", "SET", "SUBMIT", "TAKE"}
_FT_NOT_NAMES = {"wo", "work", "the", "this", "it", "today", "yesterday", "me", "labor", "labour", "craft",
                 "asset", "meter", "item", "storeroom", "store", "site", "is", "at", "on", "of", "to", "for",
                 "reading", "new", "a", "an", "value", "now"}


def _ft_word(pattern, text):
    """First match of `pattern` (group 1) that is not a filler word, upper-cased."""
    for match in re.finditer(pattern, text, re.I):
        word = match.group(1)
        if word.lower() not in _FT_NOT_NAMES:
            return word.upper()
    return None


def plan_field_action(q, siteid=None):
    """Field-technician actuals: labour hours, materials used, meter readings, failure codes.

    Returns a plan, a {"tool": None, "message": ...} asking for a missing detail,
    or None when the message is not one of these.
    """
    if re.search(r"\bwork\s*log\b", q, re.I):
        return None  # "add a work log ... saying spent 2 hours" stays a work log
    wo = _FT_WO.search(q)
    site = {"siteid": siteid} if siteid else {}

    # Failure codes, optionally completing the work order:
    #   complete WO 1001 with problem LEAK cause SEALWORN remedy REPLSEAL
    #   record failure codes on wo 1001: problem LEAK, failure class PUMPS
    problem = _ft_word(r"\bproblem(?:\s+code)?\s+(?:is\s+|=\s*|:\s*)?([A-Za-z0-9][\w.-]*)", q)
    if wo and problem:
        arguments = {"wonum": wo.group(1).upper(), "problem": problem, **site}
        for key in ("cause", "remedy"):
            value = _ft_word(rf"\b{key}(?:\s+code)?\s+(?:is\s+|=\s*|:\s*)?([A-Za-z0-9][\w.-]*)", q)
            if value:
                arguments[key] = value
        failure_class = _ft_word(r"\bfailure\s+class\s+(?:is\s+|=\s*|:\s*)?([A-Za-z0-9][\w.-]*)", q)
        if failure_class:
            arguments["failurecode"] = failure_class
        if re.search(r"\b(?:complete|completed|finish|finished|close\s+out)\b", q, re.I):
            arguments["complete"] = True
        return {"tool": "record_failure_report", "arguments": arguments}

    # Labour: report 2.5 hours for WILSON on WO 1001 / WILSON worked 3h on work order 1001
    hours = _FT_HOURS.search(q)
    if wo and hours and re.search(r"\b(?:report|log|book|record|add|charge|enter|worked|spent)\b", q, re.I):
        laborcode = (_ft_word(r"\blabou?r(?:\s+code)?\s+([A-Za-z][\w.-]*)", q)
                     or _ft_word(r"\b(?:for|by)\s+([A-Za-z][\w.-]*)", q)
                     or _ft_word(r"^\s*([A-Za-z][\w.-]*)\s+(?:worked|spent)\b", q))
        if laborcode in {"I", "WE"}:
            laborcode = None
        if not laborcode:
            return {"tool": None, "message": (
                "Whose hours are these? Name the labour code, e.g. "
                f"\"report {hours.group(1)} hours for WILSON on work order {wo.group(1).upper()}\".")}
        arguments = {"wonum": wo.group(1).upper(), "laborcode": laborcode, "hours": float(hours.group(1)), **site}
        craft = _ft_word(r"\bcraft\s+([A-Za-z][\w.-]*)", q)
        if craft:
            arguments["craft"] = craft
        return {"tool": "report_labor", "arguments": arguments}

    # Materials: used 2 of item 0-0001 from CENTRAL on WO 1001 / issue 3 x PUMP-SEAL to work order 1001
    material = re.search(
        r"\b(?:used?|issued?|consumed|record|add)\s+" + _FT_NUM
        + r"\s*(?:x\s*|pcs?\s+|units?\s+|of\s+|each\s+)*(?:item\s+)?" + _FT_ID, q, re.I)
    if wo and material and material.group(2).upper() != wo.group(1).upper():
        arguments = {"wonum": wo.group(1).upper(), "itemnum": material.group(2).upper(),
                     "quantity": float(material.group(1)), **site}
        storeloc = _ft_word(r"\b(?:from|storeroom)\s+(?:the\s+)?(?:storeroom\s+|store\s+)?([A-Za-z0-9][\w.-]*)", q)
        if storeloc:
            arguments["storeloc"] = storeloc
        return {"tool": "record_material", "arguments": arguments}

    # Meter readings: enter meter reading 1234 for RUNHOURS on asset 11430 / asset 11430 TEMP meter is 55
    asset = _FT_ASSET.search(q)
    if asset and re.search(r"\b(?:meter|reading)\b", q, re.I):
        reading = re.search(r"\breading\s+(?:of\s+|is\s+|=\s*|to\s+|:\s*)?(-?\d+(?:\.\d+)?)", q, re.I) \
            or re.search(r"\b(?:is|at|=|reads?|to|of)\s+(-?\d+(?:\.\d+)?)\b", q, re.I)
        if not reading:
            return {"tool": None, "message": "What is the new meter reading? e.g. "
                                             f"\"meter reading 1234 on asset {asset.group(1).upper()}\"."}
        arguments = {"assetnum": asset.group(1).upper(), "reading": reading.group(1), **site}
        metername = (_ft_word(r"\bfor\s+(?:meter\s+)?([A-Za-z][\w.-]*)\s+(?:on|of|for)\s+asset\b", q)
                     or _ft_word(r"\bmeter\s+(?!reading\b)(?:name\s+)?([A-Za-z][\w.-]*)", q)
                     or _ft_word(r"\b([A-Za-z][\w.-]*)\s+meter\b", q))
        if metername in _FT_VERBS:
            metername = None
        if metername and metername.lower() not in {"reading", "new", "a", "an"}:
            arguments["metername"] = metername
        return {"tool": "record_meter_reading", "arguments": arguments}

    return None


def plan_action(question: str, known_sites=None):

    q = question.strip()
    q_lower = q.lower()

    siteid = _site_from_text(q, known_sites)

    memo = _memo_from_text(q)

    # Field-technician actuals first: "complete WO 1001 with problem ..." must not
    # fall into the plain status-change rules below.
    field_plan = plan_field_action(q, siteid if _explicit_site(q, known_sites) else None)
    if field_plan is not None:
        return field_plan

    # --------------------------------------------------
    # ROUTE / ACCEPT / REJECT WORKFLOW ON A WORK ORDER
    # --------------------------------------------------

    match = re.search(
        r"\b(route|accept|reject|send\s+back)\s+(?:the\s+)?(?:workflow\s+(?:assignment\s+|task\s+)?(?:for|on|of)\s+)?"
        r"(?:work\s*order|wo)\b\s*(?:number\s+|no\.?\s*|#\s*)?((?=[\w.-]*\d)[A-Za-z0-9][\w.-]*)",
        q,
        re.I
    )

    if match:
        arguments = {"wonum": match.group(2).upper(),
                     "accept": match.group(1).lower() in ("route", "accept")}
        if _explicit_site(q, known_sites):
            arguments["siteid"] = siteid
        if memo:
            arguments["memo"] = memo
        return {"tool": "route_workflow", "arguments": arguments}

    # --------------------------------------------------
    # APPROVE WORK ORDER (before the generic status rules)
    # --------------------------------------------------

    match = re.search(
        r"\bapprove\s+(?:the\s+)?(?:work\s*order|wo)\b\s*(?:number\s+|no\.?\s*|#\s*)?((?=[\w.-]*\d)[A-Za-z0-9][\w.-]*)",
        q,
        re.I
    )

    if match:
        arguments = {"wonum": match.group(1).upper()}
        # Only pass a site the user actually named; otherwise the tool works it out.
        if _explicit_site(q, known_sites):
            arguments["siteid"] = siteid
        if memo:
            arguments["memo"] = memo  # used when the approval goes through workflow
        return {"tool": "approve_work_order", "arguments": arguments}

    # --------------------------------------------------
    # CHANGE STATUS
    # --------------------------------------------------

    patterns = [

        r"change\s+status\s+of\s+wo\s+(\d+)\s+to\s+(.+)",
        r"change\s+status\s+of\s+work\s+order\s+(\d+)\s+to\s+(.+)",

        r"set\s+wo\s+(\d+)\s+to\s+(.+)",
        r"set\s+work\s+order\s+(\d+)\s+to\s+(.+)",

        r"change\s+wo\s+(\d+)\s+to\s+(.+)",
        r"change\s+work\s+order\s+(\d+)\s+to\s+(.+)",
    ]

    for pattern in patterns:

        match = re.search(
            pattern,
            q_lower,
            re.I
        )

        if match:

            wonum = match.group(1)

            status = _normalize_status(
                match.group(2)
            )

            return {
                "tool": "change_work_order_status",
                "arguments": {
                    "wonum": wonum,
                    "status": status
                }
            }



    # --------------------------------------------------
    # COMPLETE WO
    # --------------------------------------------------

    match = re.search(
        r"(complete|finish)\s+(?:wo|work order)\s+(\d+)",
        q_lower,
        re.I
    )

    if match:
        return {
            "tool": "change_work_order_status",
            "arguments": {
                "wonum": match.group(2),
                "status": "COMP"
            }
        }

    # --------------------------------------------------
    # CLOSE WO
    # --------------------------------------------------

    match = re.search(
        r"close\s+(?:wo|work order)\s+(\d+)",
        q_lower,
        re.I
    )

    if match:
        return {
            "tool": "change_work_order_status",
            "arguments": {
                "wonum": match.group(1),
                "status": "CLOSE"
            }
        }

    # --------------------------------------------------
    # CANCEL WO
    # --------------------------------------------------

    match = re.search(
        r"cancel\s+(?:wo|work order)\s+(\d+)",
        q_lower,
        re.I
    )

    if match:
        return {
            "tool": "change_work_order_status",
            "arguments": {
                "wonum": match.group(1),
                "status": "CAN"
            }
        }

    # --------------------------------------------------
    # CHANGE PO STATUS
    # --------------------------------------------------

    match = re.search(
        r"change\s+(?:po|purchase\s+order)\s+([\w.-]+)\s+(?:status\s+)?to\s+(.+)",
        q_lower,
        re.I
    )

    if match:

        return {
            "tool": "change_po_status",
            "arguments": {
                "ponum": match.group(1),
                "status": _normalize_status(
                    match.group(2)
                )
            }
        }

    match = re.search(
        r"set\s+(?:po|purchase\s+order)\s+([\w.-]+)\s+to\s+(.+)",
        q_lower,
        re.I
    )

    if match:

        return {
            "tool": "change_po_status",
            "arguments": {
                "ponum": match.group(1),
                "status": _normalize_status(
                    match.group(2)
                )
            }
        }

    # --------------------------------------------------
    # CHANGE PR STATUS
    # --------------------------------------------------

    match = re.search(
        r"change\s+(?:pr|purchase\s+requisition)\s+([\w.-]+)\s+(?:status\s+)?to\s+(.+)",
        q_lower,
        re.I
    )

    if match:

        return {
            "tool": "change_pr_status",
            "arguments": {
                "prnum": match.group(1),
                "status": _normalize_status(
                    match.group(2)
                )
            }
        }

    match = re.search(
        r"set\s+(?:pr|purchase\s+requisition)\s+([\w.-]+)\s+to\s+(.+)",
        q_lower,
        re.I
    )

    if match:

        return {
            "tool": "change_pr_status",
            "arguments": {
                "prnum": match.group(1),
                "status": _normalize_status(
                    match.group(2)
                )
            }
        }


    
    # --------------------------------------------------
    # ADD WORK LOG
    # Example:
    # add work log to wo 1234 waiting for parts
    # --------------------------------------------------

    match = re.search(
        r"add\s+(?:an?\s+)?work\s*log\s+(?:to|on|for)\s+(?:wo|work\s*order)\s*#?\s*([A-Za-z0-9_-]*\d[A-Za-z0-9_-]*)"
        r"\s*[:,-]?\s*(?:saying|that\s+says|that|with\s+(?:the\s+)?text|text|note)?\s*[:,-]?\s*(.+)",
        q,
        re.I
    )

    if match:
        return {
            "tool": "add_work_log",
            "arguments": {
                "wonum": match.group(1),
                "text": match.group(2).strip().strip("\"'")
            }
        }

    # --------------------------------------------------
    # ASSIGN LABOR
    # Example:
    # assign labor VISAGAN to wo 1234
    # --------------------------------------------------

    match = re.search(
        r"assign\s+labor\s+(\w+)\s+to\s+(?:wo|work order)\s+(\d+)",
        q,
        re.I
    )

    if match:
        return {
            "tool": "assign_labor",
            "arguments": {
                "laborcode": match.group(1),
                "wonum": match.group(2)
            }
        }

    # --------------------------------------------------
    # CREATE ASSET
    # Examples:
    #   create asset Air Compressor 5
    #   create asset Pump P-100 in BEDFORD
    #   create asset Pump assetnum P-100 location PUMPROOM parent 13145
    # --------------------------------------------------

    match = re.match(
        _CREATE + r"asset\b" + _CALLED + r"\s*(.*)",
        q,
        re.I | re.S
    )

    if match:
        rest = match.group(1)

        site, rest = _pull_site(rest, siteid)

        # Explicit syntax:
        # Create asset Air Compressor 5 assetnum COMP001
        assetnum, rest = _pull(
            rest,
            r"\basset\s*(?:num|number)\s+([\w.-]+)"
        )

        # Alternative syntax:
        # Create asset COMP001 Air Compressor 5
        if not assetnum:
            m = re.match(
                r"^\s*([\w.-]+)\s+(.+)$",
                rest
            )

            if m:
                assetnum = m.group(1)
                rest = m.group(2)

        location, rest = _pull(
            rest,
            r"\blocation\s+([\w.-]+)"
        )

        parent, rest = _pull(
            rest,
            r"\bparent\s+([\w.-]+)"
        )

        if not assetnum:
            return {
                "tool": None,
                "arguments": {},
                "message": (
                    "Asset number is required.\n\n"
                    "Example:\n"
                    "Create asset COMP001 Air Compressor 5"
                )
            }

        arguments = {
            "assetnum": assetnum,
            "description": _tidy(rest),
            "siteid": site
        }

        if location:
            arguments["location"] = location

        if parent:
            arguments["parent"] = parent

        if not arguments["description"]:
            return {
                "tool": None,
                "arguments": {},
                "message": "Please give the asset a description."
            }

        return {
            "tool": "create_asset",
            "arguments": arguments
        }
    # --------------------------------------------------
    # CREATE TOOL
    # Examples:
    #   create tool TORQUE-01 Torque Wrench
    #   create tool DRILL-05 Cordless Drill in storeroom CENTRAL
    # --------------------------------------------------

    match = re.match(
        _CREATE + r"tool\b" + _CALLED + r"\s+([\w.-]+)\s*(.*)",
        q,
        re.I | re.S
    )

    if match:
        itemnum = match.group(1)
        rest = match.group(2)

        site, rest = _pull_site(rest, siteid)
        storeroom, rest = _pull(
            rest, r"\b(?:in\s+)?(?:storeroom|location)\s+([\w.-]+)"
        )

        arguments = {
            "itemnum": itemnum,
            "description": _tidy(rest) or itemnum
        }

        if storeroom:
            arguments["siteid"] = site
            arguments["location"] = storeroom

        return {"tool": "create_tool", "arguments": arguments}

    # --------------------------------------------------
    # CREATE CONTRACT
    # Examples:
    #   create contract C-1001 Annual pump service
    #   create contract C-1001 Pump lease type LEASE vendor ACME org EAGLENA
    # --------------------------------------------------

    match = re.match(
        _CREATE + r"contract\b" + _CALLED + r"\s+([\w.-]+)\s*(.*)",
        q,
        re.I | re.S
    )

    if match:
        contractnum = match.group(1)
        rest = match.group(2)

        ctype, rest = _pull(rest, r"\b(?:contract\s+)?type\s+(\w+)")
        vendor, rest = _pull(rest, r"\bvendor\s+([\w.-]+)")
        orgid, rest = _pull(rest, r"\borg(?:id)?\s+([\w.-]+)")

        arguments = {
            "contractnum": contractnum,
            "description": _tidy(rest) or contractnum
        }

        if ctype:
            arguments["contracttype"] = ctype.upper()
        if vendor:
            arguments["vendor"] = vendor.upper()
        if orgid:
            arguments["orgid"] = orgid.upper()

        return {"tool": "create_contract", "arguments": arguments}

    # --------------------------------------------------
    # CREATE PM
    # Examples:
    #   create pm Compressor inspection for asset 13145 every 30 days
    #   create pm Monthly lubrication asset 13145 in BEDFORD
    #   new pm Weekly check location PUMPROOM weekly
    # --------------------------------------------------

    match = re.match(
        _CREATE + r"(?:pm|preventive\s+maintenance)\b" + _CALLED + r"\s*(.*)",
        q,
        re.I | re.S
    )

    if match:
        rest = match.group(1)

        site, rest = _pull_site(rest, siteid)
        pmnum, rest = _pull(rest, r"\bpm\s*(?:num|number)\s+([\w.-]+)")
        assetnum, rest = _pull(rest, r"\b(?:for\s+)?asset\s+([\w.-]+)")
        location, rest = _pull(rest, r"\blocation\s+([\w.-]+)")

        frequency = None
        frequnit = None

        freq, rest = _pull(
            rest, r"\bevery\s+(\d+\s*(?:day|week|month|year)s?)\b"
        )

        if freq:
            freq_match = re.match(r"(\d+)\s*(day|week|month|year)", freq, re.I)
            frequency = int(freq_match.group(1))
            frequnit = freq_match.group(2).upper() + "S"
        else:
            word, rest = _pull(rest, r"\b(daily|weekly|monthly|yearly)\b")

            if word:
                frequency = 1
                frequnit = {
                    "daily": "DAYS",
                    "weekly": "WEEKS",
                    "monthly": "MONTHS",
                    "yearly": "YEARS"
                }[word.lower()]

        description = _tidy(rest)

        if not description:
            return {
                "tool": None,
                "arguments": {},
                "message": "Please give the PM a description."
            }

        arguments = {
            "description": description,
            "siteid": site
        }

        if pmnum:
            arguments["pmnum"] = pmnum
        if assetnum:
            arguments["assetnum"] = assetnum
        if location:
            arguments["location"] = location
        if frequency:
            arguments["frequency"] = frequency
            arguments["frequnit"] = frequnit

        return {"tool": "create_pm", "arguments": arguments}

         # --------------------------------------------------
    # CREATE SR / HELP-DESK FAULT REPORTING
    # --------------------------------------------------

    sr_match = re.match(
        _CREATE +
        r"(?:sr|service\s+request)\b" +
        _CALLED +
        r"\s*(.*)",
        q,
        re.I | re.S
    )
    fault_match = None
    if not sr_match:
        fault_match = re.match(
            r"\s*" + _POLITE +
            r"(?:report|log|submit|raise|file|open)\s+(?:a\s+|an\s+)?(?:fault|issue|incident|problem|service\s+request|sr)\b[:\s-]*(.*)",
            q,
            re.I | re.S,
        )

    match = sr_match or fault_match

    if match:

        rest = match.group(1)
        rest = re.sub(r"^(?:for|about|regarding|that)\s+", "", rest, flags=re.I)

        site, rest = _pull_site(rest, siteid)

        reportedby, rest = _pull(
            rest,
            r"\breported\s+by\s+([\w.-]+)"
        )

        priority, rest = _pull(
            rest,
            r"\bpriority\s+(\d+)"
        )

        description = _tidy(rest)

        if not description:
            return {
                "tool": None,
                "arguments": {},
                "message": "Please provide a fault or service request description."
            }

        arguments = {
            "description": description,
            "siteid": site
        }

        if reportedby:
            arguments["reportedby"] = reportedby

        if priority:
            arguments["priority"] = int(priority)

        return {
            "tool": "create_sr",
            "arguments": arguments
        }

    # --------------------------------------------------
    # CREATE PR
    # --------------------------------------------------

    match = re.match(
        _CREATE +
        r"(?:pr|purchase\s+requisition)\b" +
        _CALLED +
        r"\s*(.*)",
        q,
        re.I | re.S
    )

    if match:

        rest = match.group(1)

        site, rest = _pull_site(rest, siteid)

        requestedby, rest = _pull(
            rest,
            r"\brequested\s+by\s+([\w.-]+)"
        )

        description = _tidy(rest)

        if not description:
            return {
                "tool": None,
                "arguments": {},
                "message": "Please provide a requisition description."
            }

        arguments = {
            "description": description,
            "siteid": site
        }

        if requestedby:
            arguments["requestedby"] = requestedby

        return {
            "tool": "create_pr",
            "arguments": arguments
        }

    # --------------------------------------------------
    # CREATE PO
    # --------------------------------------------------

    match = re.match(
        _CREATE +
        r"(?:po|purchase\s+order)\b" +
        _CALLED +
        r"\s*(.*)",
        q,
        re.I | re.S
    )

    if match:

        rest = match.group(1)

        site, rest = _pull_site(rest, siteid)

        vendor, rest = _pull(
            rest,
            r"\bvendor\s+([\w.-]+)"
        )

        description = _tidy(rest)

        if not description:
            return {
                "tool": None,
                "arguments": {},
                "message": "Please provide a purchase order description."
            }

        if not vendor:
            return {
                "tool": None,
                "arguments": {},
                "message":
                    "Vendor is required. Example: Create PO for bearings vendor DATACHIP"
            }

        arguments = {
            "description": description,
            "vendor": vendor,
            "siteid": site
        }

        return {
            "tool": "create_po",
            "arguments": arguments
        }


    #--------------------------------------------------
    # APPROVE PO
    #-------------------------------------------------- 
    match = re.search(
    r"approve\s+(?:po|purchase\s+order)\s+([\w.-]+)",
    q,
    re.I
)

    if match:

        return {
            "tool": "approve_po",
            "arguments": {
                "ponum": match.group(1)
            }
        }


# --------------------------------------------------
# APPROVE PR
# --------------------------------------------------

    match = re.search(
        r"approve\s+(?:pr|purchase\s+requisition)\s+([\w.-]+)",
        q,
        re.I
    )

    if match:

        return {
            "tool": "change_pr_status",
            "arguments": {
                "prnum": match.group(1),
                "status": "APPR"
            }
        }

# --------------------------------------------------
# CHANGE PR STATUS
# --------------------------------------------------

    match = re.search(
        r"change\s+(?:pr|purchase\s+requisition)\s+([\w.-]+)\s+(?:status\s+)?to\s+(.+)",
        q_lower,
        re.I
    )

    if match:

        return {
            "tool": "change_pr_status",
            "arguments": {
                "prnum": match.group(1),
                "status": _normalize_status(
                    match.group(2)
                )
            }
        }



    # --------------------------------------------------
    # CREATE WORK ORDER
    # --------------------------------------------------

    create_keywords = [
        "create work order",
        "create wo",
        "new work order",
        "new wo"
    ]

    create_match = re.search(
        r"\b(?:create|raise|open|log|add|new)\s+(?:an?\s+)?(?:new\s+)?(?:work\s*order|wo)\b", q, re.I
    )
    if any(keyword in q_lower for keyword in create_keywords) or create_match:

        description = q
        if create_match:
            description = description.replace(create_match.group(0), " ")

        # case-insensitive removal so the user's capitalisation is kept
        for keyword in create_keywords:
            description = re.sub(
                re.escape(keyword),
                "",
                description,
                flags=re.I
            )

        # Drop the site phrase and leading filler: "for leaking pump at BEDFORD" -> "leaking pump".
        description = re.sub(rf"\b(?:at|in)\s+(?:site\s+)?{re.escape(siteid)}\b", " ", description, flags=re.I)
        description = re.sub(r"^\s*(?:please\s+)?(?:for|to|about|:|-)\s+", "", description.strip(), flags=re.I)
        description = re.sub(r"\s{2,}", " ", description).strip(" .,")
        if description:
            description = description[0].upper() + description[1:]

        return {
            "tool": "create_work_order",
            "arguments": {
                "description": description,
                "siteid": siteid
            }
        }



    # --------------------------------------------------
    # NO MATCH
    # --------------------------------------------------

    return {
        "tool": None,
        "arguments": {},
        "message": "No supported action detected."
    }