import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import json
import requests
import urllib3
from dotenv import load_dotenv
from collections import Counter


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent
MAXIMO_OBJECTS_FILE = PROJECT_DIR / "apis.txt"

load_dotenv(PROJECT_DIR / ".env")

BASE_URL = (
    os.getenv(
        "MAXIMO_BASE_URL",
        "https://web.manage.demo.apps.mas9.eam-commit.com/maximo",
    ).strip().rstrip("/")
)
VERIFY_SSL = os.getenv("MAXIMO_VERIFY_SSL", "false").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

if not VERIFY_SSL:
    urllib3.disable_warnings()


MAXIMO_OBJECTS = {
    name.strip()
    for name in MAXIMO_OBJECTS_FILE.read_text(encoding="utf-8").splitlines()
    if re.fullmatch(r"MXAPI[A-Z0-9_]+", name.strip())
}

# Built-in API catalog.  apis.txt can still contain additional objects, but
# these names are always accepted by the generic Maximo query path.
MAXIMO_OBJECTS.update(['MXAPIACTION', 'MXAPIADDRESS', 'MXAPIADMIN', 'MXAPIAHASSETAPMVAL', 'MXAPIAHBLTHRESHOLD', 'MXAPIAHCAPAD', 'MXAPIAHCLASSIFICATN', 'MXAPIAHCONTAINERCFG', 'MXAPIAHDRIVERLIB', 'MXAPIAHFACTORLIB', 'MXAPIAHHISTORY', 'MXAPIAHLOCAPMVAL', 'MXAPIAHMATRIXCFG', 'MXAPIAHMEASUREPOINT', 'MXAPIAHMETHODOLOGY', 'MXAPIAHRRPLAN', 'MXAPIAHTHRESHOLD', 'MXAPIAHWODETAIL', 'MXAPIAIDOMAINRULE', 'MXAPIAIOASSET', 'MXAPIAIOASSETSCORE', 'MXAPIAIOPROJECT', 'MXAPIAIOSCHEDASSET', 'MXAPIAIOSCHEDULE', 'MXAPIAIOSTRATEGY', 'MXAPIAIOTEMPLATE', 'MXAPIALERT', 'MXAPIALLPRODUCTS', 'MXAPIALNDOMAIN', 'MXAPIAMCREW', 'MXAPIAMCREWT', 'MXAPIANALYTICDATASET', 'MXAPIAPIKEY', 'MXAPIAPMOBJECTATTR', 'MXAPIAPMVALUE', 'MXAPIAPMVALUEATTR', 'MXAPIAPMVALUEMETHOD', 'MXAPIAPPDOCTYPE', 'MXAPIAPPPROPCFG', 'MXAPIASSET', 'MXAPIASSETATTRIBUTE', 'MXAPIASSETINT', 'MXAPIASSETMETER', 'MXAPIASSETRRPLAN', 'MXAPIASSETSPARE', 'MXAPIASSETSTATUS', 'MXAPIASSIGNMENT', 'MXAPIATTRFORMULA', 'MXAPIAUTHCI', 'MXAPIAUTOSCRIPT', 'MXAPIBILLTOSHIPTO', 'MXAPIBOOKMARK', 'MXAPIBULLETINBOARD', 'MXAPICAASSETWO', 'MXAPICALOCATIONWO', 'MXAPICLASSSTRUCTURE', 'MXAPICNTBOOK', 'MXAPICNTBOOKLINE', 'MXAPICOA', 'MXAPICOLLECTAUTH', 'MXAPICOLLECTION', 'MXAPICOMMODITY', 'MXAPICOMPONENT', 'MXAPICONTRACT', 'MXAPICONVERSION', 'MXAPICRAFT', 'MXAPICRONTASKDEF', 'MXAPICTEMPLATE', 'MXAPIDATAPROFILE', 'MXAPIDATARESTRICTION', 'MXAPIDOCINFO', 'MXAPIDOCTYPE', 'MXAPIDOCTYPES', 'MXAPIDOMAIN', 'MXAPIEMPACT', 'MXAPIENDPOINT', 'MXAPIEXPGROUP', 'MXAPIEXPGROUPCHILD', 'MXAPIFAILURECODE', 'MXAPIFAILURELIST', 'MXAPIFILEIMPORTQUEUE', 'MXAPIGLCOMP', 'MXAPIGLCONFIGURE', 'MXAPIGLTXN', 'MXAPIGROUP', 'MXAPIHAZARD', 'MXAPIINCIDENT', 'MXAPIINSIGHT', 'MXAPIINSIGHTFACTOR', 'MXAPIINSPACTIONS', 'MXAPIINSPECTIONRES', 'MXAPIINSPFDOCLINKS', 'MXAPIINSPFIELD', 'MXAPIINSPFORM', 'MXAPIINSPFORMSTATUS', 'MXAPIINSPFORMUSEWITH', 'MXAPIINSPRESULT', 'MXAPIINTOBJECT', 'MXAPIINVBAL', 'MXAPIINVENTORY', 'MXAPIINVISSUE', 'MXAPIINVOICE', 'MXAPIINVPICKLIST', 'MXAPIINVRES', 'MXAPIINVRESVIEW', 'MXAPIINVUSE', 'MXAPIINVVENDOR', 'MXAPIITEM', 'MXAPIITEMCONDITION', 'MXAPIJOBPLAN', 'MXAPIKPIHISTORY', 'MXAPIKPIMAIN', 'MXAPILABEL', 'MXAPILABOR', 'MXAPILABORCRAFTRATE', 'MXAPILABTRANS', 'MXAPILAUNCHPOINT', 'MXAPILBSLOCATION', 'MXAPILBSLOCHISTORY', 'MXAPILICAPPACCESS', 'MXAPILICENSE', 'MXAPILINEARREFMETHOD', 'MXAPILOCANCESTOR', 'MXAPILOCATION', 'MXAPILOCATIONMETER', 'MXAPILOCATIONS', 'MXAPILOCHIERARCHY', 'MXAPILOCRRPLAN', 'MXAPILOCSYS', 'MXAPILOCSYSTEM', 'MXAPIMAPMANAGER', 'MXAPIMASTERPM', 'MXAPIMATUSETRANSVIEW', 'MXAPIMEASUREMENTCBM', 'MXAPIMEASUREUNIT', 'MXAPIMESSAGE', 'MXAPIMETER', 'MXAPIMETERDATA', 'MXAPIMETERGROUP', 'MXAPIMOBPROPGROUP', 'MXAPIMOBSHAREDDEVICE', 'MXAPIMPFORMULA', 'MXAPIMR', 'MXAPIMSGHUB', 'MXAPIMSGREPROC', 'MXAPIMSGTRACK', 'MXAPIMVI', 'MXAPINOTIFICATION', 'MXAPINUMERICDOMAIN', 'MXAPIOAUTHCLIENT', 'MXAPIOBJECT', 'MXAPIOBJECTAUTH', 'MXAPIOBJFORMULA', 'MXAPIOPERLOC', 'MXAPIOPERLOCINT', 'MXAPIOPERSTORELOC', 'MXAPIORGANIZATION', 'MXAPIOSEVENT', 'MXAPIOSLCQUERY', 'MXAPIPC', 'MXAPIPERGROUP', 'MXAPIPERSON', 'MXAPIPERSONALIZATION', 'MXAPIPERSONGROUP', 'MXAPIPERSONGROUPVIEW', 'MXAPIPERUSER', 'MXAPIPLUSCASSETSTAT', 'MXAPIPM', 'MXAPIPO', 'MXAPIPOFANALYSIS', 'MXAPIPOFUSED', 'MXAPIPR', 'MXAPIPREGENEXECLOG', 'MXAPIPROBLEM', 'MXAPIPROJ', 'MXAPIPROP', 'MXAPIQTOSLCREF', 'MXAPIQUERY', 'MXAPIQUERYRECSTATE', 'MXAPIQUERYTEMPLATE', 'MXAPIRCVROTITM', 'MXAPIRECEIPT', 'MXAPIRESOURCEAUTH', 'MXAPIRETURN', 'MXAPIROUTES', 'MXAPISCORINGRANGE', 'MXAPISERADDRESS', 'MXAPISERVITEM', 'MXAPISITE', 'MXAPISKDODMERUN', 'MXAPISKDPROJACTIVITY', 'MXAPISKDPROJECT', 'MXAPISOLUTION', 'MXAPISR', 'MXAPISRGUESTDOMAIN', 'MXAPISRGUESTEMAIL', 'MXAPISRGUESTPOLICY', 'MXAPISRVAD', 'MXAPISRWATCHLIST', 'MXAPISRWATCHLISTDTS', 'MXAPISTATEMANAGER', 'MXAPISTORELOC', 'MXAPISYNONYMDOMAIN', 'MXAPITABLEDOMAIN', 'MXAPITKCLASS', 'MXAPITKSRVAD', 'MXAPITKTEMPLATE', 'MXAPITOOLINV', 'MXAPITOOLITEM', 'MXAPIVENDOR', 'MXAPIVENDORMSTR', 'MXAPIVIEWMANAGER', 'MXAPIVMUSEROPTIONS', 'MXAPIWEATHERGROUP', 'MXAPIWEATHERORG', 'MXAPIWEATHERPRODUCT', 'MXAPIWEATHERZONE', 'MXAPIWFASSIGNMENT', 'MXAPIWFPROCESS', 'MXAPIWMASSIGNMENT', 'MXAPIWO', 'MXAPIWOASSETTYPE', 'MXAPIWOCHANGESTATUS', 'MXAPIWODETAIL', 'MXAPIWOHIER', 'MXAPIWOINT', 'MXAPIWORKLOG', 'MXAPIWORKQUEUE', 'MXAPIWORKSCAPELAYOUT', 'MXAPIWORKTYPE', 'MXAPIWORKVIEW', 'MXAPIWORKZONE', 'MXAPIWOSDATASET', 'MXAPIWOSRVAD', 'MXAPIWPEDITSETTING'])

MAX_PAGE_SIZE = 100


API_KEY = os.getenv("MAXIMO_API_KEY", "").strip()

HEADERS = {
    "apikey": API_KEY,
    "Accept": "application/json",
}


# ---------------------------------------------------------------------------
# Default fields returned for common Maximo objects
# ---------------------------------------------------------------------------

DEFAULT_SELECTS = {
    "MXAPIWO": (
        "wonum,description,status,"
        "assetnum,location,siteid,wopriority,worktype"
    ),
    "MXAPIASSET": (
        "assetnum,description,status,"
        "location,siteid,parent"
    ),
    "MXAPITOOLINV": (
        "itemnum,description,status,"
        "location,siteid,itemtype"
    ),
    "MXAPIITEM": (
        "itemnum,description,status,"
        "itemtype,commodity,itemsetid"
    ),

    "MXAPICONTRACT": (
        "contractnum,contracttype,"
        "description,status,vendor"
   ),

    "MXAPIPO": (
        "ponum,description,status,"
        "vendor,orderdate,requireddate,siteid"
    ),
    "MXAPILOCATIONS": (
        "location,description,status,"
        "siteid,parent"
    ),
    "MXAPIPERSON": (
        "personid,displayname,status,"
        "title,primaryphone,primaryemail"
    ),
    "MXAPIPM": (
        "pmnum,description,status,"
        "assetnum,location,siteid,frequency"
    ),
    "MXAPIMASTERPM": (
        "pmnum,description,status,"
        "frequency,frequencyunit"
    ),
    "MXAPISR": (
        "ticketid,description,reportedby,status,"
        "owner,ownergroup,vendor,priority,siteid"
    ),
    "MXAPIPR": (
        "prnum,description,status,"
        "siteid,requestedby,vendor"
    ),
}


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MaximoConfigurationError(RuntimeError):
    """Raised when the Maximo API key is not configured."""


# ---------------------------------------------------------------------------
# Internal validation helpers
# ---------------------------------------------------------------------------

def _validate_select(select):
    """Validate an OSLC select field list."""

    if not isinstance(select, str) or not select.strip():
        raise ValueError("Maximo select must be a non-empty field list")

    selected_fields = [
        field.strip()
        for field in select.split(",")
    ]

    if select.strip() == "*":
        return

    if any(
        not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_]*",
            field
        )
        for field in selected_fields
    ):
        print("VALIDATING SELECT:")
        print(select)
        raise ValueError("Maximo select contains an invalid field")


def _normalize_order_by(order_by):
    """Validate order_by and return it in OSLC form ("+field" / "-field").

    Maximo's oslc.orderBy only accepts +/- prefixes (HTTP 400 for
    "field asc"), so "field asc|desc" is accepted and converted.
    """

    order_fields = [part.strip() for part in order_by.split(",") if part.strip()]
    normalized = []
    for field in order_fields:
        match = re.fullmatch(
            r"([+-]?)([A-Za-z][A-Za-z0-9_]*)(?:\s+(asc|desc))?",
            field,
            re.IGNORECASE
        )
        if not match or (match.group(1) and match.group(3)):
            raise ValueError("Maximo order_by contains an invalid field")
        sign = match.group(1)
        if not sign:
            sign = "-" if (match.group(3) or "").lower() == "desc" else "+"
        normalized.append(f"{sign}{match.group(2)}")
    if not normalized:
        raise ValueError("Maximo order_by contains an invalid field")
    return ",".join(normalized)


def _validate_identifier_field(identifier_field):
    """Validate a Maximo identifier field name."""

    if not isinstance(identifier_field, str):
        raise ValueError("Maximo identifier field must be a string")

    if not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_]*",
        identifier_field
    ):
        raise ValueError("Invalid Maximo identifier field")


def _validate_identifier(identifier):
    """Validate a Maximo identifier value."""

    if not isinstance(identifier, str) or not identifier:
        raise ValueError("Maximo identifier must be a non-empty string")

    if not re.fullmatch(
        r"[A-Za-z0-9._-]+",
        identifier
    ):
        raise ValueError("Invalid Maximo identifier")


# ---------------------------------------------------------------------------
# Generic Maximo object request
# ---------------------------------------------------------------------------

def get_object(
    object_name,
    page_size=5,
    where=None,
    page_number=None,
    select=None,
    order_by=None,
    extra_params=None
):
    """
    Fetch records from a Maximo OSLC object.

    Args:
        object_name: Maximo API object name, e.g. MXAPIWO.
        page_size: Number of records to request.
        where: Optional Maximo OSLC where clause.
        page_number: Optional page number.
        select: Optional comma-separated list of fields.
        order_by: Optional Maximo OSLC order-by expression.

    Returns:
        Parsed JSON response from Maximo.
    """

    # Validate object name.
    if object_name not in MAXIMO_OBJECTS:
        raise ValueError(
            "Maximo object name is not in apis.txt"
        )

    # Validate page size.
    if (
        not isinstance(page_size, int)
        or not 1 <= page_size <= MAX_PAGE_SIZE
    ):
        raise ValueError(
            f"Maximo page size must be between "
            f"1 and {MAX_PAGE_SIZE}"
        )

    # Validate page number.
    if page_number is not None and (
        not isinstance(page_number, int)
        or page_number < 1
    ):
        raise ValueError(
            "Maximo page number must be a positive integer"
        )

    # Validate select.
    if select is not None:
        _validate_select(select)

    # Validate order-by.
    if order_by is not None:
        if not isinstance(order_by, str) or not order_by.strip():
            raise ValueError("Maximo order_by must be a non-empty field name")
        order_by = _normalize_order_by(order_by)

    # Validate API key.
    if not API_KEY:
        raise MaximoConfigurationError(
            "Set MAXIMO_API_KEY in the project .env file"
        )

    # Build URL.
    url = f"{BASE_URL}/api/os/{object_name}"

    # Base parameters.
    params = {
        "lean": "1",
        "oslc.pageSize": page_size,
    }

    # -----------------------------------------------------------------------
    # Select fields
    # -----------------------------------------------------------------------

    if select is not None:
        params["oslc.select"] = select.strip()

    elif object_name in DEFAULT_SELECTS:
        params["oslc.select"] = DEFAULT_SELECTS[object_name]

    else:
        params["oslc.select"] = "*"

    # -----------------------------------------------------------------------
    # Optional where clause
    # -----------------------------------------------------------------------

    if where:
        params["oslc.where"] = where

    # -----------------------------------------------------------------------
    # Optional pagination
    # -----------------------------------------------------------------------

    if page_number is not None:
        params["pageno"] = page_number

    # -----------------------------------------------------------------------
    # Optional sorting
    # -----------------------------------------------------------------------

    if order_by is not None:
        params["oslc.orderBy"] = order_by.strip()

    # -----------------------------------------------------------------------
    # Execute request
    # -----------------------------------------------------------------------
    if extra_params:
        params.update(extra_params)

    started_at = time.perf_counter()

    print(
        f"[Maximo API] GET {url} params={params}"
    )

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            params=params,
            verify=VERIFY_SSL,
            timeout=30,
        )

        # Maximo may return HTTP 400 when an OSLC select contains an
        # attribute that is not exposed by a particular object structure.
        # Do not interpret that as an authorization failure. Retry once
        # without oslc.select so the object can still be queried with the
        # same credentials.
        if response.status_code == 400 and "oslc.select" in params:
            print(
                "[Maximo API] HTTP 400 with oslc.select; "
                "retrying without explicit select"
            )
            fallback_params = dict(params)
            fallback_params.pop("oslc.select", None)
            response = requests.get(
                url,
                headers=HEADERS,
                params=fallback_params,
                verify=VERIFY_SSL,
                timeout=30,
            )

    except requests.RequestException as error:
        elapsed = time.perf_counter() - started_at

        print(
            f"[Maximo API] Request failed: "
            f"{type(error).__name__} "
            f"after {elapsed:.2f}s"
        )

        raise

    elapsed = time.perf_counter() - started_at

    print(
        f"[Maximo API] HTTP {response.status_code} "
        f"in {elapsed:.2f}s"
    )

    if isinstance(response.status_code, int) and response.status_code >= 400:
        print("MAXIMO ERROR BODY:")
        print(response.text)

    # Raise HTTPError for 4xx/5xx responses.
    response.raise_for_status()

    # Parse JSON.
    result = response.json()

    # Log record count (group-by queries return a plain list).
    members = result.get("member", []) if isinstance(result, dict) else result

    print(
        f"[Maximo API] Records returned: "
        f"{len(members)}"
    )

    return result


def change_tool_status(
    itemnum: str | None = None,
    status: str | dict = "NOTACTIVE",
):
    """Change the status of a Maximo tool inventory item (MXAPITOOLINV)."""

    if not itemnum:
        raise ValueError("itemnum is required to update tool status")

    target_status = (
        status.get("status", "NOTACTIVE")
        if isinstance(status, dict)
        else status
    )
    target_status = str(target_status or "").strip().upper()
    if not target_status:
        raise ValueError("status is required to update tool status")

    tool = get_tool(itemnum)
    members = tool.get("member", [])
    if not members:
        raise ValueError(f"Tool {itemnum} not found")

    results = []
    for record in members:
        href = record.get("href")
        if not href:
            continue

        response = requests.post(
            f"{href}?lean=1",
            headers={
                **HEADERS,
                "x-method-override": "PATCH",
                "patchtype": "MERGE",
                "Content-Type": "application/json",
            },
            json={
                "status": target_status,
                "statusiface": True,
            },
            verify=VERIFY_SSL,
            timeout=30,
        )
        if not response.ok:
            try:
                error = response.json()
                return {
                    "success": False,
                    "itemnum": itemnum,
                    "message": error.get("Error", {}).get("message", response.text),
                }
            except Exception:
                response.raise_for_status()
        results.append({
            "siteid": record.get("siteid"),
            "location": record.get("location"),
        })

    if not results:
        raise ValueError(f"Tool {itemnum} has no updatable Maximo href")

    updated = get_tool(itemnum)
    updated_members = updated.get("member", [])
    final_status = (
        updated_members[0].get("status", target_status)
        if updated_members
        else target_status
    )

    return {
        "success": True,
        "itemnum": itemnum,
        "status": final_status,
        "updated_locations": results,
    }
# ---------------------------------------------------------------------------
# Count records
# ---------------------------------------------------------------------------

def get_object_count(object_name, where=None):
    """Return the exact record count using collectioncount=1 with page-walk fallback."""

    select_field = "wonum" if object_name == "MXAPIWO" else None
    result = get_object(
        object_name=object_name,
        page_size=MAX_PAGE_SIZE,
        where=where,
        page_number=1,
        select=select_field,
        extra_params={"collectioncount": 1},
    )
    info = result.get("responseInfo") or result.get("responseinfo") or {}
    total = info.get("totalCount") or info.get("totalcount")
    if total is not None:
        return int(total)

    # Fallback: already fetched page 1, so accumulate it and follow nextPage.
    total = len(result.get("member", []))
    page = 2
    while True:
        if not (info.get("nextPage") or info.get("nextpage")):
            return total
        result = get_object(
            object_name=object_name,
            page_size=MAX_PAGE_SIZE,
            where=where,
            page_number=page,
            select=select_field,
        )
        total += len(result.get("member", []))
        info = result.get("responseInfo") or result.get("responseinfo") or {}
        page += 1


def group_count(object_name, column, where=None, limit=10):
    """Return [(value, count)] for the most common values of `column`.

    Uses Maximo's server-side group-by (gbcols=<column>,count.*), so it is a
    single fast request instead of downloading every record. Rows where the
    column is empty are skipped.
    """

    if not isinstance(column, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", column):
        raise ValueError("Maximo group-by column is invalid")
    if not isinstance(limit, int) or not 1 <= limit <= MAX_PAGE_SIZE - 1:
        raise ValueError("Maximo group-by limit is invalid")

    result = get_object(
        object_name=object_name,
        # One extra row in case the empty-value group is among the top ones.
        page_size=limit + 1,
        where=where,
        extra_params={"gbcols": f"{column},count.*", "gbsortby": "-count"},
    )
    rows = result if isinstance(result, list) else result.get("member", [])
    counts = [
        (row.get(column), int(row.get("count") or 0))
        for row in rows
        if row.get(column) not in (None, "")
    ]
    return counts[:limit]


# ---------------------------------------------------------------------------
# Fetch one record
# ---------------------------------------------------------------------------

def get_record(
    object_name,
    identifier_field,
    identifier,
    select=None,
):
    """
    Fetch one Maximo record by identifier field and value.

    Args:
        object_name: Maximo API object name.
        identifier_field: Field used for lookup.
        identifier: Identifier value.
        select: Optional field list.

    Returns:
        Maximo API JSON response.
    """

    _validate_identifier_field(identifier_field)
    _validate_identifier(identifier)

    request_options = {}

    if select is not None:
        request_options["select"] = select

    return get_object(
        object_name=object_name,
        page_size=1,
        where=f'{identifier_field}="{identifier}"',
        **request_options,
    )


# ---------------------------------------------------------------------------
# Work Order
# ---------------------------------------------------------------------------

def get_work_order(wonum, select=None):
    """Fetch one work order by its Maximo work-order number."""

    return get_record(
        "MXAPIWO",
        "wonum",
        wonum,
        select=select,
    )


# ---------------------------------------------------------------------------
# Asset
# ---------------------------------------------------------------------------

def get_asset(assetnum, select=None):
    """Fetch one asset by its Maximo asset number."""

    return get_record(
        "MXAPIASSET",
        "assetnum",
        assetnum,
        select=select,
    )


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------

def get_contract(contractnum, select=None):
    """Fetch one contract by its contract number."""

    return get_record(
        "MXAPICONTRACT",
        "contractnum",
        contractnum,
        select=select
    )


# ---------------------------------------------------------------------------
# Tool Inventory
# ---------------------------------------------------------------------------

def get_tool(itemnum, select=None):
    """Fetch one stocked tool by its Maximo item number."""

    return get_record(
        "MXAPITOOLINV",
        "itemnum",
        itemnum,
        select=select,
    )


# ---------------------------------------------------------------------------
# Inventory Item
# ---------------------------------------------------------------------------

def get_item(itemnum, select=None):
    """Fetch one inventory item by its Maximo item number."""

    return get_record(
        "MXAPIITEM",
        "itemnum",
        itemnum,
        select=select,
    )


# ---------------------------------------------------------------------------
# Purchase Order
# ---------------------------------------------------------------------------

def get_purchase_order(ponum, select=None):
    """Fetch one purchase order by its PO number."""

    return get_record(
        "MXAPIPO",
        "ponum",
        ponum,
        select=select,
    )


# ---------------------------------------------------------------------------
# Location
# ---------------------------------------------------------------------------

def get_location(location, select=None):
    """Fetch one location by its Maximo location identifier."""

    return get_record(
        "MXAPILOCATIONS",
        "location",
        location,
        select=select,
    )

def get_pr(prnum, select=None):
    return get_record(
        "MXAPIPR",
        "prnum",
        prnum,
        select=select,
    )


def get_sr(ticketid, select=None):
    return get_record(
        "MXAPISR",
        "ticketid",
        ticketid,
        select=select,
    )


# ---------------------------------------------------------------------------
# Person
# ---------------------------------------------------------------------------

def get_person(personid, select=None):
    """Fetch one person by their Maximo person identifier."""

    return get_record(
        "MXAPIPERSON",
        "personid",
        personid,
        select=select,
    )

def get_pm(pmnum, select=None):
    """Fetch one PM by PM number."""

    return get_record(
        "MXAPIPM",
        "pmnum",
        pmnum,
        select=select,
    )

def get_master_pm(pmnum, select=None):
    """Fetch one Master PM by PM number."""

    return get_record(
        "MXAPIMASTERPM",
        "pmnum",
        pmnum,
        select=select,
    )



def create_work_order(
    description: str,
    siteid: str,
    location: str | None = None,
    assetnum: str | None = None,
    worktype: str = "CM",
    wopriority: str = "3"
):
    """Create a work order in Maximo and return its WO number."""

    if not API_KEY:
        raise MaximoConfigurationError(
            "Set MAXIMO_API_KEY in the project .env file"
        )

    if not description or not description.strip():
        raise ValueError("Work order description is required")

    if not siteid or not siteid.strip():
        raise ValueError("Site ID is required")

    try:
        priority = int(wopriority)
    except (TypeError, ValueError) as error:
        raise ValueError(
            "Work order priority must be an integer"
        ) from error

    if priority not in (0, 1, 2, 3, 4, 5):
        raise ValueError("Invalid work order priority")

    url = f"{BASE_URL}/api/os/MXAPIWO"

    payload = {
        "description": description.strip(),
        "siteid": siteid.strip(),
        "worktype": worktype,
        "wopriority": priority,
    }

    if location:
        payload["location"] = location.strip()

    if assetnum:
        payload["assetnum"] = assetnum.strip()

    print("[Maximo] Creating work order")
    print("[Maximo] Site:", siteid)
    print("[Maximo] Payload:", json.dumps(payload, indent=2))

    response = requests.post(
        url,
        headers={
            **HEADERS,
            "Content-Type": "application/json",
        },
        params={"lean": "1"},
        json=payload,
        verify=VERIFY_SSL,
        timeout=30,
    )

    print("[Maximo] HTTP status:", response.status_code)
    print("[Maximo] Response body:", response.text)
    print("========== CREATE WO DEBUG ==========")
    print("STATUS:", response.status_code)
    print("TEXT:", repr(response.text))
    print("HEADERS:")

    for k, v in response.headers.items():
        print(f"{k}: {v}")

    print("=====================================")

    if not response.ok:
        raise requests.HTTPError(
            f"Failed to create work order. "
            f"HTTP {response.status_code}: {response.text}",
            response=response,
        )

    # First, check whether Maximo returned the created record.
    try:
        result = response.json() if response.text.strip() else {}
    except ValueError:
        result = {"raw_response": response.text}

    # Get the newly created WO
    wonum = None

    try:
        latest = get_object(
        "MXAPIWO",
        where=(
            f'description="{description.strip()}" '
            f'and siteid="{siteid.strip()}"'
        ),
        page_size=1
    )

        members = latest.get("member", [])

        if members:
            wonum = members[0].get("wonum")

    except Exception as e:
        print("Could not retrieve WO number:", e)

    return {
        "success": True,
        "status": response.status_code,
        "message": "Work order created successfully",
        "wonum": wonum
    }


def update_work_order(
    wonum: str,
    siteid: str,
    fields: dict
  ):
    """Update fields on an existing work order."""

    if not API_KEY:
        raise MaximoConfigurationError(
            "Set MAXIMO_API_KEY in the project .env file"
        )

    _validate_identifier(wonum)

    if not siteid or not siteid.strip():
        raise ValueError("Site ID is required")

    if not isinstance(fields, dict) or not fields:
        raise ValueError(
            "Update fields must be a non-empty dictionary"
        )

    url = f"{BASE_URL}/api/os/MXAPIWO"

    payload = {
        **fields,
        "siteid": siteid
    }

    print("========== UPDATE WO DEBUG ==========")
    print("WO:", wonum)
    print("SITE:", siteid)
    print("PAYLOAD:", json.dumps(payload, indent=2))
    print("=====================================")

    response = requests.post(
        url,
        headers={
            **HEADERS,
            "Content-Type": "application/json",
        },
        params={
            "lean": "1",
            "oslc.where": (
                f'wonum="{wonum}" '
                f'and siteid="{siteid}"'
            ),
        },
        json=payload,
        verify=VERIFY_SSL,
        timeout=30,
    )

    print("UPDATE STATUS:", response.status_code)
    print("UPDATE RESPONSE:", response.text)

    if not response.ok:
        raise requests.HTTPError(
            f"Failed to update work order {wonum}. "
            f"HTTP {response.status_code}: {response.text}",
            response=response,
        )

    try:
        result = (
            response.json()
            if response.text.strip()
            else {}
        )
    except ValueError:
        result = {
            "raw_response": response.text
        }

    return {
        "success": True,
        "wonum": wonum,
        "siteid": siteid,
        "message": "Work order updated successfully",
        "status": response.status_code,
        "result": result,
    }

def build_counts(records, field):
    counter = Counter()

    for record in records:
        value = record.get(field)

        if value:
            counter[str(value)] += 1

    return dict(counter)

def change_work_order_status(
    wonum: str,
    status: str
):

    wo = get_work_order(wonum)

    members = wo.get("member", [])

    if not members:
        raise ValueError(
            f"Work Order {wonum} not found"
        )

    record = members[0]

    href = record["href"]

    response = requests.post(
    f"{href}?lean=1",
    headers={
        **HEADERS,
        "x-method-override": "PATCH",
        "patchtype": "MERGE",
        "Content-Type": "application/json"
    },
    json={
        "status": status,
        "statusiface": True
    },
    verify=VERIFY_SSL
    )

    print("STATUS:", response.status_code)
    print("BODY:", response.text)

    if not response.ok:
        return {
            "success": False,
            "message": response.text
        }

    print("STATUS:", response.status_code)
    print("BODY:", response.text)

    response.raise_for_status()

    updated = get_work_order(wonum)

    return {
        "success": True,
        "wonum": wonum,
        "status": updated["member"][0]["status"]
    }


# ---------------------------------------------------------------------------
# Work-order lifecycle: status domain, approval, workflow, status history
# ---------------------------------------------------------------------------

# Internal (MAXVALUE) statuses. Sites can add synonyms (e.g. WPCOND = APPR),
# so always compare internal values, never the raw status.
WO_STATUS_DEFAULTS = {
    "WAPPR": ("WAPPR", "Waiting on approval"), "APPR": ("APPR", "Approved"),
    "WSCH": ("WSCH", "Waiting to be scheduled"), "WMATL": ("WMATL", "Waiting on material"),
    "INPRG": ("INPRG", "In progress"), "COMP": ("COMP", "Completed"), "CLOSE": ("CLOSE", "Closed"),
    "CAN": ("CAN", "Canceled"), "HISTEDIT": ("HISTEDIT", "Edited in history"),
}
# Internal statuses that can still move to APPR.
WO_APPROVABLE_STATUSES = {"WAPPR", "WSCH", "WMATL"}
WO_APPROVE_SELECT = ("workorderid,wonum,siteid,status,description,worktype,wopriority,"
                     "assetnum,location,reportedby,reportdate")
_WO_STATUS_CACHE = {"at": 0.0, "values": None}


def wo_status_domain():
    """{status value: (internal value, description)} from Maximo's WOSTATUS domain (cached 1 h)."""
    if _WO_STATUS_CACHE["values"] and time.time() - _WO_STATUS_CACHE["at"] < 3600:
        return _WO_STATUS_CACHE["values"]
    values = dict(WO_STATUS_DEFAULTS)
    try:
        response = requests.get(
            f"{BASE_URL.rstrip('/')}/api/os/mxapidomain", headers=HEADERS, verify=VERIFY_SSL, timeout=30,
            params={"lean": 1, "oslc.where": 'domainid="WOSTATUS"',
                    "oslc.select": "domainid,synonymdomain{value,maxvalue,description}"},
        )
        response.raise_for_status()
        for member in response.json().get("member", []):
            for row in member.get("synonymdomain", []):
                if row.get("value"):
                    values[row["value"].upper()] = ((row.get("maxvalue") or row["value"]).upper(),
                                                    row.get("description") or row["value"])
    except Exception as error:  # fall back to the standard values
        print(f"[WOSTATUS] domain lookup failed, using defaults: {error}")
    _WO_STATUS_CACHE.update(at=time.time(), values=values)
    return values


def internal_wo_status(status):
    status = (status or "").upper()
    return wo_status_domain().get(status, (status, status))[0]


def wo_status_label(status):
    """'WPCOND – Waiting on plant cond' style label."""
    status = (status or "").upper()
    description = wo_status_domain().get(status, (status, ""))[1]
    return f"{status} – {description}" if description and description.upper() != status else status


def find_work_order(wonum: str, siteid: str = None, select: str = WO_APPROVE_SELECT):
    """Exactly one work order, as (record, problem). Asks for the site when the number is ambiguous."""
    wonum = str(wonum).strip()
    _validate_identifier(wonum)
    where = f'wonum="{wonum}"'
    if siteid:
        _validate_identifier(siteid)
        where += f' and siteid="{str(siteid).strip().upper()}"'
    members = get_object("MXAPIWO", where=where, select=select, page_size=10).get("member", [])
    if not members:
        at = f" at site {str(siteid).upper()}" if siteid else ""
        return None, f"Work order {wonum} was not found{at}."
    if len(members) > 1:
        sites = ", ".join(sorted({m.get("siteid") or "?" for m in members}))
        return None, (f"Work order {wonum} exists at more than one site ({sites}). "
                      f"Say which one, e.g. \"work order {wonum} at {members[0].get('siteid')}\".")
    return members[0], None


def find_work_order_for_approval(wonum: str, siteid: str = None):
    """Look up a work order before approving it.

    Returns (record, problem). `problem` is a plain-language reason it cannot be
    approved (not found, several sites, already approved, wrong status), else None.
    """
    record, problem = find_work_order(wonum, siteid)
    if problem:
        return None, problem
    status = (record.get("status") or "").upper()
    internal = internal_wo_status(status)
    if internal == "APPR":
        alias = "" if status == "APPR" else f" (its status {wo_status_label(status)} counts as approved)"
        return record, f"Work order {record['wonum']} is already approved{alias}."
    if internal not in WO_APPROVABLE_STATUSES:
        return record, (f"Work order {record['wonum']} cannot be approved – its status is "
                        f"{wo_status_label(status) or 'unknown'}. Only work orders waiting for approval, "
                        f"scheduling or material can be approved.")
    return record, None


# ----------------------------------------------------------------- workflow

ASSIGNMENT_SELECT = ("wfassignmentid,assignid,assigncode,assignstatus,description,processname,nodeid,"
                     "ownertable,ownerid,ownerdescription,app,startdate,duedate,origperson,href,"
                     "wfaction{actionid,instruction,ispositive}")


def _assignment_query(where):
    response = requests.get(
        f"{BASE_URL.rstrip('/')}/api/os/mxapiwfassignment", headers=HEADERS, verify=VERIFY_SSL, timeout=60,
        params={"lean": 1, "oslc.where": where, "oslc.select": ASSIGNMENT_SELECT, "oslc.pageSize": 100},
    )
    response.raise_for_status()
    return response.json().get("member", [])


def get_active_wf_assignments(ownertable=None, ownerid=None):
    """Active workflow assignments visible to the API user (its inbox), optionally for one record."""
    where = 'assignstatus="ACTIVE"'
    if ownertable:
        _validate_identifier(ownertable)
        where += f' and ownertable="{ownertable.upper()}"'
    if ownerid is not None:
        where += f" and ownerid={int(ownerid)}"
    return _assignment_query(where)


def work_order_assignments(record):
    """Active workflow assignments on a work-order record (needs workorderid)."""
    if not record or record.get("workorderid") is None:
        return []
    return get_active_wf_assignments("WORKORDER", record["workorderid"])


def _maximo_host_ok(url):
    """Only follow URLs that point at our Maximo (workflow 'location' answers)."""
    from urllib.parse import urlsplit as _split
    base = _split(BASE_URL).hostname or ""
    host = _split(url or "").hostname or ""
    domain = base.split(".", 1)[-1]
    return bool(host) and (host == base or host.endswith("." + domain)) and str(url).startswith("https://")


def _workflow_response(response):
    """Interpret a completeAssignment / choice response."""
    if not response.ok:
        return {"success": False, "message": f"Maximo refused: {_maximo_error_message(response)}"}
    try:
        body = response.json() if response.text.strip() else {}
    except ValueError:
        body = {}
    location = response.headers.get("Location") or response.headers.get("location")
    members = body.get("member") if isinstance(body, dict) else None
    if isinstance(members, list) and members and all("actionid" in m for m in members):
        return {"success": True, "needs_choice": True, "location": location,
                "options": [{"actionid": str(m["actionid"]), "instruction": m.get("instruction") or str(m["actionid"])}
                            for m in members]}
    if isinstance(body, dict) and str(body.get("internalnodetype", "")).upper() == "WFINTERACTION":
        return {"success": True, "interaction": True, "location": location,
                "message": "The workflow is waiting for a step in the Maximo screen (interaction node). "
                           "Open the record in Maximo to continue."}
    return {"success": True}


def _workflow_outcome(result, record):
    """Add the work order's status and the workflow's next step after routing."""
    try:
        fresh, _ = find_work_order(record["wonum"], record["siteid"])
        result["status"] = (fresh or {}).get("status")
        result["next_assignments"] = [
            {"task": a.get("description"), "assignee": a.get("assigncode"), "process": a.get("processname")}
            for a in work_order_assignments(fresh)
        ]
    except Exception as error:
        result["status_error"] = str(error)
    return result


def route_workflow(wonum: str, siteid: str = None, accept: bool = True, memo: str = ""):
    """Complete the active workflow assignment on a work order (accept = positive action).

    If the next workflow node is an input node, Maximo answers with choices;
    they come back as needs_choice/options/location for choose_workflow_option.
    """
    record, problem = find_work_order(wonum, siteid)
    base = {"wonum": str(wonum).strip(), "siteid": (record or {}).get("siteid") or siteid,
            "description": (record or {}).get("description"), "previous_status": (record or {}).get("status"),
            "accepted": bool(accept), "memo": memo or ""}
    if problem:
        return {**base, "success": False, "message": problem}
    assignments = work_order_assignments(record)
    if not assignments:
        return {**base, "success": False,
                "message": f"Work order {record['wonum']} has no active workflow assignment."}
    assignment = assignments[0]
    base.update(process=assignment.get("processname"), task=assignment.get("description"),
                assignee=assignment.get("assigncode"))
    response = requests.post(
        f"{assignment['href']}?action=wsmethod:completeAssignment&lean=1",
        headers={**HEADERS, "x-method-override": "PATCH", "Content-Type": "application/json"},
        json={"memo": memo or ("Accepted" if accept else "Rejected") + " from the Maximo chatbot",
              "accepted": bool(accept)},
        verify=VERIFY_SSL, timeout=60,
    )
    result = {**base, **_workflow_response(response)}
    if result.get("needs_choice") and not _maximo_host_ok(result.get("location")):
        result.update(success=False, needs_choice=False,
                      message="Maximo offered workflow choices but no usable address to answer them. "
                              "Finish this step in Maximo.")
    return _workflow_outcome(result, record) if result.get("success") else result


def choose_workflow_option(wonum: str, siteid: str, location: str, actionid: str, memo: str = ""):
    """Answer a workflow input node (after route_workflow returned options)."""
    record, problem = find_work_order(wonum, siteid)
    base = {"wonum": str(wonum).strip(), "siteid": siteid, "actionid": str(actionid), "memo": memo or ""}
    if problem:
        return {**base, "success": False, "message": problem}
    if not _maximo_host_ok(location):
        return {**base, "success": False, "message": "That workflow choice address is not on this Maximo server."}
    response = requests.post(
        location if "lean=" in location else f"{location}{'&' if '?' in location else '?'}lean=1",
        headers={**HEADERS, "x-method-override": "PATCH", "Content-Type": "application/json"},
        json={"actionid": str(actionid), "memo": memo or "Chosen from the Maximo chatbot"},
        verify=VERIFY_SSL, timeout=60,
    )
    result = {**base, **_workflow_response(response)}
    return _workflow_outcome(result, record) if result.get("success") else result


def get_wo_status_history(wonum: str, siteid: str = None):
    """(record, history rows oldest first, problem) for a work order."""
    record, problem = find_work_order(wonum, siteid)
    if problem:
        return None, [], problem
    response = requests.get(
        f"{BASE_URL.rstrip('/')}/api/os/mxapiwodetail", headers=HEADERS, verify=VERIFY_SSL, timeout=60,
        params={"lean": 1, "oslc.where": f'wonum="{record["wonum"]}" and siteid="{record["siteid"]}"',
                "oslc.select": "wonum,rel.wostatus{status,changedate,changeby,memo}"},
    )
    response.raise_for_status()
    members = response.json().get("member", [])
    rows = (members[0].get("wostatus") if members else None) or []
    rows.sort(key=lambda row: row.get("changedate") or "")
    return record, rows, None


def _maximo_error_message(response):
    try:
        error = response.json().get("Error", {})
        return error.get("message") or response.text
    except ValueError:
        return response.text


def approve_work_order(wonum: str, siteid: str = None):
    """Change a work order to APPR, after checking it is waiting for approval.

    Returns {"success", "wonum", "siteid", "previous_status", "status",
    "description", "message"}. Maximo errors (e.g. workflow or permission
    rules) come back as success=False with Maximo's own message.
    """
    record, problem = find_work_order_for_approval(wonum, siteid)
    base = {"wonum": str(wonum).strip(), "siteid": (record or {}).get("siteid") or siteid,
            "description": (record or {}).get("description"),
            "previous_status": (record or {}).get("status")}
    if problem:
        return {**base, "success": False, "status": base["previous_status"], "message": problem}
    assignments = work_order_assignments(record)
    if assignments:
        a = assignments[0]
        return {**base, "success": False, "status": base["previous_status"],
                "message": (f"Work order {record['wonum']} is in workflow {a.get('processname')} "
                            f"(task \"{a.get('description')}\", assigned to {a.get('assigncode')}). "
                            f"Approve it by routing the workflow (route_workflow), not by changing the status.")}

    href = record["href"]
    response = requests.post(
        f"{href}?lean=1",
        headers={**HEADERS, "x-method-override": "PATCH", "patchtype": "MERGE",
                 "Content-Type": "application/json"},
        json={"status": "APPR", "statusiface": True},
        verify=VERIFY_SSL,
        timeout=60,
    )
    if not response.ok:
        return {**base, "success": False, "status": base["previous_status"],
                "message": f"Maximo refused the approval: {_maximo_error_message(response)}"}

    # Read the status back rather than trusting the PATCH.
    refreshed = requests.get(f"{href}?lean=1&oslc.select=status", headers=HEADERS,
                             verify=VERIFY_SSL, timeout=60)
    status = refreshed.json().get("status") if refreshed.ok else None
    if status and status.upper() != "APPR":
        return {**base, "success": False, "status": status,
                "message": f"Maximo accepted the request but the status is still {status}."}
    return {**base, "success": True, "status": status or "APPR",
            "message": "Work order approved."}


def add_work_log(
    wonum: str,
    log_text: str
):
    url = (
        f"{BASE_URL}/api/os/MXAPIWO"
        f'?oslc.where=wonum="{wonum}"'
    )

    payload = {
        "worklog": [
            {
                "description": "Chatbot Update",
                "description_longdescription": log_text
            }
        ]
    }

    response = requests.patch(
        url,
        headers={
            **HEADERS,
            "Content-Type": "application/json"
        },
        json=payload,
        verify=VERIFY_SSL,
        timeout=30
    )

    response.raise_for_status()

    return {
        "success": True
    }



# ---------------------------------------------------------------------------
# Generic create helper (used by asset / tool / contract / PM)
# ---------------------------------------------------------------------------

def _clean(value):
    """Strip strings; return None for empty values."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def create_record(object_name, payload, id_field=None):
    """
    POST a new record to a Maximo object structure.

    Args:
        object_name: e.g. MXAPIASSET
        payload: dict of fields to create the record with
        id_field: optional key field (e.g. "assetnum") used to re-read the
                  record if Maximo does not return it in the POST response.

    Returns:
        dict with success flag, HTTP status, Location header and the
        created record (when it could be read back).
    """

    if object_name not in MAXIMO_OBJECTS:
        raise ValueError(f"Unknown Maximo object: {object_name}")

    if not API_KEY:
        raise MaximoConfigurationError(
            "Set MAXIMO_API_KEY in the project .env file"
        )

    if not isinstance(payload, dict) or not payload:
        raise ValueError("Create payload must be a non-empty dictionary")

    url = f"{BASE_URL}/api/os/{object_name}"

    print(f"[Maximo] CREATE {object_name}")
    print("[Maximo] Payload:", json.dumps(payload, indent=2))

    response = requests.post(
        url,
        headers={**HEADERS, "Content-Type": "application/json"},
        params={"lean": "1"},
        json=payload,
        verify=VERIFY_SSL,
        timeout=30,
    )

    print("[Maximo] HTTP status:", response.status_code)
    print("[Maximo] Response body:", repr(response.text))

    if not response.ok:
        raise requests.HTTPError(
            f"Failed to create {object_name}. "
            f"HTTP {response.status_code}: {response.text}",
            response=response,
        )

    # Maximo (lean=1) normally answers 201 with an EMPTY body and a
    # Location header pointing at the new record.
    location = response.headers.get("Location")
    record = None

    # 1) Body, if Maximo sent one
    if response.text.strip():
        try:
            record = response.json()
        except ValueError:
            record = {"raw_response": response.text}

    # 2) Follow the Location header
    if not record and location:
        try:
            read_back = requests.get(
                location,
                headers=HEADERS,
                params={"lean": "1"},
                verify=VERIFY_SSL,
                timeout=30,
            )
            if read_back.ok and read_back.text.strip():
                record = read_back.json()
        except Exception as error:
            print("[Maximo] Could not follow Location header:", error)

    # 3) Look it up by its key field
    if not record and id_field and payload.get(id_field):
        try:
            found = get_record(object_name, id_field, str(payload[id_field]))
            members = found.get("member", [])
            if members:
                record = members[0]
        except Exception as error:
            print("[Maximo] Could not look up created record:", error)

    return {
        "success": True,
        "object": object_name,
        "status": response.status_code,
        "location": location,
        "record": record,
    }


# ---------------------------------------------------------------------------
# Asset
# ---------------------------------------------------------------------------

def create_asset(
    description: str,
    siteid: str,
    location: str | None = None,
    assetnum: str | None = None,
    parent: str | None = None,
):
    """Create a new asset (MXAPIASSET)."""

    description = _clean(description)
    siteid = _clean(siteid)

    if not description:
        raise ValueError("Asset description is required")
    if not siteid:
        raise ValueError("Site ID is required")

    payload = {"description": description, "siteid": siteid}

    for key, value in (
        ("assetnum", assetnum),
        ("location", location),
        ("parent", parent),
    ):
        value = _clean(value)
        if value:
            payload[key] = value

    result = create_record("MXAPIASSET", payload, id_field="assetnum")
    result["message"] = "Asset created successfully"
    return result


# ---------------------------------------------------------------------------
# Tool (item master of type TOOL, optionally stocked in a storeroom)
# ---------------------------------------------------------------------------

def create_tool(
    itemnum: str,
    description: str,
    itemsetid: str,
    siteid: str | None = None,
    location: str | None = None,
):
    """
    Create a new tool.

    Always creates the tool item (MXAPITOOLITEM, itemtype TOOL).
    If siteid AND location (storeroom) are given, it also stocks the tool
    in that storeroom (MXAPITOOLINV).
    """

    itemnum = _clean(itemnum)
    description = _clean(description)

    if not itemnum:
        raise ValueError("Tool item number is required")
    _validate_identifier(itemnum)

    if not description:
        raise ValueError("Tool description is required")

    item_payload = {
        "itemnum": itemnum,
        "description": description,
        "itemtype": "TOOL",
        "itemsetid": itemsetid,
    }

    result = create_record("MXAPITOOLITEM", item_payload, id_field="itemnum")
    result["message"] = "Tool created successfully"

    siteid = _clean(siteid)
    location = _clean(location)

    if siteid and location:
        inv = create_record(
            "MXAPITOOLINV",
            {"itemnum": itemnum, "siteid": siteid, "location": location},
            id_field="itemnum",
        )
        result["inventory"] = inv

    return result


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------

def create_contract(
    contractnum: str,
    description: str,
    contracttype: str = "PURCHASE",
    vendor: str | None = None,
    orgid: str | None = None,
    startdate: str | None = None,
    enddate: str | None = None,
):
    """
    Create a new contract (MXAPICONTRACT).

    contracttype examples: PURCHASE, LEASE, LABOR, WARRANTY, PRICE, SERVICE.
    Dates must be ISO format, e.g. 2026-11-01T00:00:00+08:00
    """

    contractnum = _clean(contractnum)
    description = _clean(description)

    if not contractnum:
        raise ValueError("Contract number is required")
    _validate_identifier(contractnum)

    if not description:
        raise ValueError("Contract description is required")

    payload = {
        "contractnum": contractnum,
        "revisionnum": 0,
        "description": description,
        "contracttype": (_clean(contracttype) or "PURCHASE").upper(),
    }

    for key, value in (
        ("vendor", vendor),
        ("orgid", orgid),
        ("startdate", startdate),
        ("enddate", enddate),
    ):
        value = _clean(value)
        if value:
            payload[key] = value

    result = create_record("MXAPICONTRACT", payload, id_field="contractnum")
    result["message"] = "Contract created successfully"
    return result


# ---------------------------------------------------------------------------
# Preventive Maintenance (PM)
# ---------------------------------------------------------------------------

def create_pm(
    description: str,
    siteid: str,
    assetnum: str | None = None,
    location: str | None = None,
    frequency: int | None = None,
    frequnit: str | None = None,
    pmnum: str | None = None,
    jpnum: str | None = None,
):
    """
    Create a new PM (MXAPIPM).

    frequency + frequnit make it a time-based PM, e.g. 30 + DAYS
    (frequnit values: DAYS, WEEKS, MONTHS, YEARS).
    """

    description = _clean(description)
    siteid = _clean(siteid)

    if not description:
        raise ValueError("PM description is required")
    if not siteid:
        raise ValueError("Site ID is required")

    payload = {"description": description, "siteid": siteid}

    for key, value in (
        ("pmnum", pmnum),
        ("assetnum", assetnum),
        ("location", location),
        ("jpnum", jpnum),
    ):
        value = _clean(value)
        if value:
            payload[key] = value

    if frequency is not None:
        try:
            payload["frequency"] = int(frequency)
        except (TypeError, ValueError) as error:
            raise ValueError("PM frequency must be an integer") from error

        unit = _clean(frequnit)
        if not unit:
            raise ValueError("PM frequency unit is required with frequency")
        payload["frequnit"] = unit.upper()

    result = create_record("MXAPIPM", payload, id_field="pmnum")
    result["message"] = "PM created successfully"
    return result

def create_sr(
    description: str,
    siteid: str,
    reportedby: str | None = None,
    priority: int | None = None
):

    payload = {
        "description": description,
        "siteid": siteid
    }

    if reportedby:
        payload["reportedby"] = reportedby

    if priority is not None:
        try:
            payload["reportedpriority"] = int(priority)
        except (TypeError, ValueError):
            payload["reportedpriority"] = priority

    result = create_record(
        "MXAPISR",
        payload,
        id_field="ticketid"
    )

    result["message"] = (
        "Service Request created successfully"
    )

    record = result.get("record", {})

    return {
        "success": True,
        "message": "Service Request created successfully",
        "ticketid": (
            record.get("ticketid")
            or record.get("srnum")
        ),
        "description": record.get("description"),
        "priority": record.get("reportedpriority") or record.get("priority"),
        "reportedpriority": record.get("reportedpriority"),
        "status": record.get("status"),
        "reportedby": record.get("reportedby"),
        "owner": record.get("owner"),
        "ownergroup": record.get("ownergroup")
    }


def create_pr(
    description: str,
    siteid: str,
    requestedby: str | None = None
):

    payload = {
        "description": description,
        "siteid": siteid
    }

    if requestedby:
        payload["requestedby"] = requestedby

    result = create_record(
        "MXAPIPR",
        payload,
        id_field="prnum"
    )

    result["message"] = (
        "Purchase Requisition created successfully"
    )

    record = result.get("record", {})

    return {
        "success": True,
        "message": "Purchase Requisition created successfully",
        "prnum": record.get("prnum"),
        "description": record.get("description"),
        "status": record.get("status"),
        "requestedby": (
            record.get("requestedby")
            or record.get("requestby")
        ),
        "siteid": record.get("siteid"),
        "vendor": record.get("vendor")
    }

def create_po(
    description: str,
    vendor: str,
    siteid: str
):

    payload = {
        "description": description,
        "vendor": vendor,
        "siteid": siteid
    }

    result = create_record(
        "MXAPIPO",
        payload,
        id_field="ponum"
    )

    result["message"] = (
        "Purchase Order created successfully"
    )

    record = result.get("record", {})

    return {
        "success": True,
        "message": "Purchase Order created successfully",
        "ponum": record.get("ponum"),
        "description": record.get("description"),
        "vendor": record.get("vendor"),
        "status": record.get("status"),
        "siteid": record.get("siteid"),
    }


def approve_po(ponum: str):

    po = get_purchase_order(ponum)

    members = po.get("member", [])

    if not members:
        raise ValueError(
            f"PO {ponum} not found"
        )

    record = members[0]

    href = record["href"]

    response = requests.post(
        f"{href}?lean=1",
        headers={
            **HEADERS,
            "x-method-override": "PATCH",
            "patchtype": "MERGE",
            "Content-Type": "application/json"
        },
        json={
            "status": "APPR",
            "statusiface": True
        },
        verify=VERIFY_SSL
    )

    response.raise_for_status()

    updated = get_purchase_order(ponum)

    return {
        "success": True,
        "ponum": ponum,
        "status": updated["member"][0]["status"],
        "message": "Purchase Order approved successfully"
    }

def reject_po(ponum: str):

    po = get_purchase_order(ponum)

    record = po["member"][0]

    href = record["href"]

    response = requests.post(
        f"{href}?lean=1",
        headers={
            **HEADERS,
            "x-method-override": "PATCH",
            "patchtype": "MERGE",
            "Content-Type": "application/json"
        },
        json={
            "status": "CAN",
            "statusiface": True
        },
        verify=VERIFY_SSL
    )

    response.raise_for_status()

    return {
        "success": True,
        "ponum": ponum,
        "status": "CAN"
    }


def change_po_status(
    ponum: str,
    status: str
):

    po = get_purchase_order(ponum)

    members = po.get("member", [])

    if not members:
        raise ValueError(
            f"PO {ponum} not found"
        )

    record = members[0]

    href = record["href"]

    response = requests.post(
        f"{href}?lean=1",
        headers={
            **HEADERS,
            "x-method-override": "PATCH",
            "patchtype": "MERGE",
            "Content-Type": "application/json"
        },
        json={
            "status": status,
            "statusiface": True
        },
        verify=VERIFY_SSL
    )

    if not response.ok:
        try:
            error = response.json()

            return {
                "success": False,
                "ponum": ponum,
                "message": error["Error"]["message"]
            }

        except Exception:
            response.raise_for_status()

    updated = get_purchase_order(ponum)

    return {
        "success": True,
        "ponum": ponum,
        "status": updated["member"][0]["status"]
    }


def change_pr_status(
    prnum: str,
    status: str
):

    pr = get_pr(prnum)

    members = pr.get("member", [])

    if not members:
        raise ValueError(
            f"PR {prnum} not found"
        )

    record = members[0]

    href = record["href"]

    response = requests.post(
        f"{href}?lean=1",
        headers={
            **HEADERS,
            "x-method-override": "PATCH",
            "patchtype": "MERGE",
            "Content-Type": "application/json"
        },
        json={
            "status": status,
            "statusiface": True
        },
        verify=VERIFY_SSL
    )

    print("STATUS:", response.status_code)
    print("BODY:", response.text)

    response.raise_for_status()

    updated = get_pr(prnum)

    return {
        "success": True,
        "prnum": prnum,
        "status": updated["member"][0]["status"]
    }

    

