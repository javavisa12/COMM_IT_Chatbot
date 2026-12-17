"""Use IBM's Maximo MCP server (tool ``apischema``) inside the chatbot.

IBM's MCP server returns the live data model of any Maximo object structure:
field names, titles, descriptions, types, max lengths and numeric ranges.
This module uses that in two ways:

1. Data-model questions in chat ("what fields does a work order have?",
   "what does wopriority mean?") are answered from IBM's schema.
2. Write actions are checked against IBM's schema in the gateway before
   anything is sent to Maximo (unknown field, wrong type, too long, out of range).

Everything here is pure (schema dict in, text/errors out), so it is easy to
test; fetching the schema is done by the caller through the MCP gateway.
"""

import difflib
import re

from backend.services.answer_formatter import markdown_table

# Chat wording -> object structure (API) name understood by apischema.
OBJECT_ALIASES = (
    (r"work\s*orders?|\bwos?\b", "mxapiwo", "Work order"),
    (r"service\s*requests?|\bsrs?\b", "mxapisr", "Service request"),
    (r"purchase\s*requisitions?|\bprs?\b", "mxapipr", "Purchase requisition"),
    (r"purchase\s*orders?|\bpos?\b", "mxapipo", "Purchase order"),
    (r"preventive\s*maintenance|\bpms?\b", "mxapipm", "PM"),
    (r"assets?", "mxapiasset", "Asset"),
    (r"locations?", "mxapilocations", "Location"),
    (r"inventory|storeroom", "mxapiinventory", "Inventory"),
    (r"\bitems?\b", "mxapiitem", "Item"),
    (r"contracts?", "mxapicontract", "Contract"),
    (r"\bpersons?\b|\bpeople\b", "mxapiperson", "Person"),
)
API_LABELS = {api: label for _, api, label in OBJECT_ALIASES}

# The fields most people care about, shown for "what fields does X have".
KEY_FIELDS = {
    "mxapiwo": ["wonum", "description", "status", "worktype", "wopriority", "assetnum", "location",
                "siteid", "reportdate", "targstartdate", "targcompdate", "actfinish", "failurecode",
                "lead", "owner", "ownergroup", "pmnum", "jpnum", "parent", "istask"],
    "mxapiasset": ["assetnum", "description", "status", "assettype", "location", "siteid", "parent",
                   "serialnum", "manufacturer", "vendor", "installdate", "purchaseprice",
                   "failurecode", "priority", "isrunning"],
    "mxapisr": ["ticketid", "description", "status", "reportedby", "reportedpriority", "assetnum",
                "location", "siteid", "reportdate", "affectedperson", "classstructureid"],
    "mxapipr": ["prnum", "description", "status", "requestedby", "requireddate", "vendor", "siteid",
                "totalcost", "issuedate", "statusdate"],
    "mxapipo": ["ponum", "description", "status", "vendor", "orderdate", "requireddate", "siteid",
                "totalcost", "purchaseagent", "potype", "statusdate"],
    "mxapipm": ["pmnum", "description", "status", "assetnum", "location", "siteid", "frequency",
                "frequnit", "nextdate", "laststartdate", "jpnum", "worktype"],
}

_QUESTION = re.compile(r"\b(what|which|list|show|describe|explain|tell me|how long|how many|is)\b|\?")
_SCHEMA_WORDS = re.compile(r"\b(fields?|attributes?|columns?|schema|data\s*model)\b")
_MEANING = re.compile(r"\bwhat\s+(?:does|is)\s+(?:the\s+)?(?:field\s+)?([a-z_][a-z0-9_]*)\s+mean\b"
                      r"|\bmeaning\s+of\s+(?:the\s+)?(?:field\s+)?([a-z_][a-z0-9_]*)")
_REQUIRED = re.compile(r"\b(required|mandatory|must)\b")
_STOP = {
    "what", "which", "does", "do", "is", "are", "the", "a", "an", "of", "for", "on", "in", "to", "me",
    "field", "fields", "attribute", "attributes", "column", "columns", "schema", "data", "model",
    "have", "has", "list", "show", "describe", "explain", "tell", "mean", "means", "meaning", "all",
    "maximo", "object", "there", "how", "many", "long", "can", "be", "store", "stores", "hold", "holds",
    "about", "with", "and", "or", "i", "we", "it", "that", "this", "where", "record", "records",
    "are", "used", "use", "get", "give", "available", "possible", "needed", "need", "create",
    "creating", "new", "when", "you", "my", "our", "your", "related", "relate",
}


def _object_from_text(text):
    for pattern, api, _label in OBJECT_ALIASES:
        if re.search(pattern, text):
            return api
    return None


def schema_question(question: str):
    """Return {"api", "mode", "words"} for a data-model question, else None.

    mode: "field" (one named field), "required", "search" (find fields by
    words) or "list" (overview of an object's fields).
    """

    text = (question or "").lower().strip()
    if not text:
        return None
    meaning = _MEANING.search(text)
    if not meaning and not (_SCHEMA_WORDS.search(text) and _QUESTION.search(text)):
        return None
    # "set field X on WO 1001 to Y" is a change request, not a question.
    if re.search(r"\b(set|update|change|modify)\b.*\bto\b", text):
        return None

    api = _object_from_text(text) or ("mxapiwo" if meaning else None)
    if not api:
        return None
    words = [w for w in re.findall(r"[a-z_][a-z0-9_]*", text) if w not in _STOP]
    if meaning:
        return {"api": api, "mode": "field", "words": [meaning.group(1) or meaning.group(2)]}
    if _REQUIRED.search(text):
        return {"api": api, "mode": "required", "words": words}
    return {"api": api, "mode": "search", "words": words}


def _type_of(prop):
    kind = prop.get("type") or ("object" if "properties" in prop else "—")
    if isinstance(kind, list):
        kind = "/".join(kind)
    return kind


def _limits(prop):
    if prop.get("maxLength"):
        if prop.get("type") in ("integer", "number"):
            return f"up to {prop['maxLength']} digits"
        return f"max {prop['maxLength']} chars"
    lo, hi = prop.get("minimum"), prop.get("maximum")
    if lo is not None and hi is not None and abs(hi) < 1e9:
        return f"{lo:g} to {hi:g}"
    return "—"


def _field_rows(props, names):
    return [[n, props[n].get("title") or "—", _type_of(props[n]), _limits(props[n])] for n in names]


def _source_note(api):
    return f"_Source: IBM Maximo MCP server, `apischema` for `{api}` (live from your Maximo)._"


def format_schema_answer(schema: dict, request: dict) -> str:
    api = request["api"]
    label = API_LABELS.get(api, api.upper())
    props = {k: v for k, v in (schema.get("properties") or {}).items() if not k.startswith("_")}
    required = [f for f in schema.get("required") or [] if f in props]
    if not props:
        return f"IBM's Maximo MCP server returned no fields for `{api}`."

    words = request.get("words") or []
    exact = [w for w in words if w in props]

    if request["mode"] == "field" or exact:
        if not exact:
            close = difflib.get_close_matches((words or [""])[0], list(props), n=5, cutoff=0.6)
            hint = f" Did you mean: {', '.join(f'`{c}`' for c in close)}?" if close else ""
            return f"`{(words or ['?'])[0]}` is not a field of the {label} object (`{api}`).{hint}\n\n{_source_note(api)}"
        blocks = []
        for name in exact[:3]:
            prop = props[name]
            blocks.append(markdown_table(["Property", "Value"], [
                ["Field", name],
                ["Title", prop.get("title") or "—"],
                ["Meaning", prop.get("description") or "—"],
                ["Type", _type_of(prop)],
                ["Limits", _limits(prop)],
                ["Default", prop.get("default") if prop.get("default") is not None else "—"],
                ["Required by Maximo", "Yes" if name in required else "No"],
            ]))
        return "\n\n".join([f"**{label} field{'s' if len(exact) > 1 else ''}: {', '.join(exact[:3])}**",
                            *blocks, _source_note(api)])

    if request["mode"] == "required":
        groups = {}
        for name in required:
            prop = props[name]
            if name == "siteid":
                who = "You (the site)"
            elif prop.get("default") is not None:
                who = f"Maximo – default {prop['default']}"
            elif prop.get("type") in ("number", "integer"):
                who = "Maximo – defaults to 0"
            elif prop.get("type") == "boolean":
                who = "Maximo – defaults to false"
            elif name == "orgid":
                who = "Maximo – from the site"
            else:
                who = "Maximo – set automatically"
            groups.setdefault(who, []).append(name)
        order = sorted(groups, key=lambda w: (not w.startswith("You"), w))
        you = groups.get("You (the site)", [])
        return "\n".join([
            f"**Required fields: {label}**",
            "",
            f"Maximo marks {len(required)} of {len(props)} fields as required, but "
            + (f"you only need to give **{', '.join(you)}**; Maximo fills the rest itself." if you
               else "Maximo fills all of them itself."),
            "",
            markdown_table(["Filled by", "Fields"], [[w, ", ".join(groups[w])] for w in order]),
            "",
            "_In practice also give a description, plus the asset or location the record is for._",
            "",
            _source_note(api),
        ])

    # search: match words against field names, titles and descriptions.
    terms = [w for w in words if len(w) > 2 and not re.search(_OBJECT_WORDS, w)]
    if terms:
        def score(name):
            prop = props[name]
            hay_title = f"{name} {prop.get('title') or ''}".lower()
            hay_desc = (prop.get("description") or "").lower()
            return sum(3 * (t in hay_title) + (t in hay_desc) for t in terms)
        hits = sorted((n for n in props if score(n)), key=lambda n: (-score(n), n))[:15]
        if hits:
            return "\n".join([
                f"**{label} fields matching “{' '.join(terms)}”** ({len(hits)} shown)",
                "",
                markdown_table(["Field", "Title", "Type", "Limits"], _field_rows(props, hits)),
                "",
                "_Ask `what does <field> mean` for the full description._",
                "",
                _source_note(api),
            ])

    key = [n for n in KEY_FIELDS.get(api, []) if n in props] or sorted(props)[:20]
    return "\n".join([
        f"**{label} fields** ({len(props)} in total, {len(required)} required by Maximo); key fields:",
        "",
        markdown_table(["Field", "Title", "Type", "Limits"], _field_rows(props, key)),
        "",
        f"_Ask `which {label.lower()} fields are about cost`, `what does {key[0]} mean`, "
        f"or `which {label.lower()} fields are required`._",
        "",
        _source_note(api),
    ])


_OBJECT_WORDS = r"^(work|orders?|wos?|assets?|service|requests?|srs?|purchase|requisitions?|prs?|pos?|pms?|" \
                r"preventive|maintenance|locations?|inventory|storeroom|items?|contracts?|persons?|people)$"


# ------------------------------------------------- pre-write validation

# Gateway write tool -> object structure whose schema its arguments must fit.
WRITE_TOOL_API = {
    "create_work_order": "mxapiwo",
    "update_work_order": "mxapiwo",
    "create_asset": "mxapiasset",
    "update_asset": "mxapiasset",
    "create_sr": "mxapisr",
    "create_pr": "mxapipr",
    "create_po": "mxapipo",
    "create_purchase_order": "mxapipo",
    "create_pm": "mxapipm",
    "update_pm": "mxapipm",
    "create_contract": "mxapicontract",
}
# Tool argument names that are chatbot aliases for a Maximo field.
ARGUMENT_ALIASES = {"create_sr": {"priority": "reportedpriority"}}


def _type_error(name, value, prop):
    kind = prop.get("type")
    if kind == "integer":
        try:
            if isinstance(value, bool) or float(value) != int(float(value)):
                raise ValueError
            number = int(float(value))
        except (TypeError, ValueError):
            return f"`{name}` must be a whole number (got {value!r})."
    elif kind == "number":
        try:
            number = float(value)
        except (TypeError, ValueError):
            return f"`{name}` must be a number (got {value!r})."
    elif kind == "boolean":
        if not isinstance(value, bool) and str(value).lower() not in ("true", "false", "0", "1"):
            return f"`{name}` must be true or false (got {value!r})."
        return None
    elif kind == "string":
        if isinstance(value, (dict, list)):
            return f"`{name}` must be text."
        if prop.get("maxLength") and len(str(value)) > prop["maxLength"]:
            return (f"`{name}` ({prop.get('title') or name}) is {len(str(value))} characters; "
                    f"Maximo allows at most {prop['maxLength']}.")
        return None
    else:
        return None
    lo, hi = prop.get("minimum"), prop.get("maximum")
    if lo is not None and number < lo or hi is not None and number > hi:
        return f"`{name}` must be between {lo:g} and {hi:g} (got {value})."
    return None


def validate_fields(fields: dict, schema: dict, strict: bool) -> list[str]:
    """Check values against IBM's schema. strict=True also rejects unknown field names."""

    props = schema.get("properties") or {}
    lower = {k.lower(): k for k in props}
    errors = []
    for raw_name, value in (fields or {}).items():
        if value is None or raw_name.startswith("_") or raw_name.lower() == "href":
            continue
        name = lower.get(raw_name.lower())
        if name is None:
            if strict:
                close = difflib.get_close_matches(raw_name.lower(), list(lower), n=3, cutoff=0.6)
                hint = f" Did you mean {', '.join(f'`{lower[c]}`' for c in close)}?" if close else ""
                errors.append(f"`{raw_name}` is not a field of this Maximo object.{hint}")
            continue
        error = _type_error(name, value, props[name])
        if error:
            errors.append(error)
    return errors


def validate_tool_arguments(tool: str, arguments: dict, schema: dict) -> list[str]:
    """Validate a gateway write tool's arguments against IBM's schema."""

    arguments = dict(arguments or {})
    errors = []
    nested = arguments.pop("fields", None)
    if isinstance(nested, dict):
        errors += validate_fields(nested, schema, strict=True)
    aliases = ARGUMENT_ALIASES.get(tool, {})
    mapped = {aliases.get(k, k): v for k, v in arguments.items()}
    errors += validate_fields(mapped, schema, strict=False)
    return errors
