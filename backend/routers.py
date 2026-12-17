"""Define HTTP routes for chat, uploads, history, and knowledge inspection."""

import asyncio
import concurrent.futures
import contextvars
import csv
import io
import json
import os
import re
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit
from collections import Counter
from datetime import datetime
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, Field
import requests

from backend.services.agent_service import (
    plan_action
)
from backend import core, chat_history
from backend.core import (
    MAX_RECENT_MESSAGES,
    RECENT_MESSAGES,
    SESSION_FILES,
    reset_chat_state
)
from backend.services.answer_formatter import (
    format_answer,
    format_answer_stream
)
from backend.services.chat_service import generate_response
from backend.services.file_service import (
    STATUS_ALIASES,
    build_file_context,
    build_spreadsheet_waiting_approval_list_answer,
    build_spreadsheet_column_count_answer,
    build_spreadsheet_asset_count_answer,
    build_spreadsheet_asset_filter_count_answer,
    build_spreadsheet_count_answer,
    build_spreadsheet_distinct_column_count_answer,
    build_spreadsheet_distinct_location_count_answer,
    build_spreadsheet_location_count_answer,
    build_spreadsheet_location_answer,
    build_spreadsheet_item_count_answer,
    build_spreadsheet_priority_answer,
    build_spreadsheet_relationship_list_answer,
    build_spreadsheet_status_answer,
    question_references_tabular_column,
    rebuild_session_index,
    save_uploaded_file
)
from backend.services.llm_service import llm
from backend.services.rag_service import (
    get_knowledge_explorer,
    get_knowledge_statistics
)

from maximo_service import (
    find_work_order_for_approval,
    find_work_order,
    internal_wo_status,
    wo_status_label,
    work_order_assignments,
    group_count,
    DEFAULT_SELECTS,
    MaximoConfigurationError,
    MAXIMO_OBJECTS,
    get_asset,
    get_contract,
    get_item,
    get_location,
    get_object,
    get_object_count,
    get_person,
    get_purchase_order,
    get_record,
    get_tool,
    get_work_order,
    get_pm,
    get_master_pm,
    get_pr,
    get_sr,
)
from maximo_mcp_client import (
    MAXIMO_MCP_URL,
    MCP_PROVIDER,
    hybrid_mcp_client,
)
from mcp_client import MaximoMCPClient
from backend.services import analytics
from backend.services.analytics import maintenance_dashboard
from backend.services.answer_formatter import markdown_table
from backend.services.gateway_tools import match_gateway_request
from backend.services.load_more import load_more
from backend.services.wo_lifecycle import say_link
from backend.services import wo_filters
from backend.services import saved_views
from backend.services import focus_record
from backend.services import field_actions
from backend.services.maximo_schema import format_schema_answer, schema_question
from backend.services.presentation import (
    LIST_COLUMNS,
    _argument_rows,
    action_confirmation,
    action_done,
    action_failed,
    action_title,
    list_select,
    count_answer,
    list_answer,
    describe_where,
    fmt_value,
    record_card,
    records_table,
    shown_note,
)
from backend.services.use_cases import (
    OPEN_WO_WHERE,
    _pick_record_id,
    asset_history_requested,
    get_asset_work_history,
    get_storeroom_check_answer,
    get_supervisor_morning_brief,
    manuals_plus_maximo_requested,
    storeroom_check_requested,
    supervisor_morning_brief_requested,
)

# MCP_PROVIDER=gateway (default): the chatbot talks only to our gateway MCP
# server (mcp_server.py), which proxies IBM's Maximo MCP tools and adds the
# analytics / recommendation / prediction / business-rule tools.
# MCP_PROVIDER=hybrid: the older in-process path (IBM MCP + local overlay).
mcp_client = (
    hybrid_mcp_client
    if MCP_PROVIDER == "hybrid" and MAXIMO_MCP_URL
    else MaximoMCPClient()
)

# Per browser session (see backend/core.py): one user's YES never runs another's plan.
PENDING_ACTIONS = core.SessionDict("pending_actions")
PENDING_TOOL_LOOKUP = core.SessionDict("pending_tool_lookup")



# Ordered (not a set) so detection is deterministic.
# Declared here, BEFORE load_maximo_sites() runs. It used to be re-assigned to []
# further down the module, which wiped the list loaded from Maximo at startup.
KNOWN_MAXIMO_SITES = (
    "BEDFORD",
    "NASHUA",
    "TEXAS",
    "DENVER",
    "FLEET",
    "LAREDO",
    "SHENZEN",
    "MCLEAN"
)
_SITES_LAST_TRY = 0.0


def ensure_known_sites(retry_after=60):
    """Reload the site list if the startup load failed (Maximo down / slow)."""
    global _SITES_LAST_TRY
    if KNOWN_MAXIMO_SITES or time.time() - _SITES_LAST_TRY < retry_after:
        return
    load_maximo_sites()


def load_maximo_sites():

    global KNOWN_MAXIMO_SITES, _SITES_LAST_TRY
    _SITES_LAST_TRY = time.time()

    try:

        result = get_object(
            object_name="MXAPISITE",
            page_size=100,
            select="siteid" 
        )

        KNOWN_MAXIMO_SITES = sorted({
            row.get("siteid", "").upper()
            for row in result.get("member", [])
            if row.get("siteid")
        })

        print(
            f"Loaded {len(KNOWN_MAXIMO_SITES)} sites"
        )

        print(KNOWN_MAXIMO_SITES)

    except Exception as error:

        print(
            "Failed to load Maximo sites:",
            error
        )



router = APIRouter()
chat_history.init_db()
load_maximo_sites()

def write_audit_log(
    question,
    plan,
    result
):

    with open(
        "audit.log",
        "a",
        encoding="utf-8"
    ) as audit:

        audit.write(
            json.dumps({
                "timestamp": datetime.utcnow().isoformat() + "Z",
                "question": question,
                "plan": plan,
                "result": str(result)
            }, default=str)
        )

        audit.write("\n")



# Optional hardening for the /download proxy endpoint.
#   DOWNLOAD_ALLOWED_HOSTS: comma-separated host names; when set, only those
#                           hosts may be fetched (prevents SSRF).
#   DOWNLOAD_VERIFY_SSL:    "true" to verify TLS certificates. The default
#                           keeps the previous behaviour (no verification).
DOWNLOAD_ALLOWED_HOSTS = {
    host.strip().lower()
    for host in os.getenv("DOWNLOAD_ALLOWED_HOSTS", "").split(",")
    if host.strip()
}
DOWNLOAD_VERIFY_SSL = os.getenv("DOWNLOAD_VERIFY_SSL", "false").strip().lower() in (
    "1", "true", "yes"
)

MAXIMO_DESCRIPTION_OBJECTS = {
    "asset": "MXAPIASSET",
    "tool": "MXAPITOOLINV",
    "location": "MXAPILOCATIONS",
    "contract": "MXAPICONTRACT",
    "item": "MXAPIITEM",
    "person": "MXAPIPERSON",
    "pm": "MXAPIPM",
    "master pm": "MXAPIMASTERPM",
    "purchase requisition": "MXAPIPR",
    "pr": "MXAPIPR",
    "purchase order": "MXAPIPO",
    "service request": "MXAPISR",
    "po": "MXAPIPO",
    "sr": "MXAPISR"
}

# Single shared mapping from a resolved resource name to the API resource
# name understood by get_maximo_api_record().
MAXIMO_RESOURCE_API_NAMES = {
    "work_order": "work-orders",
    "asset": "assets",
    "contract": "contracts",
    "tool": "tools",
    "item": "items",
    "purchase order": "purchase-orders",
    "location": "locations",
    "person": "people",
    "pm": "pms",
    "master pm": "master-pms",
    "sr": "service-requests",
    "service request": "service-requests",
    "pr": "purchase-requisitions",
    "purchase requisition": "purchase-requisitions"
}

# Resolved resource name -> Maximo object structure.
MAXIMO_RESOURCE_OBJECTS = {
    "work_order": "MXAPIWO",
    "asset": "MXAPIASSET",
    "contract": "MXAPICONTRACT",
    "tool": "MXAPITOOLINV",
    "item": "MXAPIITEM",
    "purchase order": "MXAPIPO",
    "location": "MXAPILOCATIONS",
    "person": "MXAPIPERSON",
    "pm": "MXAPIPM",
    "master pm": "MXAPIMASTERPM",
    "sr": "MXAPISR",
    "service request": "MXAPISR",
    "pr": "MXAPIPR",
    "purchase requisition": "MXAPIPR",
    "po": "MXAPIPO",
    "purchase order": "MXAPIPO",
}

# NOTE: "master pm" must come before "pm" so that "master pm 123" is not
# swallowed by the plain "pm" pattern.
MAXIMO_REFERENCE_APIS = {
    "contract": {
        "pattern": r"\bcontract(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "contractnum",
        "fields": (
            ("Vendor", "vendor", None),
            ("Total Cost", "totalcost", None),
            ("Status", "status", None)

        )
    },
    "tool": {
        "pattern": r"\btools?(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "itemnum",
        "fields": (
            ("Status", "status", "itemstatus"),
            ("Location", "location", None),
            ("Site", "siteid", None),
            ("Vendor", "vendor", None),
            ("Commodity", "commodity", None)
        )
    },
    "item": {
        "pattern": r"\bitems?(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "itemnum",
        "fields": (
            ("Status", "status", None),
            ("Item type", "itemtype", None),
            ("Commodity", "commodity", None)
        )
    },
    "purchase order": {
        # (?![A-Za-z]) stops "po" matching the start of words like "position".
        "pattern": r"\b(?:purchase\s+orders?|pos?)(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "ponum",
        "fields": (
            ("Status", "status_description", "status"),
            ("Vendor", "vendor", None),
            ("Order date", "orderdate", None),
            ("Required date", "requireddate", None),
            ("Contract", "contractrefnum", None)
        )
    },
    "location": {
        "pattern": r"\blocations?(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "location",
        "fields": (
            ("Status", "status_description", "status"),
            ("Site", "siteid", None),
            ("Type", "type", None),
            ("Parent", "parent", None)
        )
    },
    "person": {
        "pattern": r"\b(?:people|person|employee)s?(?![A-Za-z])\s*(?:id|number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "personid",
        "fields": (
            ("Name", "displayname", None),
            ("Status", "status_description", "status"),
            ("Title", "title", None),
            ("Phone", "primaryphone", None),
            ("Email", "primaryemail", None)
        )
    },
    "master pm": {
        "pattern": r"\bmaster\s+pm\s*"
                   r"(?:number|no\.?|#)?\s*"
                   r"([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "pmnum",
        "fields": (
            ("Status", "status", None),
            ("Frequency", "frequency", None),
            ("Frequency Unit", "frequencyunit", None),
        )
    },
    "pm": {
        # (?![A-Za-z]) stops "pm" matching the start of words like "pmnum".
        "pattern": r"\bpm(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        "identifier": "pmnum",
        "fields": (
            ("Status", "status", None),
            ("Asset", "assetnum", None),
            ("Location", "location", None),
            ("Frequency", "frequency", None),
        )
    },      
    "sr": {
            "pattern":r"\b(?:sr|service\s+request)\s+([A-Za-z0-9._-]+)",
            "identifier": "ticketid",
            "fields": (
                ("Summary", "description", "summary"),
                ("Reported By", "reportedby", None),
                ("Priority", "priority", None),
                ("Vendor", "vendor", None),
#("Status", "status", None),
                ("Owner", "owner", None),
                ("Owner Group", "ownergroup", None),
            )
        },
   "pr": {
            "pattern":r"\b(?:pr|purchase\s+requisition)\s+([A-Za-z0-9._-]+)",
            "identifier": "prnum",
            "fields": (
                ("Description", "description", None),
                ("Requested By", "requestedby", None),
                ("Site", "siteid", None),
                ("Vendor", "vendor", None),
            )
        },
}


MAXIMO_NON_IDENTIFIER_WORDS = {
    "a", "all", "an", "and", "are", "have", "has" , "had" "available", "data", "details",
    "do", "does", "for", "from", "have", "information", "is", "list",
    "me", "my", "of", "on", "please", "record", "records", "s", "show",
    "tell", "the", "this", "what", "which", "with", "status", "active",
    "not", "inactive", "inventory", "catalog", "summary", "count",
    # Prepositions/quantifiers that follow a resource word but are never an ID,
    # e.g. "count tools in bedford", "assets at site X", "items per location".
    "in", "at", "by", "per", "to", "under", "within", "across", "each",
    "every", "into", "near", "between", "that", "those", "these", "are",
    "was", "were", "how", "many", "total", "number", "numbers",
    "type", "types", "category", "categories", "breakdown", "distribution"
}
MAXIMO_COLLECTION_APIS = {
    r"\b(?:purchase\s+orders?|pos?)\b": "MXAPIPO",
    r"\bcontracts?\b": "MXAPICONTRACT",
    r"\btools?\b": "MXAPITOOLINV",
    r"\bitems?\b": "MXAPIITEM",
    r"\bassets?\b": "MXAPIASSET",
    r"\bwork\s*orders?\b|\bwos?\b": "MXAPIWO",
    r"\blocations?\b": "MXAPILOCATIONS",
    r"\b(?:people|persons?|employees?)\b": "MXAPIPERSON",
    r"\bmaster\s+pms?\b": "MXAPIMASTERPM",
    r"\bpms?\b": "MXAPIPM",
    r"\b(?:service\s+requests?|srs?)\b": "MXAPISR",
    r"\b(?:purchase\s+requisitions?|prs?)\b": "MXAPIPR",
}

DYNAMIC_OBJECT_ALIASES = {
    "kpi": "MXAPIKPIMAIN",
    "kpis": "MXAPIKPIMAIN",

    "kpi template": "MXAPIKPITEMPLATE",
    "kpi templates": "MXAPIKPITEMPLATE",

    "organization": "MXAPIORGANIZATION",
    "organizations": "MXAPIORGANIZATION",

    "vendor": "MXAPIVENDOR",
    "vendors": "MXAPIVENDOR",

    "labor": "MXAPILABOR",
    "labors": "MXAPILABOR",

    "shift": "MXAPISHIFT",
    "shifts": "MXAPISHIFT",

    "job plan": "MXAPIJOBPLAN",
    "job plans": "MXAPIJOBPLAN",

    "service request": "MXAPISR",
    "service requests": "MXAPISR",

    "incident": "MXAPIINCIDENT",
    "incidents": "MXAPIINCIDENT",
}

MAXIMO_CONTRACT_TYPES = {
    "purchase": "PURCHASE",

    "lease": "LEASE",
    "rental": "LEASE",
    "lease/rental": "LEASE",

    "labor rate": "LABOR",
    "labor": "LABOR",

    "master": "MASTER",

    "warranty": "WARRANTY",
}
MAXIMO_SITE_FILTERABLE_OBJECTS = {
    "MXAPIASSET",
    "MXAPIWO",
    "MXAPITOOLINV",
    "MXAPILOCATIONS",
    # These expose siteid too; before, a site named in the question was
    # silently dropped for them.
    "MXAPIPM",
    "MXAPISR",
    "MXAPIPR",
    "MXAPIPO",
    "MXAPIINVENTORY",
}


# Objects that carry a "location" field and can be exported per location.
MAXIMO_LOCATION_FILTERABLE_OBJECTS = {
    "MXAPIASSET",
    "MXAPIWO",
    "MXAPITOOLINV",
    "MXAPIPM",
}

# Objects where a location="X" where-clause is valid in chat queries.
# (Used to be applied to every object, so e.g. contracts/POs got a bogus
# location filter and errored or returned nothing.)
MAXIMO_LOCATION_WHERE_OBJECTS = MAXIMO_LOCATION_FILTERABLE_OBJECTS | {
    "MXAPILOCATIONS",
    "MXAPISR",
    "MXAPIINVENTORY",
}


MAXIMO_OBJECT_IDENTIFIERS = {
    "MXAPIASSET": "assetnum",
    "MXAPIWO": "wonum",
    "MXAPICONTRACT": "contractnum",
    "MXAPITOOLINV": "itemnum",
    "MXAPIITEM": "itemnum",
    "MXAPIPO": "ponum",
    "MXAPILOCATIONS": "location",
    "MXAPIPERSON": "personid",
    "MXAPIPM": "pmnum",
    "MXAPIMASTERPM": "pmnum",
    "MXAPISR": "ticketid",
    "MXAPIPR": "prnum",
    }


MAXIMO_SELECT_ALIASES = {
    "MXAPIASSET": {
        "assetnum": ("asset number", "assetnum"),
        "location": ("location",),
        "description": ("description",),
        "status": ("status", "condition", "state"),
        "siteid": ("site", "site id", "siteid"),
        "serialnum": ("serial number", "serialnum"),
        "manufacturer": ("manufacturer",),
        "modelnum": ("model", "model number", "modelnum"),
        "parent": ("parent asset", "parent"),
        "assettype": ("asset type", "assettype"),
        "priority": ("priority",),
        "installdate": ("install date", "installation date", "installdate"),
        "warrantyexpdate": ("warranty expiry", "warranty expiration", "warrantyexpdate")
    },
    "MXAPIWO": {
        "wonum": ("work order number", "work order", "wo number", "wonum"),
        "description": ("description",),
        "status": ("status", "state"),
        "assetnum": ("asset number", "assetnum", "asset"),
        "location": ("location",),
        "siteid": ("site", "site id", "siteid"),
        "wopriority": ("priority", "wopriority"),
        "worktype": ("work type", "worktype"),
        "schedstart": ("scheduled start", "schedstart"),
        "schedfinish": ("scheduled finish", "schedfinish"),
        "reportedby": ("reported by", "reportedby"),
        "supervisor": ("supervisor",)
    },
    "MXAPITOOLINV": {
        "itemnum": ("item number", "itemnum", "tool number"),
        "description": ("description",),
        "status": ("status", "state"),
        "location": ("location",),
        "siteid": ("site", "site id", "siteid"),
        "commoditygroup": ("commodity group", "commoditygroup"),
        "issueunit": ("issue unit", "issueunit"),
        "itemtype": ("item type", "itemtype")
    },
    "MXAPIITEM": {
        "itemnum": ("item number", "itemnum"),
        "description": ("description",),
        "status": ("status", "state"),
        "itemtype": ("item type", "itemtype"),
        "commodity": ("commodity",),
        "orderunit": ("order unit", "orderunit"),
        "issueunit": ("issue unit", "issueunit"),
        "manufacturer": ("manufacturer",),
        "modelnum": ("model", "model number", "modelnum")
    },
    "MXAPICONTRACT": {
        "contractnum": ("contract number", "contractnum"),
        "description": ("description",),
        "status": ("status", "state"),
        "vendor": ("vendor",),
        "contracttype": (
            "contract type",
            "contracttype",
            "type",
            "purchase",
            "price",
            "lease",
            "rental",
            "lease/rental",
            "labor rate",
            "labor",
            "master",
            "warranty"
        ),
        "contracttype_description": (
            "contract type description",
            "contract type name",
            "type description"
        ),
        "startdate": ("start date", "startdate"),
        "enddate": ("end date", "enddate"),
        "totalcost": ("total cost", "totalcost")
    },

    "MXAPIPO": {
        "ponum": ("purchase order number", "po number", "ponum"),
        "description": ("description",),
        "status": ("status", "state"),
        "vendor": ("vendor",),
        "orderdate": ("order date", "orderdate"),
        "requireddate": ("required date", "requireddate"),
        "contractrefnum": ("contract", "contract number", "contractrefnum")
    },
    "MXAPILOCATIONS": {
        "location": ("location",),
        "description": ("description",),
        "status": ("status", "state"),
        "siteid": ("site", "site id", "siteid"),
        "type": ("type", "location type"),
        "parent": ("parent", "parent location")
    },
    "MXAPIPERSON": {
        "personid": ("person id", "personid", "employee id"),
        "displayname": ("name", "display name", "displayname"),
        "status": ("status", "state"),
        "title": ("title",),
        "primaryphone": ("phone", "telephone", "primaryphone"),
        "primaryemail": ("email", "primaryemail")
    },

    "MXAPIPM": {
        "pmnum": ("pm number", "pmnum"),
        "description": ("description",),
        "status": ("status", "state"),
        "assetnum": ("asset", "asset number", "assetnum"),
        "location": ("location",),
        "siteid": ("site", "site id", "siteid"),
        "frequency": ("frequency",),
    },
    "MXAPIMASTERPM": {
        "pmnum": (
            "master pm",
            "master pm number",
            "pmnum"
        ),
        "description": ("description",),
        "status": ("status",),
        "frequency": ("frequency",),
        "frequencyunit": (
            "frequency unit",
            "frequencyunit"
        )
    },
}


def _load_maximo_object_titles():
    metadata_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "apimeta.json"
    )
    try:
        with open(metadata_path, encoding="utf-8") as metadata_file:
            metadata = json.load(metadata_file)
    except (OSError, json.JSONDecodeError):
        return {}

    titles = {}
    for entry in metadata:
        object_name = str(entry.get("osName") or "").upper()
        title = str(entry.get("title") or "").strip()
        if object_name not in MAXIMO_OBJECTS or not title:
            continue
        title = re.sub(r"^Maximo\s+(?:API|table)\s+for\s+", "", title, flags=re.IGNORECASE)
        titles[title] = object_name
    return titles


MAXIMO_OBJECT_TITLES = _load_maximo_object_titles()


class ChatRequest(BaseModel):
    message: str
    history: list[dict] = Field(default_factory=list)


class SaveChatRequest(BaseModel):
    title: str
    messages: list
    conversation_id: str | None = None


_SUMMARY_LOCK = threading.Lock()


def update_summary():
    """Update the conversation summary after enough messages accumulate."""

    if not RECENT_MESSAGES:
        return

    snapshot = list(RECENT_MESSAGES)
    summary_prompt = f"""
Existing Summary

{core.CHAT_SUMMARY}

Recent Conversation

{json.dumps(snapshot, indent=2)}

Update the summary.

Keep:
- Important decisions
- Code changes
- Requirements
- User requests
- Findings

Maximum 500 words.
"""

    with _SUMMARY_LOCK:
        try:
            core.CHAT_SUMMARY = generate_response([
                {
                    "role": "user",
                    "content": summary_prompt
                }
            ])

            print("\nSUMMARY UPDATED\n")

        except Exception as error:
            print("SUMMARY ERROR:", error)


def maybe_update_summary():
    """Refresh the summary in the background once every five recorded exchanges."""

    session = core.current_session()
    session.messages_since_summary += 1
    if session.messages_since_summary >= 5:
        session.messages_since_summary = 0
        # A new thread starts without the request's context; copy it so the
        # summary is written to this user's session.
        threading.Thread(
            target=contextvars.copy_context().run,
            args=(update_summary,),
            name="chat-summary-updater",
            daemon=True,
        ).start()


@router.get("/")
def home():

    return FileResponse("frontend/index.html")


@router.get("/health")
def health(check_llm: bool = False):
    from maximo_service import API_KEY as MAXIMO_API_KEY

    payload = {
        "status": "ok",
        "active_sessions": core.session_count(),
        "files_in_session": len(SESSION_FILES),
        "recent_messages": len(RECENT_MESSAGES),
        "summary_length": len(core.CHAT_SUMMARY),
        "maximo_configured": bool(MAXIMO_API_KEY),
        "known_sites": len(KNOWN_MAXIMO_SITES),
    }
    if check_llm:
        payload["llm_available"] = llm.is_healthy(timeout=0.5)
    return payload


def target_tool_status(question):
    """Map free text to ACTIVE / NOTACTIVE (the negative forms must win)."""

    text = (question or "").lower()

    # "notactive" contains "active", so the negative spellings are checked
    # first; the old substring test turned NOTACTIVE into ACTIVE.
    if re.search(r"\b(?:not[\s_-]*active|non[\s_-]*active|inactive|deactivat\w*)\b", text):
        return "NOTACTIVE"

    if re.search(r"\bactive\b|\bactivat\w*", text):
        return "ACTIVE"

    return None


@router.get("/download")
def download_file(url: str, filename: str | None = None):
    """Fetch an external document and force a browser download to the client."""

    if not url:
        raise HTTPException(status_code=400, detail="Missing file URL")

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HTTPException(status_code=400, detail="Invalid file URL")
    if DOWNLOAD_ALLOWED_HOSTS and parts.hostname.lower() not in DOWNLOAD_ALLOWED_HOSTS:
        raise HTTPException(status_code=403, detail="Download host is not allowed")

    try:
        response = requests.get(
            url,
            headers={"User-Agent": "COMM_IT-AI/1.0"},
            timeout=30,
            verify=DOWNLOAD_VERIFY_SSL,
            stream=True
        )
        response.raise_for_status()
    except requests.RequestException as error:
        raise HTTPException(status_code=502, detail=f"Failed to download file: {error}") from error

    content_type = response.headers.get("Content-Type") or "application/octet-stream"
    fallback_name = (filename or url.rsplit("/", 1)[-1] or "download.pdf").strip()
    if not fallback_name.lower().endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt")):
        fallback_name = f"{fallback_name}.pdf" if content_type.lower().startswith("application/pdf") else fallback_name

    # Keep quotes and line breaks out of the Content-Disposition header.
    fallback_name = re.sub(r'["\r\n]', "_", fallback_name)

    def stream_and_close():
        # Always release the upstream connection, even if the client aborts.
        try:
            yield from response.iter_content(chunk_size=65536)
        finally:
            response.close()

    disposition = f'attachment; filename="{fallback_name}"'
    return StreamingResponse(
        stream_and_close(),
        media_type=content_type,
        headers={"Content-Disposition": disposition}
    )


EXPORT_COLUMNS = {

    "MXAPIASSET": [
        "assetnum",
        "description",
        "status",
        "location",
        "siteid",
        "parent"
    ],

    "MXAPIWO": [
        "wonum",
        "description",
        "status",
        "assetnum",
        "location",
        "wopriority",
        "worktype"
    ],

    "MXAPITOOLINV": [
        "itemnum",
        "description",
        "status",
        "location",
        "siteid",
        "itemtype"
    ],

    "MXAPIITEM": [
        "itemnum",
        "description",
        "status",
        "itemtype",
        "commodity"
    ],

   "MXAPICONTRACT": [
    "contractnum",
    "contracttype",
    "description",
    "status",
    "vendor",
    "totalcost"
   ],

    "MXAPIPO": [
        "ponum",
        "description",
        "status",
        "vendor",
        "orderdate"
    ],

    "MXAPILOCATIONS": [
        "location",
        "description",
        "status",
        "siteid",
        "parent"
    ],

    "MXAPIPERSON": [
        "personid",
        "displayname",
        "status",
        "title",
        "primaryemail"
    ],

    "MXAPIPM": [
        "pmnum",
        "description",
        "status",
        "assetnum",
        "location",
        "siteid",
        "frequency"
    ],

    "MXAPIMASTERPM": [
        "pmnum",
        "description",
        "status",
        "frequency",
        "frequencyunit"
    ],

    "MXAPIKPIMAIN": [
        "kpiname",
        "description"
    ],

    "MXAPIORGANIZATION": [
        "orgid",
        "description"
    ],

    "MXAPIVENDOR": [
        "company",
        "name"
    ],

    "MXAPILABOR": [
        "laborcode",
        "displayname"
    ],
    "MXAPIMETER": [
    "metername",
    "description",
    "metertype",
    "measureunitid",
    "domainid"
   ],


}


def _export_select(object_name):

    default_select = DEFAULT_SELECTS.get(object_name) or []

    if isinstance(default_select, str):
        default_select = default_select.split(",")

    fields = list(dict.fromkeys(
        list(default_select)
        + list(EXPORT_COLUMNS.get(object_name) or [])
    ))

    if not fields:
        return "*"

    return ",".join(fields)


def _export_fieldnames(object_name, columns):
    """Return the export columns, hiding Maximo link/stamp metadata fields."""

    if object_name in EXPORT_COLUMNS:
        return EXPORT_COLUMNS[object_name]
    return [
        field
        for field in columns
        if not (
            field.endswith("_href")
            or field.endswith("_collectionref")
            or field == "href"
            or field == "_rowstamp"
        )
    ]


def _next_page_number(result, page_number):
    """Return the next page number from a Maximo response, or None when done."""

    response_info = result.get("responseInfo") or result.get("responseinfo") or {}
    next_page = response_info.get("nextPage") or response_info.get("nextpage")
    if not next_page:
        return None

    next_href = next_page.get("href") if isinstance(next_page, dict) else next_page
    query = parse_qs(urlsplit(next_href).query) if isinstance(next_href, str) else {}
    next_number = query.get("pageno", [page_number + 1])[0]
    try:
        next_number = int(next_number)
    except (TypeError, ValueError) as error:
        raise RuntimeError("Maximo returned an invalid next-page number") from error
    if next_number <= page_number:
        raise RuntimeError("Maximo returned a non-advancing next-page link")
    return next_number


def _download_maximo_csv(object_name, filename, where=None):
    """Export Maximo records as CSV while streaming subsequent pages."""

    download_select = _export_select(object_name)

    first_page = get_object(
        object_name,
        page_size=50,
        where=where,
        page_number=1,
        select=download_select
    )

    first_records = first_page.get("member", [])
    if not first_records:
        raise HTTPException(status_code=404, detail="Maximo returned no records to download")

    def csv_pages():
        page_number = 1
        result = first_page
        records = first_records
        columns = {}

        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", newline="") as spool:
            while True:
                for record in records:
                    for field in record:
                        columns.setdefault(field, None)
                    spool.write(json.dumps(record, ensure_ascii=True))
                    spool.write("\n")

                next_number = _next_page_number(result, page_number)
                if next_number is None:
                    break
                if not records:
                    raise RuntimeError("Maximo returned an empty page with a next-page link")

                page_number = next_number
                result = get_object(
                    object_name,
                    page_size=50,
                    where=where,
                    page_number=page_number,
                    select=download_select
                )
                records = result.get("member", [])

            fieldnames = _export_fieldnames(object_name, columns)
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(fieldnames)
            yield output.getvalue()

            spool.seek(0)
            for line in spool:
                record = json.loads(line)
                output = io.StringIO(newline="")
                writer = csv.writer(output)
                writer.writerow([
                    json.dumps(record.get(field), ensure_ascii=True)
                    if isinstance(record.get(field), (dict, list))
                    else record.get(field)
                    for field in fieldnames
                ])
                yield output.getvalue()

    return StreamingResponse(
        csv_pages(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


def _download_maximo_excel(object_name, filename, where=None):
    """Fetch every Maximo page, discover all columns, and return an XLSX file."""

    download_select = _export_select(object_name)

    print("DOWNLOAD SELECT:", download_select)
    
    result = get_object(
        object_name,
        page_size=50,
        where=where,
        page_number=1,
        select=download_select
    )

    records = result.get("member", [])

    if not records:
        raise HTTPException(
            status_code=404,
            detail="Maximo returned no records to download"
        )

    columns = {}
    workbook_file = tempfile.TemporaryFile(mode="w+b")

    try:
        with tempfile.TemporaryFile(
            mode="w+t",
            encoding="utf-8"
        ) as spool:

            page_number = 1

            while True:
                for record in records:
                    for field in record:
                        columns.setdefault(field, None)

                    spool.write(json.dumps(record, ensure_ascii=True))
                    spool.write("\n")

                next_number = _next_page_number(result, page_number)
                if next_number is None:
                    break
                if not records:
                    raise RuntimeError(
                        "Maximo returned an empty page with a next-page link"
                    )

                page_number = next_number

                result = get_object(
                    object_name,
                    page_size=50,
                    where=where,
                    page_number=page_number,
                    select=download_select
                )

                records = result.get("member", [])

            fieldnames = _export_fieldnames(object_name, columns)

            workbook = Workbook(write_only=True)

            sheet = workbook.create_sheet(
                "Tool Inventory"
                if object_name == "MXAPITOOLINV"
                else "Maximo Data"
            )

            sheet.append(fieldnames)

            # The spool must still be open here.
            spool.seek(0)

            for line in spool:
                record = json.loads(line)

                sheet.append([
                    json.dumps(record.get(field), ensure_ascii=True)
                    if isinstance(record.get(field), (dict, list))
                    else record.get(field)
                    for field in fieldnames
                ])

            workbook.save(workbook_file)

        workbook_file.seek(0)

    except Exception:
        workbook_file.close()
        raise

    def workbook_chunks():
        try:
            while chunk := workbook_file.read(65536):
                yield chunk
        finally:
            workbook_file.close()

    return StreamingResponse(
        workbook_chunks(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition":
            f'attachment; filename="{filename}"'
        }
    )


def download_item_list(itemnum=None):
    if itemnum is None:
        return _download_maximo_csv("MXAPIITEM", "items.csv")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", itemnum):
        raise HTTPException(status_code=422, detail="Invalid item number")
    return _download_maximo_csv(
        "MXAPIITEM",
        f"item_{itemnum}.csv",
        where=f'itemnum="{itemnum}"'
    )


def download_work_orders(wonum=None):
    if wonum is None:
        return _download_maximo_csv("MXAPIWO", "work_orders.csv")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", wonum):
        raise HTTPException(status_code=422, detail="Invalid work order number")
    return _download_maximo_csv(
        "MXAPIWO",
        f"work_order_{wonum}.csv",
        where=f'wonum="{wonum}"'
    )


def download_assets(assetnum=None):
    if assetnum is None:
        return _download_maximo_csv("MXAPIASSET", "assets.csv")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", assetnum):
        raise HTTPException(status_code=422, detail="Invalid asset number")
    return _download_maximo_csv(
        "MXAPIASSET",
        f"asset_{assetnum}.csv",
        where=f'assetnum="{assetnum}"'
    )


def download_maximo_object(object_name, where_field=None, identifier=None, where=None):
    """Download scalar fields for any catalogued Maximo object structure."""

    object_name = (object_name or "").upper()
    if object_name not in MAXIMO_OBJECTS:
        raise HTTPException(status_code=404, detail="Unknown Maximo object structure")
    if (where_field is None) != (identifier is None):
        raise HTTPException(status_code=422, detail="Both filter field and identifier are required")

    
    if where is None and where_field is not None:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", where_field):
            raise HTTPException(status_code=422, detail="Invalid Maximo filter field")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", identifier):
            raise HTTPException(status_code=422, detail="Invalid Maximo identifier")
        where = f'{where_field}="{identifier}"'

    filename = f"{object_name[5:].lower() or 'maximo'}.xlsx"
    try:
        return _download_maximo_excel(object_name, filename, where=where)
    except MaximoConfigurationError as error:
        raise HTTPException(status_code=503, detail="Maximo is not configured") from error
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        raise HTTPException(
            status_code=status_code if status_code < 500 else 502,
            detail=f"Maximo API rejected the download request (HTTP {status_code})"
        ) from error
    except requests.RequestException as error:
        raise HTTPException(status_code=502, detail="Maximo API request failed") from error


LEGACY_DOWNLOAD_TOOLS = {
    "download_item_list": download_item_list,
    "download_work_orders": download_work_orders,
    "download_assets": download_assets,
}


TOOLS = {
    "download_maximo_object": download_maximo_object,
}


def download(tool_name, identifier=None):
    """Dispatch a legacy download alias or the generic catalogued-object tool."""

    tool = LEGACY_DOWNLOAD_TOOLS.get(tool_name) or TOOLS.get(tool_name)
    if tool is None:
        raise HTTPException(status_code=404, detail="Unknown download tool")
    if tool is download_maximo_object and identifier is None:
        # The generic tool requires an object name; calling it bare would
        # raise a TypeError (HTTP 500).
        raise HTTPException(status_code=422, detail="A Maximo object name is required")
    try:
        return tool(identifier) if identifier is not None else tool()
    except MaximoConfigurationError as error:
        raise HTTPException(status_code=503, detail="Maximo is not configured") from error
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        raise HTTPException(
            status_code=status_code if status_code < 500 else 502,
            detail=f"Maximo API rejected the download request (HTTP {status_code})"
        ) from error
    except requests.RequestException as error:
        raise HTTPException(status_code=502, detail="Maximo API request failed") from error


def tool_status_update_request(question):
    text = (question or "").lower()

    if not re.search(
        r"\b(change|update|set|make|mark)\b",
        text
    ):
        return False

    return (
        "tool" in text
        or "tools" in text
        or "mxapitoolinv" in text
    ) and (
        "status" in text
        or "active" in text
        or "inactive" in text
        or "not active" in text
    )


def find_maximo_object_from_text(question):

    text = (question or "").lower()

    print(f"[OBJECT SEARCH] {text}")

    for alias, object_name in DYNAMIC_OBJECT_ALIASES.items():

        if re.search(
            rf"\b{re.escape(alias)}\b",
            text,
            re.IGNORECASE
        ):

            print(
                f"[ALIAS MATCH] "
                f"{alias} -> {object_name}"
            )

            return object_name

    for object_name in sorted(
        MAXIMO_OBJECTS,
        key=len,
        reverse=True
    ):

        stem = object_name.removeprefix("MXAPI").lower()

        if re.search(
            rf"\b{re.escape(stem)}s?\b",
            text,
            re.IGNORECASE
        ):

            print(
                f"[AUTO MATCH] "
                f"{stem} -> {object_name}"
            )

            return object_name

    print("[OBJECT SEARCH] NO MATCH")

    return None


# Pending confirmations expire so a stray "YES" an hour later cannot fire an
# old write. State is process-wide (single user); key it per session if this
# router ever serves several people at once.
PENDING_ACTION_TTL_SECONDS = 600

_CANCEL_WORDS = {"cancel", "no", "stop", "abort", "nevermind", "never mind"}
_ALL_TOOLS_WORDS = {"all", "all tools", "all the tools", "every tool", "every tools"}


def _run_mcp_tool(tool, arguments):
    """Call an MCP tool from sync code, even if an event loop is already running."""

    print("RUN MCP TOOL =", tool)
    print("ARGUMENTS =", arguments)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(mcp_client.call_tool(tool, arguments))

    # asyncio.run() raises inside a running loop, so hop to a worker thread.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(
            lambda: asyncio.run(mcp_client.call_tool(tool, arguments))
        ).result()


def _gateway_answer(tool, arguments):
    """Run one gateway MCP tool and return its text for the chat."""

    print(f"[GATEWAY] {tool} {arguments}")
    try:
        result = _run_mcp_tool(tool, arguments)
    except Exception as error:
        return f"The Maximo gateway could not run {tool}: {error}"
    text = "\n".join(
        getattr(block, "text", "") for block in (getattr(result, "content", None) or [])
    ).strip()
    if getattr(result, "isError", False):
        return f"⚠️ {text or f'{tool} failed.'}"
    return text or f"{tool} returned no data."


_IBM_SCHEMA_CACHE = {}
_IBM_SCHEMA_TTL_SECONDS = 3600


def _parse_schema_result(api, result):
    text = "".join(getattr(block, "text", "") for block in (getattr(result, "content", None) or []))
    if getattr(result, "isError", False):
        raise RuntimeError(text or f"apischema({api}) failed")
    return getattr(result, "structuredContent", None) or json.loads(text)


def _ibm_schema(api):
    """Schema for one object structure from IBM's Maximo MCP server (via the gateway), cached 1h."""

    api = api.lower()
    cached = _IBM_SCHEMA_CACHE.get(api)
    if cached and time.monotonic() - cached[0] < _IBM_SCHEMA_TTL_SECONDS:
        return cached[1]
    schema = _parse_schema_result(api, _run_mcp_tool("apischema", {"api": api}))
    _IBM_SCHEMA_CACHE[api] = (time.monotonic(), schema)
    return schema


def _schema_answer(request):
    try:
        schema = _ibm_schema(request["api"])
    except Exception as error:
        return (f"IBM's Maximo MCP server could not return the schema for `{request['api']}`: {error}")
    return format_schema_answer(schema, request)


def _audit(question, plan, result):
    """Best-effort audit trail for executed write actions."""

    try:
        write_audit_log(question, plan, result)
    except Exception as error:
        print(f"[AUDIT] could not write audit log: {type(error).__name__}")


def _set_pending_plan(plan, question):
    PENDING_ACTIONS["latest"] = {
        "plan": plan,
        "question": question,
        "ts": time.monotonic()
    }


def _peek_pending_plan():
    """Return (plan, question) for a live pending plan, discarding expired ones."""

    entry = PENDING_ACTIONS.get("latest")
    if not entry:
        return None, None
    if time.monotonic() - entry.get("ts", 0) > PENDING_ACTION_TTL_SECONDS:
        PENDING_ACTIONS.pop("latest", None)
        return None, None
    return entry["plan"], entry.get("question")


def _set_pending_tool_status(status=None, tool=None):
    PENDING_ACTIONS["tool_status"] = {
        "status": status,
        "tool": tool,
        "ts": time.monotonic()
    }


def handle_tool_status_update(message):
    """Return a response dict if this is a tool-status change request, else None."""

    if not tool_status_update_request(message):
        return None

    status = target_tool_status(message)

    # Identify which tool to change; without it the MCP call has no target.
    # Adjust the "itemnum" key if your MCP tool expects a different name.
    resource, tool_identifier = maximo_reference(message)
    if resource != "tool":
        tool_identifier = None

    # Remember what is already known so the user's next reply (just the
    # status, or just the item number) completes the request. Previously the
    # question was asked but nothing was stored, so the answer was lost.
    if not status or not tool_identifier:
        _set_pending_tool_status(status, tool_identifier)
        if not status:
            return {"response": "Should the tool status be ACTIVE or NOTACTIVE?"}
        return {
            "response": "Which tool (item number) should I change the status of? "
                        "Reply with the item number, or CANCEL."
        }

    PENDING_ACTIONS.pop("tool_status", None)
    payload = {"itemnum": tool_identifier, "status": status}
    try:
        result = _run_mcp_tool("change_tool_status", payload)
    except Exception as error:
        return {"response": f"Tool status update failed: {error}"}
    _audit(message, {"tool": "change_tool_status", "arguments": payload}, result)
    return {"response": str(result)}


def handle_pending_tool_status(message):
    """Complete a half-specified tool-status request from the user's next reply.

    Returns a response dict, or None when the reply is unrelated (in which case
    the pending request is dropped so normal question handling continues).
    """

    pending = PENDING_ACTIONS.get("tool_status")
    if not pending:
        return None
    if time.monotonic() - pending.get("ts", 0) > PENDING_ACTION_TTL_SECONDS:
        PENDING_ACTIONS.pop("tool_status", None)
        return None

    text = (message or "").strip()
    lowered = text.lower()

    if lowered in _CANCEL_WORDS:
        PENDING_ACTIONS.pop("tool_status", None)
        return {"response": "Cancelled the tool status change."}

    if lowered in _ALL_TOOLS_WORDS:
        # The old flow asked "Confirm changing ALL tools... Reply YES" and
        # then sent the word "YES" to Maximo as an item number.
        return {
            "response": "Changing every tool at once is not supported. "
                        "Please give a specific tool item number, or CANCEL."
        }

    status = pending.get("status")
    tool = pending.get("tool")

    if not status:
        status = target_tool_status(text)
        if not status:
            PENDING_ACTIONS.pop("tool_status", None)
            return None
    elif not tool:
        looks_like_id = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", text)
        if (
            not looks_like_id
            or lowered in MAXIMO_NON_IDENTIFIER_WORDS
            or lowered == "yes"
        ):
            PENDING_ACTIONS.pop("tool_status", None)
            return None
        tool = text

    if not tool:
        pending["status"] = status
        return {
            "response": "Which tool (item number) should I change the status of? "
                        "Reply with the item number, or CANCEL."
        }

    # A bare reply is ambiguous, so confirm before writing.
    PENDING_ACTIONS.pop("tool_status", None)
    plan = {
        "tool": "change_tool_status",
        "arguments": {"itemnum": tool, "status": status}
    }
    _set_pending_plan(plan, f"change tool {tool} status to {status}")
    return {"response": action_confirmation(plan)}

def handle_pending_tool_lookup(message):
    pending = PENDING_TOOL_LOOKUP.get("latest")
    if not pending:
        return None

    text = (message or "").strip().lower()
    matches = pending["matches"]

    if text in ("both", "all"):
        PENDING_TOOL_LOOKUP.pop("latest", None)
        return "\n\n".join(
            build_tool_inventory_list([tool], detailed=True)
            for tool in matches
        )

    if text.isdigit():
        index = int(text) - 1
        if 0 <= index < len(matches):
            PENDING_TOOL_LOOKUP.pop("latest", None)
            return build_tool_inventory_list([matches[index]], detailed=True)
    return None


@router.get("/download/tool/{tool_name}")
def download_tool(tool_name: str, identifier: str | None = None):
    return download(tool_name, identifier=identifier)


@router.get("/download/maximo/{object_name}")
def download_maximo_object_route(
    object_name: str,
    where_field: str | None = None,
    identifier: str | None = None,
    where: str | None = None
):
    return download_maximo_object(
        object_name,
        where_field,
        identifier,
        where
    )

@router.post("/new-chat")
def new_chat():

    reset_chat_state(clear_knowledge=False)
    return {"success": True}


@router.post("/mcp/tool/status")
async def change_tool_status(request: dict):
    return await mcp_client.call_tool(
        "change_tool_status",
        request
    )


@router.post("/upload")
async def upload_file(
    file: UploadFile = File(...),
    replace_session: bool = True
):

    return await save_uploaded_file(file, replace_session)


@router.post("/mcp/workorder/status")
async def change_status(request: dict):

    return await mcp_client.call_tool(
        "change_work_order_status",
        request
    )


@router.post("/mcp/workorder/create")
async def create_workorder(request: dict):

    return await mcp_client.call_tool(
        "create_work_order",
        request
    )


@router.post("/mcp/workorder/worklog")
async def add_worklog(request: dict):

    return await mcp_client.call_tool(
        "add_work_log",
        request
    )


@router.get("/mcp/status")
async def mcp_status():
    if hasattr(mcp_client, "status"):
        if hasattr(mcp_client, "_discover_remote_tools"):
            await mcp_client._discover_remote_tools()
        return mcp_client.status()
    tools = (await mcp_client.list_tools()).tools
    ibm = [t.name for t in tools if (t.description or "").startswith("[IBM Maximo MCP]")]
    return {
        "provider": "gateway",
        "remote_url": MAXIMO_MCP_URL or None,
        "local_mcp_on_hold": False,
        "remote_tools": ibm,
        "gateway_tool_count": len(tools),
        "gateway_tools": sorted(t.name for t in tools),
    }


@router.get("/mcp/schema/{api}")
async def mcp_schema(api: str):
    if hasattr(mcp_client, "get_schema_with_overlay"):
        try:
            return await mcp_client.get_schema_with_overlay(api)
        except Exception as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
    # Gateway mode: ask IBM's apischema tool through the gateway.
    try:
        schema = _parse_schema_result(api, await mcp_client.call_tool("apischema", {"api": api.lower()}))
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    properties = schema.get("properties", {})
    return {
        "api": api.lower(),
        "remote_mcp_available": True,
        "remote_attribute_count": len(properties),
        "required": schema.get("required", []),
        "attributes": {name: {"source": "remote_mcp", "schema": prop} for name, prop in properties.items()},
    }


@router.post("/rebuild-rag")
def rebuild_rag():

    rebuild_session_index()
    return {"success": True}


@router.get("/knowledge/stats")
def knowledge_stats():

    return get_knowledge_statistics()


@router.get("/knowledge/explorer")
def knowledge_explorer():

    return {
        "context_id": core.ACTIVE_CONTEXT_ID,
        "records": get_knowledge_explorer()
    }


def is_general_question(question):
    """Identify questions that should be answered without uploaded-file context."""

    text = (question or "").strip().lower()
    if not text:
        return False

    if question_references_tabular_column(question):
        return False

    file_keywords = [
        "file", "uploaded", "document", "pdf", "excel", "spreadsheet",
        "csv", "work order", "status", "site", "contract", "maximo",
        "annual leave", "medical leave", "sick leave", "allowance",
        "salary", "wages", "compensation", "remuneration", "benefits",
        "entitlement", "approval", "approved", "item", "description",
        "commodity group", "rotating", "kit", "condition", "asset", "location",
        "loop location", "parent", "rotating item", "m&te", "linear",
        "calibration", "scheduled start", "priority", "is dynamic",
        "dynamic job plan", "qualifications required", "this file",
        "uploaded file", "read this"
    ]

    if any(keyword in text for keyword in file_keywords):
        return False

    return bool(re.search(
        r"\b(what|who|when|where|why|how|which|define|explain|compare|tell me about)\b",
        text
    ))


def maximo_work_order_number(question):
    """Return an explicitly named work-order identifier, including alphabetic IDs."""

    match = re.search(
        r"\b(?:work\s*order|wo)\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        question,
        re.IGNORECASE
    )
    if not match:
        return None

    identifier = match.group(1).strip()

    # IDs can be alphabetic (e.g. "work order ABC"), but generic query words
    # such as "status" or "details" must not be treated as record identifiers.
    if identifier.casefold() in MAXIMO_NON_IDENTIFIER_WORDS:
        return None

    # Alphabetic IDs are written as codes ("work order ABC"); a lowercase word
    # without digits ("work order trend", "wo backlog") is part of the sentence.
    if not re.search(r"\d", identifier) and not identifier.isupper():
        return None

    return identifier

_AGENT_COMMAND_PREFIX = (
    r"^\s*(?:(?:please|kindly|can\s+you|could\s+you|would\s+you|"
    r"i\s+(?:want|need|would\s+like)\s+to|let'?s)\s+)*"
)
_AGENT_VERBS = (
    r"(?:"
    r"create|"
    r"open|"
    r"update|"
    r"change|"
    r"set|"
    r"close|"
    r"complete|"
    r"cancel|"
    r"assign|"
    r"add|"
    r"approve|"
    r"reject|"
    r"route|"
    r"accept|"
    r"send\s+back"
    r")\b"
)
_AGENT_TARGETS = _AGENT_TARGETS = (
    r"\b(?:"
    r"work\s*orders?|"
    r"wos?|"

    r"assets?|"

    r"contracts?|"

    r"tools?|"

    r"pms?|"

    r"srs?|"
    r"service\s+requests?|"

    r"prs?|"
    r"purchase\s+requisitions?|"

    r"pos?|"
    r"purchase\s+orders?"
    r")\b"
)


# "create a new asset called X", "add tool X", "new pm ...", "make a contract ..."
_AGENT_CREATE_REQUEST = (
    _AGENT_COMMAND_PREFIX +
    r"(?:(?:create|add|make)\s+(?:an?\s+)?(?:new\s+)?|new\s+)"
    r"(?:asset|tool|contract|pm|preventive\s+maintenance)\b"
)

# Field-technician actuals: "report 2 hours for WILSON on WO 1001", "WILSON worked 3h on
# work order 1001", "used 2 of item 0-0001 on wo 1001", "meter reading 1234 on asset
# 11430", "complete WO 1001 with problem LEAK cause WORN remedy REPLACE".
_AGENT_FIELD_TECH = (
    _AGENT_COMMAND_PREFIX
    + r"(?:(?:report|log|book|record|add|charge|enter|issue|use|used|consumed|update|complete|finish)\b.*"
      r"(?:\b\d+(?:\.\d+)?\s*(?:h|hrs?|hours?)\b|\bmeter\b|\breading\b|\bproblem\b|\bitem\b"
      r"|\b\d+(?:\.\d+)?\s*(?:x|pcs?|units?|of)\s)"
      r"|[a-z][\w.-]*\s+(?:worked|spent)\s+\d)"
    # "meter reading 1234 on asset 11430", "asset 11430 TEMP meter is 55" (no verb first)
    + r"|^(?=.*\bmeter\b)(?=.*\basset\b).*\b(?:reading|is|to|=|reads?)\s*-?\d"
)
_QUESTION_START = r"^\s*(?:how|what|which|show|list|when|who|why|is|are|does|do|did|can\s+i\s+see)\b"

_AGENT_FAULT_REQUEST = (
    _AGENT_COMMAND_PREFIX +
    r"(?:report|log|submit|raise|file|open)\s+(?:a\s+|an\s+)?"
    r"(?:fault|issue|incident|problem|service\s+request|sr)\b"
)


def agent_action_requested(question):
    """True only for an imperative request to change a work order / work log.

    The old check fired on any message containing "open work order" or any of
    create/update/change/set/close/complete/cancel/assign/add, so read-only
    questions ("how many open work orders are there?") were turned into
    write-approval prompts.
    """

    text = (question or "").lower()

    # Tool status changes have their own dedicated flow.
    if tool_status_update_request(question):
        return False

    is_command = bool(re.search(_AGENT_COMMAND_PREFIX + _AGENT_VERBS, text))
    has_target = bool(re.search(_AGENT_TARGETS, text))
    is_create = bool(re.search(_AGENT_CREATE_REQUEST, text))
    is_fault = bool(re.search(_AGENT_FAULT_REQUEST, text))
    is_field_tech = bool(re.search(_AGENT_FIELD_TECH, text)) and not re.search(_QUESTION_START, text)
    result = (is_command and has_target) or is_create or is_fault or is_field_tech

    print(f"[AGENT CHECK] command={is_command} target={has_target} -> {result}")
    return result


def maximo_asset_number(question):
    """Return an asset number when the question explicitly contains one."""

    match = re.search(
        r"\basset\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        question,
        re.IGNORECASE
    )
    if match and re.search(r"\d", match.group(1)):
        return match.group(1)
    return None


def maximo_pm_number(question):
    """Return a PM number when the question explicitly contains one."""

    # "master pm 123" is a master PM, not a plain PM.
    if re.search(r"\bmaster\s+pm", question, re.IGNORECASE):
        return None

    # (?![A-Za-z]) stops "pm" matching the start of "pms"/"pmnum", and the
    # digit requirement (same as work orders/assets) stops "pm status" -> "status".
    match = re.search(
        r"\bpm(?![A-Za-z])\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
        question,
        re.IGNORECASE
    )

    if match and re.search(r"\d", match.group(1)):
        return match.group(1)

    return None

def location_details_requested(question):

    return bool(
        re.search(
            r"\b(location|locations)\b",
            question,
            re.IGNORECASE
        )
    )


def get_description_search_answer(
    object_name,
    search_term
):

    # Sanitize the term before interpolating it into the where clause.
    safe_term = re.sub(r"[^A-Za-z0-9_ .-]", " ", search_term or "").strip()

    where = f'description="%{safe_term}%"'

    return get_object(
        object_name,
        page_size=20,
        where=where
    )


_LOCATION_NAME_FILLER = {
    "me", "us", "my", "our", "the", "a", "an", "all", "any", "this", "that",
    "its", "their", "each", "every", "which", "current", "of", "for", "to"
}


def _clean_location_name(value):
    """Drop conversational filler so "the"/"me" are never treated as a name."""

    words = (value or "").split()
    while words and words[0].casefold() in _LOCATION_NAME_FILLER:
        words.pop(0)
    while words and words[-1].casefold() in _LOCATION_NAME_FILLER:
        words.pop()
    return " ".join(words) or None


def maximo_location_search_term(question):

    patterns = (
        r"\btell\s+me\s+about\s+(.+?)\s+location\b",
        r"\bwhat\s+is\s+(.+?)\s+location\b",
        r"\bshow\s+(?:me\s+)?(.+?)\s+location\b",
        r"\bfind\s+(.+?)\s+location\b",
    )

    for pattern in patterns:
        match = re.search(
            pattern,
            question,
            re.IGNORECASE
        )

        if match:
            name = _clean_location_name(match.group(1))
            if name:
                return name

    return None


_FILTERABLE_NOUN_RE = re.compile(
    r"\b(?:tools?|assets?|work\s*orders?|wos?|pms?|preventive\s+maintenance|"
    r"service\s+requests?|srs?|purchase\s+(?:orders?|requisitions?)|pos?|prs?|"
    r"inventory|items?)\b",
    re.IGNORECASE,
)


def maximo_filtered_collection_request(question):
    """True for "<things> at site X / location Y" style list requests.

    Such a question is a FILTER on a collection. It must not be read as a
    lookup of one location record: "work orders at location BR100" used to
    become a lookup of location BR100, and "show tools in location CENTRAL
    site BEDFORD" a lookup of a location named "tools in".
    (Deliberately does not call maximo_collection_query: that function calls
    maximo_reference, so doing so here would recurse.)
    """
    text = question or ""
    if not _FILTERABLE_NOUN_RE.search(text):
        return False
    return bool(maximo_site_id(text) or maximo_location_code(text))


def maximo_reference(question):
    """
    Return the Maximo object type and identifier
    explicitly named by a query.
    """

    # Work Orders
    wonum = maximo_work_order_number(question)

    if wonum:
        print(f"[WO DETECTED] {wonum}")
        return "work_order", wonum

    # Assets
    assetnum = maximo_asset_number(question)

    if assetnum:
        print(f"[ASSET DETECTED] {assetnum}")
        return "asset", assetnum

    # PM
    pmnum = maximo_pm_number(question)

    if pmnum:
        print(f"[PM DETECTED] {pmnum}")
        return "pm", pmnum

    filtered_collection = maximo_filtered_collection_request(question)

    # Locations by description
    location_name = None if filtered_collection else maximo_location_name(question)

    if location_name:
        print(f"[LOCATION DETECTED] {location_name}")
        return "location", location_name

    # Generic reference APIs
    for resource, config in MAXIMO_REFERENCE_APIS.items():

        match = re.search(
            config["pattern"],
            question,
            re.IGNORECASE
        )

        if not match:
            continue

        # "<things> at location X" is a filter, not a location lookup.
        if resource == "location" and filtered_collection:
            continue

        identifier = (
            match.group(1) or ""
        ).strip()

        if not identifier:
            continue

        if (
            identifier.lower()
            in MAXIMO_NON_IDENTIFIER_WORDS
        ):
            continue

        print(
            f"[REFERENCE DETECTED] "
            f"{resource} -> {identifier}"
        )

        return resource, identifier

    return None, None

def maximo_kpi_reference(question):

    text = (question or "").strip()

    # Remove common filler words
    text = re.sub(
        r"\b(get|show|tell|me|about|detail|details|information|info)\b",
        " ",
        text,
        flags=re.IGNORECASE
    )

    text = re.sub(r"\s+", " ", text).strip()

    # Matches: KPI09, KPI9, KPI-9
    match = re.search(
        r"\b(kpi[-]?\d+)\b",
        text,
        re.IGNORECASE
    )

    if match:
        return match.group(1)

    # Matches: KPI 9, KPI 12
    match = re.search(
        r"\bkpi\s+(\d+)\b",
        text,
        re.IGNORECASE
    )

    if match:
        return f"KPI-{match.group(1)}"

    # Matches: KPI backlog, KPI rework
    match = re.search(
        r"\bkpi\s+(?!templates?\b)(?!history\b)(.+?)\s*$",
        text,
        re.IGNORECASE
    )

    if not match:
        return None

    kpi_name = match.group(1).strip()

    blacklist = {
        "list",
        "all",
        "records",
        "details",
        "detail",
        "information",
        "info",
        "template",
        "templates",
        "history"
    }

    if kpi_name.lower() in blacklist:
        return None

    return kpi_name


def maximo_download_identifier(question, tool_name):
    """Extract a validated Maximo identifier relevant to one export tool."""

    if tool_name == "download_work_orders":
        return maximo_work_order_number(question)
    if tool_name == "download_assets":
        return maximo_asset_number(question)
    if tool_name == "download_item_list":
        resource, identifier = maximo_reference(question)
        if resource == "item":
            return identifier
    return None


def maximo_object_query(question):
    """Parse an explicit API object and field=value lookup from chat text."""

    match = re.search(
        r"\b(MXAPI[A-Z0-9_]+)\s+([A-Za-z][A-Za-z0-9_]*)\s*=\s*([A-Za-z0-9._-]+)",
        question,
        re.IGNORECASE
    )
    if match:
        return match.group(1).upper(), match.group(2), match.group(3)
    return None


def maximo_tool_search_term(question):
    """Extract a specific tool name/keyword from a natural-language tool lookup."""

    text = (question or "").strip()
    if not text:
        return None

    patterns = (
        r"\b(?:details?|information|info)\s+(?:on|about)\s+(?:the\s+)?(.+?)\s+tools?\b",
        r"\b(?:tell\s+me\s+about|what\s+is|what\s+about)\s+(?:the\s+)?(.+?)\s+tools?\b",
        r"\b(?:find|show(?:\s+me)?|get|search\s+for|list)\s+(?:the\s+)?(.+?)\s+tools?\b",
        r"\btools?\s+(?:named|called)\s+(.+?)(?:\s+(?:in|at|for)\b.*)?$",
    )

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            term = match.group(1).strip(" \"'.,:;?-\t")
            # Drop conversational filler ("get me punch tool details" -> "punch").
            filler = {
                "me", "us", "my", "our", "all", "any", "the", "a", "an",
                "details", "detail", "info", "information", "about", "on",
                "of", "for", "please", "give", "tell", "show", "get"
            }
            words = term.split()
            while words and words[0].casefold() in filler:
                words.pop(0)
            while words and words[-1].casefold() in filler:
                words.pop()
            term = " ".join(words)
            if term:
                return term


    return None


def maximo_location_name(question):

    patterns = (
        r"\btell\s+me\s+about\s+(.+?)\s+location\b",
        r"\bwhat\s+is\s+(.+?)\s+location\b",
        r"\bshow\s+(?:me\s+)?(.+?)\s+location\b",
        r"\bfind\s+(.+?)\s+location\b",
        r"\bdetails?\s+(?:on|about)\s+(.+?)\s+location\b",
    )

    for pattern in patterns:
        match = re.search(
            pattern,
            question,
            re.IGNORECASE
        )

        if match:
            name = _clean_location_name(match.group(1))
            if name:
                return name

    return None


def maximo_collection_query(question):
    """Return a Maximo object structure for an explicit list/search request."""

    q = question.lower()

    if "tool" in q or "tools" in q:
        return "MXAPITOOLINV"

    if "asset" in q or "assets" in q:
        return "MXAPIASSET"

    if "work order" in q or "wo" in q:
        return "MXAPIWO"


    if parent_asset_requested(question):
     return None

    if child_asset_requested(question):
     return None


    resource, identifier = maximo_reference(question)

    if resource:
        return None 
    
    pmnum = maximo_pm_number(question)

    if pmnum:
            return None

    if maximo_kpi_reference(question):
        return None

    tool_search_term = maximo_tool_search_term(question)
    tool_inventory_question = re.search(
        r"\btools\b|\btool\s+(?:inventory|records|list|catalog)\b|\bhow many tools\b",
        question,
        re.IGNORECASE
    )
    collection_intent = re.search(
        r"\b(show|list|find|get|search|display|count|total|how many|number of|summarize|summary|overview|describe)\b",
        question,
        re.IGNORECASE
    )
    # Explicit API object query:
    #   "list MXAPIPM"
    #   "show MXAPIACTION"
    #   "count MXAPIASSET"
    #   "MXAPIPM records"
    explicit_object = re.search(
        r"\b(MXAPI[A-Z0-9_]+)\b",
        question or "",
        re.IGNORECASE
    )
    if explicit_object:
        explicit_name = explicit_object.group(1).upper()
        if explicit_name in MAXIMO_OBJECTS:
            return explicit_name

    if not tool_inventory_question and not collection_intent and not tool_search_term:
        return None

    # maximo_reference() already returned above when it found a reference, so
    # it must not be re-evaluated (10 regex scans) on every loop iteration.
    for pattern, object_name in MAXIMO_COLLECTION_APIS.items():
        if re.search(pattern, question, re.IGNORECASE):
            return object_name

    # Dynamic discovery
    dynamic_object = find_maximo_object_from_text(question)

    if dynamic_object:
        print(
            f"[Dynamic Object Detection] "
            f"Question='{question}' "
            f"-> {dynamic_object}"
        )
        return dynamic_object

    print(
        f"[Dynamic Object Detection] "
        f"No object found for: {question}"
    )

    return None


def maximo_download_tool_requested(question):
    """Select a registered CSV export for an explicit download request."""

    text = (question or "").lower()
    if not re.search(r"\b(download|export|save)\b", text):
        return None

    list_request = bool(re.search(r"\b(list|all|records|as\s+csv)\b", text))
    resources = (
        ("download_work_orders", r"\bwork\s*orders?\b|\bwos?\b"),
        ("download_assets", r"\bassets?\b"),
        ("download_item_list", r"\bitems?\b")
    )
    for tool_name, pattern in resources:
        match = re.search(pattern, text)
        if match and (
            list_request
            or match.group(0).endswith("s")
            or maximo_download_identifier(text, tool_name)
        ):
            return tool_name
    return None


def maximo_contract_type(question):
    """Detect the Maximo contract type requested by the user."""

    text = (question or "").lower()

    patterns = [
        # Purchase Contract
        (r"\bpurchase\s+contracts?\b", "PURCHASE"),

        # Lease / Rental Contract
        # Maximo stores both lease and rental as LEASE
        (r"\blease\s*/\s*rental\s+contracts?\b", "LEASE"),
        (r"\blease\s+contracts?\b", "LEASE"),
        (r"\brental\s+contracts?\b", "LEASE"),
        (r"\brental\s+agreements?\b", "LEASE"),

        # Labor Contract
        # User may call it "labor rate", but Maximo stores it as LABOR
        (r"\blabor\s+rate\s+contracts?\b", "LABOR"),
        (r"\blabor\s+contracts?\b", "LABOR"),
        (r"\blabor\s+rate\b", "LABOR"),

        # Master Contract
        (r"\bmaster\s+contracts?\b", "MASTER"),

        # Warranty Contract
        (r"\bwarranty\s+contracts?\b", "WARRANTY"),
    ]

    for pattern, contract_type in patterns:
        if re.search(pattern, text, re.IGNORECASE):
            return contract_type

    return None


def maximo_contract_type_list_requested(question):
    """Detect requests asking for the available Maximo contract types."""

    text = (question or "").lower()

    patterns = (
        r"\b(?:list(?:\s+down)?|show|display|give(?:\s+me)?|what\s+are)\b"
        r".{0,30}\bcontract\s+types?\b",

        r"\bcontract\s+types?\b.{0,30}"
        r"\b(?:list|show|display|give|available|are)\b",

        r"\b(?:list|show|display)\b.{0,30}"
        r"\btypes?\b.{0,20}\bcontracts?\b",
    )

    return any(
        re.search(pattern, text, re.IGNORECASE)
        for pattern in patterns
    )


def maximo_download_object_requested(question):
    """Resolve a downloadable Maximo object from its API or natural-language name."""

    text = question or ""
    explicit_object = re.search(r"\b(MXAPI[A-Z0-9_]+)\b", text, re.IGNORECASE)
    if explicit_object:
        object_name = explicit_object.group(1).upper()
        return object_name if object_name in MAXIMO_OBJECTS else None

    for pattern, object_name in MAXIMO_COLLECTION_APIS.items():
        if re.search(pattern, text, re.IGNORECASE) and object_name in MAXIMO_OBJECTS:
            return object_name

    for title, object_name in sorted(
        MAXIMO_OBJECT_TITLES.items(),
        key=lambda entry: len(entry[0]),
        reverse=True
    ):
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(title)}(?![A-Za-z0-9])", text, re.IGNORECASE):
            return object_name

    # Dynamic object support
    dynamic_object = find_maximo_object_from_text(text)

    if dynamic_object:
        print(
            f"[DOWNLOAD DYNAMIC OBJECT] "
            f"{dynamic_object}"
        )
        return dynamic_object

    resource, _ = maximo_reference(text)
    object_name = MAXIMO_RESOURCE_OBJECTS.get(resource)
    if object_name in MAXIMO_OBJECTS:
        return object_name

    compact_text = re.sub(r"[^a-z0-9]", "", text.lower())
    for candidate in sorted(MAXIMO_OBJECTS, key=len, reverse=True):
        stem = candidate.removeprefix("MXAPI").lower()
        if len(stem) >= 4 and stem in compact_text:
            return candidate
    return None


def maximo_download_filter(question, object_name):
    """Build a safe identifier/type/site filter when the request names a specific export."""

    object_query = maximo_object_query(question)
    if object_query and object_query[0] == object_name:
        return object_query[1], object_query[2]

    resource, identifier = maximo_reference(question)
    resource_filters = {
        "work_order": ("MXAPIWO", "wonum"),
        "asset": ("MXAPIASSET", "assetnum"),
        "contract": ("MXAPICONTRACT", "contractnum"),
        "tool": ("MXAPITOOLINV", "itemnum"),
        "item": ("MXAPIITEM", "itemnum"),
        "purchase order": ("MXAPIPO", "ponum"),
        "location": ("MXAPILOCATIONS", "location"),
        "person": ("MXAPIPERSON", "personid"),
        "pm": ("MXAPIPM", "pmnum"),
        "master pm": ("MXAPIMASTERPM", "pmnum"),
    }
    resource_filter = resource_filters.get(resource)
    if resource_filter and resource_filter[0] == object_name:
        return resource_filter[1], identifier

    # Work-order exports: reuse the chat where-builder so status, pending,
    # priority, site and location filters all combine, e.g.
    # "download priority 1 work orders in BEDFORD".
    if object_name == "MXAPIWO":
        wo_where = maximo_collection_where(question, object_name)
        if wo_where:
            return "__where__", wo_where

    # Asset exports filtered by status
    if object_name == "MXAPIASSET":

        q = question.lower()

        asset_statuses = {
            "operating": "OPERATING",
            "not ready": "NOT READY",
            "decommissioned": "DECOMMISSIONED",
            "inactive": "INACTIVE"
        }

        for phrase, status in asset_statuses.items():
            if phrase in q:
                return "__where__", f'status="{status}"'

        status_match = re.search(
            r"status\s+(.+)",
            question,
            re.IGNORECASE
        )

        if status_match:
            status = status_match.group(1).strip().upper()

            return "__where__", f'status="{status}"'

    # Location-filtered exports, e.g. "download assets in location KL01".
    # (A reference like "location KL01" resolves to the location resource above,
    # which does not match the asset/work-order object being exported.)
    if object_name in MAXIMO_LOCATION_FILTERABLE_OBJECTS:
        location_code = maximo_location_code(question)
        if location_code:
            return "location", location_code.upper()

    # Contract exports can be filtered by the requested Maximo contract type.
    if object_name == "MXAPICONTRACT":
        contract_type = maximo_contract_type(question)
        if contract_type:
            return "contracttype", contract_type

    # Collection exports filtered by site, e.g.:
    # "download/export assets for site SHENZEN".
    site_id = maximo_site_id(question)
    if site_id and object_name in MAXIMO_SITE_FILTERABLE_OBJECTS:
        return "siteid", site_id

    # ---------------------------------------------------------
    # PO STATUS FILTER
    # ---------------------------------------------------------
    if object_name == "MXAPIPO":

        q = question.lower()

        if "waiting for approval" in q:
            return "__where__", 'status="WAPPR"'

        if "approved" in q:
            return "__where__", 'status="APPR"'

        if "closed" in q:
            return "__where__", 'status="CLOSE"'


    # ---------------------------------------------------------
    # PR STATUS FILTER
    # ---------------------------------------------------------
    if object_name == "MXAPIPR":

        q = question.lower()

        if "waiting for approval" in q:
            return "__where__", 'status="WAPPR"'

        if "approved" in q:
            return "__where__", 'status="APPR"'

        if "closed" in q:
            return "__where__", 'status="CLOSE"'

        

    return None, None


def maximo_download_needs_location(question, object_name, where_field):
    """True when the user wants a per-location export but gave no location code."""

    if where_field or object_name not in MAXIMO_LOCATION_FILTERABLE_OBJECTS:
        return False
    return bool(re.search(
        r"\b(?:by|per|based\s+on|for|in|at|of)\s+(?:the\s+|each\s+|a\s+|specific\s+)?locations?\b"
        r"|\blocation[\s-]*(?:wise|based)\b",
        question or "",
        re.IGNORECASE
    ))


def maximo_download_tool_url(question, tool_name, identifier=None):
    """Build the internal download route, including a specific record identifier."""

    url = f"/download/tool/{tool_name}"
    identifier = identifier or maximo_download_identifier(question, tool_name)
    if identifier:
        return f"{url}?identifier={quote(identifier, safe='')}"
    return url


def resolve_maximo_download_request(question, history=None):
    """Resolve a catalogued download target from the request or recent chat turns."""

    if not re.search(
        r"\b(download|export|save)\b",
        question or "",
        re.IGNORECASE
    ):
        return None, None, None

    object_name = maximo_download_object_requested(question)

    if object_name:

        where_field, identifier = maximo_download_filter(
            question,
            object_name
        )

        # BEDFORD shortcut
        site_id = maximo_site_id(question)
        print("SITE ID DETECTED:", site_id)

        if (
            object_name in MAXIMO_SITE_FILTERABLE_OBJECTS
            and site_id
            and where_field is None
        ):
            where_field = "siteid"
            identifier = site_id

        print("DOWNLOAD OBJECT:", object_name)
        print("WHERE FIELD:", where_field)
        print("IDENTIFIER:", identifier)

        return object_name, where_field, identifier

    for entry in reversed(history or []):

        if not isinstance(entry, dict):
            continue

        context = " ".join(
            str(entry.get(key) or "")
            for key in ("content", "user", "assistant")
        )

        object_name = maximo_download_object_requested(context)

        if object_name:

            where_field, identifier = maximo_download_filter(
                context,
                object_name
            )

            return object_name, where_field, identifier

    return None, None, None


def maximo_download_url(
    object_name,
    where_field=None,
    identifier=None,
    where=None
):
    url = f"/download/maximo/{quote(object_name, safe='')}"

    params = []

    if where_field == "__where__" and identifier:
        where = identifier
        where_field = identifier = None

    if where_field and identifier:
        params.append(
            f"where_field={quote(where_field, safe='')}"
        )
        params.append(
            f"identifier={quote(identifier, safe='')}"
        )

    if where:
        params.append(
            f"where={quote(where, safe='')}"
        )

    if params:
        return f"{url}?{'&'.join(params)}"

    return url


# Words that can follow "site" / precede "site" without being a site id.
SITE_NON_ID_WORDS = {
    "level", "wise", "based", "name", "names", "code", "codes", "list",
    "details", "location", "locations", "asset", "assets", "wo", "tool",
    "tools", "id", "ids", "only", "wide", "specific", "main", "same",
    "other", "another", "different", "one", "two", "both", "any", "our",
    "their", "your", "his", "her", "its", "work", "orders", "order",
}


def maximo_site_id(question):
    """Extract an explicitly supplied Maximo site ID from natural language.

    Supported examples:
      - site id = SHENZEN
      - siteid SHENZEN
      - site id: "SHENZEN"
      - site SHENZEN
      - at site SHENZEN
      - at SHENZEN 
      - in SHENZEN
    """
    text = (question or "").strip()
    if not text:
        return None

    ensure_known_sites()

    print("KNOWN_MAXIMO_SITES =", KNOWN_MAXIMO_SITES)
    print("QUESTION =", question)

    patterns = (
        r"\bsite\s*id\s*(?:is|=|:)?\s*['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\bsiteid\s*(?:is|=|:)?\s*['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\bsite\s*(?:is|=|:)\s*['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\b(?:at|in|for|from|on|of|under|within)\s+(?:the\s+)?site\s+['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\b(?:at|in|for|from|on|of|under|within)\s+['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?\s+site\b",
        # bare "site BEDFORD" (lowest priority explicit form)
        r"\bsite\s+['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
    )

    # Explicit "site X" phrasing wins; the hard-coded list is only a fallback.
    # (Previously an unordered set was scanned first, so a name such as
    # "Denver" anywhere in the text overrode "site id = SHENZEN".)
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            candidate = match.group(1)
            # "in the site" / "at this site" are not site ids.
            if candidate.lower() in MAXIMO_NON_IDENTIFIER_WORDS:
                continue
            if candidate.lower() in SITE_NON_ID_WORDS:
                continue
            return candidate.upper()

    text_upper = text.upper()
    for site in KNOWN_MAXIMO_SITES:
        if re.search(rf"\b{re.escape(site)}\b", text_upper):
            print("SITE MATCH =", site)
            return site

    return None


def work_order_status_from_question(question):
    """Map natural-language work order states to a Maximo where clause.

    Returns (operator, status_code) or None. Word boundaries are used so that
    e.g. "waiting for approval" is WAPPR (not APPR) and "company" is not COMP.
    """

    text = (question or "").lower()

    # Order matters: WAPPR must be tested before APPR.
    status_patterns = (
        ("WAPPR", r"\bwappr\b|\b(?:waiting|awaiting|pending)\s+(?:for\s+)?approval\b"),
        ("WMATL", r"\bwmatl\b|\b(?:waiting|awaiting)\s+(?:for\s+|on\s+)?(?:materials?|parts)\b"),
        ("WSCH", r"\bwsch\b|\b(?:waiting|awaiting)\s+(?:to\s+be\s+|for\s+)?schedul"),
        ("APPR", r"\bappr\b|\bapproved\b"),
        ("INPRG", r"\binprg\b|\bin[\s-]?progress\b"),
        ("COMP", r"\bcomp\b|\bcompleted?\b"),
        ("CLOSE", r"\bclose\b|\bclosed\b"),
        ("CAN", r"\bcancell?ed\b"),
    )

    for code, pattern in status_patterns:
        match = re.search(pattern, text)
        if match:
            negated = bool(re.search(
                r"\b(?:not|isn'?t|aren'?t|non)[\s-]+(?:yet\s+)?$",
                text[:match.start()]
            ))
            return ("!=" if negated else "="), code

    return None


PENDING_WO_EXCLUDED_STATUSES = ("COMP", "CLOSE", "CAN")


def work_order_pending_requested(question):
    """True when the user asks for 'pending' work orders (not yet completed)."""

    return bool(re.search(r"\bpending\b", question or "", re.IGNORECASE))


def work_order_pending_where():
    """Pending = every status except COMP, CLOSE and CAN."""

    return " and ".join(
        f'status!="{code}"' for code in PENDING_WO_EXCLUDED_STATUSES
    )


OPEN_SR_WHERE = 'status!="RESOLVED" and status!="CLOSED" and status!="CANCELLED"'
STATE_FILTERABLE_OBJECTS = {"MXAPIASSET", "MXAPILOCATIONS", "MXAPIPM", "MXAPIITEM", "MXAPIPERSON", "MXAPICONTRACT"}


def work_order_filter_spec(question):
    """(spec, warnings) for a work-order question, using the router's site/location detectors."""
    return wo_filters.parse(question, site=maximo_site_id(question), location=maximo_location_code(question))


def maximo_collection_where(question, object_name):
    """Build safe OSLC filters for supported Maximo collection queries."""

    if object_name == "MXAPIWO":
        return wo_filters.where(work_order_filter_spec(question)[0])

    filters = []

    # ---------------------------------------------------------
    # SITE FILTER
    # ---------------------------------------------------------
    # Site filters apply only to Maximo objects that expose siteid.
    site_id = maximo_site_id(question)

    print("SITE ID DETECTED:", site_id)
    print("OBJECT:", object_name)


    if site_id and object_name in MAXIMO_SITE_FILTERABLE_OBJECTS:
        filters.append(f'siteid="{site_id}"')

    # ---------------------------------------------------------
    # CONTRACT TYPE FILTER
    # ---------------------------------------------------------
    if object_name == "MXAPICONTRACT":
        contract_type = maximo_contract_type(question)

        if contract_type:
            filters.append(f'contracttype="{contract_type}"')

    # ---------------------------------------------------------
    # WORK ORDER PRIORITY FILTER
    # ---------------------------------------------------------
    if object_name == "MXAPIWO" and "priority" in (question or "").lower():

        question_text = (question or "").lower()

        # Prefer the numbers written right after the word "priority"
        # (e.g. "priority 2", "priority 1 and 2") so that unrelated numbers
        # such as "top 10" are not treated as priorities. Fall back to every
        # number in the question when no such phrase is found.
        scoped_match = re.search(
            r"\bpriorit(?:y|ies)\s*(?:is|are|=|:)?\s*"
            r"((?:\d+\s*(?:,|and|or|/)?\s*)+)",
            question_text
        )
        priority_source = scoped_match.group(1) if scoped_match else question_text

        priorities = [
            int(value)
            for value in re.findall(r"\b\d+\b", priority_source)
            if 1 <= int(value) <= 100
        ]

        unique_priorities = sorted(set(priorities))

        if len(unique_priorities) == 1:
            filters.append(
                f"wopriority={unique_priorities[0]}"
            )

        elif unique_priorities:
            filters.append(
                "wopriority in ["
                + ",".join(str(priority) for priority in unique_priorities)
                + "]"
            )

    # ---------------------------------------------------------
    # TOOL SEARCH FILTER
    # ---------------------------------------------------------
    # Example: "give me details on purge tool"
    # Searches both item number and description while preserving
    # site/location/status filters.
    if object_name == "MXAPITOOLINV":

     tool_search_term = maximo_tool_search_term(question)

     if tool_search_term:

        safe_term = re.sub(
            r"[^A-Za-z0-9_ .-]",
            " ",
            tool_search_term
        ).strip()

        if safe_term:

            # exact item number search first
            if " " not in safe_term and re.search(r"\d", safe_term):
                filters.append(f'itemnum="{safe_term}"')

            else:
                # do not apply description filter
                # let Python do fuzzy matching later
                print("TOOL DESCRIPTION SEARCH:", safe_term)
    # ---------------------------------------------------------
    # STATUS FILTER
    # ---------------------------------------------------------
    # Examples:
    #   status=ACTIVE
    #   status: ACTIVE
    #   with status OPERATING
    #   active only
    # Maximo status codes are uppercase, so values are upper-cased.
    status_match = re.search(
        r"\bstatus\s*(?:is|=|:)\s*['\"]?([A-Za-z0-9_-]+)['\"]?",
        question or "",
        re.IGNORECASE
    ) or re.search(
        r"\b(?:with|where|having)\s+status\s+['\"]?([A-Za-z0-9_-]+)['\"]?",
        question or "",
        re.IGNORECASE
    ) or re.search(
        r"\bstatus\s+(?!(?:of|in|at|on|for|with|to|from|as|report|summary|"
        r"breakdown|update|overview|change|not|is|are|by|per|grouped|according)\b)"
        r"['\"]?([A-Za-z0-9_-]+)['\"]?",
        question or "",
        re.IGNORECASE
    )

    question_lower = (question or "").lower()

    # One status filter at most. Word boundaries matter: "appr" must not match
    # inside "wappr" (that used to produce status="APPR" and status="WAPPR").
    status_filter = None
    if status_match and status_match.group(1).lower() not in ("open", "pending"):
        status_filter = f'status="{status_match.group(1).upper()}"'
    else:
        for status_code, aliases in STATUS_ALIASES.items():
            if any(re.search(rf"\b{re.escape(alias)}\b", question_lower) for alias in aliases):
                status_filter = f'status="{status_code}"'
                break

    if status_filter:
        filters.append(status_filter)

    elif object_name == "MXAPIWO" and work_order_status_from_question(question):
        operator, wo_status = work_order_status_from_question(question)
        filters.append(f'status{operator}"{wo_status}"')

    elif object_name == "MXAPIWO" and work_order_pending_requested(question):
        filters.append(work_order_pending_where())

    elif object_name == "MXAPIWO" and re.search(r"\bopen\b", question_lower):
        filters.append(OPEN_WO_WHERE)

    elif object_name == "MXAPISR" and re.search(r"\b(open|outstanding|unresolved)\b", question_lower):
        filters.append(OPEN_SR_WHERE)

    else:
        # Lifecycle states written in plain words ("operating assets",
        # "active PMs", "decommissioned assets"). "inactive" before "active".
        state_match = re.search(
            r"\b(inactive|active|operating|decommissioned|not\s+ready|broken)\b",
            question_lower,
        )
        if state_match and object_name in STATE_FILTERABLE_OBJECTS:
            filters.append(
                f'status="{re.sub(r"\s+", " ", state_match.group(1)).upper()}"'
            )

    # Work type and urgency words for work orders.
    if object_name == "MXAPIWO":
        if re.search(r"\bemergenc(?:y|ies)\b", question_lower):
            filters.append('worktype="EM"')
        elif re.search(r"\bcorrective\b", question_lower):
            filters.append('worktype="CM"')
        if not any(f.startswith("wopriority") for f in filters) and re.search(
            r"\b(?:high|highest|top|urgent|critical)[\s-]+priority\b", question_lower
        ):
            filters.append("wopriority=1")

    # "work orders for asset 11430", "PMs on asset 11430".
    if object_name in ("MXAPIWO", "MXAPIPM", "MXAPISR"):
        asset_match = re.search(
            r"\b(?:for|on|of|against)\s+asset\s*(?:number|no\.?|#)?\s*([A-Za-z0-9][A-Za-z0-9._-]*)",
            question or "", re.IGNORECASE,
        )
        if asset_match:
            filters.append(f'assetnum="{asset_match.group(1).upper()}"')

    # ---------------------------------------------------------
    # LOCATION FILTER
    # ---------------------------------------------------------
    # Examples:
    #   location=KL01
    #   at location KL01
    #   in location KL01
    #   for/of/under location KL01, "in KL01 location"
    location_code = maximo_location_code(question)
    if location_code and object_name in MAXIMO_LOCATION_WHERE_OBJECTS:
        # Maximo stores location codes in upper case.
        filters.append(f'location="{location_code.upper()}"')

    if object_name == "MXAPILOCATIONS":

        location_term = maximo_location_search_term(question)

        if location_term:
            # Strip characters that could break out of the quoted LIKE value.
            safe_location = re.sub(r"[^A-Za-z0-9_ .-]", " ", location_term).strip()
            if safe_location:
                filters.append(
                    f'description="%{safe_location.upper()}%"'
                )

    # ---------------------------------------------------------
    # FINAL WHERE CLAUSE
    # ---------------------------------------------------------
    return " and ".join(filters) if filters else None


def maximo_tool_where_candidates(question):
    """Where-clause variants for a tool name search (case + field fallbacks)."""

    base = maximo_collection_where(question, "MXAPITOOLINV")
    if not base:
        return [base]
    clause = re.search(r'(description|itemnum)="%([^"%]*)%"', base)
    if not clause:
        return [base]

    field, term = clause.group(1), clause.group(2)
    fields = [field, "itemnum" if field == "description" else "description"]
    variants = [term, term.upper(), term.title(), term.lower()]

    candidates = []
    for candidate_field in fields:
        for variant in variants:
            where = base.replace(
                clause.group(0), f'{candidate_field}="%{variant}%"'
            )
            if where not in candidates:
                candidates.append(where)
    return candidates


def maximo_tool_where(question):
    """Return the first tool filter that actually matches records in Maximo."""

    print("MAXIMO_TOOL_WHERE CALLED")
    print("QUESTION:", question)


    candidates = maximo_tool_where_candidates(question)
    if len(candidates) == 1:
        # Nothing to choose between: skip the probe call entirely.
        return candidates[0]
    for where in candidates:
        try:
            if get_object_count("MXAPITOOLINV", where=where) > 0:
                print(f"[TOOL SEARCH] matched with: {where}")
                if get_object_count("MXAPITOOLINV", where=where) > 0:
                 print("RETURNING WHERE:", where)
                 return where
        except (MaximoConfigurationError, requests.ConnectionError, requests.Timeout) as error:
            # Every remaining variant would fail the same way.
            print(f"[TOOL SEARCH] aborting variants: {type(error).__name__}")
            break
        except Exception as error:
            print(f"[TOOL SEARCH] {where} failed: {type(error).__name__}")
    print("[TOOL SEARCH] no variant matched")

    term = maximo_tool_search_term(question)

    if term:
        return None
    print("[TOOL SEARCH] no variant matched")
    print("RETURNING:", candidates[0])

    return candidates[0]


def maximo_collection_page_size(question, default=20):
    """Extract an explicit collection result limit without confusing priorities/IDs."""
    text = question or ""
    patterns = (
        r"\b(?:limit|show|return|give(?:\s+me)?)\s+(\d{1,3})\s+(?:records?|results?|items?|assets?|work\s*orders?|tools?|locations?|people|persons?|contracts?|purchase\s+orders?)\b",
        r"\b(?:first|top)\s+(\d{1,3})\s+(?:records?|results?|items?|assets?|work\s*orders?|tools?|locations?|people|persons?|contracts?|purchase\s+orders?)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return max(1, min(int(match.group(1)), 100))
    return default


def maximo_collection_order_by(question, object_name):
    """Translate natural-language sorting into a validated Maximo field expression."""
    text = question or ""
    aliases = MAXIMO_SELECT_ALIASES.get(object_name, {})
    if not aliases:
        return None

    direction = "asc"
    if re.search(r"\b(?:descending|desc)\b", text, re.IGNORECASE):
        direction = "desc"
    elif re.search(r"\b(?:ascending|asc)\b", text, re.IGNORECASE):
        direction = "asc"

    # Prefer explicit "order by/sorted by" wording.
    for field, field_aliases in aliases.items():
        for alias in sorted(field_aliases, key=len, reverse=True):
            if re.search(
                rf"\b(?:sorted|ordered|order|sort)\s+by\s+{re.escape(alias)}\b",
                text,
                re.IGNORECASE
            ):
                return f"{field} {direction}"
    return None


def tool_inventory_summary_requested(question):
    """Detect questions asking for aggregate tool-inventory statistics."""

    return bool(re.search(
        r"\b(summary|summarize|overview|how many|count|distribution|breakdown|"
        r"concentration|largest|most common|most tools|across locations?)\b",
        question,
        re.IGNORECASE
    ))


def maximo_named_entity_search(question):

    patterns = (
        r"\btell\s+me\s+about\s+(.+?)\s+(asset|tool|location|contract|item|person|pm|master pm)\b",
        r"\bwhat\s+is\s+(.+?)\s+(asset|tool|location|contract|item|person|pm|master pm)\b",
        r"\bshow\s+(?:me\s+)?(.+?)\s+(asset|tool|location|contract|item|person|pm|master pm)\b",
        r"\bfind\s+(.+?)\s+(asset|tool|location|contract|item|person|pm|master pm)\b",
        r"\bdetails?\s+(?:on|about)\s+(.+?)\s+(asset|tool|location|contract|item|person|pm|master pm)\b",
    )

    for pattern in patterns:
        match = re.search(
            pattern,
            question,
            re.IGNORECASE
        )

        if match:
            return (
                match.group(2).lower(),
                match.group(1).strip()
            )

    return None
def maintenance_focus_requested(question):
    text = (question or "").lower()

    return any(
        phrase in text
        for phrase in [
            "focus on today",
            "maintenance focus",
            "what should maintenance focus on",
            "what should we focus on",
            "recommend maintenance actions",
            "maintenance recommendations"
        ]
    )

def asset_360_requested(question):
    text = (question or "").lower()

    return any(
        phrase in text
        for phrase in [
            "asset 360",
            "asset overview",
            "asset summary",
            "asset profile",
            "show asset"
        ]
    )

def maintenance_dashboard_requested(question):
    text = (question or "").lower()

    return any(
        phrase in text
        for phrase in [
            "maintenance dashboard",
            "maintenance overview",
            "maintenance summary",
            "maintenance kpi",
            "dashboard"
        ]
    )


def maximo_collection_count_requested(question):
    """Detect questions that ask for a total number of Maximo records."""

    text = (question or "").strip().lower()

    return bool(re.search(
        r"\b("
        r"how\s+many|"
        r"count|"
        r"number\s+of|"
        r"total\s+(?:number\s+of\s+)?|"
        r"quantity\s+of"
        r")\b",
        text,
        re.IGNORECASE
    ))


def maximo_asset_location_count_requested(question):
    """Detect asset-by-location count questions that must be answered from Maximo."""

    text = (question or "").lower()
    return (
        "asset" in text
        and "location" in text
        and maximo_collection_count_requested(question)
    )


LOCATION_CODE_STOPWORDS = MAXIMO_NON_IDENTIFIER_WORDS | {
    "based", "wise", "by", "per", "in", "at", "to", "each", "every", "this",
    "that", "any", "same", "different", "grouped", "group", "breakdown",
    "distribution", "where", "having", "which", "our", "their", "name",
    "names", "code", "codes", "hierarchy", "type", "types", "details",
    "assets", "asset", "wise"
}

def parent_asset_requested(question):

   return bool(
        re.search(
            r"\bparent\s+asset\b",
            question,
            re.IGNORECASE
        )
    )

def child_asset_requested(question):

    return bool(
        re.search(
            r"\bchild\s+assets?\b",
            question,
            re.IGNORECASE
        )
    )




def maximo_location_code(question):
    """Extract an explicit location code (e.g. KL01) from natural language."""

    # "location <code>" forms come BEFORE the "<code> location" form so that
    # "work orders in bedford location BR100" gives BR100, not "bedford".
    patterns = (
        r"\blocation\s*(?:is|=|:)\s*['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\b(?:at|in|from|for|of|under|within|on)\s+(?:the\s+)?location\s+['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\blocated\s+(?:at|in|under|within|on)\s+(?:location\s+)?['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\blocation\s+['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?",
        r"\b(?:at|in|from|for|of|under|within|on)\s+['\"]?([A-Za-z0-9][A-Za-z0-9._-]*)['\"]?\s+location\b",
    )
    ensure_known_sites()
    site_id = maximo_site_id(question)
    for pattern in patterns:
        for match in re.finditer(pattern, question or "", re.IGNORECASE):
            code = match.group(1).strip()
            if code.lower() in LOCATION_CODE_STOPWORDS:
                continue
            # A site name is not a location code ("in bedford location ...").
            if code.upper() in KNOWN_MAXIMO_SITES or (
                site_id and code.upper() == site_id
            ):
                continue
            return code
    return None


def maximo_asset_location_request(question):
    """Detect asset listings/counts filtered or grouped by location."""

    text = question or ""
    if not re.search(r"\bassets?\b", text, re.IGNORECASE):
        return False
    if not re.search(r"\blocations?\b", text, re.IGNORECASE):
        return False
    if maximo_asset_number(text) or maximo_work_order_number(text):
        return False
    return True


def get_maximo_assets_by_location_answer(question):
    """Answer asset-by-location questions straight from Maximo, without LLM guesswork.

    - With a location code: exact total plus a table of the matching assets.
    - Without one: assets counted per location by Maximo (server-side group-by).
    """

    where = maximo_collection_where(question, "MXAPIASSET")
    location_code = maximo_location_code(question)
    print("ASSET WHERE:", where)

    try:
        total = get_object_count("MXAPIASSET", where=where)
        if location_code:
            if maximo_collection_count_requested(question):
                return count_answer("assets", total, where)
            if not total:
                return f"No assets match this request.\n\n_Filter: {describe_where(where)}._"
            limit = maximo_collection_page_size(question, default=100)
            asset_select = "assetnum,description,status,location,siteid,assettype"
            records = get_object(
                "MXAPIASSET", page_size=limit, where=where, select=asset_select,
            ).get("member", [])
            return list_answer("MXAPIASSET", records, total=total, where=where, select=asset_select)

        groups = group_count("MXAPIASSET", "location", where=where, limit=50)
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except ValueError as error:
        return f"Invalid Maximo API query: {error}."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."

    if not total:
        return f"No assets match this request.\n\n_Filter: {describe_where(where)}._"
    rows = [[loc, f"{count:,}", f"{100 * count / total:.0f}%"] for loc, count in groups]
    rest = total - sum(count for _, count in groups)
    if rest > 0:
        rows.append(["Other locations / no location", f"{rest:,}", f"{100 * rest / total:.0f}%"])
    return "\n".join([
        f"**Assets by location** — {total:,} in total (top {len(groups)} locations)",
        "",
        f"_Filter: {describe_where(where)}._",
        "",
        markdown_table(["Location", "Assets", "Share"], rows, right_align=(1, 2)),
    ])


def get_monthly_work_order_trend():
    return analytics.monthly_work_order_trend()


def maximo_document_download_requested(question):
    """Detect only genuine PM/procedure document download requests."""

    text = (question or "").lower()
    has_download_intent = bool(re.search(
        r"\b(download|attached document|attached documents|attachment|download file|download the\s+pm)\b",
        text,
        re.IGNORECASE
    ))
    has_pm_reference = bool(re.search(
        r"\b(pm|p\.m\.|procedure|preventive|maintenance|pump|work instruction|document)\b",
        text,
        re.IGNORECASE
    ))
    return has_download_intent and has_pm_reference


def _is_downloadable_document_url(value):
    """Return True only for file-like URLs rather than plain web pages."""

    if not isinstance(value, str):
        return False

    candidate = value.strip()
    if not re.search(r"https?://", candidate, re.IGNORECASE):
        return False

    lowered = candidate.lower()
    if re.search(r"\.(pdf|docx?|xlsx?|csv|txt|pptx?)(?:[?#].*)?$", lowered):
        return True

    if any(token in lowered for token in ("/download", "/attachment", "/docs/", "/file", "/documents/")):
        return True

    return False


def maximo_status_change_requested(question):
    return bool(re.search(
        r"\b(change|update|set|make|mark)\b.{0,60}\bstatus\b|"
        r"\bstatus\b.{0,30}\bto\b",
        question or "", re.IGNORECASE
    ))


def _collect_download_hrefs(value, seen=None):
    """Recursively collect only document-like URL values from Maximo metadata."""

    hrefs = []

    if isinstance(value, dict):
        for key, nested_value in value.items():
            lower_key = str(key).lower()
            if lower_key in {
                "href", "url", "fileurl", "documenturl", "downloadurl",
                "doclink", "doclinkhref", "link"
            } and isinstance(nested_value, str) and _is_downloadable_document_url(nested_value):
                hrefs.append(nested_value)
            hrefs.extend(_collect_download_hrefs(nested_value))
    elif isinstance(value, list):
        for item in value:
            hrefs.extend(_collect_download_hrefs(item))
    elif isinstance(value, str) and _is_downloadable_document_url(value):
        hrefs.append(value)

    return list(dict.fromkeys(hrefs))   # ordered, de-duplicated


def _extract_download_title(record):
    """Pick the best readable attachment title from a Maximo document record."""

    for nested_field in ("doclinks", "attachments", "documents", "documentlinks"):
        nested_value = record.get(nested_field)
        if isinstance(nested_value, list):
            for item in nested_value:
                if isinstance(item, dict):
                    for key in ("title", "name", "filename", "fileName", "docname", "documentname"):
                        value = item.get(key)
                        if isinstance(value, str) and value.strip():
                            return value.strip()
        elif isinstance(nested_value, dict):
            for key in ("title", "name", "filename", "fileName", "docname", "documentname"):
                value = nested_value.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()

    for key in (
        "description", "record_descriptor", "docname", "documentname",
        "filename", "fileName", "title", "name", "docdesc", "docdescription"
    ):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "PM document"


def _build_download_url(href):
    """Build a same-origin route that downloads the file rather than opening it."""

    href = href.strip()
    filename = href.rsplit("/", 1)[-1] or "download.pdf"
    encoded_url = quote(href, safe="")
    encoded_name = quote(filename, safe="")
    return f"/download?url={encoded_url}&filename={encoded_name}"


def find_maximo_document_download(question):
    """Return a direct Maximo document download link when the user asks for one."""

    if not maximo_document_download_requested(question):
        return ""

    searched = False
    try:
        lowered = (question or "").lower()
        for keyword in ("pump", "maintenance", "procedure", "pm"):
            if not re.search(rf"\b{re.escape(keyword)}\b", lowered):
                continue
            searched = True
            where = f'description="%{keyword}%"'
            for object_name in ("MXAPIPM", "MXAPIMASTERPM", "MXAPIDOCINFO"):
                try:
                    result = get_object(object_name, page_size=10, where=where)
                except (MaximoConfigurationError, ValueError, requests.HTTPError, requests.RequestException):
                    continue
                for record in result.get("member", []):
                    hrefs = _collect_download_hrefs(record)
                    if hrefs:
                        return _build_download_url(hrefs[0])
            break

        # Only scan unfiltered when no keyword could narrow the search.
        # Otherwise a failed keyword search used to hand back the first
        # attachment of some unrelated PM.
        if not searched:
            for object_name in ("MXAPIPM", "MXAPIMASTERPM", "MXAPIDOCINFO"):
                try:
                    result = get_object(object_name, page_size=10)
                except (MaximoConfigurationError, ValueError, requests.HTTPError, requests.RequestException):
                    continue
                for record in result.get("member", []):
                    hrefs = _collect_download_hrefs(record)
                    if hrefs:
                        return _build_download_url(hrefs[0])
    except Exception:
        return ""

    return (
        "I could not find a PM document with a downloadable attachment link. "
        "The Maximo API did not expose one in this response; open the PM record "
        "in Maximo and use the attached document link there."
    )

def contract_type_count_requested(question):
    """Detect 'count / how many / breakdown of contracts by type' requests."""

    text = question or ""
    return bool(
        re.search(r"\b(count|counts|how\s+many|number\s+of|total|breakdown|distribution)\b", text, re.IGNORECASE)
        and re.search(r"\bcontracts?\b", text, re.IGNORECASE)
        and re.search(r"\b(types?|categories|category)\b", text, re.IGNORECASE)
    )

def vendor_with_most_contracts_requested(question):
    text = (question or "").lower()

    return bool(
        re.search(
            r"(which|what).*vendor.*most contracts|top vendor.*contracts",
            text
        )
    )

def site_with_most_work_orders_requested(question):
    text = (question or "").lower()

    return bool(
        re.search(
            r"(which|what).*site.*most work orders|top site.*work orders",
            text
        )
    )

def asset_with_most_pms_requested(question):
    text = (question or "").lower()

    return bool(
        re.search(
            r"(which|what).*asset.*most pms?|top asset.*pms?|most preventive maintenance",
            text
        )
    )


def work_order_status_breakdown_requested(question):

    text = (question or "").lower()

    if not (
        "work order" in text
        or "work orders" in text
        or re.search(r"\bwo\b", text)
    ):
        return False

    return bool(
        re.search(
            r"\b(status breakdown|according to status|by status|status summary)\b",
            text
        )
    )


def asset_with_most_work_orders_requested(question):
    text = (question or "").lower()

    return bool(
        re.search(
            r"(which|what).*asset.*most work orders|top asset.*work orders",
            text
        )
    )


def site_with_most_assets_requested(question):
    text = (question or "").lower()

    return bool(
        re.search(
            r"(which|what).*site.*most assets|top site.*assets",
            text
        )
    )


def site_asset_comparison_requested(question):

    text = (question or "").upper()

    sites_found = [
        site
        for site in KNOWN_MAXIMO_SITES
        if site in text
    ]

    return (
        "COMPARE" in text
        and "ASSET" in text
        and len(sites_found) >= 2
    )


def build_spreadsheet_answer(question):
    """Try the existing deterministic spreadsheet answer builders in priority order."""

    answer_builders = (

        build_spreadsheet_waiting_approval_list_answer,
        build_spreadsheet_relationship_list_answer,
        build_spreadsheet_priority_answer,
        build_spreadsheet_status_answer,
        build_spreadsheet_distinct_column_count_answer,
        build_spreadsheet_distinct_location_count_answer,
        build_spreadsheet_location_count_answer,
        build_spreadsheet_asset_filter_count_answer,
        build_spreadsheet_location_answer,
        build_spreadsheet_asset_count_answer,
        build_spreadsheet_item_count_answer,
        build_spreadsheet_count_answer,
        build_spreadsheet_column_count_answer
    )
    for build_answer in answer_builders:
        answer = build_answer(question)
        if answer:
            return answer
    return ""


def clear_conversation_memory():
    """Clear the in-memory summary and recent turns."""

    RECENT_MESSAGES.clear()
    core.CHAT_SUMMARY = ""
    core.current_session().messages_since_summary = 0


def format_maximo_record_block(
    resource_label,
    identifier_label,
    identifier,
    description=None,
    status=None,
    fields=(),
):
    """Format one Maximo record as a titled Field | Value table.

    All resource-specific answer functions use this shared layout so identifiers,
    descriptions, status, and remaining fields appear in a predictable order.
    ``fields`` is an iterable of (label, value) pairs.
    """
    return record_card(
        f"{resource_label} {identifier}",
        [("Description", description), ("Status", status), *fields],
    )


RESOURCE_DISPLAY_NAMES = {
    "work_order": "Work order",
    "asset": "Asset",
    "contract": "Contract",
    "tool": "Tool",
    "item": "Item",
    "purchase order": "Purchase order",
    "po": "Purchase order",
    "location": "Location",
    "person": "Person",
    "pm": "PM",
    "master pm": "Master PM",
    "sr": "Service request",
    "service request": "Service request",
    "pr": "Purchase requisition",
    "purchase requisition": "Purchase requisition",
}


def _not_found(resource, identifier):
    label = RESOURCE_DISPLAY_NAMES.get(resource, str(resource).replace("_", " ").capitalize())
    return f"{label} **{identifier}** was not found in Maximo."


def get_maximo_work_order_answer(wonum):
    """Return a readable Maximo work-order summary without invoking the LLM."""

    try:
        # Request woactivity to retrieve the associated tasks
        result = get_work_order(
    wonum,
    select=(
        "wonum,description,status,"
        "assetnum,location,"
        "wopriority,worktype,"
        "schedstart,schedfinish,"
        "supervisor"
    )
)
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the work-order request (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."

    if not result.get("member"):
        return _not_found("work_order", wonum)

    record = result["member"][0]
    status = record.get("status_description") or record.get("status")
    fields = (
        ("Priority", record.get("wopriority")),
        ("Site", record.get("siteid")),
        ("Location", record.get("location")),
        ("Asset", record.get("assetnum")),
        ("Work type", record.get("worktype")),
        ("Scheduled start", record.get("schedstart")),
        ("Scheduled finish", record.get("schedfinish")),
        ("Supervisor", record.get("supervisor")),
    )
    lines = [format_maximo_record_block(
        "Work order",
        "Work order",
        record.get("wonum", wonum),
        description=record.get("description"),
        status=status,
        fields=fields,
    )]

    tasks = record.get("woactivity", [])
    if tasks:
        lines.extend(["", "**Tasks**", "", records_table(tasks, [
            ("Task", "taskid"),
            ("Description", "description"),
            ("Status", lambda t: t.get("status_description") or t.get("status")),
        ])])
    return "\n".join(lines)


def get_maximo_asset_answer(assetnum):
    """Return a readable Maximo asset summary without invoking the LLM."""

    try:
        result = get_asset(assetnum)
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the asset request (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."

    if not result.get("member"):
        return _not_found("asset", assetnum)

    record = result["member"][0]
    status = record.get("status_description") or record.get("status")
    fields = (
        ("Site", record.get("siteid")),
        ("Location", record.get("location")),
        ("Parent Asset", record.get("parent")),
        ("Asset Type", record.get("assettype")),
        ("Serial Number", record.get("serialnum")),
        ("Manufacturer", record.get("manufacturer")),
        ("Model", record.get("modelnum")),
    )
    return format_maximo_record_block(
        "Asset",
        "Asset",
        record.get("assetnum", assetnum),
        description=record.get("description"),
        status=status,
        fields=fields,
    )


def get_maximo_reference_answer(resource, identifier):
    """Fetch and format a supported Maximo record without chat or file context."""

    if resource == "work_order":
        return get_maximo_work_order_answer(identifier)
    if resource == "asset":
        return get_maximo_asset_answer(identifier)

    config = MAXIMO_REFERENCE_APIS[resource]
    try:
        result = get_maximo_api_record(
            MAXIMO_RESOURCE_API_NAMES[resource],
            identifier
        )
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except ValueError as error:
        return f"Invalid Maximo API query: {error}."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the {resource} request (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."

    if not result.get("member"):
        return _not_found(resource, identifier)

    record = result["member"][0]
    identifier_value = record.get(config["identifier"], identifier)
    status = record.get("status_description") or record.get("status")
    description = (
        record.get("description")
        or record.get("record_descriptor")
        or record.get("description_longdescription")
    )
    fields = []
    for label, field, fallback in config["fields"]:
        value = record.get(field)
        if value in (None, "") and fallback:
            value = record.get(fallback)
        if value not in (None, "", status, description):
            fields.append((label, value))
    return format_maximo_record_block(
        RESOURCE_DISPLAY_NAMES.get(resource, resource.replace("_", " ").capitalize()),
        config["identifier"].replace("_", " ").title(),
        identifier_value,
        description=description,
        status=status,
        fields=fields,
    )


def get_kpi_answer(kpi_name):
    """Look up a Maximo KPI by name (KPI-8) or by its description (PM Performance)."""

    try:
        records = get_object("MXAPIKPIMAIN", page_size=100).get("member", [])
    except Exception as error:
        return _maximo_error_text(error) or f"KPI lookup failed: {error}"

    def norm(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").lower())

    wanted = norm(kpi_name)
    matches = []
    for rule in (
        lambda r: norm(r.get("kpiname")) == wanted,
        lambda r: norm(r.get("description")) == wanted,
        lambda r: wanted and (wanted in norm(r.get("kpiname")) or wanted in norm(r.get("description"))),
    ):
        matches = [r for r in records if rule(r)]
        if matches:
            break
    if not matches:
        return f"No KPI matches “{kpi_name}”. Ask `show KPI` to see all KPIs."

    if len(matches) > 1:
        return "\n".join([
            f"**{len(matches)} KPIs match “{kpi_name}”**",
            "",
            records_table(matches, LIST_COLUMNS["MXAPIKPIMAIN"][1]),
        ])

    record = matches[0]
    return record_card(f"KPI {record.get('kpiname', kpi_name)}", [
        ("Description", record.get("description")),
        ("Current value", record.get("kpivalue")),
        ("Last value", record.get("lastkpivalue")),
        ("Target", record.get("target") if record.get("target") is not None else record.get("targetvalue")),
        ("Caution range", " – ".join(str(v) for v in (record.get("cautionmin"), record.get("cautionmax"))
                                     if v is not None) or None),
        ("Alert range", " – ".join(str(v) for v in (record.get("alertmin"), record.get("alertmax"))
                                   if v is not None) or None),
        ("Last calculated", record.get("lastkpidate")),
        ("Owner", record.get("owner")),
    ])


def get_maximo_object_answer(object_name, identifier_field, identifier):
    """Query any catalogued Maximo object and summarize its first match."""

    try:
        result = get_record(object_name, identifier_field, identifier)
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except ValueError as error:
        return f"Invalid Maximo API query: {error}."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."

    records = result.get("member", [])
    if not records:
        return f"No record found in {object_name} where {identifier_field} is {identifier}."

    record = records[0]
    lines = [f"{object_name} record"]
    lines.append(f"{identifier_field}: {record.get(identifier_field, identifier)}")
    description = (
        record.get("description")
        or record.get("record_descriptor")
        or record.get("description_longdescription")
    )
    if description:
        lines.append(f"Description: {description}")

    display_fields = (
        "status_description", "status", "siteid", "orgid", "location",
        "vendor", "contractnum", "ponum", "itemnum", "personid", "wonum",
        "assetnum", "startdate", "enddate", "orderdate", "requireddate"
    )
    for field in display_fields:
        value = record.get(field)
        if field != identifier_field and value not in (None, ""):
            label = field.replace("_", " ").title()
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


def search_saved_history(identifier):
    """Find recent saved-chat messages that mention the exact record identifier."""

    identifier_pattern = re.compile(
        rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])",
        re.IGNORECASE
    )
    matches = []
    for filename in chat_history.list_history()[:20]:
        for message in chat_history.load_chat(filename):
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if content is None:
                content = message.get("user") or message.get("assistant") or ""
            if identifier_pattern.search(str(content)):
                role = message.get("role", "message")
                excerpt = str(content).strip().replace("\n", " ")[:400]
                # Label each excerpt with the chat it really came from.
                matches.append(f"[{filename}] {role.title()}: {excerpt}")
                if len(matches) >= 3:
                    return "Saved chats: " + " | ".join(matches)
    if matches:
        return "Saved chats: " + " | ".join(matches)
    return ""


def maximo_collection_request_options(question, object_name):
    """Resolve the live collection options requested in natural language."""
    target = {"kind": "collection", "object_name": object_name}
    return {
        "page_size": maximo_collection_page_size(question),
        "select": maximo_select_fields(question, target),
        "order_by": maximo_collection_order_by(question, object_name),
    }


TOOL_SUMMARY_LIMIT = 50


def get_maximo_collection_answer(
    object_name,
    page_size=10,
    where=None,
    summarize_tools=False,
    exact_count=False,
    select=None,
    order_by=None,
    detailed=False,
    question=None
):
    """Fetch a page of records from a catalogued Maximo object structure."""

    try:
        if exact_count:
            total = get_object_count(object_name, where=where)
            resource_names = {
                "MXAPITOOLINV": "tools",
                "MXAPIWO": "work orders",
                "MXAPIASSET": "assets",
                "MXAPIPO": "purchase orders",
                "MXAPICONTRACT": "contracts",
                "MXAPIITEM": "items",
                "MXAPILOCATIONS": "locations",
                "MXAPIPERSON": "people",
                "MXAPIPM": "preventive maintenance",
                "MXAPIMASTERPM": "master preventive maintenance",
            }
            resource_names.update({"MXAPISR": "service requests", "MXAPIPR": "purchase requisitions",
                                   "MXAPIPM": "PMs", "MXAPISITE": "sites"})
            resource_name = resource_names.get(object_name, "records")
            return count_answer(resource_name, total, where)
        if summarize_tools:
            # The summary describes a sample of TOOL_SUMMARY_LIMIT records; fetch that many.
            page_size = max(page_size, TOOL_SUMMARY_LIMIT)
        result = get_object(
            object_name,
            page_size=page_size,
            where=where,
            select=list_select(object_name, select),
            order_by=order_by
        )
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except ValueError as error:
        return f"Invalid Maximo API query: {error}."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."

    records = result.get("member", [])
    if not records:
        return f"No {LIST_COLUMNS.get(object_name, (object_name,))[0].lower()} match this request.\n\n_Filter: {describe_where(where)}._"


    if object_name == "MXAPITOOLINV":
        if summarize_tools:
            return build_tool_inventory_summary(records)
        return build_tool_inventory_list(records, detailed=detailed)

    try:
        total = get_object_count(object_name, where=where)
    except Exception as error:  # noqa: BLE001 - the list is still useful without a total
        print(f"[Collection] count failed: {type(error).__name__}")
        total = None
    return list_answer(object_name, records, total=total, where=where,
                       select=list_select(object_name, select), order_by=order_by)


def get_asset_360(assetnum):
    return analytics.asset_360(assetnum)


def get_site_with_most_assets():
    return analytics.ranking_answer("site_assets")


def _pm_counts_by_asset(limit=10):
    """Top assets by PM records, counted server-side by Maximo (group-by).

    Returns a Counter so callers can keep using most_common().
    """

    return Counter(dict(group_count("MXAPIPM", "assetnum", limit=limit)))


def get_asset_with_most_pms():
    return analytics.ranking_answer("asset_pms")


def get_maintenance_hotspots():
    return analytics.maintenance_hotspots()


def get_maintenance_focus_recommendations():

    recommendations = []

    # ------------------------------------------
    # Hotspots
    # ------------------------------------------

    hotspot_text = get_maintenance_hotspots()

    recommendations.append({
        "priority": 1,
        "title": "Highest Risk Location",
        "details": hotspot_text.split("\n")[2:7]
    })

    # ------------------------------------------
    # Asset with Most Work Orders
    # ------------------------------------------

    asset_text = get_asset_with_most_work_orders()

    recommendations.append({
        "priority": 2,
        "title": "Most Problematic Asset",
        "details": asset_text.split("\n")[0:3]
    })

    # ------------------------------------------
    # Open Priority 1 WOs
    # ------------------------------------------

    priority1 = get_object_count(
        "MXAPIWO",
        where=(
            'wopriority=1 '
            'and status!="COMP" '
            'and status!="CLOSE" '
            'and status!="CAN"'
        )
    )

    recommendations.append({
        "priority": 3,
        "title": "Critical Work Orders",
        "details": [
            f"{priority1:,} Priority 1 work orders remain open."
        ]
    })

    # ------------------------------------------
    # Emergency WOs
    # ------------------------------------------

    emergency = get_object_count(
        "MXAPIWO",
        where=(
            'worktype="EM" '
            'and status!="COMP" '
            'and status!="CLOSE" '
            'and status!="CAN"'
        )
    )

    recommendations.append({
        "priority": 4,
        "title": "Emergency Maintenance",
        "details": [
            f"{emergency:,} emergency work orders require attention."
        ]
    })

    lines = [
        "MAINTENANCE FOCUS RECOMMENDATIONS",
        ""
    ]

    for item in recommendations:

        lines.append(
            f"{item['priority']}. {item['title']}"
        )

        for detail in item["details"]:
            lines.append(f"   {detail}")

        lines.append("")

    return "\n".join(lines)

def get_pr(prnum, select=None):
    """Fetch one Purchase Requisition."""

    return get_record(
        "MXAPIPR",
        "prnum",
        prnum,
        select=select,
    )


def get_sr(ticketid, select=None):
    """Fetch one Service Request by SR number."""

    return get_record(
        "MXAPISR",
        "ticketid",
        ticketid,
        select=select,
    )


def get_maintenance_dashboard():
    """Maintenance KPIs plus top assets by work orders and by PMs, as tables."""

    return maintenance_dashboard()


def get_work_order_status_breakdown():
    return analytics.status_breakdown("MXAPIWO", "Work orders")


def _work_order_counts_by_asset(limit=10):
    """Top assets by work orders (all time), counted server-side by Maximo (group-by).

    Returns a Counter so callers can keep using most_common().
    """

    return Counter(dict(group_count("MXAPIWO", "assetnum", limit=limit)))


def get_asset_with_most_work_orders():
    return analytics.ranking_answer("asset_work_orders")


def get_vendor_with_most_contracts():
    return analytics.ranking_answer("vendor_contracts")


def get_site_with_most_work_orders():
    return analytics.ranking_answer("site_work_orders")


def compare_sites_assets(site1, site2):
    return analytics.compare_sites("MXAPIASSET", "Assets", [site1, site2])


def maintenance_hotspots_requested(question):
    text = (question or "").lower()

    keywords = [
        "maintenance hotspots",
        "hotspots",
        "requires attention",
        "most attention",
        "maintenance hot spots"
    ]

    return any(
        keyword in text
        for keyword in keywords
    )


def maximo_summary_target(question):
    """Resolve a Maximo summary/lookup into one API operation description."""

    object_query = maximo_object_query(question)
    if object_query:
        return {"kind": "record", "object_query": object_query}

    # One named record ("summarize work order 1001") before the whole collection;
    # checked the other way round, the record number was ignored.
    wonum = maximo_work_order_number(question)
    if wonum:
        return {"kind": "reference", "resource": "work_order", "identifier": wonum}

    resource, identifier = maximo_reference(question)
    if resource:
        return {"kind": "reference", "resource": resource, "identifier": identifier}

    collection_object = maximo_collection_query(question)
    if collection_object:
        return {"kind": "collection", "object_name": collection_object}

    if re.search(r"\b(summary|summarize|overview|describe)\b", question, re.IGNORECASE):
        object_name = maximo_download_object_requested(question)
        if object_name:
            where_field, identifier = maximo_download_filter(question, object_name)
            if where_field and identifier:
                return {
                    "kind": "record",
                    "object_query": (object_name, where_field, identifier)
                }
            return {"kind": "collection", "object_name": object_name}
    return None


def maximo_select_fields(question, target):
    """Select only object fields mentioned by the user, plus the record key."""

    if not target:
        return None
    if target["kind"] == "record":
        object_name, identifier_field, _ = target["object_query"]
    elif target["kind"] == "reference":
        object_name = MAXIMO_RESOURCE_OBJECTS.get(target["resource"])
        identifier_field = MAXIMO_OBJECT_IDENTIFIERS.get(object_name)
    else:
        object_name = target["object_name"]
        identifier_field = MAXIMO_OBJECT_IDENTIFIERS.get(object_name)

    object_aliases = MAXIMO_SELECT_ALIASES.get(object_name)
    if not object_aliases:
        return None

    requested_fields = []
    normalized_question = (question or "").casefold()
    for field, aliases in object_aliases.items():
        if any(
            re.search(
                rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])",
                normalized_question,
                re.IGNORECASE
            )
            for alias in aliases
        ):
            requested_fields.append(field)

    if not requested_fields:
        return None
    selected_fields = list(dict.fromkeys(
        field for field in (identifier_field, *requested_fields) if field
    ))
    if selected_fields == [identifier_field]:
        return None
    if object_name == "MXAPITOOLINV" and "description" not in selected_fields:
        selected_fields.append("description")
    if object_name == "MXAPICONTRACT":
        return (
            "contractnum,"
            "description,"
            "status,"
            "vendor,"
            "totalcost,"
            "contracttype"
        )

    return ",".join(selected_fields)


def classify_chat_intent(question, history=None):
    """Classify a chat request before choosing the API or language-model path."""

    if resolve_maximo_download_request(question, history)[0]:
        return "download"
    if maximo_document_download_requested(question):
        return "download"
    if maximo_summary_target(question):
        return "summary"
    return "general"

import json
from collections import Counter
import requests

def get_maximo_summary_answer(question, target):
    """Fetch Maximo data and return meaningful summaries."""

    select = maximo_select_fields(question, target)
    object_label = ""
    maximo_data = None

    try:
        # ---------------------------------------------------------
        # RECORD LOOKUP
        # ---------------------------------------------------------
        if target["kind"] == "record":
            object_name, identifier_field, identifier = target["object_query"]

            if select:
                maximo_data = get_record(
                    object_name,
                    identifier_field,
                    identifier,
                    select=select
                )
            else:
                maximo_data = get_record(
                    object_name,
                    identifier_field,
                    identifier
                )

            object_label = object_name

        # ---------------------------------------------------------
        # REFERENCE LOOKUP
        # ---------------------------------------------------------
        elif target["kind"] == "reference":
            resource = target["resource"]
            identifier = target["identifier"]

            reference_getters = {
                "work_order": get_work_order,
                "asset": get_asset,
                "contract": get_contract,
                "tool": get_tool,
                "item": get_item,
                "purchase order": get_purchase_order,
                "location": get_location,
                "person": get_person,
                "pm": get_pm,
                "master pm": get_master_pm,
                "sr": get_sr,
                "service request": get_sr,
                "pr": get_pr,
                "purchase requisition": get_pr,
                "po": get_purchase_order,

            }

            if select:
                maximo_data = reference_getters[resource](
                    identifier,
                    select=select
                )
            else:
                maximo_data = reference_getters[resource](
                    identifier
                )

            object_label = f"{resource} {identifier}"

        # ---------------------------------------------------------
        # COLLECTION SUMMARY
        # ---------------------------------------------------------
        else:
            object_name = target["object_name"]
            where = maximo_collection_where(question, object_name)

            # Exact count requests
            question_lower = (question or "").lower()


            print(
                    "COUNT REQUEST?",
                    maximo_collection_count_requested(question)
                )
            
            if maximo_collection_count_requested(question):

                print("===== COUNT PATH REACHED =====")
                print("WHERE =", where)

                maximo_data = {
                    "object": object_name,
                    "exact_count": get_object_count(
                        object_name,
                        where=where
                    )
                }
            elif "summary" in question.lower():
                records = []
                page = 1

                while True:
                    result = get_object(
                        object_name,
                        page_size=100,
                        page_number=page,
                        where=where
                    )

                    members = result.get("member", [])
                    records.extend(members)

                    print(f"SUMMARY PAGE {page}: {len(members)} records")

                    if len(members) < 100:
                        break

                    page += 1

                summary = {
                    "total_records": len(records)
                }

                # -------------------------------------------------
                # ASSETS
                # -------------------------------------------------
                if object_name == "MXAPIASSET":
                    status_counts = Counter()
                    location_counts = Counter()
                    parent_assets = 0
                    child_assets = 0

                    for row in records:
                        status = row.get("status")
                        location = row.get("location")

                        if status:
                            status_counts[status] += 1
                        if location:
                            location_counts[location] += 1
                        if row.get("parent"):
                            child_assets += 1
                        else:
                            parent_assets += 1

                    summary.update({
                        "status_breakdown": dict(status_counts),
                        "location_breakdown": dict(location_counts.most_common(10)),
                        "parent_assets": parent_assets,
                        "child_assets": child_assets
                    })

                # -------------------------------------------------
                # WORK ORDERS
                # -------------------------------------------------
                elif object_name == "MXAPIWO":
                    status_counts = Counter()
                    priority_counts = Counter()
                    worktype_counts = Counter()
                    location_counts = Counter()

                    for row in records:
                        status = row.get("status")
                        priority = row.get("wopriority")
                        worktype = row.get("worktype")
                        location = row.get("location")

                        if status:
                            status_counts[status] += 1
                        if priority is not None:
                            priority_counts[str(priority)] += 1
                        if worktype:
                            worktype_counts[worktype] += 1
                        if location:
                            location_counts[location] += 1

                    summary.update({
                        "status_breakdown": dict(status_counts),
                        "priority_breakdown": dict(priority_counts),
                        "worktype_breakdown": dict(worktype_counts),
                        "location_breakdown": dict(location_counts.most_common(10))
                    })

                # -------------------------------------------------
                # TOOLS
                # -------------------------------------------------
                elif object_name == "MXAPITOOLINV":
                    status_counts = Counter()
                    location_counts = Counter()

                    for row in records:
                        status = row.get("status")
                        location = row.get("location")

                        if status:
                            status_counts[status] += 1
                        if location:
                            location_counts[location] += 1

                    summary.update({
                        "status_breakdown": dict(status_counts),
                        "location_breakdown": dict(location_counts.most_common(10))
                    })

                # -------------------------------------------------
                # CONTRACTS
                # -------------------------------------------------
                elif object_name == "MXAPICONTRACT":
                    type_counts = Counter()
                    status_counts = Counter()
                    vendor_counts = Counter()

                    for row in records:
                        ctype = row.get("contracttype")
                        status = row.get("status")
                        vendor = row.get("vendor")

                        if ctype:
                            type_counts[ctype] += 1
                        if status:
                            status_counts[status] += 1
                        if vendor:
                            vendor_counts[vendor] += 1

                    summary.update({
                        "contract_type_breakdown": dict(type_counts),
                        "status_breakdown": dict(status_counts),
                        "vendor_breakdown": dict(vendor_counts),
                        "contracts": [
                            {
                                "contractnum": row.get("contractnum"),
                                "description": row.get("description"),
                                "vendor": row.get("vendor"),
                                "status": row.get("status")
                            }
                            for row in records[:20]
                        ]
                    })

                elif object_name == "MXAPIPM":
                    status_counts = Counter()
                    frequency_counts = Counter()

                    for row in records:
                        status = row.get("status")
                        frequency = row.get("frequency")

                        if status:
                            status_counts[status] += 1
                        if frequency:
                            frequency_counts[str(frequency)] += 1

                    summary.update({
                        "status_breakdown": dict(status_counts),
                        "frequency_breakdown": dict(frequency_counts)
                    })

                # -------------------------------------------------
                # LOCATIONS
                # -------------------------------------------------
                elif object_name == "MXAPILOCATIONS":
                    status_counts = Counter()

                    for row in records:
                        status = row.get("status")

                        if status:
                            status_counts[status] += 1

                    summary.update({
                        "status_breakdown": dict(status_counts)
                    })

                maximo_data = summary

            # Standard listing
            else:
                request_options = {"select": select} if select else {}
                if object_name == "MXAPICONTRACT":
                    request_options = {}

                maximo_data = get_object(
                    object_name,
                    page_size=20,
                    where=where,
                    **request_options
                )

            object_label = object_name

    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."

    except ValueError as error:
        return f"Invalid Maximo API query: {error}."

    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."

    except requests.RequestException:
        return "The Maximo API request failed."

    # ---------------------------------------------------------
    # PROMPT GENERATION
    # ---------------------------------------------------------
    if object_label in ["MXAPIWO", "MXAPIWORKORDER"]:
        instructions = """
Provide:
- Total work orders
- Status breakdown
- Priority breakdown
- Work type breakdown
- Key insights
- Maintenance observations

Do NOT mention contracts or vendors.
"""
    elif object_label == "MXAPICONTRACT":
        instructions = """
Provide:
- Total contracts
- Contract types
- Vendor breakdown
- Status breakdown
- Important observations
"""
    elif object_label == "MXAPIASSET":
        instructions = """
Provide:
- Total assets
- Asset status breakdown
- Location breakdown
- Parent vs child assets
- Asset management insights
"""
    elif object_label == "MXAPIITEM":
        instructions = """
Provide:
- Total items
- Item types
- Status breakdown
- Inventory insights
"""
    else:
        instructions = """
Provide:
- Total records
- Status breakdown
- Key observations
"""

    prompt = f"""
Answer the user's Maximo question using only the live API result.

{instructions}

Question:
{question}

Maximo object:
{object_label}

Live Maximo API result:
{json.dumps(maximo_data, ensure_ascii=True, indent=2)}
"""

    # ---------------------------------------------------------
    # LLM CALL
    # ---------------------------------------------------------
    try:
        return generate_response([
            {
                "role": "user",
                "content": prompt
            }
        ])
    except Exception as error:
        print(f"[Intent engine] LLM summary failed: {type(error).__name__}")
        return (
            "Maximo data was retrieved, "
            "but the AI model could not summarize it right now."
        )

def build_tool_inventory_summary(records):
    """Summarize returned Maximo tool records by status, site, and location."""

    if not records:
        return "Maximo returned no tool records."

    statuses = {}
    sites = {}
    locations = {}
    active_count = 0

    for record in records:
        status = str(
            record.get("status_description") or record.get("status") or "Unknown"
        ).strip()
        statuses[status] = statuses.get(status, 0) + 1
        if status.casefold() == "active":
            active_count += 1

        for field, counts in (("siteid", sites), ("location", locations)):
            value = str(record.get(field) or "").strip()
            if value:
                counts[value] = counts.get(value, 0) + 1

    coverage = []
    if locations:
        coverage.append(
            f"{len(locations)} location{'s' if len(locations) != 1 else ''}"
        )
    if sites:
        coverage.append(f"{len(sites)} site{'s' if len(sites) != 1 else ''}")
    coverage_text = f" across {' and '.join(coverage)}" if coverage else ""
    summary = [
        f"Maximo returned {len(records)} tool records{coverage_text} in this "
        f"result (the request limit is {TOOL_SUMMARY_LIMIT} records)."
    ]

    if active_count > len(records) / 2:
        percentage = round(active_count * 100 / len(records))
        summary.append(
            f"Most tools are active: {active_count} of {len(records)} "
            f"({percentage}%)."
        )
    elif statuses:
        status_breakdown = ", ".join(
            f"{status}: {count}"
            for status, count in sorted(
                statuses.items(), key=lambda item: (-item[1], item[0].casefold())
            )
        )
        summary.append(f"Status breakdown: {status_breakdown}.")

    for label, counts in (("Site", sites), ("Location", locations)):
        if not counts:
            continue
        highest_count = max(counts.values())
        most_common = sorted(
            name for name, count in counts.items() if count == highest_count
        )
        if len(most_common) == 1:
            summary.append(
                f"Largest concentration by {label.lower()}: {most_common[0]} "
                f"({highest_count} tools)."
            )
        else:
            tied_names = " and ".join(most_common)
            summary.append(
                f"Largest concentration by {label.lower()} is tied between "
                f"{tied_names} ({highest_count} tools each)."
            )

    return " ".join(summary)


def build_tool_inventory_list(records, detailed=False):
    """List the returned tools without adding inventory-wide statistics."""

    # Specific lookup ("details on hose tool"): one labelled block per tool with
    # its description. The same tool stocked in several places is grouped.
    if detailed or 0 < len(records) <= 3:
        groups = {}
        for record in records:
            identifier = record.get("itemnum") or record.get("toolnum") or "Tool"
            description = (
                record.get("description")
                or record.get("record_descriptor")
                or record.get("description_longdescription")
                or "No description"
            )
            groups.setdefault((identifier, description), []).append(record)

        blocks = []
        status_of = lambda r: r.get("status_description") or r.get("status")  # noqa: E731
        for (identifier, description), items in groups.items():
            item_types = {r.get("itemtype") for r in items if r.get("itemtype")}
            rows = [("Description", description)]
            if len(item_types) == 1:
                rows.append(("Item type", next(iter(item_types))))
            if len(items) == 1:
                rows += [("Status", status_of(items[0])), ("Site", items[0].get("siteid")),
                         ("Location", items[0].get("location"))]
                blocks.append(record_card(f"Tool {identifier}", rows))
            else:
                blocks.append("\n".join([
                    record_card(f"Tool {identifier}", rows),
                    "",
                    f"**Stocked in {len(items)} places**",
                    "",
                    records_table(items, [("Site", "siteid"), ("Location", "location"), ("Status", status_of)]),
                ]))
        return "\n\n".join(blocks)

    return "\n".join([
        f"**Tools** — {len(records)} shown",
        "",
        records_table(records, [
            ("Tool", lambda r: r.get("itemnum") or r.get("toolnum")),
            ("Description", lambda r: r.get("description") or r.get("record_descriptor")),
            ("Status", lambda r: r.get("status_description") or r.get("status")),
            ("Site", "siteid"),
            ("Location", "location"),
        ]),
        "",
        "_Ask for a specific tool (e.g. `show purge tools`) or a site/location to narrow the list._",
    ])


def get_maximo_chat_answer(
    question,
    reference=None,
    object_query=None,
    collection_object=None
):
    """Search history and uploaded context before fetching current Maximo data."""

    # A direct collection lookup is only possible when a collection object was
    # resolved; object_query/reference lookups fall through to the 3-step path.
    if collection_object and (
        collection_object == "MXAPITOOLINV"
        or maximo_collection_count_requested(question)
    ):
        print("[Chat search] Direct collection request: using Maximo records directly")
        options = maximo_collection_request_options(question, collection_object)
        return get_maximo_collection_answer(
            collection_object,
            where=maximo_collection_where(question, collection_object),
            summarize_tools=(
                collection_object == "MXAPITOOLINV"
                and tool_inventory_summary_requested(question)
            ),
            exact_count=maximo_collection_count_requested(question),
            question=question,
            **options
        )

    if not (object_query or reference or collection_object):
        raise ValueError("get_maximo_chat_answer needs a reference, object_query or collection_object")

    # Only look through saved chats for a real record identifier. For plain
    # collection requests the old code used the whole question as the
    # "identifier", which can never match but still loaded up to 20 chats.
    identifier = (
        object_query[2]
        if object_query
        else reference[1]
        if reference
        else None
    )
    history_context = ""
    if identifier:
        print(f"[Chat search] Step 1/3: checking saved chat history for {identifier}")
        try:
            history_context = search_saved_history(identifier)
        except Exception as error:
            print(f"[Chat search] Saved-history search failed: {type(error).__name__}")
    print(
        "[Chat search] Saved-chat matches found"
        if history_context else "[Chat search] No matching saved-chat history"
    )

    print(f"[Chat search] Step 2/3: checking uploaded documents for: {question}")
    try:
        document_context = build_file_context(question)
    except Exception as error:
        document_context = ""
        print(f"[Chat search] Uploaded-document search failed: {type(error).__name__}")

    if document_context:
        print("[Chat search] Uploaded-document context found")
    else:
        print("[Chat search] No relevant uploaded-document context found")

    print("[Chat search] Step 3/3: querying Maximo")
    if object_query:
        api_answer = get_maximo_object_answer(*object_query)
    elif collection_object:
        collection_where = maximo_collection_where(question, collection_object)
        options = maximo_collection_request_options(question, collection_object)
        api_answer = get_maximo_collection_answer(
            collection_object,
            where=collection_where,
            summarize_tools=(
                collection_object == "MXAPITOOLINV"
                and tool_inventory_summary_requested(question)
            ),
            question=question,
            **options
        )
    else:
        api_answer = get_maximo_reference_answer(*reference)

        return api_answer

    source_context = "\n\n".join(
        section
        for section in (history_context, document_context, api_answer)
        if section
    )
    final_prompt = f"""
Answer the user's question using the context below. Give one direct, polished
chatbot answer. Do not list the sources separately or describe the search steps.
Prefer saved-chat and uploaded-document context when it directly answers the
question. Use the live Maximo result only for explicit live-system lookups or
when the file/chat context is absent or unrelated. Do not let Maximo override
direct document evidence when the uploaded files answer the question precisely.
Do not invent details that are absent from the context.

Question:
{question}

Context gathered from saved conversations, uploaded documents, and the live
Maximo API:
{source_context}
"""

    try:
        return generate_response([{"role": "user", "content": final_prompt}])
    except Exception as error:
        print(
            "[Chat search] Final answer generation failed: "
            f"{type(error).__name__}"
        )
        return api_answer

def tool_count_by_site_requested(question):
    """True for "tools per site"/"count tools by site", not for "tools at site X"."""

    text = question or ""
    # A specific site was named: that is a filtered lookup, not a breakdown.
    if maximo_site_id(text):
        return False
    return bool(
        re.search(
            r"\b(?:count|how\s+many|number\s+of|total)\b.*\btools?\b.*\b(?:by|per|each)\s+site\b|"
            r"\btools?\b.*\b(?:by|per|each)\s+site\b|"
            r"\b(?:by|per|each)\s+site\b.*\btools?\b",
            text,
            re.IGNORECASE
        )
    )


def get_tool_count_by_site():
    """Count tools per site across every page (capped), not just the first 100."""

    counts = {}
    scanned = 0
    truncated = False
    page_number = 1
    max_pages = 100  # 100 pages x 100 records = 10,000 tools

    try:
        while True:
            result = get_object(
                "MXAPITOOLINV",
                page_size=100,
                page_number=page_number,
                select="itemnum,siteid"
            )
            records = result.get("member", [])
            for record in records:
                site = record.get("siteid") or "UNKNOWN"
                counts[site] = counts.get(site, 0) + 1
                scanned += 1

            next_number = _next_page_number(result, page_number)
            if next_number is None or not records:
                break
            if page_number >= max_pages:
                truncated = True
                break
            page_number = next_number
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except ValueError as error:
        return f"Invalid Maximo API query: {error}."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."
    except RuntimeError as error:
        return f"Unable to read all Maximo tools: {error}."

    if not counts:
        return "Maximo returned no tools."

    lines = ["Tool count by site:"]
    for site, count in sorted(counts.items()):
        lines.append(f"- {site}: {count}")
    lines.append(f"Total: {scanned}")
    if truncated:
        lines.append(f"(Only the first {scanned} tools were counted; the rest were not scanned.)")
    return "\n".join(lines)


def get_maximo_api_record(resource, identifier):
    """Fetch a supported Maximo object structure for a direct API endpoint."""

    if resource == "work-orders":
        return get_work_order(identifier)

    if resource == "assets":
        return get_asset(identifier)

    resource_apis = {
        "contracts": "contract",
        "tools": "tool",
        "items": "item",

        "purchase-orders": "purchase order",

        "purchase-requisitions": "pr",
        "service-requests": "sr",

        "locations": "location",
        "people": "person",
        "pms": "pm",
        "master-pms": "master pm",
    }

    key = resource_apis.get(resource)

    if not key:
        raise ValueError("Unsupported Maximo resource")

    api_getters = {
        "contract": get_contract,
        "tool": get_tool,
        "item": get_item,

        "purchase order": get_purchase_order,

        "pr": get_pr,
        "sr": get_sr,

        "location": get_location,
        "person": get_person,
        "pm": get_pm,
        "master pm": get_master_pm,
    }

    return api_getters[key](identifier)


def build_prompt(question):
    """Create the LLM prompt containing conversation and uploaded-file context."""

    resource, identifier = maximo_reference(question)
    if is_general_question(question):
        file_context = ""
    elif resource and not manuals_plus_maximo_requested(question, bool(SESSION_FILES)):
        file_context = ""
    else:
        file_context = build_file_context(question)

    maximo_context = ""
    if resource:
        try:
            maximo_context = json.dumps(
                get_maximo_api_record(
                    MAXIMO_RESOURCE_API_NAMES[resource],
                    identifier
                ),
                indent=2
            )
        except (requests.RequestException, ValueError):
            maximo_context = "The Maximo API lookup failed. Do not guess the record data."
        except MaximoConfigurationError:
            maximo_context = "Maximo is not configured. Do not guess the record data."

    is_maximo_lookup = bool(resource)
    conversation_summary = "" if is_maximo_lookup else core.CHAT_SUMMARY
    recent_messages = [] if is_maximo_lookup else list(RECENT_MESSAGES)

    file_context_label = (
        file_context
        if file_context
        else "No directly relevant uploaded-file context was found. This section is informational only; ignore it when the question is general and unrelated to the uploaded files."
    )

    return f"""
You are a Senior Enterprise Software Engineer.

Conversation Summary:

{conversation_summary}

Recent Messages:

{json.dumps(recent_messages, indent=2)}

Relevant Context Retrieved From Files:

{file_context_label}

Live Maximo API Context:

{maximo_context or "No specific Maximo record was requested from the Maximo API."}

Current Question:

{question}

Instructions:

- Use the retrieved file context only when it is directly relevant to the question.
- If there is no relevant file context, ignore this section and answer using general knowledge.
- Do not say that the uploaded files contain no information for general questions that are unrelated to the uploaded files.
- Do not say that you have no knowledge or that the answer is unavailable just because it is not in the uploaded files.
- For count, total, or "how many" questions about a spreadsheet, count the complete retrieved spreadsheet data. Do not estimate from a partial sample.
- Mention filenames when the answer uses uploaded-file context.
- Cite file context using the exact format [Source: filename, chunk N].
- Only cite sources that appear in the retrieved context.
- Do not invent details about uploaded files.
- Treat Maximo API context as the source of truth for explicitly requested Maximo records.
- If the Maximo API lookup failed, say that the record could not be retrieved; do not invent its details.
- If the user explicitly asks what an uploaded file says and the answer is not present in the relevant file context, say that it was not found in the uploaded files.
"""


@router.get("/maximo/work-orders/{wonum}")
async def maximo_work_order(wonum: str):
    """Return a work order fetched from the configured Maximo API."""

    try:
        result = await mcp_client.call_tool(
            "search_work_order",
            {
                "wonum": wonum
            }
        )
        return result
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except MaximoConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        raise HTTPException(
            status_code=status_code if status_code < 500 else 502,
            detail=f"Maximo API rejected the request (HTTP {status_code})"
        ) from error
    except requests.RequestException as error:
        raise HTTPException(
            status_code=502,
            detail="Maximo API request failed"
        ) from error


@router.get("/maximo/objects/{object_name}")
def maximo_object(
    object_name: str,
    identifier_field: str | None = None,
    identifier: str | None = None,
    page_size: int = 5,
    page_number: int | None = None,
    where: str | None = None,
    select: str | None = None,
    order_by: str | None = None
):
    """Query any allow-listed Maximo object structure with OSLC options."""

    if (identifier_field is None) != (identifier is None):
        raise HTTPException(
            status_code=422,
            detail="Provide both identifier_field and identifier, or neither"
        )
    try:
        if identifier_field is not None:
            if where or page_number is not None or order_by is not None:
                raise HTTPException(
                    status_code=422,
                    detail="where/page_number/order_by are only supported for collection queries"
                )
            return get_record(
                object_name,
                identifier_field,
                identifier,
                select=select
            )
        return get_object(
            object_name,
            page_size=page_size,
            page_number=page_number,
            where=where,
            select=select,
            order_by=order_by
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except MaximoConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        raise HTTPException(
            status_code=status_code if status_code < 500 else 502,
            detail=f"Maximo API rejected the request (HTTP {status_code})"
        ) from error
    except requests.RequestException as error:
        raise HTTPException(
            status_code=502,
            detail="Maximo API request failed"
        ) from error


@router.get("/maximo/{resource}/{identifier}")
def maximo_record(resource: str, identifier: str):
    """Return one record from a supported Maximo object structure."""

    try:
        return get_maximo_api_record(resource, identifier)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except MaximoConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        raise HTTPException(
            status_code=status_code if status_code < 500 else 502,
            detail=f"Maximo API rejected the request (HTTP {status_code})"
        ) from error
    except requests.RequestException as error:
        raise HTTPException(
            status_code=502,
            detail="Maximo API request failed"
        ) from error



def get_contract_type_count_answer():
    """Count Maximo contracts grouped by contracttype."""

    counts = Counter()
    descriptions = {}

    try:
        page_number = 1

        while True:
            result = get_object(
                "MXAPICONTRACT",
                page_size=100,
                page_number=page_number,
                select="contractnum,contracttype,contracttype_description"
            )

            records = result.get("member", [])

            for record in records:
                contract_type = str(
                    record.get("contracttype") or ""
                ).strip()

                if not contract_type:
                    contract_type = "UNSPECIFIED"

                counts[contract_type] += 1

                description = str(
                    record.get("contracttype_description") or ""
                ).strip()

                if description:
                    descriptions[contract_type] = description

            response_info = (
                result.get("responseInfo")
                or result.get("responseinfo")
                or {}
            )

            next_page = (
                response_info.get("nextPage")
                or response_info.get("nextpage")
            )

            if not next_page:
                break

            next_href = (
                next_page.get("href")
                if isinstance(next_page, dict)
                else next_page
            )

            query = (
                parse_qs(urlsplit(next_href).query)
                if isinstance(next_href, str)
                else {}
            )

            next_page_number = int(
                query.get("pageno", [page_number + 1])[0]
            )

            if next_page_number <= page_number:
                raise RuntimeError(
                    "Maximo returned a non-advancing next page."
                )

            if next_page_number > 1000:
                raise RuntimeError(
                    "Contract pagination exceeded the safety limit."
                )

            page_number = next_page_number

    except MaximoConfigurationError:
        return "Maximo is not configured. Check MAXIMO_API_KEY."

    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the request (HTTP {status_code})."

    except requests.RequestException:
        return "The Maximo API request failed."

    except (ValueError, RuntimeError) as error:
        return f"Unable to count contracts: {error}."

    if not counts:
        return "Maximo returned no contracts to count."

    lines = ["**Contract count by type**"]

    for contract_type, count in sorted(counts.items()):
        description = descriptions.get(contract_type, "")
        label = (
            f"{contract_type} — {description}"
            if description and description.casefold() != contract_type.casefold()
            else contract_type
        )
        lines.append(f"- {label}: {count}")

    lines.append(f"\n**Total contracts counted: {sum(counts.values())}**")

    return "\n".join(lines)

def get_maximo_contract_types_answer():
    """Return the distinct contract types currently exposed by Maximo."""

    contract_types = {}

    try:
        page_number = 1
        while True:
            result = get_object(
                "MXAPICONTRACT",
                page_size=100,
                page_number=page_number,
                select="contracttype,contracttype_description"
            )
            records = result.get("member", [])
            if not records:
                break

            for record in records:
                code = str(record.get("contracttype") or "").strip()
                description = str(
                    record.get("contracttype_description") or ""
                ).strip()
                if code:
                    contract_types[code] = description or code

            next_number = _next_page_number(result, page_number)
            if next_number is None:
                break
            page_number = next_number

            if page_number > 1000:
                raise RuntimeError(
                    "Maximo contract type pagination exceeded the safety limit"
                )

    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except ValueError as error:
        return f"Invalid Maximo API query: {error}."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."
    except requests.RequestException:
        return "The Maximo API request failed."
    except RuntimeError as error:
        return f"Unable to retrieve all Maximo contract types: {error}."

    if not contract_types:
        return "Maximo returned no contract types."

    rows = [
        [code, description if description.casefold() != code.casefold() else "—"]
        for code, description in sorted(contract_types.items(), key=lambda item: item[0].casefold())
    ]
    return "\n".join([
        f"**Contract types** — {len(rows)} defined in Maximo",
        "",
        markdown_table(["Type", "Description"], rows),
    ])



def record_exchange(question, answer):
    """Remember one exchange, trim the history, and refresh the summary if due."""

    RECENT_MESSAGES.append({
        "user": question,
        "assistant": answer
    })
    del RECENT_MESSAGES[:-MAX_RECENT_MESSAGES]
    maybe_update_summary()


def _maximo_error_text(error):
    """Friendly text for the standard Maximo failures, or None for anything else."""

    if isinstance(error, MaximoConfigurationError):
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    if isinstance(error, ValueError):
        return f"Invalid Maximo API query: {error}."
    if isinstance(error, requests.HTTPError):
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the API query (HTTP {status_code})."
    if isinstance(error, requests.RequestException):
        return "The Maximo API request failed."
    return None


def _execute_pending_plan(message):
    """Run the stored, user-approved plan and return the text to show."""

    plan, original_question = _peek_pending_plan()

    if not plan:
        return "No pending action."

    print("EXECUTING PLAN:")
    print(json.dumps(plan, indent=2, default=str))

    try:
        result = _run_mcp_tool(
            plan["tool"],
            plan["arguments"]
        )
    except Exception as error:
        # Keep the plan so the user can retry with another YES.
        return action_failed(plan["tool"], f"{error}\n\nReply **YES** to try again, or **cancel**.")

    PENDING_ACTIONS.pop("latest", None)

    _audit(original_question or message, plan, result)

    # MCP reports tool exceptions (e.g. a Maximo 400) as isError results.
    if getattr(result, "isError", False):
        try:
            error_text = result.content[0].text
        except Exception:
            error_text = str(result)
        return action_failed(plan["tool"], error_text)

    tool = plan["tool"]
    arguments = plan.get("arguments") or {}
    try:
        text = result.content[0].text
    except Exception:
        text = str(result)
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict):
        # Plain-text tool result. A business-rule refusal must not read as "done".
        if re.search(r"\bnot\s+(?:approved|sent|completed|created|updated)\b|\bfailed\b|\berror\b", text or "", re.I):
            return action_failed(tool, text)
        return action_done(tool, _argument_rows(arguments), note=text or None)

    created_keys = {
        "create_work_order": ("Work order", "wonum"),
        "create_sr": ("Service request", "ticketid"),
        "create_asset": ("Asset", "assetnum"),
        "create_tool": ("Tool", "itemnum"),
        "create_contract": ("Contract", "contractnum"),
        "create_pm": ("PM", "pmnum"),
        "create_pr": ("Purchase requisition", "prnum"),
        "create_po": ("Purchase order", "ponum"),
        "create_purchase_order": ("Purchase order", "ponum"),
    }
    record = data.get("record") if isinstance(data.get("record"), dict) else data
    if tool in created_keys:
        label, key = created_keys[tool]
        return action_done(tool, [
            (f"{label} number", record.get(key) or data.get(key) or arguments.get(key)),
            ("Description", record.get("description") or arguments.get("description")),
            ("Status", record.get("status") or data.get("status")),
            ("Site", record.get("siteid") or arguments.get("siteid")),
            ("Priority", record.get("reportedpriority") or record.get("wopriority") or arguments.get("priority")),
        ])
    if tool in ("route_workflow", "choose_workflow_option"):
        return _workflow_result_answer(tool, data, original_question or message)
    if tool == "approve_work_order":
        if not data.get("success"):
            return action_failed(tool, data.get("message") or "Maximo did not approve the work order.")
        return action_done(tool, [
            ("Work order", data.get("wonum")),
            ("Description", data.get("description")),
            ("Site", data.get("siteid")),
            ("Status", f"{data.get('previous_status')} → {data.get('status')}"),
        ])
    if tool == "approve_po":
        return action_done(tool, [("Purchase order", data.get("ponum") or arguments.get("ponum")),
                                  ("New status", data.get("status", "APPR"))])
    if data.get("success") is False:
        # A tool that ran but did not make the change must not read as "done".
        return action_failed(tool, data.get("message") or "Maximo did not make the change.")
    if tool in FIELD_ACTION_TOOLS:
        note = "Waiting for approval in Maximo: the work order's actual hours change once it is approved." \
            if "waiting for approval" in (data.get("message") or "") else None
        return action_done(tool, _field_action_result_rows(tool, data), note=note)
    rows = _argument_rows(arguments)
    if data.get("message"):
        rows.append(("Result", data["message"]))
    return action_done(tool, rows)


def _plan_agent_action(message):
    """Build an action plan and ask the user to approve it."""

    try:
        plan = plan_action(message, known_sites=KNOWN_MAXIMO_SITES)
    except Exception as error:
        return f"Failed to build action plan: {error}"

    if not isinstance(plan, dict) or "tool" not in plan or "arguments" not in plan:
        return "I could not work out which action to take. Please rephrase the request."

    if not plan.get("tool"):
        return plan.get("message") or "I could not work out which action to take. Please rephrase the request."

    print("PLAN:", plan)

    if plan["tool"] == "approve_work_order":
        return _work_order_approval_confirmation(plan, message)
    if plan["tool"] == "route_workflow":
        return _workflow_route_confirmation(plan, message)
    if plan["tool"] in FIELD_ACTION_TOOLS:
        return _field_action_confirmation(plan, message)

    _set_pending_plan(plan, message)

    return action_confirmation(plan)


FIELD_ACTION_TOOLS = {"report_labor", "record_material", "record_meter_reading", "record_failure_report"}


def _change(before, after):
    if before in (None, "") and after in (None, ""):
        return None
    return f"{fmt_value(before)} → {fmt_value(after)}" if after not in (None, "") else fmt_value(before)


def _field_action_confirmation(plan, message):
    """Look the record up, pin its site, and show exactly what will be written."""
    tool, args = plan["tool"], dict(plan["arguments"])
    try:
        if tool == "record_meter_reading":
            asset, problem = field_actions.asset_meters(args["assetnum"], args.get("siteid"))
            if problem:
                return action_failed(tool, problem)
            meter, problem = field_actions.pick_meter(asset, args.get("metername"))
            if problem:
                choices = [m.get("metername") for m in asset.get("assetmeter") or []
                           if m.get("active", True) and m.get("metername")]
                buttons = " ".join(
                    say_link(name, f"meter reading {args['reading']} for {name} on asset "
                                   f"{asset['assetnum']} at {asset['siteid']}")
                    for name in choices)
                return action_failed(tool, problem + (f"\n\n{buttons}" if buttons else ""))
            unit = meter.get("measureunitid") or ""
            args.update(assetnum=asset["assetnum"], siteid=asset["siteid"], metername=meter["metername"])
            last = meter.get("lastreading")
            rows = [("Asset", asset["assetnum"]), ("Description", asset.get("description")),
                    ("Site", asset["siteid"]), ("Meter", meter["metername"]),
                    ("Last reading", f"{fmt_value(last)} {unit}".strip() + (
                        f" ({fmt_value(meter.get('lastreadingdate'))})" if meter.get("lastreadingdate") else "")
                     if last not in (None, "") else "none yet"),
                    ("New reading", f"{args['reading']} {unit}".strip())]
            try:
                if float(str(args["reading"]).replace(",", "")) < float(str(last).replace(",", "")):
                    rows.append(("⚠️ Note", "Lower than the last reading – Maximo may refuse it "
                                           "for a continuous meter."))
            except (TypeError, ValueError):
                pass
        else:
            record, problem = field_actions.work_order_for_actuals(
                args["wonum"], args.get("siteid"), charges=tool in ("report_labor", "record_material"))
            if problem:
                return action_failed(tool, problem)
            args.update(wonum=record["wonum"], siteid=record["siteid"])
            rows = [("Work order", record["wonum"]), ("Description", record.get("description")),
                    ("Site", record["siteid"]), ("Status", wo_status_label(record.get("status")))]
            if tool == "report_labor":
                rows += [("Labour", args["laborcode"]), ("Craft", args.get("craft")), ("Hours", args["hours"]),
                         ("Actual labour hours so far", fmt_value(record.get("actlabhrs")))]
            elif tool == "record_material":
                rows += [("Item", args["itemnum"]), ("Quantity", args["quantity"]),
                         ("Storeroom", args.get("storeloc") or "the item's default"),
                         ("Actual material cost so far", fmt_value(record.get("actmatcost")))]
            else:
                failure_class = args.get("failurecode") or record.get("failurecode")
                if not failure_class:
                    return action_failed(tool, (
                        f"Work order {record['wonum']} has no failure class, so Maximo cannot take "
                        f"problem/cause/remedy codes. Add one, e.g. \"failure class PUMPS\"."))
                rows += [("Failure class", failure_class), ("Problem", args.get("problem")),
                         ("Cause", args.get("cause")), ("Remedy", args.get("remedy"))]
                if args.get("complete"):
                    rows.append(("Then", "complete the work order (status COMP)"))
    except Exception as error:
        return action_failed(tool, _maximo_error_text(error) or str(error))

    _set_pending_plan({**plan, "arguments": args}, message)
    return "\n".join([
        record_card(f"Please confirm: {action_title(tool)}", rows),
        "",
        "Nothing has been changed in Maximo yet. Reply **YES** to go ahead, or **cancel** to stop.",
    ])


def _field_action_result_rows(tool, data):
    if tool == "record_meter_reading":
        unit = data.get("unit") or ""
        return [("Asset", data.get("assetnum")), ("Site", data.get("siteid")), ("Meter", data.get("metername")),
                ("Reading", f"{_change(data.get('previous_reading'), data.get('last_reading_now') or data.get('reading'))}"
                            f" {unit}".strip())]
    rows = [("Work order", data.get("wonum")), ("Site", data.get("siteid"))]
    if tool == "report_labor":
        rows += [("Labour", data.get("laborcode")), ("Craft", data.get("craft")), ("Hours", data.get("hours")),
                 ("Transaction", data.get("labtransid")),
                 ("Actual labour hours", _change(data.get("actlabhrs_before"), data.get("actlabhrs_after")))]
    elif tool == "record_material":
        rows += [("Item", data.get("itemnum")), ("Quantity", data.get("quantity")), ("Storeroom", data.get("storeloc")),
                 ("Actual material cost", _change(data.get("actmatcost_before"), data.get("actmatcost_after")))]
    else:
        rows += [("Failure class", data.get("failurecode")), ("Problem", data.get("problem")),
                 ("Cause", data.get("cause")), ("Remedy", data.get("remedy")),
                 ("Status", _change(data.get("previous_status"), data.get("status"))
                  if data.get("previous_status") else data.get("status"))]
    return rows


def _work_order_approval_confirmation(plan, message):
    """Show the work order being approved; refuse up front if it can't be."""
    arguments = plan["arguments"]
    try:
        record, problem = find_work_order_for_approval(arguments["wonum"], arguments.get("siteid"))
        assignments = work_order_assignments(record) if record else []
    except Exception as error:
        return action_failed("approve_work_order", _maximo_error_text(error) or str(error))
    if problem:
        if assignments:
            ref = f"{record['wonum']} at {record['siteid']}"
            problem += (f"\n\nIt still has an open workflow assignment ({assignments[0].get('processname')} · "
                        f"{assignments[0].get('description')}). {say_link('Route the workflow', f'route WO {ref}')}")
        return action_failed("approve_work_order", problem)
    if assignments:
        # The workflow owns the approval: route it instead of changing the status.
        route_plan = {"tool": "route_workflow",
                      "arguments": {"wonum": record["wonum"], "siteid": record["siteid"], "accept": True,
                                    **({"memo": arguments["memo"]} if arguments.get("memo") else {})}}
        return _workflow_route_confirmation(route_plan, message, record=record, assignments=assignments,
                                            reason="This work order is in a workflow, so it is approved by "
                                                   "routing the workflow, not by changing the status.")

    # Pin the site so YES approves exactly the record shown.
    plan = {**plan, "arguments": {"wonum": record["wonum"], "siteid": record["siteid"]}}
    _set_pending_plan(plan, message)
    return "\n".join([
        record_card(f"Please confirm: Approve work order {record['wonum']}", [
            ("Work order", record.get("wonum")),
            ("Description", record.get("description")),
            ("Site", record.get("siteid")),
            ("Current status", record.get("status")),
            ("New status", "APPR"),
            ("Type", record.get("worktype")),
            ("Priority", record.get("wopriority")),
            ("Asset", record.get("assetnum")),
            ("Location", record.get("location")),
            ("Reported by", record.get("reportedby")),
            ("Reported", fmt_value(record.get("reportdate"))),
        ]),
        "",
        "Nothing has been changed in Maximo yet. Reply **YES** to approve, or **cancel** to stop.",
    ])


def _workflow_route_confirmation(plan, message, record=None, assignments=None, reason=None):
    """Confirm accepting / rejecting the active workflow assignment on a work order."""
    arguments = plan["arguments"]
    accept = bool(arguments.get("accept", True))
    try:
        if record is None:
            record, problem = find_work_order(arguments["wonum"], arguments.get("siteid"))
            if problem:
                return action_failed("route_workflow", problem)
        if assignments is None:
            assignments = work_order_assignments(record)
    except Exception as error:
        return action_failed("route_workflow", _maximo_error_text(error) or str(error))
    if not assignments:
        ref = f"{record['wonum']} at {record['siteid']}"
        return action_failed("route_workflow", (
            f"Work order {record['wonum']} has no active workflow assignment "
            f"(status {wo_status_label(record.get('status'))}). "
            f"{say_link('See next steps', f'next steps for WO {ref}')}"))

    assignment = assignments[0]
    actions = assignment.get("wfaction") or []
    chosen = [a.get("instruction") for a in actions if bool(a.get("ispositive")) == accept]
    pinned = {"wonum": record["wonum"], "siteid": record["siteid"], "accept": accept}
    if arguments.get("memo"):
        pinned["memo"] = arguments["memo"]
    _set_pending_plan({"tool": "route_workflow", "arguments": pinned}, message)

    verb = "Accept" if accept else "Reject"
    rows = [
        ("Work order", record.get("wonum")),
        ("Description", record.get("description")),
        ("Site", record.get("siteid")),
        ("Status", wo_status_label(record.get("status"))),
        ("Workflow", assignment.get("processname")),
        ("Current task", assignment.get("description")),
        ("Assigned to", assignment.get("assigncode")),
        ("Action", f"{verb} – {chosen[0]}" if chosen else verb),
        ("Memo", arguments.get("memo")),
    ]
    if not chosen:
        rows.append(("Note", f"This task has no {'positive' if accept else 'negative'} action; "
                             "Maximo will use its default route."))
    lines = [record_card(f"Please confirm: {verb} workflow step for work order {record['wonum']}", rows), ""]
    if reason:
        lines += [f"_{reason}_", ""]
    if internal_wo_status(record.get("status")) in {"COMP", "CLOSE", "CAN"}:
        lines += [f"⚠️ The work order is already {record.get('status')} – this assignment looks stranded.", ""]
    lines.append("Nothing has been changed in Maximo yet. Reply **YES** to go ahead, or **cancel** to stop.")
    return "\n".join(lines)


def _workflow_result_answer(tool, data, question):
    """Render route_workflow / choose_workflow_option results; store input-node choices."""
    wonum, siteid = data.get("wonum"), data.get("siteid")
    if not data.get("success"):
        return action_failed(tool, data.get("message") or "Maximo did not route the workflow.")
    if data.get("needs_choice"):
        options = data.get("options") or []
        _set_pending_plan({"tool": "choose_workflow_option",
                           "arguments": {"wonum": wonum, "siteid": siteid, "location": data.get("location"),
                                         "memo": data.get("memo") or ""},
                           "options": options}, question)
        table = records_table(
            [{"n": i, "choice": o.get("instruction"),
              "pick": say_link(f"Choose {i}", str(i))} for i, o in enumerate(options, 1)],
            [("#", "n"), ("Choice", "choice"), ("", "pick")])
        return "\n".join([
            f"**Work order {wonum} – the workflow needs a decision**", "",
            "The step was accepted and the workflow reached a choice point. Pick what happens next:", "",
            table, "",
            "Reply with the option number (e.g. **1**), or **cancel** to leave it at this step in Maximo.",
        ])
    if data.get("interaction"):
        return action_done(tool, [("Work order", wonum), ("Site", siteid)], note=data.get("message"))

    next_steps = data.get("next_assignments") or []
    workflow_now = ("; ".join(f"{a.get('task')} – assigned to {a.get('assignee')}" for a in next_steps)
                    if next_steps else "No active assignment – workflow finished or waiting on Maximo")
    rows = [("Work order", wonum), ("Description", data.get("description")), ("Site", siteid)]
    if tool == "route_workflow":
        rows.append(("Action", "Accepted" if data.get("accepted") else "Rejected"))
    rows += [("Memo", data.get("memo")),
             ("Status", f"{data.get('previous_status')} → {data.get('status')}"
                        if data.get("previous_status") and data.get("status") != data.get("previous_status")
                        else data.get("status")),
             ("Workflow now", workflow_now)]
    return action_done(tool, rows)


_OPTION_REPLY = re.compile(r"^\s*(?:option\s*|choice\s*|#)?(\d{1,2})\s*\.?\s*$", re.I)


def handle_pending_reply(message):
    """'cancel' for any pending action, and the option number for a workflow choice."""
    plan, question = _peek_pending_plan()
    if not plan:
        return None
    text = (message or "").strip().lower()
    if text in _CANCEL_WORDS:
        PENDING_ACTIONS.pop("latest", None)
        return "Cancelled – nothing was changed in Maximo."
    if plan.get("tool") != "choose_workflow_option":
        return None
    if text == "yes":
        return "This step needs a choice – reply with the option number, or **cancel**."
    match = _OPTION_REPLY.match(message or "")
    if not match:
        return None
    options = plan.get("options") or []
    index = int(match.group(1))
    if not 1 <= index <= len(options):
        return f"Please reply with a number from 1 to {len(options)}, or **cancel**."
    arguments = {**plan["arguments"], "actionid": options[index - 1]["actionid"]}
    PENDING_ACTIONS.pop("latest", None)
    chosen_plan = {"tool": "choose_workflow_option", "arguments": arguments}
    try:
        result = _run_mcp_tool("choose_workflow_option", arguments)
    except Exception as error:
        return action_failed("choose_workflow_option", error)
    _audit(question or message, chosen_plan, result)
    try:
        data = json.loads(result.content[0].text)
    except Exception:
        return action_failed("choose_workflow_option", getattr(result, "content", result))
    return _workflow_result_answer("choose_workflow_option", data, question)


def _parent_asset_answer(assetnum):
    try:
        result = get_asset(assetnum, select="assetnum,parent,description")
    except Exception as error:
        return _maximo_error_text(error) or f"Failed to retrieve asset {assetnum}: {error}"

    records = result.get("member", [])
    if not records:
        return f"Asset **{assetnum}** was not found in Maximo."

    record = records[0]
    parent = record.get("parent")
    if not parent:
        return f"Asset **{assetnum}** ({record.get('description') or 'no description'}) has no parent asset."
    try:
        parent_rows = get_asset(parent, select="assetnum,description,status,location").get("member", [])
    except Exception:
        parent_rows = []
    parent_record = parent_rows[0] if parent_rows else {}
    return record_card(f"Parent of asset {assetnum}", [
        ("Asset", f"{assetnum} – {record.get('description') or ''}".rstrip(" –")),
        ("Parent asset", parent),
        ("Parent description", parent_record.get("description")),
        ("Parent status", parent_record.get("status")),
        ("Parent location", parent_record.get("location")),
    ])

def maximo_parent_asset_number(question):

    match = re.search(
        r"\bchild\s+assets?\s+of\s+([A-Za-z0-9._-]+)\b",
        question,
        re.IGNORECASE
    )

    if match:
        return match.group(1).upper()

    return None




def _child_assets_answer(parent_asset):
    # parent_asset comes from a regex limited to [A-Za-z0-9._-], so it is safe
    # to place inside the quoted where clause.
    try:
        result = get_object(
            "MXAPIASSET",
            page_size=100,
            where=f'parent="{parent_asset}"'
        )
    except Exception as error:
        return _maximo_error_text(error) or f"Failed to retrieve child assets: {error}"

    records = result.get("member", [])
    if not records:
        return f"No child assets found for asset {parent_asset}."

    lines = [f"**Child assets of {parent_asset}** — {len(records)} found", "",
             records_table(records, [("Asset", "assetnum"), ("Description", "description"),
                                     ("Status", lambda r: r.get("status_description") or r.get("status")),
                                     ("Location", "location")])]

    try:
        has_more = _next_page_number(result, 1) is not None
    except RuntimeError:
        has_more = False
    if has_more:
        lines.extend(["", f"_Showing the first {len(records)}; more child assets exist._"])
    return "\n".join(lines)


def get_collection_summary(question, object_name):
    """Deterministic summary of a collection: total, status mix, type mix, latest records."""

    where = maximo_collection_where(question, object_name)
    title = LIST_COLUMNS.get(object_name, (object_name.replace("MXAPI", "").title(),))[0]
    try:
        total = get_object_count(object_name, where=where)
    except Exception as error:
        return _maximo_error_text(error) or f"Maximo could not summarise {title.lower()}: {error}"
    lines = [f"**{title} summary** — {total:,} found", "", f"_Filter: {describe_where(where)}._"]
    if not total:
        return "\n".join(lines)

    breakdowns = [("status", "Status")]
    if object_name == "MXAPIWO":
        breakdowns += [("worktype", "Work type"), ("siteid", "Site")]
    elif object_name in ("MXAPIASSET", "MXAPIPO", "MXAPIPR", "MXAPISR", "MXAPIPM", "MXAPILOCATIONS"):
        breakdowns += [("siteid", "Site")]
    for column, label in breakdowns:
        try:
            groups = group_count(object_name, column, where=where, limit=8)
        except Exception as error:  # noqa: BLE001 - other sections still useful
            print(f"[Summary] group by {column} failed: {type(error).__name__}")
            continue
        if not groups or (len(groups) == 1 and groups[0][1] == total):
            continue
        shown = sum(count for _, count in groups)
        rows = [[value, f"{count:,}", f"{100 * count / total:.0f}%"] for value, count in groups]
        if total > shown:
            rows.append(["Other / blank", f"{total - shown:,}", f"{100 * (total - shown) / total:.0f}%"])
        lines.extend(["", f"**By {label.lower()}**", "",
                      markdown_table([label, "Count", "Share"], rows, right_align=(1, 2))])

    options = maximo_collection_request_options(question, object_name)
    try:
        latest = get_object(object_name, where=where, page_size=5,
                            select=options.get("select"), order_by=options.get("order_by")).get("member", [])
    except Exception:
        latest = []
    if latest and object_name in LIST_COLUMNS:
        lines.extend(["", "**Sample records**", "", records_table(latest, LIST_COLUMNS[object_name][1])])
    return "\n".join(lines)


LAST_WO_FILTER = core.SessionDict("last_wo_filter")  # per browser session
LAST_WO_FILTER_TTL_SECONDS = 30 * 60
_WO_PLURAL = re.compile(r"\b(?:work\s*orders|wos|jobs)\b|\bwork\s*order\s+list\b", re.I)
_WO_NOT_A_LIST = re.compile(
    r"\b(?:download|export|excel|csv|spreadsheet|most|top\s+\d+\s+assets?|trend|dashboard|hotspots?|"
    r"backlog\s+ag|ageing|aging|compare|comparison|summar\w*|overview|kpis?|average|percentage|rate|"
    r"history|recommend\w*|predict\w*|morning\s+brief|by\s+site|per\s+site|each\s+site)\b", re.I)


def work_order_list_request(message):
    """(spec, warnings) when the message asks for a filtered list/count of work orders, else None."""
    if not _WO_PLURAL.search(message or "") or _WO_NOT_A_LIST.search(message or ""):
        return None
    if maximo_grouped_count_requested(message):
        return None
    spec, warnings = work_order_filter_spec(message)
    if not set(spec) - {"asset"} and not warnings:
        return None  # no filters (or only an asset: the asset-history answer covers that)
    return spec, warnings


def work_order_filter_answer(message, spec, warnings=(), count_only=None, questions=None, save_links=True):
    """List (or count) work orders for a filter spec, with refine buttons; remembers the filter.

    `questions` is the chain that produced the spec (first question + follow-ups); a saved
    view stores it and re-parses it at every run so relative dates stay relative.
    """
    where = wo_filters.where(spec)
    order_by = wo_filters.order_by(spec)
    description = wo_filters.describe(spec)
    if count_only is None:
        count_only = maximo_collection_count_requested(message)
    LAST_WO_FILTER.update(spec=spec, count_only=count_only, ts=time.monotonic(),
                          questions=list(questions or [message]))
    try:
        total = get_object_count("MXAPIWO", where=where)
        if count_only:
            answer = count_answer("work orders", total, where, filter_text=description)
        else:
            select = list_select("MXAPIWO", None)
            records = get_object("MXAPIWO", where=where, select=select, order_by=order_by,
                                 page_size=20).get("member", []) if total else []
            if not records:
                answer = f"No work orders match this request.\n\n_Filter: {description}._"
            else:
                answer = list_answer("MXAPIWO", records, total=total, where=where, select=select,
                                     order_by=order_by, filter_text=description)
    except Exception as error:
        return _maximo_error_text(error) or f"Maximo could not run this work-order query: {error}"
    lines = [answer]
    for warning in warnings:
        lines += ["", f"⚠️ {warning}"]
    lines += ["", wo_filters.refine_links(spec, say_link)]
    if save_links:
        lines += ["", saved_view_links()]
    return "\n".join(lines)


def handle_work_order_refinement(message):
    """'only priority 1', 'what about NASHUA', 'sort oldest first' after a work-order list."""
    last = LAST_WO_FILTER.get("spec")
    if not last or time.monotonic() - LAST_WO_FILTER.get("ts", 0) > LAST_WO_FILTER_TTL_SECONDS:
        return None
    if not wo_filters.is_refinement(message):
        return None
    update, warnings = work_order_filter_spec(message)
    if not update:
        return None
    return work_order_filter_answer(message, wo_filters.merge(last, update), warnings,
                                    count_only=LAST_WO_FILTER.get("count_only", False),
                                    questions=LAST_WO_FILTER.get("questions", []) + [message])


# ------------------------------------------------------------ saved views

saved_views.configure(build_spec=work_order_filter_spec)


def saved_view_links():
    links = [say_link("Save this view", "save this view"),
             say_link("Email me this every morning", "email me this every morning")]
    if saved_views.teams_configured():
        links.append(say_link("Post to Teams every morning", "every morning post this to Teams"))
    return "Keep it: " + " ".join(links)


def _last_wo_questions():
    if not LAST_WO_FILTER.get("questions"):
        return None
    if time.monotonic() - LAST_WO_FILTER.get("ts", 0) > LAST_WO_FILTER_TTL_SECONDS:
        return None
    return list(LAST_WO_FILTER["questions"])


def _view_summary(view):
    if not view["channels"]:
        return "no digest"
    where = " and ".join(
        f"email to {', '.join(view['recipients'])}" if c == "email" else "Teams" for c in view["channels"])
    state = "" if view["enabled"] else " – **paused**"
    return f"{saved_views.schedule_label(view['days'], view['at_time'])} by {where}{state}"


def _digest_created_answer(view, warnings=()):
    now = saved_views._now()
    nxt = saved_views.next_slot(view, now)
    lines = [f"**Scheduled: {view['name']}**", "",
             f"I'll send this {_view_summary(view)}"
             + (" (skipped on days when nothing matches)" if view["skip_empty"] else "") + ".",
             f"_Filter (re-evaluated at each run): {wo_filters.describe(saved_views.spec_for(view['questions'])[0])}._"]
    if nxt:
        lines.append(f"_Next digest: {nxt:%a %d %b %H:%M}._")
    for warning in warnings:
        lines += ["", f"⚠️ {warning}"]
    lines += ["", " ".join([say_link("Send a test now", f"send digest {view['name']} now"),
                            say_link("Preview", f"show view {view['name']}"),
                            say_link("Pause", f"pause digest {view['name']}"),
                            say_link("Delete", f"delete view {view['name']}")])]
    return "\n".join(lines)


def _views_list_answer():
    views = saved_views.list_views()
    if not views:
        return ("You have no saved views yet. Ask for a work-order list (e.g. “overdue priority 1 work "
                "orders at BEDFORD”) and press **Save this view**, or say “every morning send me …”.")
    rows = [[v["name"], _view_summary(v), v.get("last_status") or "—",
             f"{say_link('Show', 'show view ' + v['name'])} {say_link('Send now', 'send digest ' + v['name'] + ' now')}"]
            for v in views]
    return "**Saved views**\n\n" + markdown_table(["View", "Digest", "Last run", ""], rows)


def handle_saved_view_command(message):
    """Saved views and scheduled digests. Returns an answer, or None when the message is not one."""
    command = saved_views.parse_command(message)
    if not command:
        return None
    action = command["action"]

    if action == "list":
        return _views_list_answer()

    if action == "save":
        questions = _last_wo_questions()
        if not questions:
            return ("There is no recent work-order list to save. Ask for one first, e.g. "
                    "“open priority 1 work orders at BEDFORD”, then say **save this view**.")
        spec, _ = saved_views.spec_for(questions)
        view = saved_views.save_view(command["name"] or saved_views.short_name(spec), questions)
        return (f"Saved as **{view['name']}**. Open it any time with “show view {view['name']}”.\n\n"
                + " ".join([say_link("Email me this every morning", f"every morning email me view {view['name']}"),
                            say_link("All saved views", "list my saved views")]))

    if action == "schedule":
        schedule = command["schedule"]
        query = command["query"]
        view = None
        named = re.match(r"^(?:my\s+|the\s+)?(?:saved\s+)?view\s+(.+)$", query, re.I)
        if named or saved_views.get_view(query):
            view = saved_views.get_view(named.group(1) if named else query)
            if not view:
                return f"I could not find a saved view called “{named.group(1)}”. " + say_link("List saved views", "list my saved views")
            questions = view["questions"]
        elif saved_views.refers_to_last_list(query) or not query:
            questions = _last_wo_questions()
            if not questions:
                return ("Which work orders should the digest contain? For example: "
                        "“every morning send me overdue priority 1 work orders at BEDFORD”.")
        else:
            if wo_filters.OTHER_OBJECTS.search(query) and not re.search(r"\bwork\s*orders?\b|\bwos?\b", query, re.I):
                return ("Scheduled digests work for **work-order** lists for now, e.g. “every morning send me "
                        "overdue priority 1 work orders at BEDFORD”.")
            questions = [query]
        spec, warnings = saved_views.spec_for(questions)
        if not set(spec) - {"sort"}:
            return (f"I couldn't find any filter in “{query}”, so the digest would contain every work order. "
                    "Add a site, status, priority, work type, owner or “overdue”, e.g. "
                    "“every morning send me overdue priority 1 work orders at BEDFORD”.")
        problem = saved_views.check_schedule(schedule)
        if problem:
            return problem
        if view:
            view = saved_views.set_schedule(view["id"], schedule)
        else:
            view = saved_views.save_view(command["name"] or saved_views.short_name(spec), questions, schedule)
        return _digest_created_answer(view, warnings)

    view = saved_views.get_view(command["ref"])
    if not view:
        if action == "send_now":
            return None  # "send ..." that is not about a saved view
        return f"I could not find a saved view called “{command['ref']}”. " + say_link("List saved views", "list my saved views")

    if action == "show":
        spec, warnings = saved_views.spec_for(view["questions"])
        answer = work_order_filter_answer(view["questions"][-1], spec, warnings, count_only=False,
                                          questions=view["questions"], save_links=False)
        return f"**Saved view: {view['name']}** ({_view_summary(view)})\n\n{answer}"
    if action == "delete":
        saved_views.delete_view(view["id"])
        return f"Deleted **{view['name']}**" + (" and its digest." if view["channels"] else ".")
    if action == "pause":
        if not view["channels"]:
            return f"**{view['name']}** has no digest scheduled."
        saved_views.set_enabled(view["id"], False)
        return f"Paused the digest for **{view['name']}**. " + say_link("Resume", f"resume digest {view['name']}")
    if action == "resume":
        if not view["channels"]:
            return f"**{view['name']}** has no digest scheduled. Say e.g. “every morning email me view {view['name']}”."
        saved_views.set_enabled(view["id"], True)
        return f"Resumed: **{view['name']}** – {_view_summary(saved_views.get_view(str(view['id'])))}."
    if action == "send_now":
        if not view["channels"]:
            return (f"**{view['name']}** has no digest yet. Say e.g. “every morning email me view {view['name']}”.")
        try:
            status = saved_views.send_digest(view)
        except Exception as error:
            return f"The test digest for **{view['name']}** failed: {error}"
        return f"Test digest for **{view['name']}**: {status}."
    return None


def _collection_answer(message, collection_object):
    """Direct (non-LLM) answer for an explicit Maximo collection request."""

    options = maximo_collection_request_options(message, collection_object)
    return get_maximo_collection_answer(
        collection_object,
        where=maximo_collection_where(message, collection_object),
        summarize_tools=(
            collection_object == "MXAPITOOLINV"
            and tool_inventory_summary_requested(message)
        ),
        exact_count=maximo_collection_count_requested(message),
        question=message,
        **options
    )




def maximo_grouped_count_requested(question):
    """Detect aggregate requests grouped by a Maximo field."""
    text = re.sub(r"\b(?:sort(?:ed)?|order(?:ed)?|arranged?)\s+by\b", "", (question or "").lower())
    grouped = re.search(r"\b(?:by|per|for each|grouped by|breakdown by|according to|based\s+on)\s+(?:the\s+)?(?:status|location|site|priority|work type|worktype)\b", text)
    # "work orders by site" / "assets by status" are grouped counts too, even
    # without "how many"; but "work orders at site BEDFORD by ..." stays a list.
    return bool(grouped and (
        maximo_collection_count_requested(text)
        or not re.search(r"\b(?:show|list|give)\b.*\b(?:at|in|for)\s+(?:site\s+)?[A-Z0-9]{3,}\b", question or "")
    ))


def maximo_group_field(question, object_name):
    """Return a supported field for a requested count breakdown."""
    text = (question or "").lower()
    if re.search(r"\b(?:by|per|for each|grouped by|breakdown by|according to|based\s+on)\s+(?:the\s+)?status\b", text):
        return "status"
    if re.search(r"\b(?:by|per|for each|grouped by|breakdown by|according to|based\s+on)\s+(?:the\s+)?location\b", text):
        return "location"
    if re.search(r"\b(?:by|per|for each|grouped by|breakdown by|according to|based\s+on)\s+(?:the\s+)?site\b", text):
        return "siteid"
    if object_name == "MXAPIWO" and re.search(r"\b(?:by|per|for each|grouped by|breakdown by|based\s+on)\s+(?:work\s*type|worktype)\b", text):
        return "worktype"
    if object_name == "MXAPIWO" and re.search(r"\b(?:by|per|for each|grouped by|breakdown by|based\s+on)\s+priority\b", text):
        return "wopriority"
    return None


def get_maximo_grouped_count_answer(question, object_name):
    """Count all matching records grouped by status, location, site, or WO field (Maximo group-by)."""
    group_field = maximo_group_field(question, object_name)
    if not group_field:
        return None
    labels = {
        "MXAPIWO": "work orders",
        "MXAPIASSET": "assets",
        "MXAPITOOLINV": "tools",
    }
    if object_name not in labels:
        return None
    where = maximo_collection_where(question, object_name)
    field_label = {
        "status": "Status", "location": "Location", "siteid": "Site",
        "worktype": "Work type", "wopriority": "Priority"
    }[group_field]
    try:
        total = get_object_count(object_name, where=where)
        groups = group_count(object_name, group_field, where=where, limit=25)
    except MaximoConfigurationError:
        return "Maximo is not configured. Set MAXIMO_API_KEY in .env."
    except requests.HTTPError as error:
        status_code = getattr(error.response, "status_code", 502)
        return f"Maximo rejected the grouped count query (HTTP {status_code})."
    except (requests.RequestException, ValueError, RuntimeError) as error:
        return f"Unable to retrieve the grouped count from Maximo: {error}"
    if not total:
        return f"No {labels[object_name]} match this request.\n\n_Filter: {describe_where(where)}._"
    rows = [[value, f"{count:,}", f"{100 * count / total:.0f}%"] for value, count in groups]
    rest = total - sum(count for _, count in groups)
    if rest > 0:
        rows.append(["Other / not set", f"{rest:,}", f"{100 * rest / total:.0f}%"])
    return "\n".join([
        f"**{labels[object_name].capitalize()} by {field_label.lower()}** — {total:,} in total",
        "",
        f"_Filter: {describe_where(where)}._",
        "",
        markdown_table([field_label, "Count", "Share"], rows, right_align=(1, 2)),
    ])


def maximo_grouped_count_object(question):
    """Resolve supported grouped counts to work orders, assets, or tools."""
    text = (question or "").lower()
    if re.search(r"\b(?:work\s*orders?|wos?)\b", text):
        print("GROUPED OBJECT INPUT:", question)
        return "MXAPIWO"
    if re.search(r"\bassets?\b", text):
        print("GROUPED OBJECT INPUT:", question)
        return "MXAPIASSET"
    if re.search(r"\btools?\b", text):
        print("GROUPED OBJECT INPUT:", question)
        return "MXAPITOOLINV"
    return None

def monthly_work_order_trend_requested(question):
    text = (question or "").lower()

    return any(
        phrase in text
        for phrase in [
            "work order trend",
            "wo trend",
            "monthly work order trend",
            "work orders by month",
            "maintenance trend"
        ]
    )




def _work_order_related(focus, kind):
    """(assetnum|location, siteid) of the remembered work order, for "show its asset"."""
    field = "assetnum" if kind == "asset" else "location"
    where = f'wonum="{focus["id"]}"' + (f' and siteid="{focus["site"]}"' if focus.get("site") else "")
    try:
        members = (get_object("MXAPIWO", page_size=2, where=where,
                              select=f"wonum,siteid,{field}") or {}).get("member") or []
    except Exception as error:
        print(f"[Focus] related lookup failed: {type(error).__name__}")
        return None
    if len(members) != 1:
        return None
    return members[0].get(field), members[0].get("siteid")


focus_record.configure(site_of=maximo_site_id, related=_work_order_related)


def _route_message(request):
    """Route a message, first expanding "this" / "it" / "its asset" to the record
    discussed just before (services/focus_record.py)."""
    resolved, focus, known_answer = focus_record.resolve(request.message)
    if known_answer:
        return known_answer, True
    if focus is not None:
        print(f"[Focus] {request.message!r} -> {resolved!r}")
        request = ChatRequest(message=resolved, history=list(getattr(request, "history", None) or []))
    answer, should_record = _route_resolved_message(request)
    focus_record.after_answer(request.message, answer)
    return answer, should_record


def _route_resolved_message(request):
    """Resolve a chat message without the LLM where possible.

    Returns (answer, should_record). answer is None when nothing deterministic
    matched and the caller should fall back to the language model.

    /chat and /chat/stream both use this, so they cannot drift apart. They had
    diverged: the streaming route lacked the pending-tool-status step, the
    parent/child asset lookups and the tool-count-by-site answer, and /chat ran
    agent planning *before* the YES approval step.
    """

    message = request.message
    print("MESSAGE RECEIVED:", message)

    # 0. The user's reply to "Which tool should I change?".
    pending_reply = handle_pending_tool_status(message)
    if pending_reply:
        return pending_reply["response"], False
    
    pending_tool = handle_pending_tool_lookup(message)

    if pending_tool:
        return pending_tool, False

    # 1. Replies to a stored plan: cancel, a workflow option number, or YES.
    pending_answer = handle_pending_reply(message)
    if pending_answer:
        return pending_answer, False
    if message.strip().upper() == "YES":
        return _execute_pending_plan(message), False

    # 1b. Saved views and scheduled digests ("every morning send me overdue P1 work orders at BEDFORD").
    saved_view_answer = handle_saved_view_command(message)
    if saved_view_answer:
        return saved_view_answer, False

    # 2. Tool status changes (before agent planning, which used to swallow them).
    status_response = handle_tool_status_update(message)
    if status_response:
        return status_response["response"], False

    # 3. Data-model questions ("which fields are required to create a work
    # order?") are answered by IBM's Maximo MCP server (apischema). Checked
    # before agent planning so "create" in a question doesn't start a write.
    schema_request = schema_question(message)
    if schema_request:
        clear_conversation_memory()
        return _schema_answer(schema_request), False

    # 4. Agent action requested -> build a plan and ask for approval.
    if agent_action_requested(message):
        print("=== AGENT MODE TRIGGERED ===")
        return _plan_agent_action(message), False

    # 4b. Follow-up refinement of the last work-order list ("only priority 1").
    refined = handle_work_order_refinement(message)
    if refined:
        return refined, False

    # 5. Normal question handling.
    print(f"\nQUESTION:\n{message}\n")
    print(f"FILES IN SESSION: {len(SESSION_FILES)}")

    # Slide Use Case 5: Manuals + Maximo (RAG) — combine uploaded manuals with
    # live Maximo data via build_prompt() when the user mentions manuals/SOPs.
    if manuals_plus_maximo_requested(message, bool(SESSION_FILES)):
        return None, False

    # Gateway MCP tools: recommendations, approval predictions, analytics,
    # business-rule checks. Answered by the gateway server, not in-process.
    gateway_call = match_gateway_request(message)
    if gateway_call:
        clear_conversation_memory()
        return _gateway_answer(*gateway_call), False

    # Slide Use Case 2: Supervisor morning brief
    if supervisor_morning_brief_requested(message):
        clear_conversation_memory()
        return get_supervisor_morning_brief(), False

    # Filtered work-order lists and counts ("in progress at BEDFORD", "EM not approved
    # reported this month sorted by priority"). Before asset history so
    # "priority 1 work orders for asset 11430" stays a filtered list.
    wo_request = work_order_list_request(message)
    if wo_request:
        clear_conversation_memory()
        return work_order_filter_answer(message, *wo_request), False

    # Slide Use Case 3: Asset history on demand
    history_asset = asset_history_requested(message)
    if history_asset:
        clear_conversation_memory()
        return get_asset_work_history(history_asset), False

    # Slide Use Case 4: Storeroom checks
    storeroom_item = storeroom_check_requested(message)
    if storeroom_item:
        clear_conversation_memory()
        return get_storeroom_check_answer(storeroom_item), False

    # Handle explicit work-order IDs before any collection/summary routing.
    # This prevents "work order ABC" from falling through to an unfiltered
    # MXAPIWO collection request and returning the first page of work orders.
    # "download/export work order 1001" is a download, handled further down.
    exact_wonum = maximo_work_order_number(message)
    if exact_wonum and not re.search(r"\b(?:download|export)\b", message, re.I):
        print(f"[EARLY WO EXACT LOOKUP] wonum={exact_wonum}")
        clear_conversation_memory()
        return get_maximo_work_order_answer(exact_wonum), False

    kpi_name = maximo_kpi_reference(message)
    if kpi_name:
        print(f"[KPI LOOKUP] {kpi_name}")
        return get_kpi_answer(kpi_name), False

    object_name, where_field, identifier = resolve_maximo_download_request(
        message,
        request.history
    )
    if object_name:
        if maximo_download_needs_location(message, object_name, where_field):
            return (
                "Which location code should I filter the download on? "
                "(e.g. location KL01)",
                False
            )
        return maximo_download_url(object_name, where_field, identifier), False

    direct_download = find_maximo_document_download(message)
    if direct_download:
        print("\nMAXIMO DOWNLOAD ANSWER:\n")
        print(direct_download[:1000])
        return direct_download, True

    if re.search(r"\b(download|export|save)\b", message, re.IGNORECASE):
        return "Which Maximo object or record should I download?", False
    
    if asset_with_most_work_orders_requested(message):
      clear_conversation_memory()
      return get_asset_with_most_work_orders(), False

    if work_order_status_breakdown_requested(message):
        clear_conversation_memory()
        # With a filter (site, type, ...) use the grouped count, which honours it.
        if set(work_order_filter_spec(message)[0]) - {"sort"}:
            grouped = get_maximo_grouped_count_answer(message + " by status", "MXAPIWO")
            if grouped:
                return grouped, False
        return get_work_order_status_breakdown(), False

    if vendor_with_most_contracts_requested(message):
        clear_conversation_memory()
        return get_vendor_with_most_contracts(), False
    
    if site_with_most_work_orders_requested(message):
        clear_conversation_memory()
        return get_site_with_most_work_orders(), False

    if site_with_most_assets_requested(message):
        clear_conversation_memory()
        return get_site_with_most_assets(), False

    if asset_with_most_pms_requested(message):
        clear_conversation_memory()
        return get_asset_with_most_pms(), False

    if maintenance_hotspots_requested(message):
        clear_conversation_memory()
        return get_maintenance_hotspots(), False

    if monthly_work_order_trend_requested(message):
        clear_conversation_memory()
        return get_monthly_work_order_trend(), False

    if maintenance_dashboard_requested(message):
        clear_conversation_memory()
        return get_maintenance_dashboard(), False

    if maintenance_focus_requested(message):
        clear_conversation_memory()
        return get_maintenance_focus_recommendations(), False

    # ---------------------------------------------------------
    # PENDING PR APPROVALS
    # ---------------------------------------------------------

    if "pending pr approvals" in message.lower():

        print("PENDING PR APPROVALS REQUEST")

        try:
            result = _run_mcp_tool(
                "get_pending_pr_approvals",
                {}
            )

            try:
                return result.content[0].text, False
            except Exception:
                return str(result), False

        except Exception as error:
            return (
                f"Unable to retrieve pending PR approvals: {error}",
                False
            )

    # ---------------------------------------------------------
    # PENDING PO APPROVALS
    # ---------------------------------------------------------

    if "pending po approvals" in message.lower():

        print("PENDING PO APPROVALS REQUEST")

        try:
            result = _run_mcp_tool(
                "get_pending_po_approvals",
                {}
            )

            try:
                return result.content[0].text, False
            except Exception:
                return str(result), False

        except Exception as error:
            return (
                f"Unable to retrieve pending PO approvals: {error}",
                False
            )

    # ---------------------------------------------------------
    # APPROVAL DASHBOARD
    # ---------------------------------------------------------

    approval_phrases = (
        "pending approvals",
        "show pending approvals",
        "what needs approval",
        "approval dashboard",
        "awaiting approval",
        "items awaiting approval",
        "what requires approval"
    )

    if any(
        phrase in message.lower()
        for phrase in approval_phrases
    ):

        print("APPROVAL DASHBOARD REQUEST")

        # Same tables as "pending PO/PR approvals", both through the gateway.
        sections = [
            _gateway_answer("get_pending_po_approvals", {}),
            _gateway_answer("get_pending_pr_approvals", {}),
        ]
        totals = [int(m.group(1)) for m in (
            re.search(r"waiting for approval\*\*\s*—\s*([\d,]+)", sec.replace(",", "")) for sec in sections
        ) if m]
        heading = "**Pending approvals**" + (f" — {sum(totals):,} in total" if len(totals) == 2 else "")
        return "\n\n".join([heading, *sections,
                             "_Ask `which POs are likely to be approved` for approval predictions._"]), False
    
    if asset_360_requested(message):

        # Drop the phrase itself first, so "asset 360 for 11430" doesn't read 360 as the asset.
        asset_text = re.sub(r"\basset\s+(?:360|overview|summary|profile)\b", " ", message, flags=re.I)
        asset_match = re.search(
            r"\b(?:asset|for|of)\s+(?:number\s+|no\.?\s+|#\s*)?([A-Za-z0-9][A-Za-z0-9._-]*\d[A-Za-z0-9._-]*|[A-Z][A-Z0-9._-]+)\b",
            asset_text,
        )

        if asset_match:
            return (
                get_asset_360(
                    asset_match.group(1)
                ),
                False
            )

    
    if site_asset_comparison_requested(message):

        sites = [
            site
            for site in KNOWN_MAXIMO_SITES
            if site in message.upper()
        ]

        return compare_sites_assets(
            sites[0],
            sites[1]
        ), False

    # Generic grouped counts for work orders, assets and tools. This supports
    # "count assets by status/location", "tools by site", and WO priority/type.
    if maximo_grouped_count_requested(message):
        grouped_object = maximo_grouped_count_object(message)
        if grouped_object and maximo_group_field(message, grouped_object):
            clear_conversation_memory()
            return get_maximo_grouped_count_answer(message, grouped_object), True

    # Count contracts grouped by contract type. This must run BEFORE the
    # contract-type *list* branch: "list the count of contracts by type"
    # matches both, and the list branch used to win and return only the
    # type names without any counts.
    if contract_type_count_requested(message):
        clear_conversation_memory()
        return get_contract_type_count_answer(), True

    if maximo_contract_type_list_requested(message):
        clear_conversation_memory()
        return get_maximo_contract_types_answer(), False

    # Asset listings/counts by location are answered directly from Maximo
    # (exact totals, no LLM summarising a truncated page of JSON).
    if maximo_asset_location_request(message):
        clear_conversation_memory()
        answer = get_maximo_assets_by_location_answer(message)
        print("\nMAXIMO ASSET LOCATION ANSWER:\n")
        print(answer[:1000])
        return answer, False

    if parent_asset_requested(message):
        assetnum = maximo_asset_number(message) or _pick_record_id(
            re.sub(r"^.*?\bparent\s+asset\b", "", message, flags=re.I | re.S)
        )
        if assetnum:
            return _parent_asset_answer(assetnum), False

    if child_asset_requested(message):
        print("[CHILD ASSET PATH HIT]")
        parent_asset = maximo_parent_asset_number(message)
        print(f"[PARENT ASSET] {parent_asset}")

        if parent_asset:
            return _child_assets_answer(parent_asset), False

    

    # ---------------------------------------------------------
    # EXACT RECORD LOOKUPS
    # ---------------------------------------------------------

    resource, identifier = maximo_reference(message)

    print("RESOURCE:", resource)
    print("IDENTIFIER:", identifier)

    if resource:
        clear_conversation_memory()

        return get_maximo_chat_answer(
            message,
            reference=(resource, identifier)
        ), False

    # ---------------------------------------------------------
    # COLLECTION LOOKUPS
    # ---------------------------------------------------------

    collection_object = maximo_collection_query(message)
    site_id = maximo_site_id(message)

    # ---------------------------------------------------------
    # SUMMARY REQUESTS
    # ---------------------------------------------------------

    if (
        collection_object
        and re.search(
            r"\b(summary|summarize|overview|breakdown)\b",
            message,
            re.IGNORECASE
        )
    ):
        clear_conversation_memory()

        target = {
            "kind": "collection",
            "object_name": collection_object
        }

        print("SUMMARY HANDLER HIT:", collection_object)

        return get_collection_summary(message, collection_object), False

    if resource:
        clear_conversation_memory()

        return get_maximo_chat_answer(
            message,
            reference=(resource, identifier)
        ), False

    # ---------------------------------------------------------
    # COLLECTION LOOKUPS
    # ---------------------------------------------------------

    collection_object = maximo_collection_query(message)
    site_id = maximo_site_id(message)
    location_filter = maximo_location_code(message)

    # Resolve explicit collection requests before the generic summary/LLM path.
    # A location-only filter now qualifies too (it used to need a site). Tool
    # name searches keep their own branch below, which also applies location.
    if (
        collection_object
        and (
            site_id
            or (
                location_filter
                and not (
                    collection_object == "MXAPITOOLINV"
                    and maximo_tool_search_term(message)
                )
            )
        )
        and not maximo_collection_count_requested(message)
    ):
        clear_conversation_memory()
        answer = _collection_answer(message, collection_object)
        print("\nFILTERED MAXIMO ANSWER:\n")
        print(answer[:1000])
        return answer, False

    # Specific natural-language tool lookups must search for the requested term,
    # across Maximo pages, and must never fall through to a generic inventory list.
    # Example: "show purge tools".
    tool_search_term = maximo_tool_search_term(message)
    if tool_search_term:
        clear_conversation_memory()
        term = tool_search_term.strip().casefold()
        select = "itemnum,description,status,location,siteid,itemtype"
        tool_where = maximo_tool_where(message)
        print("TOOL SEARCH TERM:", tool_search_term)
        print("TOOL WHERE:", tool_where)

        matches_by_key = {}
        page_number = 1
        max_pages = 100
        result = None

        try:
            for _ in range(max_pages):
                result = get_object(
                    "MXAPITOOLINV",
                    page_size=100,
                    where=tool_where,
                    page_number=page_number,
                    select=select
                )
                records = result.get("member", []) or []
                for tool in records:
                    itemnum = str(tool.get("itemnum", "") or "")
                    description = str(tool.get("description", "") or "")
                    if term in itemnum.casefold() or term in description.casefold():
                        # De-duplicate tool inventory rows that represent the same
                        # tool at multiple sites while preserving all locations.
                        key = (itemnum.casefold(), description.casefold())
                        if key not in matches_by_key:
                            matches_by_key[key] = dict(tool)
                            matches_by_key[key]["_matched_locations"] = []
                        location_entry = {
                            "siteid": tool.get("siteid"),
                            "location": tool.get("location"),
                            "status": tool.get("status"),
                        }
                        if location_entry not in matches_by_key[key]["_matched_locations"]:
                            matches_by_key[key]["_matched_locations"].append(location_entry)

                next_number = _next_page_number(result, page_number)
                if next_number is None or not records:
                    break
                page_number = next_number
            else:
                print(f"[TOOL SEARCH] stopped at safety cap of {max_pages} pages")
        except Exception as error:
            print(f"[TOOL SEARCH] Maximo lookup failed: {type(error).__name__}: {error}")
            return (
                f"I couldn't complete the search for tool '{tool_search_term}' because the Maximo lookup failed. "
                "Please try again or search by the tool's item number.",
                False
            )

        matches = list(matches_by_key.values())
        print("MATCHING TOOL RECORDS:", len(matches))

        if not matches:
            return (
                f"No tools matched '{tool_search_term}' in the Maximo tool inventory. "
                "I searched the available result pages by item number and description; no unrelated tools are shown.",
                False
            )

        if len(matches) == 1:
            tool = matches[0]
            locations = tool.get("_matched_locations") or [{
                "siteid": tool.get("siteid"),
                "location": tool.get("location"),
                "status": tool.get("status"),
            }]
            return "\n".join([
                record_card(f"Tool {tool.get('itemnum') or ''}".strip(), [
                    ("Description", tool.get("description")),
                    ("Item type", tool.get("itemtype")),
                ]),
                "",
                f"**Stocked in {len(locations)} place{'s' if len(locations) != 1 else ''}**",
                "",
                records_table(locations, [("Site", "siteid"), ("Location", "location"), ("Status", "status")]),
            ]), False

        PENDING_TOOL_LOOKUP["latest"] = {"matches": matches}
        return "\n".join([
            f"**{len(matches)} tools match “{tool_search_term}”**",
            "",
            markdown_table(["#", "Tool", "Description"], [
                [i, tool.get("itemnum") or "—", tool.get("description") or "—"]
                for i, tool in enumerate(matches, start=1)
            ], right_align=(0,)),
            "",
            "Reply with the number of the tool you want to view, or 'both' to show all matches.",
        ]), False


    # These two deterministic branches used to sit *after* the summary branch
    # below. Because a collection request always produced a summary target,
    # the summary branch returned first and these were unreachable.

        # ---------------------------------------------------------
    # MAXIMO COUNT QUERIES
    # ---------------------------------------------------------
    question = message

    collection_object = maximo_collection_query(question)

    print("QUESTION:", question)
    print("COLLECTION OBJECT:", collection_object)

    if (
        collection_object
        and maximo_collection_count_requested(question)
    ):
        clear_conversation_memory()

        where = maximo_collection_where(
            question,
            collection_object
        )

        answer = get_maximo_collection_answer(
            collection_object,
            where=where,
            exact_count=True
        )

        return answer, True


    if (
        collection_object == "MXAPITOOLINV"
        or (collection_object and maximo_collection_count_requested(message))
    ):
        clear_conversation_memory()
        return get_maximo_chat_answer(
            message,
            collection_object=collection_object
        ), False

    # Force asset location count questions to use Maximo.
    if maximo_asset_location_count_requested(message):
        clear_conversation_memory()
        answer = get_maximo_chat_answer(
            message,
            collection_object="MXAPIASSET"
        )
        print("\nMAXIMO ASSET LOCATION ANSWER:\n")
        print(answer[:1000])
        return answer, False

    # Download intents were already handled above, so a summary target is the
    # only thing classify_chat_intent could still report here.
    target = maximo_summary_target(message)
    if target:
        clear_conversation_memory()
        if target["kind"] == "collection":
            # Lists come straight from Maximo as a table; the LLM used to
            # paraphrase them (and sometimes got the figures wrong).
            if re.search(r"\b(summary|summarize|summarise|overview|breakdown|insights?|analy[sz]e)\b",
                         message, re.IGNORECASE):
                return get_collection_summary(message, target["object_name"]), False
            return _collection_answer(message, target["object_name"]), False
        return get_maximo_summary_answer(message, target), False

    spreadsheet_answer = build_spreadsheet_answer(message)
    if spreadsheet_answer:
        print("\nANSWER:\n")
        print(spreadsheet_answer[:1000])
        return spreadsheet_answer, True

    object_query = maximo_object_query(message)
    if object_query:
        clear_conversation_memory()
        return get_maximo_chat_answer(message, object_query=object_query), False

    if collection_object:
        clear_conversation_memory()
        return get_maximo_chat_answer(message, collection_object=collection_object), False

    return None, False


# Streamed LLM answers are tidied one paragraph/list/table at a time, which
# makes the text appear block by block instead of token by token. Set to
# "false" to stream raw tokens (tables from the model then stay unaligned).
FORMAT_STREAMED_ANSWERS = os.getenv(
    "FORMAT_STREAMED_ANSWERS", "true"
).strip().lower() in ("1", "true", "yes")

LLM_UNAVAILABLE_MESSAGE = (
    "The local AI model is unavailable. "
    "Start the model server on port 8001 and try again."
)


@router.post("/chat")
def chat(request: ChatRequest):
    """Return a complete answer, using deterministic logic before the LLM."""
    
    answer, should_record = _route_message(request)

    if answer is not None:
        if should_record:
            record_exchange(request.message, answer)
        return {"response": format_answer(answer)}

    # Fallback: general LLM answer.
    try:
        answer = generate_response([
            {
                "role": "user",
                "content": build_prompt(request.message)
            }
        ])
    except requests.RequestException as error:
        print(f"[Chat] Local model request failed: {type(error).__name__}")
        return {"response": LLM_UNAVAILABLE_MESSAGE}

    print("\nANSWER:\n")
    print(answer[:1000])
    record_exchange(request.message, answer)
    return {"response": format_answer(answer, structured=False)}


class LoadMoreRequest(BaseModel):
    token: str


@router.post("/chat/more")
def chat_load_more(request: LoadMoreRequest):
    """Next rows of a long table in an answer ("Show more" button)."""
    try:
        result = load_more(request.token)
    except Exception as error:
        raise HTTPException(status_code=502, detail=_maximo_error_text(error) or str(error)) from error
    if result is None:
        raise HTTPException(status_code=410, detail="This list has expired. Ask the question again.")
    return result


@router.post("/chat/stream")
def chat_stream(request: ChatRequest):
    """Stream a deterministic answer or the local LLM response."""

    print("STREAM MESSAGE:", request.message)

    answer, should_record = _route_message(request)

    if answer is not None:
        if should_record:
            record_exchange(request.message, answer)
        return StreamingResponse(
            iter([format_answer(answer)]),
            media_type="text/plain"
        )

    prompt = build_prompt(request.message)

    def generate_chunks():

        chunks = []
        yielded = False

        def raw_stream():
            for chunk in llm.create_chat_completion_stream([
                {
                    "role": "user",
                    "content": prompt
                }
            ]):
                chunks.append(chunk)
                yield chunk

        stream = (
            format_answer_stream(raw_stream())
            if FORMAT_STREAMED_ANSWERS
            else raw_stream()
        )

        try:
            for piece in stream:
                yielded = True
                yield piece
        except requests.RequestException as error:
            print(
                "[Chat stream] Local model request failed: "
                f"{type(error).__name__}"
            )
            if not yielded:
                yield LLM_UNAVAILABLE_MESSAGE
            return

        # Record the raw model text, not the re-formatted version.
        record_exchange(request.message, "".join(chunks))

    return StreamingResponse(
        generate_chunks(),
        media_type="text/plain"
    )


@router.get("/saved-views")
def saved_views_list():
    """Saved work-order views and their digest schedules."""
    return saved_views.list_views()


@router.post("/saved-views/{view_id}/send")
def saved_views_send(view_id: int):
    """Send a view's digest now (test)."""
    view = saved_views.get_view(str(view_id))
    if not view:
        raise HTTPException(status_code=404, detail="View not found")
    if not view["channels"]:
        raise HTTPException(status_code=400, detail="This view has no digest schedule")
    try:
        return {"status": saved_views.send_digest(view)}
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error))


@router.delete("/saved-views/{view_id}")
def saved_views_delete(view_id: int):
    if not saved_views.get_view(str(view_id)):
        raise HTTPException(status_code=404, detail="View not found")
    saved_views.delete_view(view_id)
    return {"deleted": view_id}


@router.post("/save-chat")
def save_chat(request: SaveChatRequest):

    filename = chat_history.save_chat(
        request.title,
        request.messages,
        request.conversation_id,
    )
    return {"success": True, "filename": filename}


@router.get("/history")
def history():

    return chat_history.list_history()


@router.get("/history/details")
def history_details():

    return chat_history.list_history_details()


@router.get("/history/{filename}/meta")
def history_meta(filename: str):

    meta = chat_history.get_chat_metadata(filename)
    if meta is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return meta


@router.get("/history/{filename}")
def load_chat(filename: str):

    return chat_history.load_chat(filename)


@router.delete("/history/{filename}")
def delete_chat(filename: str):

    return {"success": chat_history.delete_chat(filename)}