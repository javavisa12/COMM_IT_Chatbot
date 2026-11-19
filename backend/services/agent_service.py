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


def plan_action(question: str):

    q = question.strip()
    q_lower = q.lower()

    siteid = "BEDFORD"

    if "bedford" in q_lower:
        siteid = "BEDFORD"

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
    # ADD WORK LOG
    # Example:
    # add work log to wo 1234 waiting for parts
    # --------------------------------------------------

    match = re.search(
        r"add\s+work\s+log\s+to\s+(?:wo|work order)\s+(\d+)\s+(.+)",
        q,
        re.I
    )

    if match:
        return {
            "tool": "add_work_log",
            "arguments": {
                "wonum": match.group(1),
                "text": match.group(2)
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
    # CREATE SR
    # --------------------------------------------------

    match = re.match(
        _CREATE +
        r"(?:sr|service\s+request)\b" +
        _CALLED +
        r"\s*(.*)",
        q,
        re.I | re.S
    )

    if match:

        rest = match.group(1)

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
                "message": "Please provide a service request description."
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
    # CREATE WORK ORDER
    # --------------------------------------------------

    create_keywords = [
        "create work order",
        "create wo",
        "new work order",
        "new wo"
    ]

    if any(keyword in q_lower for keyword in create_keywords):

        description = q

        # case-insensitive removal so the user's capitalisation is kept
        for keyword in create_keywords:
            description = re.sub(
                re.escape(keyword),
                "",
                description,
                flags=re.I
            )

        description = description.strip()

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