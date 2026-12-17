"""Format chat answers so they are consistently arranged and aligned.

Every answer the chat routes return goes through ``format_answer`` before it
reaches the browser.  Two modes are supported:

* ``structured=True``  (default) - for the rule-based Maximo / spreadsheet
  answers.  ``Label: value`` runs become aligned two-column tables, repeated
  records become one multi-column table, ``- Key: 12`` count lists become
  Key / Count tables, ``- A: x | B: y`` lines become tables with real column
  headers, headings are bolded and raw JSON is put in a code block.
* ``structured=False`` - for free-form LLM text.  The wording and structure are
  left alone; only spacing is tidied, list markers are normalised and any
  Markdown table is re-padded so its columns line up.

The output is Markdown.  Table columns are also space-padded, so the text stays
aligned even when it is shown as raw monospace text.

The formatter never raises: if anything goes wrong the original text is
returned unchanged.
"""

import re
import unicodedata

__all__ = ["format_answer", "format_answer_stream", "markdown_table"]

# Cells longer than this are not padded to (a single long description would
# otherwise stretch every row of the raw text).
MAX_PAD_WIDTH = 60

_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_SEPARATOR_CELL = re.compile(r"^:?-+:?$")
_BULLET = re.compile(r"^(?P<indent>[ \t]*)[-*\u2022]\s+(?P<text>\S.*)$")
_NUMBERED = re.compile(r"^(?P<indent>[ \t]*)(?P<num>\d{1,3})[.)]\s+(?P<text>\S.*)$")
_KEY_VALUE = re.compile(
    r"^(?P<indent>[ \t]*)"
    r"(?P<label>[A-Za-z][A-Za-z0-9 /#.&'()_-]{0,38}?):[ \t]+(?P<value>\S.*)$"
)
_PAIR = re.compile(r"^(?P<label>[A-Za-z][A-Za-z0-9 /#.&'()_-]{0,30}):\s*(?P<value>.*)$")
_COUNT_ITEM = re.compile(r"^(?P<key>.+):\s+(?P<count>-?\d[\d,]*(?:\.\d+)?%?)$")
_NUMBER = re.compile(r"^-?\d[\d,]*(?:\.\d+)?%?$")
_COLON_HEADING = re.compile(r"^[^:|]{1,80}:$")
_BOLD_LINE = re.compile(r"^\*\*[^*].*\*\*$")
_BY_PHRASE = re.compile(r"\bby\s+(?P<field>[A-Za-z][A-Za-z ]{0,30}?)\s*:?\**$", re.IGNORECASE)
_PIPE_SPLIT = re.compile(r"\s+\|\s+")
# Labels that name a record's identifier rather than a figure.
_ID_LABEL = re.compile(
    r"\b(?:number|num|no|id|asset|work\s+order|wo|po|pr|sr|pm|item|"
    r"location|site|contract|vendor|ticket|tool)\b\.?$",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------
# Table rendering
# --------------------------------------------------------------------------

def _display_width(text):
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad(text, width, align="left"):
    gap = max(width - _display_width(text), 0)
    if align == "right":
        return " " * gap + text
    if align == "center":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def _cell(value):
    """Make a value safe to place in one Markdown table cell."""
    text = "" if value is None else str(value)
    text = re.sub(r"\s*\n\s*", " ", text).strip()
    return re.sub(r"(?<!\\)\|", r"\\|", text)


def _render_table(header, rows, aligns=None):
    """Return Markdown table lines with every column padded to line up."""
    columns = len(header)
    rows = [(list(row) + [""] * columns)[:columns] for row in rows]
    aligns = aligns or ["left"] * columns

    widths = []
    for index in range(columns):
        longest = max(_display_width(row[index]) for row in [header] + rows)
        widths.append(max(min(longest, MAX_PAD_WIDTH), 3))

    def line(cells):
        padded = (_pad(cell, widths[i], aligns[i]) for i, cell in enumerate(cells))
        return "| " + " | ".join(padded) + " |"

    def divider(index):
        width = widths[index]
        if aligns[index] == "right":
            return "-" * (width - 1) + ":"
        if aligns[index] == "center":
            return ":" + "-" * (width - 2) + ":"
        return "-" * width

    out = [line(header), "| " + " | ".join(divider(i) for i in range(columns)) + " |"]
    out.extend(line(row) for row in rows)
    return out


def markdown_table(headers, rows, right_align=(), empty="—"):
    """Build an aligned Markdown table string for answers.

    headers: column titles. rows: iterables of cell values (None / "" become
    ``empty``). right_align: column indexes to right-align (numbers).
    """
    header = [_cell(h) for h in headers]
    body = []
    for row in rows:
        cells = []
        for value in row:
            text = _cell(value)
            cells.append(text if text and text != "None" else empty)
        body.append(cells)
    aligns = ["right" if i in right_align else "left" for i in range(len(header))]
    return "\n".join(_render_table(header, body, aligns))


def _split_table_row(line):
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip()[1:-1])]


def _realign_markdown_table(lines):
    """Re-pad an existing Markdown table; return it unchanged if malformed."""
    if len(lines) < 2:
        return lines
    header = _split_table_row(lines[0])
    divider = _split_table_row(lines[1])
    if len(header) != len(divider) or not all(_SEPARATOR_CELL.match(c) for c in divider):
        return lines

    aligns = []
    for cell in divider:
        if cell.startswith(":") and cell.endswith(":"):
            aligns.append("center")
        elif cell.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    rows = [_split_table_row(line) for line in lines[2:]]
    return _render_table(header, rows, aligns)


# --------------------------------------------------------------------------
# Segmenting: split the text into headings, tables, lists, record runs, prose
# --------------------------------------------------------------------------

def _match_key_value(line):
    match = _KEY_VALUE.match(line)
    if match and len(match.group("label").split()) <= 5:
        return match
    return None


def _collect_record_groups(lines, start):
    """Read a run of "Label: value" lines starting at ``start``.

    Returns (groups, next_index).  Each group is a list of (label, value)
    pairs.  A new group starts when the first label repeats, and indented
    lines under a parent line belong to that parent's group.
    """
    groups = []
    current = []
    i = start

    while i < len(lines):
        match = _match_key_value(lines[i])
        if match is None:
            break
        label = match.group("label").strip()
        value = match.group("value").strip()
        indented = bool(match.group("indent"))
        if current and not indented and label == current[0][0]:
            groups.append(current)
            current = []
        current.append((label, value))
        i += 1

    if current:
        groups.append(current)
    return groups, i


def _segments(lines, structured):
    """Yield (kind, payload) tuples for the text, in order."""
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block: keep verbatim.
        if stripped.startswith("```"):
            j = i + 1
            while j < total and not lines[j].strip().startswith("```"):
                j += 1
            yield "fence", lines[i:min(j + 1, total)]
            i = j + 1
            continue

        # Existing Markdown table.
        if _TABLE_ROW.match(line):
            j = i
            while j < total and _TABLE_ROW.match(lines[j]):
                j += 1
            yield "table", lines[i:j]
            i = j
            continue

        # Pretty-printed JSON (e.g. the approval plan): show it as code.
        if structured and line in ("{", "["):
            closer = "}" if line == "{" else "]"
            j = i + 1
            while j < total and lines[j] != closer:
                j += 1
            if j < total:
                yield "json", lines[i:j + 1]
                i = j + 1
                continue

        if stripped.startswith("#"):
            yield "heading_md", [stripped]
            i += 1
            continue

        if _BOLD_LINE.match(stripped):
            yield "heading_bold", [stripped]
            i += 1
            continue

        # Lists: bullets / numbered items plus their indented continuations.
        if _BULLET.match(line) or _NUMBERED.match(line):
            j = i + 1
            while j < total and lines[j].strip() and (
                _BULLET.match(lines[j])
                or _NUMBERED.match(lines[j])
                or lines[j].startswith("  ")
            ):
                j += 1
            yield "list", lines[i:j]
            i = j
            continue

        if structured:
            # Records: "Label: value" lines (optionally with a title above).
            if not line[0].isspace() and _match_key_value(line) is not None:
                groups, j = _collect_record_groups(lines, i)
                yield "records", groups
                i = j
                continue

            if _COLON_HEADING.match(stripped):
                yield "heading_colon", [stripped[:-1]]
                i += 1
                continue

        # Prose: consecutive plain lines stay together as one paragraph.
        j = i + 1
        while j < total and lines[j].strip() and not _starts_new_segment(lines[j], structured):
            j += 1
        yield "prose", lines[i:j]
        i = j


def _starts_new_segment(line, structured):
    stripped = line.strip()
    if (
        stripped.startswith(("```", "#"))
        or _TABLE_ROW.match(line)
        or _BULLET.match(line)
        or _NUMBERED.match(line)
        or _BOLD_LINE.match(stripped)
    ):
        return True
    if structured:
        if line in ("{", "["):
            return True
        if not line[0].isspace() and (
            _match_key_value(line) is not None or _COLON_HEADING.match(stripped)
        ):
            return True
    return False


# --------------------------------------------------------------------------
# Rendering each segment
# --------------------------------------------------------------------------

def _render_records(groups):
    """Render "Label: value" groups as an aligned table."""
    # One record: a vertical two-column table whose header row is the title
    # line (e.g. "Work Order | 1001").
    if len(groups) == 1:
        pairs = groups[0]
        if len(pairs) == 1:
            label, value = pairs[0]
            if len(label.split()) <= 4:
                return [f"**{label}:** {value}"]
            return [f"{label}: {value}"]
        # A list of figures ("Assets: 5,441", "Active PMs: 162", ...) gets a
        # real header; promoting the first figure to the header row looks
        # broken in the UI. Records that start with an ID label
        # ("Work Order: 1001") keep the title-row layout below.
        if (
            all(_NUMBER.match(value.strip()) for _, value in pairs)
            and not _ID_LABEL.search(pairs[0][0])
        ):
            rows = [[_cell(label), _cell(value)] for label, value in pairs]
            return _render_table(["Metric", "Count"], rows, ["left", "right"])
        header = [_cell(pairs[0][0]), _cell(pairs[0][1])]
        rows = [[_cell(label), _cell(value)] for label, value in pairs[1:]]
        return _render_table(header, rows)

    # Several records: one row per record, one column per distinct label.
    columns = []
    for group in groups:
        for label, _ in group:
            if label not in columns:
                columns.append(label)
    rows = []
    for group in groups:
        values = {}
        for label, value in group:
            values.setdefault(label, value)
        rows.append([_cell(values.get(column, "")) for column in columns])
    return _render_table([_cell(c) for c in columns], rows)


def _normalise_list(lines):
    out = []
    for line in lines:
        bullet = _BULLET.match(line)
        numbered = _NUMBERED.match(line)
        if bullet:
            out.append(f"{bullet.group('indent')}- {bullet.group('text').strip()}")
        elif numbered:
            out.append(
                f"{numbered.group('indent')}{numbered.group('num')}. "
                f"{numbered.group('text').strip()}"
            )
        else:
            out.append(line)
    return out


def _list_as_pipe_table(lines):
    """"- A: x | B: y" bullets -> table with A / B headers, or None."""
    rows = []
    widest = 0
    for line in lines:
        bullet = _BULLET.match(line)
        if not bullet or bullet.group("indent"):
            return None
        parts = _PIPE_SPLIT.split(bullet.group("text").strip())
        widest = max(widest, len(parts))
        row = {}
        for part in parts:
            pair = _PAIR.match(part.strip())
            if not pair:
                return None
            row.setdefault(pair.group("label").strip(), pair.group("value").strip())
        rows.append(row)

    # At least one bullet must really be pipe-separated; a plain list of
    # "- Key: value" bullets is not a table.
    if widest < 2:
        return None

    columns = []
    for row in rows:
        for label in row:
            if label not in columns:
                columns.append(label)
    body = [[_cell(row.get(column, "")) for column in columns] for row in rows]
    return _render_table([_cell(c) for c in columns], body)


def _list_as_count_table(lines, heading):
    """"- Name: 12" bullets -> Name / Count table, or None."""
    if len(lines) < 2:
        return None
    rows = []
    for line in lines:
        bullet = _BULLET.match(line)
        if not bullet or bullet.group("indent"):
            return None
        item = _COUNT_ITEM.match(bullet.group("text").strip())
        if not item:
            return None
        rows.append([_cell(item.group("key").strip()), _cell(item.group("count"))])

    first_header = "Item"
    if heading:
        by_phrase = _BY_PHRASE.search(heading.strip("* :"))
        if by_phrase:
            first_header = by_phrase.group("field").strip().title()
    return _render_table([first_header, "Count"], rows, ["left", "right"])


MAX_MERGED_COLUMNS = 8


def _merge_record_runs(segments):
    """Fold back-to-back records with the same layout into one table.

    A list of ten work orders reads far better as one ten-row table than as
    ten separate vertical tables.  Records are only folded together when the
    combined table stays at MAX_MERGED_COLUMNS columns or fewer.
    """
    merged = []
    for kind, payload in segments:
        previous = merged[-1] if merged else None
        if (
            kind == "records"
            and previous is not None
            and previous[0] == "records"
            and all(len(group) > 1 for group in previous[1] + payload)
            and previous[1][0][0][0] == payload[0][0][0]
        ):
            columns = []
            for group in previous[1] + payload:
                for label, _ in group:
                    if label not in columns:
                        columns.append(label)
            if len(columns) <= MAX_MERGED_COLUMNS:
                merged[-1] = ("records", previous[1] + payload)
                continue
        merged.append((kind, payload))
    return merged


def _render_segments(segments, structured):
    blocks = []
    last_heading = None

    for kind, payload in segments:
        heading_for_next = None

        if kind == "fence" or kind == "heading_md":
            blocks.append(list(payload))

        elif kind == "heading_bold":
            blocks.append(list(payload))
            heading_for_next = payload[0]

        elif kind == "heading_colon":
            blocks.append([f"**{payload[0]}:**"])
            heading_for_next = payload[0]

        elif kind == "json":
            blocks.append(["```json", *payload, "```"])

        elif kind == "table":
            blocks.append(_realign_markdown_table(payload))

        elif kind == "records":
            blocks.append(_render_records(payload))

        elif kind == "list":
            rendered = None
            if structured:
                rendered = _list_as_pipe_table(payload) or _list_as_count_table(
                    payload, last_heading
                )
            blocks.append(rendered or _normalise_list(payload))

        else:  # prose
            blocks.append(list(payload))

        last_heading = heading_for_next

    return "\n\n".join("\n".join(block) for block in blocks if block)


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

def _prepare_lines(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line.expandtabs(4).rstrip() for line in text.split("\n")]


def format_answer(text, structured=True):
    """Return ``text`` arranged and aligned; never raises."""
    if not isinstance(text, str) or not text.strip():
        return text

    stripped = text.strip()
    # Download links and other single-token answers must stay untouched.
    if "\n" not in stripped and " " not in stripped:
        return text

    try:
        lines = _prepare_lines(text)
        segments = list(_segments(lines, structured))
        if structured:
            segments = _merge_record_runs(segments)
        return _render_segments(segments, structured).strip()
    except Exception as error:  # a formatter must never break the chat
        print(f"[Formatter] skipped: {type(error).__name__}: {error}")
        return text


def _find_block_end(buffer):
    """Index just past the first blank-line break that is outside a code fence."""
    for match in re.finditer(r"\n[ \t]*\n", buffer):
        fences = len(re.findall(r"^[ \t]*```", buffer[:match.start()], re.MULTILINE))
        if fences % 2 == 0:
            return match.end()
    return None


def format_answer_stream(chunks):
    """Re-emit a streamed LLM answer one formatted block at a time.

    Text is held back until a blank line closes the current paragraph / list /
    table, tidied with the light (non-structured) rules and yielded.  Streaming
    therefore advances block by block instead of token by token.
    """
    buffer = ""
    first = True

    def emit(block):
        nonlocal first
        formatted = format_answer(block, structured=False)
        if not formatted or not formatted.strip():
            return None
        piece = formatted if first else "\n\n" + formatted
        first = False
        return piece

    try:
        for chunk in chunks:
            buffer += chunk
            while True:
                end = _find_block_end(buffer)
                if end is None:
                    break
                piece = emit(buffer[:end])
                buffer = buffer[end:]
                if piece:
                    yield piece
    except Exception:
        piece = emit(buffer)
        if piece:
            yield piece
        raise

    piece = emit(buffer)
    if piece:
        yield piece