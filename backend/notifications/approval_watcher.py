"""Email administrators when Maximo WOs, POs or PRs go into WAPPR.

Every run:
  1. query each object for status WAPPR changed on/after the cut-off date
  2. drop records already notified (tracked in a small SQLite file)
  3. send ONE digest email listing the new records
  4. only after a successful send, remember them as notified
  5. forget records no longer in WAPPR, so they are notified again if they
     return to WAPPR later

The first run stores "now" as the cut-off (unless APPROVAL_NOTIFY_SINCE is
set), so the existing backlog is never emailed.

Run once from the command line:
    python -m backend.notifications.approval_watcher --once --dry-run
"""

import argparse
import html
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_DIR / ".env")

from maximo_service import BASE_URL, get_object  # noqa: E402

from .mail_sender import MailConfigurationError, send_mail  # noqa: E402

log = logging.getLogger("approval_watcher")

DB_PATH = Path(os.getenv("APPROVAL_NOTIFY_DB", PROJECT_DIR / "data" / "approval_notifications.db"))
PAGE_SIZE = 100
MAX_RECORDS_PER_OBJECT = 1000

# object code -> how to query and display it
OBJECTS = {
    "PO": {
        "api": "MXAPIPO",
        "key": "ponum",
        "app": "PO",
        "label": "Purchase Orders",
        "select": "ponum,revisionnum,description,vendor,totalcost,currencycode,siteid,orderdate,purchaseagent,statusdate",
        "columns": [("PO", "ponum"), ("Description", "description"), ("Vendor", "vendor"),
                    ("Total", "totalcost"), ("Site", "siteid"), ("Agent", "purchaseagent")],
    },
    "PR": {
        "api": "MXAPIPR",
        "key": "prnum",
        "app": "PR",
        "label": "Purchase Requisitions",
        "select": "prnum,description,requestedby,totalcost,currencycode,siteid,requireddate,statusdate",
        "columns": [("PR", "prnum"), ("Description", "description"), ("Requested by", "requestedby"),
                    ("Total", "totalcost"), ("Site", "siteid"), ("Required", "requireddate")],
    },
    "WO": {
        "api": "MXAPIWO",
        "key": "wonum",
        "app": "WOTRACK",
        "label": "Work Orders",
        "select": "wonum,description,siteid,location,assetnum,worktype,wopriority,reportedby,statusdate",
        "columns": [("WO", "wonum"), ("Description", "description"), ("Site", "siteid"),
                    ("Asset", "assetnum"), ("Type", "worktype"), ("Priority", "wopriority")],
    },
}

_run_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def _env_list(name, default=""):
    return [part.strip() for part in os.getenv(name, default).split(",") if part.strip()]


def _env_bool(name, default=False):
    value = (os.getenv(name) or "").split("#")[0].strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def settings():
    return {
        "enabled": _env_bool("APPROVAL_NOTIFY_ENABLED", False),
        "objects": [o.upper() for o in _env_list("APPROVAL_NOTIFY_OBJECTS", "PO,PR,WO") if o.upper() in OBJECTS],
        "recipients": _env_list("APPROVAL_NOTIFY_TO"),
        "interval_minutes": int(os.getenv("APPROVAL_NOTIFY_INTERVAL_MINUTES", "10")),
        "since": (os.getenv("APPROVAL_NOTIFY_SINCE") or "").strip(),
        # Extra OSLC filter per object, e.g. APPROVAL_NOTIFY_WO_WHERE=wopriority in [1,2]
        "extra_where": {code: (os.getenv(f"APPROVAL_NOTIFY_{code}_WHERE") or "").strip() for code in OBJECTS},
        "dry_run": _env_bool("APPROVAL_NOTIFY_DRY_RUN", False),
    }


# ---------------------------------------------------------------------------
# State (SQLite)
# ---------------------------------------------------------------------------

def _connect(db_path=None):
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS notified ("
        " objtype TEXT NOT NULL, siteid TEXT NOT NULL, recordkey TEXT NOT NULL,"
        " notified_at TEXT NOT NULL, PRIMARY KEY (objtype, siteid, recordkey))"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return conn


def _cutoff(conn, configured_since):
    """Return the statusdate cut-off as an ISO string accepted by OSLC."""

    if configured_since:
        return configured_since

    row = conn.execute("SELECT value FROM meta WHERE name = 'cutoff'").fetchone()
    if row:
        return row[0]

    cutoff = datetime.now(timezone.utc).astimezone().replace(microsecond=0).isoformat()
    conn.execute("INSERT INTO meta (name, value) VALUES ('cutoff', ?)", (cutoff,))
    conn.commit()
    log.info("First run: only records entering WAPPR after %s will be emailed", cutoff)
    return cutoff


# ---------------------------------------------------------------------------
# Maximo
# ---------------------------------------------------------------------------

def fetch_pending(code, cutoff, extra_where=""):
    """Return all WAPPR records of one object changed on/after cutoff."""

    spec = OBJECTS[code]
    where = f'status="WAPPR" and statusdate>="{cutoff}"'
    if extra_where:
        where += f" and {extra_where}"

    records = []
    page = 1
    while len(records) < MAX_RECORDS_PER_OBJECT:
        result = get_object(
            spec["api"], page_size=PAGE_SIZE, page_number=page,
            where=where, select=spec["select"],
        )
        members = result.get("member", [])
        records.extend(members)
        if len(members) < PAGE_SIZE or "nextPage" not in result.get("responseInfo", {}):
            break
        page += 1
    return records


def record_link(code, record):
    spec = OBJECTS[code]
    query = f"{spec['key']}={record.get(spec['key'], '')}"
    if record.get("siteid"):
        query += f"|siteid={record['siteid']}"
    return (
        f"{BASE_URL}/ui/maximo.jsp?event=loadapp&value={spec['app'].lower()}"
        f"&additionalevent=useqbe&additionaleventvalue={query}"
    )


# ---------------------------------------------------------------------------
# Email body
# ---------------------------------------------------------------------------

def build_email(new_by_object):
    total = sum(len(v) for v in new_by_object.values())
    parts = [f"{len(v)} {c}" for c, v in new_by_object.items() if v]
    subject = f"Maximo: {total} new record(s) awaiting approval ({', '.join(parts)})"

    esc = html.escape
    out = [
        "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'>",
        f"<p>{total} record(s) have gone into <b>Waiting on Approval (WAPPR)</b> in Maximo.</p>",
    ]
    for code, records in new_by_object.items():
        if not records:
            continue
        spec = OBJECTS[code]
        out.append(f"<h3 style='margin:18px 0 6px'>{esc(spec['label'])} ({len(records)})</h3>")
        out.append("<table cellpadding='6' cellspacing='0' style='border-collapse:collapse;border:1px solid #ccc'>")
        out.append("<tr style='background:#f2f2f2'>" + "".join(
            f"<th align='left' style='border:1px solid #ccc'>{esc(title)}</th>" for title, _ in spec["columns"]
        ) + "</tr>")
        for record in records:
            cells = []
            for index, (_, field) in enumerate(spec["columns"]):
                value = record.get(field)
                text = esc("" if value is None else str(value))
                if field == "totalcost" and value is not None:
                    text = esc(f"{value:,.2f} {record.get('currencycode') or ''}".strip())
                if index == 0:
                    text = f"<a href='{esc(record_link(code, record), quote=True)}'>{text}</a>"
                cells.append(f"<td style='border:1px solid #ccc'>{text}</td>")
            out.append("<tr>" + "".join(cells) + "</tr>")
        out.append("</table>")
    out.append("<p style='color:#666;font-size:12px'>Sent automatically by the COMM-IT AI chatbot.</p></div>")
    return subject, "\n".join(out)


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------

def run_once(dry_run=None, db_path=None, sender=send_mail):
    """Check Maximo and email anything new. Returns a summary dict."""

    cfg = settings()
    dry_run = cfg["dry_run"] if dry_run is None else dry_run

    if not _run_lock.acquire(blocking=False):
        log.info("Previous run still in progress; skipping")
        return {"skipped": True}

    try:
        conn = _connect(db_path)
        try:
            cutoff = _cutoff(conn, cfg["since"])
            new_by_object = {}
            current_by_object = {}
            new_keys = {}

            for code in cfg["objects"]:
                try:
                    records = fetch_pending(code, cutoff, cfg["extra_where"][code])
                except Exception as error:  # keep other objects working
                    log.error("Could not query %s: %s", code, error)
                    continue

                key = OBJECTS[code]["key"]
                current = {(r.get("siteid") or "", str(r.get(key))): r for r in records if r.get(key)}
                current_by_object[code] = current
                notified = {
                    (site, rec) for site, rec in conn.execute(
                        "SELECT siteid, recordkey FROM notified WHERE objtype = ?", (code,)
                    )
                }
                new_keys[code] = [k for k in current if k not in notified]
                new_by_object[code] = [current[k] for k in new_keys[code]]

            new_total = sum(len(v) for v in new_by_object.values())
            summary = {"cutoff": cutoff, "new": {c: len(v) for c, v in new_by_object.items()}, "sent": False}

            if new_total:
                subject, body = build_email(new_by_object)
                summary["subject"] = subject
                if dry_run:
                    preview = Path(db_path or DB_PATH).with_name("approval_email_preview.html")
                    preview.write_text(body, encoding="utf-8")
                    summary["preview"] = str(preview)
                    log.info("[dry run] would send: %s (preview: %s)", subject, preview)
                else:
                    if not cfg["recipients"]:
                        raise MailConfigurationError("APPROVAL_NOTIFY_TO is empty")
                    sender(cfg["recipients"], subject, body)
                    now = datetime.now(timezone.utc).isoformat()
                    conn.executemany(
                        "INSERT OR REPLACE INTO notified VALUES (?, ?, ?, ?)",
                        [(code, site, rec, now)
                         for code, keys in new_keys.items()
                         for site, rec in keys],
                    )
                    summary["sent"] = True
                    log.info("Sent: %s", subject)

            # Forget records that left WAPPR (only for objects queried successfully).
            if not dry_run:
                for code, current in current_by_object.items():
                    for site, rec in conn.execute(
                        "SELECT siteid, recordkey FROM notified WHERE objtype = ?", (code,)
                    ).fetchall():
                        if (site, rec) not in current:
                            conn.execute(
                                "DELETE FROM notified WHERE objtype = ? AND siteid = ? AND recordkey = ?",
                                (code, site, rec),
                            )
                conn.commit()

            return summary
        finally:
            conn.close()
    finally:
        _run_lock.release()


# ---------------------------------------------------------------------------
# Scheduler hook (called from app.py)
# ---------------------------------------------------------------------------

_scheduler = None


def start_scheduler():
    """Start the background job if APPROVAL_NOTIFY_ENABLED=true. Safe to call once."""

    global _scheduler
    cfg = settings()
    if not cfg["enabled"]:
        log.info("Approval notifications disabled (APPROVAL_NOTIFY_ENABLED is not true)")
        return None
    if _scheduler is not None:
        return _scheduler

    from apscheduler.schedulers.background import BackgroundScheduler

    def job():
        try:
            run_once()
        except Exception as error:
            log.error("Approval notification run failed: %s: %s", type(error).__name__, error)

    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.add_job(
        job, "interval", minutes=cfg["interval_minutes"],
        next_run_time=datetime.now(), max_instances=1, coalesce=True,
        id="approval_notifications",
    )
    _scheduler.start()
    log.info("Approval notifications every %s min to %s", cfg["interval_minutes"], cfg["recipients"])
    return _scheduler


def stop_scheduler():
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="run one check and exit")
    parser.add_argument("--dry-run", action="store_true", help="build the email but do not send or record anything")
    parser.add_argument("--since", help="override cut-off, e.g. 2026-12-01T00:00:00+08:00")
    args = parser.parse_args()
    if args.since:
        os.environ["APPROVAL_NOTIFY_SINCE"] = args.since
    print(run_once(dry_run=args.dry_run or None))
