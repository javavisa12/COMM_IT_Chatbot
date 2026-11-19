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

urllib3.disable_warnings()

BASE_URL = "https://web.manage.demo.apps.mas9.eam-commit.com/maximo"

PROJECT_DIR = Path(__file__).resolve().parent
MAXIMO_OBJECTS_FILE = PROJECT_DIR / "apis.txt"

load_dotenv(PROJECT_DIR / ".env")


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
        order_fields = [part.strip() for part in order_by.split(",") if part.strip()]
        if not order_fields or any(
            not re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_]*(?:\s+(?:asc|desc))?",
                field,
                re.IGNORECASE
            )
            for field in order_fields
        ):
            raise ValueError("Maximo order_by contains an invalid field")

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
            verify=False,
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
                verify=False,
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

    if response.status_code >= 400:
        print("MAXIMO ERROR BODY:")
        print(response.text)

    # Raise HTTPError for 4xx/5xx responses.
    response.raise_for_status()

    # Parse JSON.
    result = response.json()

    # Log record count.
    members = result.get("member", [])

    print(
        f"[Maximo API] Records returned: "
        f"{len(members)}"
    )

    return result

def change_tool_status(
    itemnum: str | None = None,
    status: str = "NOTACTIVE"
):
    payload = {
        "status": status
    }

    if itemnum:
        return change_tool_status(itemnum, payload)

    raise ValueError(
        "Bulk update implementation required"
    )
# ---------------------------------------------------------------------------
# Count records
# ---------------------------------------------------------------------------

def get_object_count(object_name, where=None):
    # Ask Maximo for the total directly; fall back to a correct page walk.
    result = get_object(object_name=object_name, page_size=1, where=where,
                        page_number=1, extra_params={"collectioncount": 1})
    info = result.get("responseInfo") or result.get("responseinfo") or {}
    total = info.get("totalCount") or info.get("totalcount")
    if total is not None:
        return int(total)

    # Fallback: same page size on every page, so nothing is skipped.
    total, page = 0, 1
    while True:
        result = get_object(object_name=object_name, page_size=MAX_PAGE_SIZE,
                            where=where, page_number=page,
                            select="wonum" if object_name == "MXAPIWO" else None)
        total += len(result.get("member", []))
        info = result.get("responseInfo") or result.get("responseinfo") or {}
        if not (info.get("nextPage") or info.get("nextpage")):
            return total
        page += 1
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
        verify=False,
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
        verify=False,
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
    return update_work_order(
        wonum=wonum,
        siteid="BEDFORD",
        fields={
            "status": status
        }
    )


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
        verify=False,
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
        verify=False,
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
                verify=False,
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

    if priority:
        payload["priority"] = priority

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
        "priority": record.get("priority"),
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

    payload = {
        "status": "APPR",
        "siteid": record.get("siteid"),
        "vendor": record.get("vendor")
    }

    url = f"{BASE_URL}/api/os/MXAPIPO"

    response = requests.post(
        url,
        headers={
            **HEADERS,
            "Content-Type": "application/json"
        },
        params={
            "lean": "1",
            "oslc.where": f'ponum="{ponum}"'
        },
        json=payload,
        verify=False,
        timeout=30
    )

    response.raise_for_status()

    return {
        "success": True,
        "ponum": ponum,
        "status": "APPR",
        "message": "Purchase Order approved successfully"
    }

