""""Show more" for long tables in chat answers.

An answer shows the first rows of a Maximo query and ends with
    _Showing 5 of 135._ [Show 20 more](#more-<token>)
The frontend turns that link into a button. Clicking it calls POST /chat/more
with the token; the server fetches the next rows and returns them as cells for
the same columns, so they are appended to the existing table.

The token carries the query (object, filter, sort, table layout, offset) and is
signed with HMAC, so:
  * the browser cannot change what is fetched (a modified token is rejected);
  * any process can serve it – answers built inside the gateway MCP server
    (e.g. pending approvals) work the same as answers built in the web app;
  * it survives restarts; it expires after TOKEN_TTL_SECONDS.
The signing key comes from LOAD_MORE_SECRET, else is derived from MAXIMO_API_KEY.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import time

from backend.services.presentation import LIST_COLUMNS, record_cells
from maximo_service import get_object

CHUNK = 20
TOKEN_TTL_SECONDS = 24 * 3600
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{10,3000}\.[A-Za-z0-9_-]{20,64}$")

_TABLES = {}          # table name -> (columns, right_align)


def _key():
    secret = os.getenv("LOAD_MORE_SECRET", "").strip() or os.getenv("MAXIMO_API_KEY", "").strip()
    return hashlib.sha256(f"load-more:{secret}".encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(spec: dict) -> str:
    body = _b64(json.dumps(spec, separators=(",", ":"), sort_keys=True).encode())
    return f"{body}.{_b64(hmac.new(_key(), body.encode(), hashlib.sha256).digest())}"


def _verify(token):
    if not isinstance(token, str) or not TOKEN_PATTERN.match(token):
        return None
    body, signature = token.split(".", 1)
    expected = _b64(hmac.new(_key(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        spec = json.loads(_unb64(body))
    except ValueError:
        return None
    if not isinstance(spec, dict) or time.time() - spec.get("t", 0) > TOKEN_TTL_SECONDS:
        return None
    return spec


def register_table(name, columns, right_align=()):
    """Declare a table layout once, so first rows and later rows match exactly."""
    _TABLES[name] = (list(columns), tuple(right_align))


def table_layout(name):
    if name in _TABLES:
        return _TABLES[name]
    if name.startswith("list:") and name[5:] in LIST_COLUMNS:
        return LIST_COLUMNS[name[5:]][1], ()
    raise KeyError(f"Unknown table layout {name!r}")


def more_line(table, object_name, where, shown, total, select=None, order_by=None):
    """'Showing X of Y' plus a Show-more link, or "" when nothing is left."""
    if total is None or shown >= total:
        return ""
    table_layout(table)  # fail fast on an unknown layout
    token = _sign({"tb": table, "o": object_name, "w": where, "s": select, "ob": order_by,
                   "off": shown, "tot": total, "t": int(time.time())})
    return f"_Showing {shown:,} of {total:,}._ [Show {min(CHUNK, total - shown)} more](#more-{token})"


def load_more(token):
    """Next rows for a token, or None when it is invalid or expired.

    Returns {headers, rows, right_align, shown, total, next_token, next_label}.
    """
    spec = _verify(token)
    if spec is None:
        return None
    try:
        columns, right_align = table_layout(spec["tb"])
    except KeyError:
        return None

    offset, total = int(spec["off"]), int(spec["tot"])
    count = min(CHUNK, total - offset)
    records = []
    if count > 0:
        # Fetch the page(s) that cover rows [offset, offset + count) with a fixed page size.
        first_page, last_page = offset // CHUNK + 1, (offset + count - 1) // CHUNK + 1
        fetched = []
        for page in range(first_page, last_page + 1):
            fetched.extend(get_object(
                spec["o"], where=spec["w"], select=spec["s"], order_by=spec["ob"],
                page_size=CHUNK, page_number=page,
            ).get("member", []))
        start = offset - (first_page - 1) * CHUNK
        records = fetched[start:start + count]

    shown = offset + len(records) if records else total  # list shrank since it was shown
    remaining = total - shown
    next_token = None
    if remaining > 0:
        next_token = _sign({**spec, "off": shown, "t": int(time.time())})
    return {
        "headers": [header for header, _ in columns],
        "rows": record_cells(records, columns),
        "right_align": list(right_align),
        "shown": shown,
        "total": total,
        "next_token": next_token,
        "next_label": f"Show {min(CHUNK, remaining)} more" if remaining > 0 else None,
    }
