"""Work-order filters from plain-language questions.

"work orders in BEDFORD that are in progress", "emergency WOs not approved yet
reported this month", "PM work orders for asset 11430 sorted by priority",
then follow-ups such as "only priority 1" or "what about NASHUA".

parse()      question -> spec (a plain dict) + warnings for parts it could not apply
merge()      previous spec + follow-up spec
where()      spec -> OSLC where clause (Maximo rules: no `or`, no parentheses,
             `in [...]` for lists, `not in` is rejected, `x!="*"` means empty)
describe()   spec -> "site BEDFORD · status In progress · …" for the answer

Statuses are matched on their internal value (WOSTATUS domain), so a site
synonym such as WPCOND (= APPR) is included when the user asks for "approved".
Task sub-work-orders are excluded unless asked for, like Maximo's own list.
"""

import calendar
import re
from datetime import date, datetime, timedelta

from dateutil import parser as date_parser

import maximo_service as ms

FINAL = ("COMP", "CLOSE", "CAN")

# (internal status, patterns). Order matters: specific phrases first.
STATUS_PHRASES = [
    ("WAPPR", r"waiting\s+(?:on|for)\s+approval|awaiting\s+approval|pending\s+approval|needs?\s+approval"
              r"|not\s+(?:yet\s+)?approved(?:\s+yet)?|unapproved|to\s+be\s+approved|wappr"),
    ("WMATL", r"waiting\s+(?:on|for)\s+(?:materials?|parts|spares)|awaiting\s+(?:materials?|parts)|wmatl"),
    ("WSCH", r"waiting\s+(?:to\s+be\s+|for\s+|on\s+)?schedul\w*|to\s+be\s+scheduled|unscheduled|wsch"),
    ("INPRG", r"in[\s-]+progress|inprg|ongoing|on-going|underway|being\s+worked(?:\s+on)?|started"),
    ("APPR", r"(?<!not\s)(?<!un)approved|appr"),
    ("COMP", r"completed|finished|comp"),
    ("CLOSE", r"closed"),
    ("CAN", r"cancell?ed"),
]
STATUS_WORDS = {code: re.compile(rf"\b(?:{pattern})\b", re.I) for code, pattern in STATUS_PHRASES}
OPEN_WORDS = re.compile(r"\b(?:open|outstanding|pending|active|incomplete|unfinished|backlog"
                        r"|not\s+(?:yet\s+)?(?:completed|closed|finished|done))\b", re.I)
NEGATION = re.compile(r"\b(?:not|excluding|exclude|except|without|other\s+than|no)\s+(?:the\s+)?(?:yet\s+)?$", re.I)

WORKTYPE_WORDS = [
    ("EM", r"emergenc(?:y|ies)|\bem\b"),
    ("CM", r"corrective|\bcm\b|reactive"),
    ("PM", r"preventive|preventative|\bpms?\b"),
    ("CP", r"capital\s+projects?|\bcp\b"),
]

MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})

SORTS = [
    (r"(?:highest|top)\s+priority\s+first|by\s+priority|priority\s+order", "+wopriority", "priority (highest first)"),
    (r"lowest\s+priority\s+first", "-wopriority", "priority (lowest first)"),
    (r"newest|latest|most\s+recent|recent\s+first|by\s+(?:report(?:ed)?\s+)?date\s+desc", "-reportdate", "newest first"),
    (r"oldest|by\s+(?:report(?:ed)?\s+)?date", "+reportdate", "oldest first"),
    (r"due\s+(?:date|soonest)|by\s+due|target\s+date", "+targcompdate", "due date (soonest first)"),
    (r"by\s+(?:work\s*order\s+)?number|by\s+wonum", "+wonum", "work order number"),
    (r"by\s+asset", "+assetnum", "asset"),
    (r"by\s+location", "+location", "location"),
]

DATE_FIELDS = {
    "reportdate": "reported", "actfinish": "finished", "statusdate": "closed",
    "targcompdate": "due", "actstart": "started",
}
DATE_HINT = re.compile(r"\b(?:today|yesterday|week|month|year|days?|since|before|after|ago|"
                       + "|".join(m for m in MONTHS if len(m) > 3 or m in ("jan", "feb", "mar", "apr", "jun", "jul",
                                                                           "aug", "sep", "oct", "nov", "dec"))
                       + r"|20\d\d)\b", re.I)

_SAFE = re.compile(r"[^A-Za-z0-9 _.\-/]")


def _clean(value):
    return _SAFE.sub("", value or "").strip()


def _iso(day):
    return f"{day.isoformat()}T00:00:00"


# ------------------------------------------------------------------ parsing

def _statuses(text, spec):
    """Fill include/exclude status lists from status words (with negation)."""
    lower = text.lower()
    explicit = re.search(r"\bstatus\s*(?:is|=|:|of)?\s*['\"]?([A-Za-z]{3,8})['\"]?\b", text, re.I)
    domain = ms.wo_status_domain()
    if explicit and explicit.group(1).upper() in domain:
        spec["status_codes"] = [explicit.group(1).upper()]  # exact code the user typed
        return
    # A raw code typed in capitals, e.g. "WPCOND work orders".
    for token in re.findall(r"\b[A-Z]{4,8}\b", text):
        if token in domain and token not in ("APPR", "COMP", "CLOSE", "WAPPR", "INPRG", "WMATL", "WSCH", "CAN"):
            spec["status_codes"] = [token]
            return

    found = []
    for code, pattern in STATUS_WORDS.items():
        for match in pattern.finditer(lower):
            if code == "APPR" and found and any(c == "WAPPR" for c, _, _ in found):
                continue
            negated = bool(NEGATION.search(lower[:match.start()][-25:])) and code != "WAPPR"
            found.append((code, negated, match.start()))
            break
    found = [(code, negated) for code, negated, _ in sorted(found, key=lambda item: item[2])]
    include = [code for code, negated in found if not negated]
    exclude = [code for code, negated in found if negated]
    if include:
        spec["statuses"] = include
    if exclude:
        spec["exclude_statuses"] = exclude
    if not include and OPEN_WORDS.search(lower):
        spec["open"] = True


def _worktypes(lower, spec):
    explicit = re.search(r"\bwork\s*type\s*(?:is|=|:)?\s*([A-Za-z]{2,5})\b", lower)
    if explicit:
        spec["worktypes"] = [explicit.group(1).upper()]
        return
    types = [code for code, pattern in WORKTYPE_WORDS if re.search(pattern, lower)]
    # "PM" as in 3 PM is not a work type.
    if "PM" in types and re.search(r"\b\d{1,2}\s*pm\b", lower):
        types.remove("PM")
    if types:
        spec["worktypes"] = types


def _priorities(lower, spec):
    match = re.search(r"\bpriorit(?:y|ies)\s*(?:is|are|=|:|of)?\s*(\d{1,3})\s*(?:-|to|through)\s*(\d{1,3})\b", lower)
    if match:
        low, high = sorted((int(match.group(1)), int(match.group(2))))
        spec["priorities"] = list(range(low, high + 1))[:20]
        return
    match = re.search(r"\bpriorit(?:y|ies)\s*(?:is|are|=|:|of)?\s*((?:\d{1,3}\s*(?:,|and|or|/|&)?\s*)+)", lower)
    numbers = re.findall(r"\d{1,3}", match.group(1)) if match else []
    numbers += re.findall(r"\bp([1-9])\b", lower)
    if numbers:
        spec["priorities"] = sorted({int(n) for n in numbers if 0 < int(n) <= 999})
    elif re.search(r"\b(?:high|highest|top|urgent|critical)[\s-]+priority\b", lower):
        spec["priorities"] = [1]


def _people(text, lower, spec):
    if re.search(r"\b(?:unassigned|not\s+assigned|no\s+owner|without\s+(?:an?\s+)?owner|nobody)\b", lower):
        spec["unassigned"] = True
        return
    match = re.search(r"\b(?:assigned\s+to|owned\s+by|owner(?!\s+group)\s*(?:is|=|:)?)\s+([A-Za-z][\w.-]{1,30})", text, re.I)
    if match and match.group(1).lower() not in ("me", "the", "a", "an"):
        spec["owner"] = match.group(1).upper()
    match = re.search(r"\b(?:owner\s*group|crew|team)\s*(?:is|=|:)?\s+([A-Za-z][\w.-]{1,30})", text, re.I)
    if match:
        spec["ownergroup"] = match.group(1).upper()
    match = re.search(r"\b(?:supervisor|lead)\s*(?:is|=|:)?\s+([A-Za-z][\w.-]{1,30})", text, re.I)
    if match:
        spec["lead"] = match.group(1).upper()


def _keyword(text, spec):
    text = re.sub(r"^\s*(?:ok(?:ay)?,?\s+)?(?:what|how)\s+about\b", "", text, flags=re.I)
    match = (re.search(r"\b(?:about|containing|mentioning|regarding|related\s+to|with|description\s+(?:contains|like|has)?)"
                       r"\s+['\"“]([^'\"”]{2,40})['\"”]", text, re.I)
             or re.search(r"\b(?:about|mentioning|regarding|related\s+to|description\s+(?:contains|like|has))\s+"
                          r"(?:an?\s+|the\s+)?([A-Za-z][A-Za-z0-9-]{2,30})s?\b", text, re.I))
    if match:
        word = _clean(match.group(1))
        taken = {str(spec.get(key) or "").lower() for key in ("site", "location", "asset")}
        if word.lower() not in {"work", "orders", "asset", "status", "it", "them", "those"} | taken:
            if " " not in word and len(word) > 4 and word.lower().endswith("s") and not word.lower().endswith("ss"):
                word = word[:-1]  # "pumps" should also find "pump"
            spec["keyword"] = word


def _date_field(lower, spec):
    if re.search(r"\b(?:completed|finished|done)\b", lower):
        return "actfinish"
    if re.search(r"\bclosed\b", lower):
        return "statusdate"
    if re.search(r"\b(?:due|target|scheduled\s+to\s+finish)\b", lower):
        return "targcompdate"
    if re.search(r"\bstarted\b", lower) and "INPRG" not in spec.get("statuses", []):
        return "actstart"
    return "reportdate"


def _parse_day(value, today):
    try:
        default = datetime(today.year, 1, 1)
        return date_parser.parse(value, default=default, dayfirst=True).date()
    except (ValueError, OverflowError):
        return None


def _dates(text, lower, spec, today):
    field = _date_field(lower, spec)
    start = end = None
    label = None
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)

    match = re.search(r"\b(?:last|past|previous|in\s+the\s+last)\s+(\d{1,3})\s+(day|week|month|year)s?\b", lower)
    older = re.search(r"\b(?:older\s+than|more\s+than)\s+(\d{1,3})\s+(day|week|month|year)s?(?:\s+old)?\b", lower)
    if older:
        n, unit = int(older.group(1)), older.group(2)
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[unit] * n
        end, label = today - timedelta(days=days), f"older than {n} {unit}{'s' if n != 1 else ''}"
    elif match:
        n, unit = int(match.group(1)), match.group(2)
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[unit] * n
        start, label = today - timedelta(days=days), f"last {n} {unit}{'s' if n != 1 else ''}"
    elif re.search(r"(?<!most\s)\brecent(?:ly)?\b(?!\s+first)", lower):
        start, label = today - timedelta(days=30), "in the last 30 days"
    elif re.search(r"\btoday\b", lower):
        start, end, label = today, today + timedelta(days=1), "today"
    elif re.search(r"\byesterday\b", lower):
        start, end, label = today - timedelta(days=1), today, "yesterday"
    elif re.search(r"\bthis\s+week\b", lower):
        start, label = week_start, "this week"
    elif re.search(r"\blast\s+week\b", lower):
        start, end, label = week_start - timedelta(days=7), week_start, "last week"
    elif re.search(r"\bthis\s+month\b", lower):
        start, label = month_start, "this month"
    elif re.search(r"\blast\s+month\b", lower):
        prev = (month_start - timedelta(days=1)).replace(day=1)
        start, end, label = prev, month_start, "last month"
    elif re.search(r"\bthis\s+year\b", lower):
        start, label = date(today.year, 1, 1), "this year"
    elif re.search(r"\blast\s+year\b", lower):
        start, end, label = date(today.year - 1, 1, 1), date(today.year, 1, 1), "last year"
    else:
        since = re.search(r"\b(?:since|after|from)\s+([A-Za-z0-9 ,/-]{3,20}?)(?=\s+(?:at|in|for|sorted|and|with|to|until)\b|[?.!]|$)", text, re.I)
        before = re.search(r"\b(?:before|until|till|up\s+to)\s+([A-Za-z0-9 ,/-]{3,20}?)(?=\s+(?:at|in|for|sorted|and|with)\b|[?.!]|$)", text, re.I)
        month = re.search(r"\b(?:in|during|for)\s+(" + "|".join(m for m in MONTHS if len(m) > 2) + r")(?:\s+(20\d\d))?\b", lower)
        year = re.search(r"\b(?:in|during|for)\s+(20\d\d)\b", lower)
        if since and _parse_day(since.group(1), today) and re.search(r"\d|" + "|".join(MONTHS), since.group(1).lower()):
            start = _parse_day(since.group(1), today)
            label = f"since {start:%d %b %Y}"
        if before and _parse_day(before.group(1), today) and re.search(r"\d|" + "|".join(MONTHS), before.group(1).lower()):
            end = _parse_day(before.group(1), today)
            label = (label + " and " if label else "") + f"before {end:%d %b %Y}"
        if not (start or end) and month:
            m = MONTHS[month.group(1)]
            y = int(month.group(2)) if month.group(2) else (today.year if m <= today.month else today.year - 1)
            start = date(y, m, 1)
            end = date(y + (m == 12), m % 12 + 1, 1)
            label = f"{calendar.month_name[m]} {y}"
        elif not (start or end) and year:
            y = int(year.group(1))
            start, end, label = date(y, 1, 1), date(y + 1, 1, 1), str(y)

    if start or end:
        spec["date"] = {"field": field, "from": start.isoformat() if start else None,
                        "to": end.isoformat() if end else None, "label": label}
    return bool(start or end)


def _sort(lower, spec):
    if not re.search(r"\b(?:sort(?:ed)?|order(?:ed)?|arrange[d]?|first|newest|latest|oldest|most\s+recent)\b", lower):
        return
    for pattern, order_by, label in SORTS:
        if re.search(pattern, lower):
            spec["sort"] = [order_by, label]
            return


def parse(question, site=None, location=None, today=None):
    """(spec, warnings) for a work-order question. `site`/`location` come from the router's detectors."""
    text = question or ""
    lower = text.lower()
    today = today or date.today()
    spec, warnings = {}, []

    if site:
        spec["site"] = site
    if location:
        spec["location"] = location.upper()
    match = re.search(r"\basset\s*(?:number|no\.?|#)?\s*:?\s*([A-Za-z0-9][\w.-]*\d[\w.-]*)", text, re.I)
    if match:
        spec["asset"] = match.group(1).upper()

    _statuses(text, spec)
    _worktypes(lower, spec)
    _priorities(lower, spec)
    _people(text, lower, spec)
    _keyword(text, spec)
    has_date = _dates(text, lower, spec, today)
    _sort(lower, spec)

    if re.search(r"\b(?:overdue|past\s+due|late|behind\s+schedule)\b", lower):
        spec["overdue"] = today.isoformat()
    if re.search(r"\b(?:including|include|with)\s+tasks\b|\btasks?\s+included\b", lower):
        spec["include_tasks"] = True

    if not has_date and DATE_HINT.search(re.sub(r"\b(?:top|last)\s+\d+\b(?!\s+(?:day|week|month|year))", "", lower)) \
            and not spec.get("overdue"):
        hint = DATE_HINT.search(lower).group(0)
        warnings.append(f"I could not turn \"{hint}\" into a date range, so the list is not limited by date. "
                        "Try e.g. \"reported this month\", \"last 30 days\" or \"since 1 Nov 2026\".")
    if re.search(r"\bsort(?:ed)?\s+by\b|\border(?:ed)?\s+by\b", lower) and "sort" not in spec:
        warnings.append("I could not apply the sort order. Try \"sorted by priority\", \"newest first\", "
                        "\"oldest first\" or \"by due date\".")
    return spec, warnings


# --------------------------------------------------------- refinement

REFINEMENT = re.compile(
    r"^\s*(?:ok(?:ay)?,?\s+)?(?:only|just|now|and|also|but|same|what\s+about|how\s+about|exclude|excluding|without|"
    r"include|including|sort|sorted|order|filter|narrow|limit|show\s+only|then|plus|from|at|in|for)\b"
    r"|^\s*(?:the\s+)?(?:emergency|corrective|preventive|pm|overdue|unassigned|priority\s*\d|p\d|high\s+priority|newest|"
    r"oldest|in\s+progress|approved|completed|closed)\b(?:\s+ones?)?(?:\s+only)?\s*\??\s*$",
    re.I,
)
OTHER_OBJECTS = re.compile(r"\b(?:assets?(?!\s+\w*\d)|pos?|purchase|prs?|requisitions?|contracts?|items?|tools?|"
                           r"people|persons?|vendors?|locations?(?!\s+[A-Z0-9])|service\s+requests?|srs?|kpis?)\b", re.I)


def is_refinement(question):
    """A short follow-up that changes the last work-order list ("only priority 1", "what about NASHUA")."""
    text = (question or "").strip()
    if not text or len(text.split()) > 14 or re.search(r"\bwork\s*orders?\b|\bwos?\b", text, re.I):
        return False
    return bool(REFINEMENT.search(text)) and not OTHER_OBJECTS.search(text)


def merge(previous, update):
    """Apply a follow-up spec on top of the previous one."""
    merged = dict(previous or {})
    for key, value in update.items():
        merged[key] = value
    if "statuses" in update or "status_codes" in update:
        merged.pop("open", None)
        if "statuses" in update:
            merged.pop("status_codes", None)
    if update.get("open"):
        merged.pop("statuses", None)
        merged.pop("status_codes", None)
    if update.get("unassigned"):
        merged.pop("owner", None)
    return merged


# ------------------------------------------------------------- where/describe

def _status_values(internal_codes):
    """All status values (incl. site synonyms) whose internal value is in internal_codes."""
    domain = ms.wo_status_domain()
    values = sorted({value for value, (internal, _) in domain.items() if internal in internal_codes})
    return values or sorted(internal_codes)


def _in(field, values, quote=True):
    values = list(values)
    if len(values) == 1:
        return f'{field}="{values[0]}"' if quote else f"{field}={values[0]}"
    inner = ",".join(f'"{v}"' if quote else str(v) for v in values)
    return f"{field} in [{inner}]"


def where(spec):
    """OSLC where clause for a spec (None when there is nothing to filter)."""
    parts = []
    if spec.get("site"):
        parts.append(f'siteid="{_clean(spec["site"]).upper()}"')
    if spec.get("status_codes"):
        parts.append(_in("status", spec["status_codes"]))
    elif spec.get("statuses"):
        parts.append(_in("status", _status_values(spec["statuses"])))
    elif spec.get("open") or spec.get("overdue"):
        parts += [f'status!="{value}"' for value in _status_values(FINAL)]
    for value in _status_values(spec.get("exclude_statuses") or []) if spec.get("exclude_statuses") else []:
        parts.append(f'status!="{value}"')
    if spec.get("worktypes"):
        parts.append(_in("worktype", spec["worktypes"]))
    if spec.get("priorities"):
        parts.append(_in("wopriority", spec["priorities"], quote=False))
    if spec.get("asset"):
        parts.append(f'assetnum="{_clean(spec["asset"])}"')
    if spec.get("location"):
        parts.append(f'location="{_clean(spec["location"])}"')
    if spec.get("unassigned"):
        parts += ['owner!="*"', 'ownergroup!="*"']
    if spec.get("owner"):
        parts.append(f'owner="{_clean(spec["owner"])}"')
    if spec.get("ownergroup"):
        parts.append(f'ownergroup="{_clean(spec["ownergroup"])}"')
    if spec.get("lead"):
        parts.append(f'lead="{_clean(spec["lead"])}"')
    if spec.get("keyword"):
        parts.append(f'description="%{_clean(spec["keyword"])}%"')
    window = spec.get("date")
    if window:
        if window.get("from"):
            parts.append(f'{window["field"]}>="{window["from"]}T00:00:00"')
        if window.get("to"):
            parts.append(f'{window["field"]}<"{window["to"]}T00:00:00"')
    if spec.get("overdue"):
        parts.append(f'targcompdate<"{spec["overdue"]}T00:00:00"')
    if not spec.get("include_tasks"):
        parts.append("istask=0")
    return " and ".join(parts) or None


def order_by(spec):
    return (spec.get("sort") or [None])[0]


def describe(spec):
    """Human-readable list of the filters applied."""
    bits = []
    if spec.get("site"):
        bits.append(f"site {spec['site']}")
    if spec.get("status_codes"):
        bits.append("status " + " or ".join(ms.wo_status_label(c) for c in spec["status_codes"]))
    elif spec.get("statuses"):
        labels = []
        for code in spec["statuses"]:
            values = _status_values([code])
            extra = [v for v in values if v != code]
            labels.append(ms.wo_status_label(code) + (f" (incl. {', '.join(extra)})" if extra else ""))
        bits.append("status " + " or ".join(labels))
    elif spec.get("open"):
        bits.append("open (not completed, closed or cancelled)")
    if spec.get("exclude_statuses"):
        bits.append("excluding " + ", ".join(ms.wo_status_label(c) for c in spec["exclude_statuses"]))
    if spec.get("worktypes"):
        bits.append("work type " + " or ".join(spec["worktypes"]))
    if spec.get("priorities"):
        bits.append("priority " + ", ".join(str(p) for p in spec["priorities"]))
    if spec.get("asset"):
        bits.append(f"asset {spec['asset']}")
    if spec.get("location"):
        bits.append(f"location {spec['location']}")
    if spec.get("unassigned"):
        bits.append("no owner or owner group")
    for key, label in (("owner", "owner"), ("ownergroup", "owner group"), ("lead", "lead")):
        if spec.get(key):
            bits.append(f"{label} {spec[key]}")
    if spec.get("keyword"):
        bits.append(f"description contains “{spec['keyword']}”")
    if spec.get("date"):
        bits.append(f"{DATE_FIELDS.get(spec['date']['field'], spec['date']['field'])} {spec['date']['label']}")
    if spec.get("overdue"):
        bits.append("overdue (past target completion, still open)" if not spec.get("statuses") else "past target completion")
    bits.append("tasks included" if spec.get("include_tasks") else "tasks excluded")
    if spec.get("sort"):
        bits.append(f"sorted by {spec['sort'][1]}")
    return " · ".join(bits)


def refine_links(spec, say_link):
    """Quick refinement buttons for filters not yet applied."""
    options = []
    if spec.get("priorities") != [1]:
        options.append(("Priority 1 only", "only priority 1"))
    if spec.get("worktypes") != ["EM"]:
        options.append(("Emergency only", "only emergency"))
    if not spec.get("overdue"):
        options.append(("Overdue", "only overdue"))
    if not spec.get("unassigned"):
        options.append(("Unassigned", "only unassigned"))
    if (spec.get("sort") or [None])[0] != "-reportdate":
        options.append(("Newest first", "sort newest first"))
    return "Refine: " + " ".join(say_link(label, message) for label, message in options[:5])
