"""Follow-up questions about the record just discussed ("approve this", "show its asset").

After an answer about one record (work order 1114 at BEDFORD), the chat
remembers it for the browser session. A later message that names no record of
its own but says "this", "it", "that work order", "its asset", ... is rewritten
to name the record explicitly before routing:

    approve this                -> approve work order 1114 at BEDFORD
    add a worklog to it saying x -> add a worklog to work order 1114 at BEDFORD saying x
    what is its status          -> what is the status of work order 1114 at BEDFORD
    show its asset              -> show asset 11430 at BEDFORD   (looked up on the WO)
    show its work orders        -> show work orders for asset 11430 at BEDFORD

Showing a list forgets the record, and it expires after FOCUS_TTL_SECONDS, so
"approve it" never reaches back past a list or a long pause. Changes still go
through the normal confirmation table and YES, which shows the resolved record.
"""

import re
import time

from backend import core

FOCUS_TTL_SECONDS = 30 * 60

# type -> (wording used in rewritten messages, words that name the type)
TYPES = {
    "workorder": ("work order", r"work\s*orders?|w\.?o\.?|wonum"),
    "asset": ("asset", r"assets?"),
    "location": ("location", r"locations?"),
    "po": ("PO", r"p\.?o\.?|purchase\s+orders?"),
    "pr": ("PR", r"p\.?r\.?|purchase\s+requisitions?|requisitions?"),
    "sr": ("service request", r"s\.?r\.?|service\s+requests?|tickets?"),
}
_ID = r"#?\s*([A-Za-z0-9][A-Za-z0-9._/-]*\d[A-Za-z0-9._/-]*)"
_EXPLICIT = [(kind, re.compile(rf"\b(?:{words})\s*(?:number|no\.?|num|id)?\s*{_ID}", re.I))
             for kind, (_, words) in TYPES.items()]
# Singular only: "the work orders at BEDFORD" is a list request, not this record.
_SINGULAR = r"work\s*order|w\.?o\.?|asset|location|p\.?o\.?|purchase\s+order|p\.?r\.?|purchase\s+requisition" \
            r"|requisition|s\.?r\.?|service\s+request|ticket"
_TYPE_WORD = re.compile(rf"\b(this|that|the|same)\s+({_SINGULAR}|record|one)\b", re.I)
_ITS_RELATED = re.compile(r"\b(?:its|the)\s+(asset|location)\b", re.I)
_ITS_WORK_ORDERS = re.compile(r"\bits\s+((?:open\s+|overdue\s+)?(?:work\s*orders|wos))\b", re.I)
_ITS_FIELD = re.compile(r"\bits\s+([a-z][a-z ]{1,30}?)(?=\s*(?:[?.!,]|$|\bis\b|\bare\b|\bwas\b))", re.I)
_IT = re.compile(r"\bit\b(?!['’])", re.I)
_THIS_THAT = re.compile(r"\b(this|that)\b(?=\s*(?:[?.!,]|$|\s(?:please|now|for me|too|again|one)\b))", re.I)
_FIELD_QUESTION = re.compile(
    r"^\s*(?:what(?:'s| is| are)?|who(?:'s| is)?|when(?:'s| is| was)?|which)\s+(?:is\s+|are\s+|was\s+)?the\s+"
    r"(status|supervisor|priority|owner|lead|description|site|work type|reported date|target (?:start|finish|date)"
    r"|due date|vendor|total cost|cost|reported by|failure class|problem code|crew|owner group)\s*\??\s*$",
    re.I)
_LIST_ANSWER = re.compile(r"—\s*[\d,]+\s+found|_Filter:|^No [a-z ]+ match", re.I | re.M)
# "is it possible to ...": "it" is not a record there.
_GENERIC_IT = re.compile(r"\b(?:is|was|isn't|wasn't)\s+it\s+(?:possible|ok|okay|safe|true|necessary|required|needed"
                         r"|worth|better|normal|allowed)\b", re.I)


class _NoRelated(Exception):
    """The remembered work order has no asset/location to point at."""

_site_of = None      # router's maximo_site_id(text) -> "BEDFORD" | None
_related = None      # router's lookup: (focus, "asset"|"location") -> (id, site) | None


def configure(site_of, related=None):
    global _site_of, _related
    _site_of, _related = site_of, related


def _store():
    return core.current_session().dict("focus_record")


def current():
    """The remembered record, or None when there is none or it has expired."""
    focus = _store()
    if not focus.get("id"):
        return None
    if time.monotonic() - focus.get("ts", 0) > FOCUS_TTL_SECONDS:
        focus.clear()
        return None
    return dict(focus)


def forget():
    _store().clear()


def remember(kind, record_id, site=None):
    _store().clear()
    _store().update(kind=kind, id=record_id.upper(), site=(site or "").upper() or None, ts=time.monotonic())


def explicit_record(message):
    """(kind, id) for the first record the message names itself, else None."""
    best = None
    for kind, pattern in _EXPLICIT:
        match = pattern.search(message or "")
        if match and (best is None or match.start() < best[2]):
            best = (kind, match.group(1).upper(), match.start())
    return best[:2] if best else None


def phrase(kind, record_id, site=None):
    label = TYPES[kind][0]
    return f"{label} {record_id}" + (f" at {site}" if site else "")


def _kind_of_word(word):
    for kind, (_, words) in TYPES.items():
        if re.fullmatch(words, word, re.I):
            return kind
    return None


def _related_phrase(focus, kind):
    """'asset 11430 at BEDFORD' for the asset/location of the remembered work order."""
    if focus["kind"] == kind:
        return phrase(kind, focus["id"], focus["site"])
    if focus["kind"] != "workorder" or _related is None:
        return None
    found = _related(focus, kind)
    if not found:
        return None
    if not found[0]:
        raise _NoRelated(kind)
    return phrase(kind, found[0], found[1] or focus["site"])


def resolve(message):
    """Return the message with references to the remembered record made explicit.

    Returns (new_message, focus, None) when something was resolved,
    (message, focus, answer) when the answer is already known ("work order 1003
    has no asset"), else (message, None, None).
    """
    text = message or ""
    if not text.strip() or text.strip().upper() == "YES" or explicit_record(text):
        return message, None, None
    focus = current()
    if not focus:
        return message, None, None
    record = phrase(focus["kind"], focus["id"], focus["site"])
    try:
        new = _rewrite(text, focus, record)
    except _NoRelated as missing:
        return message, focus, f"{record[0].upper()}{record[1:]} has no {missing.args[0]}."
    if new == text:
        return message, None, None
    focus["ts"] = time.monotonic()
    _store()["ts"] = focus["ts"]
    return new, focus, None


def _rewrite(text, focus, record):
    new = text

    # "show its work orders" (asset or location remembered)
    if focus["kind"] in ("asset", "location"):
        new = _ITS_WORK_ORDERS.sub(lambda m: f"{m.group(1)} for {record}", new)

    # "show its asset" / "the location" of a remembered work order
    def related(match):
        found = _related_phrase(focus, match.group(1).lower())
        return found or match.group(0)
    if focus["kind"] == "workorder":
        new = _ITS_RELATED.sub(related, new)

    # "this work order", "that asset", "the same one"
    def typed(match):
        kind = _kind_of_word(match.group(2))
        if kind is None or kind == focus["kind"]:
            return record
        return _related_phrase(focus, kind) or match.group(0)
    new = _TYPE_WORD.sub(typed, new)

    # "what is its status" -> "what is the status of work order 1114 at BEDFORD"
    new = _ITS_FIELD.sub(lambda m: f"the {m.group(1).strip()} of {record}", new)

    # bare "it" / "this" / "that"
    if not _GENERIC_IT.search(new):
        new = _IT.sub(record, new)
    new = _THIS_THAT.sub(record, new)

    # "who is the supervisor?" right after looking at a record
    if new == text and _FIELD_QUESTION.match(text):
        new = text.rstrip(" ?") + f" of {record}"
    return new


def after_answer(message, answer):
    """Update the remembered record from the (resolved) message and its answer."""
    if answer is None:
        return
    head = str(answer)[:300]
    if _LIST_ANSWER.search(head):
        forget()
        return
    named = explicit_record(message)
    if not named or "not found" in head.lower():
        return
    site = _site_of(message) if _site_of else None
    if not site:
        match = re.search(r"\|\s*Site\s*\|\s*([A-Z0-9._-]+)\s*\|", str(answer))
        site = match.group(1) if match else None
    current_focus = current()
    if not site and current_focus and (current_focus["kind"], current_focus["id"]) == named:
        site = current_focus["site"]
    remember(named[0], named[1], site)
