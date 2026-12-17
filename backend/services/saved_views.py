"""Saved work-order views and scheduled digests (email and/or Teams).

Chat examples
    every morning send me overdue priority 1 work orders at BEDFORD
    every weekday at 7:30 post emergency work orders in progress at NASHUA to Teams
    every monday email unassigned work orders at BEDFORD to planner@example.com
    save this view as Bedford P1 overdue          (after a work-order list)
    email me this every morning                    (after a work-order list)
    list my saved views
    show view Bedford P1 overdue
    send digest Bedford P1 overdue now
    pause digest Bedford P1 overdue / resume digest … / delete view …

A view keeps the *questions* that produced it (the first question plus any
follow-ups such as "only priority 1"), not the computed filter. They are
parsed again at every run, so "overdue" and "reported this month" mean
today's date when the digest goes out, not the date the view was saved.

Settings (.env)
    SAVED_VIEW_DIGESTS_ENABLED   true (default) – background sender on/off
    DIGEST_DEFAULT_TO            recipients for "send me" / "email me"
    DIGEST_DEFAULT_CHANNEL       email (default) or teams, when neither is named
    DIGEST_ALLOWED_DOMAINS       domains digests may be emailed to
                                 (default: the domain of MAIL_FROM)
    DIGEST_MORNING_TIME          07:00 – what "every morning" means
    DIGEST_TIMEZONE              e.g. Asia/Kuala_Lumpur (default: server time)
    DIGEST_MAX_ROWS              50 – rows in the email (Teams shows up to 20)
    TEAMS_WEBHOOK_URL            see backend/notifications/teams_notifier.py
    SAVED_VIEWS_DB               data/saved_views.db

Like the approval watcher, run uvicorn with a single worker or every worker
sends its own copy.
"""

import html
import json
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

import maximo_service as ms
from backend.services import wo_filters

log = logging.getLogger("saved_views")

PROJECT_DIR = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("SAVED_VIEWS_DB", PROJECT_DIR / "data" / "saved_views.db"))

TICK_SECONDS = 60
GRACE = timedelta(hours=6)          # a slot missed by more than this is skipped, not sent late
RETRY_AFTER = timedelta(minutes=15)  # wait between attempts after a failed send
TEAMS_MAX_ROWS = 20
SELECT = ("wonum,description,status,wopriority,worktype,siteid,assetnum,location,"
          "targcompdate,reportdate,owner,ownergroup")

DAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_build_spec = None      # router's work_order_filter_spec, set by configure()
_run_lock = threading.Lock()


def configure(build_spec):
    """Register the function that turns a question into (spec, warnings)."""
    global _build_spec
    _build_spec = build_spec


# ---------------------------------------------------------------- settings

def _env(name, default=""):
    return (os.getenv(name) or default).split(" #")[0].strip()


def _env_list(name):
    return [part.strip() for part in _env(name).replace(";", ",").split(",") if part.strip()]


def _tz():
    name = _env("DIGEST_TIMEZONE")
    if name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:
            log.warning("Unknown DIGEST_TIMEZONE %r – using server time", name)
    return datetime.now().astimezone().tzinfo


def _now():
    return datetime.now(_tz()).replace(microsecond=0)


def _morning():
    value = _env("DIGEST_MORNING_TIME", "07:00")
    return value if re.fullmatch(r"\d{2}:\d{2}", value) else "07:00"


def allowed_domains():
    domains = [d.lower().lstrip("@") for d in _env_list("DIGEST_ALLOWED_DOMAINS")]
    if not domains and "@" in _env("MAIL_FROM"):
        domains = [_env("MAIL_FROM").split("@", 1)[1].lower()]
    return domains


def teams_configured():
    from backend.notifications.teams_notifier import webhook_url
    return bool(webhook_url())


# ---------------------------------------------------------------- storage

def _connect(db_path=None):
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS views ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT NOT NULL UNIQUE COLLATE NOCASE,"
        " questions TEXT NOT NULL,"          # JSON list: first question + follow-ups
        " created_at TEXT NOT NULL,"
        " channels TEXT NOT NULL DEFAULT '',"  # 'email', 'teams', 'email,teams' or '' (no digest)
        " recipients TEXT NOT NULL DEFAULT '',"
        " days TEXT NOT NULL DEFAULT '',"      # weekday numbers, Monday = 0, e.g. '01234'
        " at_time TEXT NOT NULL DEFAULT '',"   # 'HH:MM' in DIGEST_TIMEZONE
        " skip_empty INTEGER NOT NULL DEFAULT 0,"
        " enabled INTEGER NOT NULL DEFAULT 1,"
        " scheduled_at TEXT,"                  # when the current schedule was set
        " last_slot TEXT,"                     # last slot handled (sent or nothing to send)
        " last_attempt_at TEXT,"
        " last_status TEXT)"
    )
    return conn


def _row(row):
    if row is None:
        return None
    view = dict(row)
    view["questions"] = json.loads(view["questions"])
    view["channels"] = [c for c in view["channels"].split(",") if c]
    view["recipients"] = [r for r in view["recipients"].split(",") if r]
    return view


def list_views(db_path=None):
    with _connect(db_path) as conn:
        return [_row(r) for r in conn.execute("SELECT * FROM views ORDER BY name")]


def get_view(ref, db_path=None):
    """A view by name (case-insensitive), '#id' or id."""
    ref = (ref or "").strip().strip("\"'“”‘’").strip()
    with _connect(db_path) as conn:
        match = re.fullmatch(r"#?(\d+)", ref)
        if match:
            row = conn.execute("SELECT * FROM views WHERE id = ?", (int(match.group(1)),)).fetchone()
            if row:
                return _row(row)
        return _row(conn.execute("SELECT * FROM views WHERE name = ?", (ref,)).fetchone())


def _unique_name(conn, name):
    name = re.sub(r"\s+", " ", name).strip()[:80] or "Work orders"
    candidate, n = name, 2
    while conn.execute("SELECT 1 FROM views WHERE name = ?", (candidate,)).fetchone():
        candidate, n = f"{name} ({n})", n + 1
    return candidate


def save_view(name, questions, schedule=None, db_path=None):
    """Create a view (and optionally its digest schedule). Returns the stored view."""
    now = _now().isoformat()
    with _connect(db_path) as conn:
        name = _unique_name(conn, name)
        fields = {"name": name, "questions": json.dumps(list(questions)), "created_at": now}
        if schedule:
            fields.update(_schedule_fields(schedule, now))
        conn.execute(f"INSERT INTO views ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                     list(fields.values()))
    return get_view(name, db_path)


def _schedule_fields(schedule, now):
    return {
        "channels": ",".join(schedule["channels"]),
        "recipients": ",".join(schedule.get("recipients") or []),
        "days": schedule["days"],
        "at_time": schedule["time"],
        "skip_empty": int(bool(schedule.get("skip_empty"))),
        "enabled": 1,
        "scheduled_at": now,
        "last_slot": None,
        "last_attempt_at": None,
        "last_status": None,
    }


def set_schedule(view_id, schedule, db_path=None):
    fields = _schedule_fields(schedule, _now().isoformat())
    _update(view_id, db_path, **fields)
    return get_view(str(view_id), db_path)


def _update(view_id, db_path=None, **fields):
    with _connect(db_path) as conn:
        conn.execute(f"UPDATE views SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     [*fields.values(), view_id])


def set_enabled(view_id, enabled, db_path=None):
    fields = {"enabled": int(enabled)}
    if enabled:  # count from now, so a long pause does not trigger an immediate send
        fields.update(scheduled_at=_now().isoformat(), last_attempt_at=None)
    _update(view_id, db_path, **fields)


def delete_view(view_id, db_path=None):
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM views WHERE id = ?", (view_id,))


# ---------------------------------------------------------------- schedules

def parse_schedule(text):
    """{'days', 'time', 'phrases'} when the text asks for a recurring send, else None."""
    lower = (text or "").lower()
    phrases = []

    def take(pattern):
        match = re.search(pattern, lower)
        if match:
            phrases.append(match.group(0))
        return match

    days = None
    part = None
    explicit_days = take(rf"\b(?:every|each|on)\s+{_DAY}s?(?:\s*(?:,|and|&)\s*{_DAY}s?)*\b")
    if explicit_days:
        days = "".join(str(i) for i, d in enumerate(DAY_NAMES)
                       if re.search(rf"\b{d}s?\b", explicit_days.group(0)))
    elif take(r"\b(?:every|each|on)\s+(?:weekdays?|working\s+days?|business\s+days?|work\s*days?)\b"
              r"|\bweekdays\b|\bmonday\s+to\s+friday\b"):
        days = "01234"
    elif take(r"\b(?:every|each|on)\s+weekends?\b"):
        days = "56"
    elif take(r"\b(?:every|each)\s+week\b|\bweekly\b"):
        days = "0"
    else:
        daily = take(r"\b(?:every|each)\s+(?:day|morning|afternoon|evening|night)\b|\bdaily\b"
                     r"|\b(?:every|each)\s+day\s+in\s+the\s+(?:morning|afternoon|evening)\b")
        if daily:
            days = "0123456"
    if days is None:
        return None

    for word, default in (("morning", _morning()), ("afternoon", "13:00"), ("evening", "17:00"), ("night", "20:00")):
        if re.search(rf"\b{word}s?\b", lower):
            part = default
            if not any(word in p for p in phrases):
                take(rf"\b(?:in\s+the\s+)?{word}s?\b")
            break

    at = take(r"\bat\s+(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?m\.?|p\.?m\.?|h|hrs|o'?clock)?(?![\w:])")
    if at:
        hour, minute, suffix = int(at.group(1)), int(at.group(2) or 0), (at.group(3) or "").replace(".", "")
        if suffix == "pm" and hour < 12:
            hour += 12
        if suffix == "am" and hour == 12:
            hour = 0
        if hour > 23 or minute > 59:
            return None
        at_time = f"{hour:02d}:{minute:02d}"
    else:
        at_time = part or _morning()
    return {"days": days, "time": at_time, "phrases": phrases}


def schedule_label(days, at_time):
    if days == "0123456":
        when = "every day"
    elif days == "01234":
        when = "every weekday"
    elif days == "56":
        when = "every weekend day"
    else:
        names = [DAY_NAMES[int(d)].title() for d in days]
        when = "every " + (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0])
    return f"{when} at {at_time}"


def _slot_on(day, at_time, tz):
    hour, minute = (int(x) for x in at_time.split(":"))
    return datetime.combine(day, dtime(hour, minute), tzinfo=tz)


def latest_slot(view, now):
    """The most recent scheduled time at or before now, or None."""
    if not view.get("days") or not view.get("at_time"):
        return None
    for back in range(8):
        day = now.date() - timedelta(days=back)
        if str(day.weekday()) in view["days"]:
            slot = _slot_on(day, view["at_time"], now.tzinfo)
            if slot <= now:
                return slot
    return None


def next_slot(view, now):
    for ahead in range(8):
        day = now.date() + timedelta(days=ahead)
        if str(day.weekday()) in view["days"]:
            slot = _slot_on(day, view["at_time"], now.tzinfo)
            if slot > now:
                return slot
    return None


def _parse_ts(value):
    return datetime.fromisoformat(value) if value else None


def is_due(view, now):
    if not view.get("enabled") or not view.get("channels"):
        return None
    slot = latest_slot(view, now)
    if slot is None or now - slot > GRACE:
        return None
    scheduled_at = _parse_ts(view.get("scheduled_at"))
    if scheduled_at and slot < scheduled_at:
        return None                     # slot was before the schedule existed
    if view.get("last_slot") == slot.isoformat():
        return None                     # already handled
    last_attempt = _parse_ts(view.get("last_attempt_at"))
    if last_attempt and last_attempt >= slot and now - last_attempt < RETRY_AFTER:
        return None                     # failed recently; retry later
    return slot


# ---------------------------------------------------------------- chat commands

_LIST = re.compile(r"^\s*(?:list|show|what\s+are|see)\s+(?:all\s+)?(?:my\s+|the\s+|our\s+)?"
                   r"(?:saved\s+views?|views|digests?|scheduled\s+digests?|subscriptions?|schedules?)\s*\??\s*$", re.I)
_SAVE = re.compile(r"^\s*(?:please\s+)?save\s+(?:this|the|that|these)?\s*(?:view|list|filter|search|query|results?)?"
                   r"(?:\s+(?:as|called|named)\s+(.+?))?\s*\.?\s*$", re.I)
_SHOW = re.compile(r"^\s*(?:show|run|open|load)\s+(?:me\s+)?(?:my\s+|the\s+)?(?:saved\s+)?view\s+(.+?)\s*$", re.I)
_DELETE = re.compile(r"^\s*(?:delete|remove)\s+(?:my\s+|the\s+)?(?:saved\s+)?(?:view|digest)\s+(.+?)\s*$", re.I)
_PAUSE = re.compile(r"^\s*(?:stop|pause|disable|unsubscribe(?:\s+from)?|cancel)\s+(?:my\s+|the\s+)?"
                    r"(?:digest|schedule|view)\s+(?:for\s+)?(.+?)\s*$", re.I)
_RESUME = re.compile(r"^\s*(?:resume|enable|restart|unpause)\s+(?:my\s+|the\s+)?(?:digest|schedule|view)\s+(?:for\s+)?(.+?)\s*$", re.I)
_SEND_NOW = re.compile(r"^\s*(?:send|test)\s+(?:the\s+)?(?:digest|view)\s+(.+?)(?:\s+now)?\s*$", re.I)
_DELIVERY = re.compile(r"\b(?:send|e-?mail|mail|post|notify|deliver|digest|message|ping|remind|share|forward)\b"
                       r"|\b(?:ms\s+|microsoft\s+)?teams\b", re.I)
_THIS = re.compile(r"^(?:this|that|these|those|it|them|this\s+(?:view|list|one|search|query|filter)|the\s+(?:same|list|view))$", re.I)

# Wording about *delivery* that must not reach the work-order filter parser.
_STRIP = [
    r"\b(?:only\s+)?(?:if|when)\s+(?:there\s+(?:are|is)\s+)?(?:any(?:thing)?|some|not\s+empty|results?)\b",
    r"\b(?:and\s+)?(?:skip|don'?t\s+send)\s+(?:it\s+)?(?:if|when)\s+(?:empty|none|nothing|there\s+are\s+none)\b",
    r"\b(?:to|on|in|into|via|by|through|over)\s+(?:the\s+)?(?:ms\s+|microsoft\s+)?teams(?:\s+channel)?\b",
    r"\b(?:to|on|in|into|via|by|through|over)\s+(?:e-?mail|mail|my\s+inbox)\b",
    r"\b(?:to|for|and)\s+" + _EMAIL.pattern,
    _EMAIL.pattern,
    r"\b(?:called|named)\s+[\"“'][^\"”']+[\"”']",
    r"\bas\s+[\"“'][^\"”']+[\"”']",
    r"\b(?:please\s+)?(?:can\s+you\s+)?(?:send|e-?mail|mail|post|notify|deliver|message|ping|remind|share|forward)"
    r"(?:\s+(?:me|us|the\s+team|everyone))?(?:\s+(?:of|about|with|on))?\b",
    r"\b(?:a|an|the|my)?\s*(?:daily|weekly)?\s*(?:digest|summary|report|list)\s+(?:of|for|with)\b",
    r"\b(?:a|an|the|my)\s+(?:daily|weekly\s+)?digest\b",
    r"\bdigest\b",
]


def _strip_delivery(text, schedule):
    query = text
    for phrase in schedule["phrases"]:
        query = re.sub(re.escape(phrase), " ", query, flags=re.I)
    for pattern in _STRIP:
        query = re.sub(pattern, " ", query, flags=re.I)
    query = re.sub(r"\s+", " ", query)
    return query.strip(" ,.;:-!?")


def _channels(text):
    lower = text.lower()
    channels = []
    if re.search(r"\b(?:e-?mail|mail|inbox)\b", lower) or _EMAIL.search(text):
        channels.append("email")
    if re.search(r"\bteams\b", lower):
        channels.append("teams")
    if not channels:
        channels.append("teams" if _env("DIGEST_DEFAULT_CHANNEL", "email").lower() == "teams" else "email")
    return channels


def _explicit_name(text):
    match = (re.search(r"\b(?:called|named)\s+[\"“']([^\"”']+)[\"”']", text, re.I)
             or re.search(r"\bas\s+[\"“']([^\"”']+)[\"”']", text, re.I))
    return match.group(1).strip() if match else None


def parse_command(message):
    """Classify a chat message as a saved-view command. Returns a dict or None."""
    text = (message or "").strip()
    if not text:
        return None
    if _LIST.match(text):
        return {"action": "list"}
    for action, pattern in (("show", _SHOW), ("delete", _DELETE), ("pause", _PAUSE), ("resume", _RESUME)):
        match = pattern.match(text)
        if match:
            return {"action": action, "ref": match.group(1)}
    match = _SAVE.match(text)
    if match and re.search(r"\b(?:view|list|filter|search|query|results?|this|that|these)\b", text, re.I):
        return {"action": "save", "name": (match.group(1) or "").strip(" \"'“”") or None}

    schedule = parse_schedule(text)
    if not schedule:
        match = _SEND_NOW.match(text)
        return {"action": "send_now", "ref": match.group(1)} if match else None
    if _DELIVERY.search(text):
        recipients = sorted({m.lower() for m in _EMAIL.findall(text)})
        return {
            "action": "schedule",
            "schedule": {
                "days": schedule["days"], "time": schedule["time"],
                "channels": _channels(text), "recipients": recipients,
                "skip_empty": bool(re.search(_STRIP[0] + "|" + _STRIP[1], text, re.I)),
            },
            "query": _strip_delivery(text, schedule),
            "name": _explicit_name(text),
        }
    return None


def refers_to_last_list(query):
    return bool(_THIS.match((query or "").strip()))


def check_schedule(schedule):
    """Fill default recipients and check delivery settings. Returns an error message or None."""
    if "email" in schedule["channels"]:
        if not schedule["recipients"]:
            schedule["recipients"] = [r.lower() for r in _env_list("DIGEST_DEFAULT_TO")]
        if not schedule["recipients"]:
            return ("Which email address should I send it to? Add it to the request, e.g. "
                    "“… to planner@yourcompany.com”, or set `DIGEST_DEFAULT_TO` in `.env` so “send me” works.")
        domains = allowed_domains()
        blocked = [r for r in schedule["recipients"] if domains and r.split("@", 1)[1] not in domains]
        if blocked:
            return (f"I can only email digests to {', '.join('@' + d for d in domains)} addresses "
                    f"(not {', '.join(blocked)}). Change `DIGEST_ALLOWED_DOMAINS` in `.env` to allow more.")
        if not domains:
            return "Email is not configured (`MAIL_FROM` is empty in `.env`)."
    if "teams" in schedule["channels"] and not teams_configured():
        return ("Teams is not configured yet: set `TEAMS_WEBHOOK_URL` in `.env` to the channel's "
                "incoming-webhook (Workflows) URL, then ask again.")
    return None


# ---------------------------------------------------------------- running a view

def spec_for(questions, build_spec=None):
    """Replay the stored questions (first + follow-ups) into a filter spec for today."""
    build = build_spec or _build_spec
    if build is None:
        raise RuntimeError("saved_views.configure(build_spec=...) was not called")
    spec, warnings = build(questions[0])
    for follow_up in questions[1:]:
        update, more = build(follow_up)
        spec = wo_filters.merge(spec, update)
        warnings = list(warnings) + list(more)
    return spec, list(warnings)


def short_name(spec):
    """'BEDFORD P1 overdue' style name for a spec."""
    bits = []
    if spec.get("site"):
        bits.append(spec["site"])
    if spec.get("location"):
        bits.append(f"loc {spec['location']}")
    if spec.get("asset"):
        bits.append(f"asset {spec['asset']}")
    if spec.get("priorities"):
        p = spec["priorities"]
        bits.append(f"P{p[0]}" if len(p) == 1 else f"P{p[0]}-{p[-1]}")
    if spec.get("worktypes"):
        bits.append("/".join(spec["worktypes"]))
    if spec.get("status_codes") or spec.get("statuses"):
        bits.append("/".join(spec.get("status_codes") or spec["statuses"]))
    elif spec.get("open") and not spec.get("overdue"):
        bits.append("open")
    if spec.get("overdue"):
        bits.append("overdue")
    if spec.get("unassigned"):
        bits.append("unassigned")
    for key in ("owner", "ownergroup", "lead"):
        if spec.get(key):
            bits.append(spec[key])
    if spec.get("keyword"):
        bits.append(f"“{spec['keyword']}”")
    if spec.get("date"):
        bits.append(spec["date"]["label"])
    return " ".join(bits) + " work orders" if bits else "Work orders"


def run_query(view, limit=None, build_spec=None):
    """(spec, description, total, records) for a view, evaluated now."""
    spec, _warnings = spec_for(view["questions"], build_spec)
    where = wo_filters.where(spec)
    order_by = wo_filters.order_by(spec) or "+wopriority,+targcompdate"
    limit = limit or int(_env("DIGEST_MAX_ROWS", "50") or 50)
    total = ms.get_object_count("MXAPIWO", where=where)
    records = []
    if total:
        records = ms.get_object("MXAPIWO", where=where, select=SELECT, order_by=order_by,
                                page_size=min(limit, 200)).get("member", [])[:limit]
    return spec, wo_filters.describe(spec), total, records


def _wo_link(record):
    from backend.notifications.approval_watcher import record_link
    return record_link("WO", record)


def _fmt(value):
    from backend.services.presentation import fmt_value
    return fmt_value(value)


EMAIL_COLUMNS = [("WO", "wonum"), ("Description", "description"), ("Status", "status"),
                 ("Priority", "wopriority"), ("Type", "worktype"), ("Site", "siteid"),
                 ("Asset", "assetnum"), ("Location", "location"), ("Due", "targcompdate"),
                 ("Owner", lambda r: r.get("owner") or r.get("ownergroup"))]


def build_email(view, description, total, records, generated_at):
    esc = html.escape
    subject = f"Maximo digest – {view['name']}: {total} work order{'s' if total != 1 else ''}"
    out = ["<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'>",
           f"<h2 style='margin:0 0 4px'>{esc(view['name'])}</h2>",
           f"<p style='margin:0 0 12px;color:#555'>{esc(description)}<br>"
           f"As of {esc(generated_at.strftime('%d %b %Y %H:%M %Z').strip())}</p>"]
    if not total:
        out.append("<p><b>No work orders match this view today.</b></p>")
    else:
        shown = f"the first {len(records)} of " if len(records) < total else ""
        out.append(f"<p><b>{total:,}</b> work order{'s' if total != 1 else ''} match; showing {shown}{total:,}.</p>")
        out.append("<table cellpadding='6' cellspacing='0' style='border-collapse:collapse;border:1px solid #ccc'>")
        out.append("<tr style='background:#f2f2f2'>" + "".join(
            f"<th align='left' style='border:1px solid #ccc'>{esc(title)}</th>" for title, _ in EMAIL_COLUMNS) + "</tr>")
        for record in records:
            cells = []
            for index, (_title, source) in enumerate(EMAIL_COLUMNS):
                value = source(record) if callable(source) else record.get(source)
                text = esc(str(_fmt(value)))
                if index == 0:
                    text = f"<a href='{esc(_wo_link(record), quote=True)}'>{text}</a>"
                cells.append(f"<td style='border:1px solid #ccc'>{text}</td>")
            out.append("<tr>" + "".join(cells) + "</tr>")
        out.append("</table>")
    out.append(f"<p style='color:#666;font-size:12px'>Scheduled digest ({esc(schedule_label(view['days'], view['at_time']))}) "
               f"from the COMM-IT AI chatbot. To stop it, tell the chatbot: "
               f"<i>pause digest {esc(view['name'])}</i>.</p></div>")
    return subject, "\n".join(out)


def build_teams(view, description, total, records, generated_at):
    """(title, subtitle, lines) for teams_notifier.send_teams_card."""
    title = f"{view['name']}: {total:,} work order{'s' if total != 1 else ''}"
    subtitle = f"{description} · as of {generated_at:%d %b %Y %H:%M}"
    lines = []
    for record in records[:TEAMS_MAX_ROWS]:
        due = record.get("targcompdate")
        bits = [f"P{record['wopriority']}" if record.get("wopriority") is not None else None,
                record.get("status"), record.get("siteid"),
                f"due {_fmt(due)}" if due else None]
        meta = " · ".join(str(b) for b in bits if b)
        description_text = (record.get("description") or "").replace("[", "(").replace("]", ")")
        lines.append(f"[{record.get('wonum')}]({_wo_link(record)}) {description_text} — {meta}")
    if total > len(lines):
        lines.append(f"_…and {total - len(lines):,} more. Ask the chatbot: show view {view['name']}_")
    if not total:
        lines.append("No work orders match this view today.")
    return title, subtitle, lines


def send_digest(view, now=None, mail_sender=None, teams_sender=None, build_spec=None):
    """Run the view and deliver it on its channels. Returns a status string; raises on failure."""
    now = now or _now()
    _spec, description, total, records = run_query(view, build_spec=build_spec)
    if not total and view.get("skip_empty"):
        return "nothing matched – not sent"
    errors, sent = [], []
    if "email" in view["channels"]:
        if mail_sender is None:
            from backend.notifications.mail_sender import send_mail as mail_sender
        try:
            subject, body = build_email(view, description, total, records, now)
            mail_sender(view["recipients"], subject, body)
            sent.append(f"email to {', '.join(view['recipients'])}")
        except Exception as error:
            errors.append(f"email: {error}")
    if "teams" in view["channels"]:
        if teams_sender is None:
            from backend.notifications.teams_notifier import send_teams_card as teams_sender
        try:
            teams_sender(*build_teams(view, description, total, records, now))
            sent.append("Teams")
        except Exception as error:
            errors.append(f"Teams: {error}")
    if errors and not sent:
        raise RuntimeError("; ".join(errors))
    status = f"{total:,} work order(s) sent by {' and '.join(sent)}"
    return status + (f" (failed: {'; '.join(errors)})" if errors else "")


def run_due(now=None, db_path=None, **senders):
    """Send every digest whose slot has come. Called each minute by the scheduler."""
    if not _run_lock.acquire(blocking=False):
        return []
    try:
        now = now or _now()
        results = []
        for view in list_views(db_path):
            slot = is_due(view, now)
            if slot is None:
                continue
            try:
                status = send_digest(view, now=now, **senders)
                _update(view["id"], db_path, last_slot=slot.isoformat(), last_attempt_at=now.isoformat(),
                        last_status=f"{now:%d %b %H:%M}: {status}")
                log.info("Digest %r: %s", view["name"], status)
            except Exception as error:
                status = f"failed: {type(error).__name__}: {error}"
                _update(view["id"], db_path, last_attempt_at=now.isoformat(),
                        last_status=f"{now:%d %b %H:%M}: {status}"[:500])
                log.error("Digest %r %s", view["name"], status)
            results.append((view["name"], status))
        return results
    finally:
        _run_lock.release()


# ---------------------------------------------------------------- scheduler

_scheduler = None


def start_scheduler():
    global _scheduler
    if _env("SAVED_VIEW_DIGESTS_ENABLED", "true").lower() not in ("1", "true", "yes", "on"):
        log.info("Saved-view digests disabled (SAVED_VIEW_DIGESTS_ENABLED)")
        return None
    if _scheduler is not None:
        return _scheduler
    from apscheduler.schedulers.background import BackgroundScheduler

    def job():
        try:
            run_due()
        except Exception as error:
            log.error("Digest run failed: %s: %s", type(error).__name__, error)

    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.add_job(job, "interval", seconds=TICK_SECONDS, max_instances=1, coalesce=True,
                       next_run_time=datetime.now() + timedelta(seconds=15), id="saved_view_digests")
    _scheduler.start()
    log.info("Saved-view digest scheduler started (checks every %ss)", TICK_SECONDS)
    return _scheduler


def stop_scheduler():
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
