# --- stdio safety: stdout is the MCP protocol channel, so every print()
# (yours and the ones in maximo_service) must go to stderr instead.
import sys
import builtins

_real_print = builtins.print


def _stderr_print(*args, **kwargs):
    kwargs.setdefault("file", sys.stderr)
    _real_print(*args, **kwargs)


builtins.print = _stderr_print
# ---------------------------------------------------------------------

print("========== MCP SERVER BUILD 999 ==========")
import time

print("BUILD 999")
print("STARTED:", time.time())
print("REGISTERED MCP TOOLS:")
from mcp.server.fastmcp import FastMCP

import maximo_service

from maximo_service import (
    get_asset,
    get_work_order,
    get_contract,
    get_tool,
    get_item,
    get_location,
    get_person,
    get_pm,
    get_master_pm,
    get_object,
    get_object_count,
    get_sr,
    get_pr,
    get_purchase_order,
    approve_po
    
)


from backend.notifications.notification_engine import (
    build_approval_summary
)

from backend.notifications.teams_notifier import (
    send_teams_message
)


mcp = FastMCP("Maximo Assistant")
print("=== MCP SERVER VERSION 3 ===")

# --------------------------------------------------
# SEARCH TOOLS
# --------------------------------------------------

@mcp.tool()
def search_asset(assetnum: str):
    return get_asset(assetnum)


@mcp.tool()
def search_work_order(wonum: str):
    return get_work_order(wonum)


@mcp.tool()
def search_contract(contractnum: str):
    return get_contract(contractnum)


@mcp.tool()
def search_tool(itemnum: str):
    return get_tool(itemnum)

@mcp.tool()
def search_sr(ticketid: str):
    return get_sr(ticketid)


@mcp.tool()
def search_inventory_item(itemnum: str):
    return get_item(itemnum)

@mcp.tool()
def search_site(siteid: str):
    return get_object(
        object_name="MXAPISITE",
        where=f'siteid="{siteid}"',
        page_size=5
    )

@mcp.tool()
def search_po(ponum: str):
    return get_purchase_order(ponum)


@mcp.tool()
def search_location(location: str):
    return get_location(location)


@mcp.tool()
def search_person(personid: str):
    return get_person(personid)


@mcp.tool()
def search_pm(pmnum: str):
    return get_pm(pmnum)


@mcp.tool()
def search_master_pm(pmnum: str):
    return get_master_pm(pmnum)


# --------------------------------------------------
# GENERIC QUERY TOOLS
# --------------------------------------------------

@mcp.tool()
def query_maximo_object(
    object_name: str,
    page_size: int = 10,
    where: str | None = None,
    select: str | None = None,
    order_by: str | None = None
):
    return get_object(
        object_name=object_name,
        page_size=page_size,
        where=where,
        select=select,
        order_by=order_by
    )


@mcp.tool()
def count_maximo_records(
    object_name: str,
    where: str | None = None
):
    return {
        "object": object_name,
        "count": get_object_count(
            object_name,
            where=where
        )
    }


# --------------------------------------------------
# WORK ORDER ACTIONS
# --------------------------------------------------



@mcp.tool()
def create_work_order(
    description: str,
    siteid: str,
    location: str | None = None,
    assetnum: str | None = None,
    wopriority: int = 3
):

    """
    Create a NEW work order.

    Use only when the user wants to create a work order.

    Examples:
    - Create a work order for leaking pump
    - Create WO for conveyor inspection

    DO NOT use for updating an existing work order.
    """

    print("######## CREATE_WORK_ORDER REACHED ########")
    print("description =", description)
    print("siteid =", siteid)

    result = maximo_service.create_work_order(
        description=description,
        siteid=siteid,
        location=location,
        assetnum=assetnum,
        wopriority=wopriority
    )

    print("[CREATE WO RESULT]")
    print(result)

    return result


@mcp.tool()
def update_work_order(
    wonum: str,
    siteid: str,
    fields: dict
):
    print("UPDATE_WORK_ORDER MCP REACHED")
    print("wonum =", wonum)
    print("siteid =", siteid)
    print("fields =", fields)

    return maximo_service.update_work_order(
        wonum=wonum,
        siteid=siteid,
        fields=fields
    )


@mcp.tool()
def change_work_order_status(
    wonum: str,
    status: str
):

    """
    Change the status of an EXISTING work order.

    Examples:
    - Set work order 1104 to INPRG
    - Complete work order 1104
    - Close work order 1104
    - Cancel work order 1104

    DO NOT create a work order.
    """

    return maximo_service.change_work_order_status(
        wonum,
        status
    )


@mcp.tool()
def add_work_log(
    wonum: str,
    text: str
):
    return maximo_service.add_work_log(
        wonum,
        text
    )


# --------------------------------------------------
# TOOL INVENTORY ACTIONS
# --------------------------------------------------

@mcp.tool()
def change_tool_status(
    itemnum: str,
    status: str
):
    return maximo_service.change_tool_status(
        itemnum=itemnum,
        status=status
    )


# --------------------------------------------------
# PM ACTIONS
# --------------------------------------------------

@mcp.tool()
def create_pm(
    description: str,
    siteid: str,
    assetnum: str | None = None,
    location: str | None = None,
    frequency: int | None = None,
    frequnit: str | None = None,
    pmnum: str | None = None,
    jpnum: str | None = None
):
    """
    Create a NEW preventive maintenance (PM) record.

    Examples:
    - Create a PM for asset 13145 every 30 days in BEDFORD
    - Create monthly PM for compressor inspection

    frequnit: DAYS, WEEKS, MONTHS or YEARS.
    DO NOT use for updating an existing PM.
    """

    return maximo_service.create_pm(
        description=description,
        siteid=siteid,
        assetnum=assetnum,
        location=location,
        frequency=frequency,
        frequnit=frequnit,
        pmnum=pmnum,
        jpnum=jpnum
    )


@mcp.tool()
def update_pm(
    pmnum: str,
    fields: dict
):
    return maximo_service.update_pm(
        pmnum,
        fields
    )


# --------------------------------------------------
# ASSET ACTIONS
# --------------------------------------------------

@mcp.tool()
def create_asset(
    assetnum: str,
    description: str,
    siteid: str,
    location: str | None = None,
    parent: str | None = None
):
    """
    Create a NEW asset.

    Asset Number (assetnum) is REQUIRED.

    Examples:
    - Create asset COMP001 called Air Compressor 5
    - Create asset PUMP100 called Feed Pump
    - Create asset MOTOR001 in BEDFORD

    DO NOT use for updating assets.
    """

    return maximo_service.create_asset(
        assetnum=assetnum,
        description=description,
        siteid=siteid,
        location=location,
        parent=parent
    )

@mcp.tool()
def update_asset(
    assetnum: str,
    fields: dict
):
    """
    Update an existing asset.

    Examples:
    - Set asset 13145 to OPERATING
    - Change asset location
    """

    return maximo_service.update_asset(
        assetnum,
        fields
    )


@mcp.tool()
def change_asset_status(
    assetnum: str,
    status: str
):
    """
    Change asset status.

    Examples:
    - Set asset 13145 to OPERATING
    - Set asset 13145 to NOT READY
    - Decommission asset 13145
    """

    return maximo_service.change_asset_status(
        assetnum,
        status
    )


# --------------------------------------------------
# TOOL CREATION
# --------------------------------------------------

@mcp.tool()
def create_tool(
    itemnum: str,
    description: str,
    itemsetid: str = "SET1",
    siteid: str | None = None,
    location: str | None = None
):
    """
    Create a NEW tool.

    Examples:
    - Create tool TORQUE-01 Torque Wrench
    - Create tool DRILL-05 Cordless Drill in storeroom CENTRAL at BEDFORD

    Give siteid AND location (storeroom) to also stock it in a storeroom.
    DO NOT use for changing tool status.
    """

    return maximo_service.create_tool(
        itemnum=itemnum,
        description=description,
        siteid=siteid,
        location=location,
        itemsetid=itemsetid
    )


# --------------------------------------------------
# CONTRACT CREATION
# --------------------------------------------------

@mcp.tool()
def create_contract(
    contractnum: str,
    description: str,
    contracttype: str = "PURCHASE",
    vendor: str | None = None,
    orgid: str | None = None,
    startdate: str | None = None,
    enddate: str | None = None
):
    """
    Create a NEW contract.

    contracttype: PURCHASE, LEASE, LABOR, WARRANTY, PRICE, SERVICE.
    Dates in ISO format, e.g. 2026-11-01T00:00:00+08:00
    """

    return maximo_service.create_contract(
        contractnum=contractnum,
        description=description,
        contracttype=contracttype,
        vendor=vendor,
        orgid=orgid,
        startdate=startdate,
        enddate=enddate
    )

@mcp.tool()
def create_sr(
    description: str,
    siteid: str,
    reportedby: str | None = None,
    priority: int | None = None
):
    """
    Create a Service Request.

    Examples:
    - Create service request for leaking roof
    - Create SR for cooling tower vibration
    """

    return maximo_service.create_sr(
        description=description,
        siteid=siteid,
        reportedby=reportedby,
        priority=priority
    )

@mcp.tool()
def create_pr(
    description: str,
    siteid: str,
    requestedby: str | None = None
):
    """
    Create Purchase Requisition.

    Examples:
    - Create PR for pump seals
    - Create purchase requisition for bearings
    """

    return maximo_service.create_pr(
        description=description,
        siteid=siteid,
        requestedby=requestedby
    )

@mcp.tool()
def create_po(
    description: str,
    vendor: str,
    siteid: str
):
    """
    Create Purchase Order.

    Examples:
    - Create PO for vendor DATACHIP
    - Create purchase order for bearings
    """

    return maximo_service.create_po(
        description=description,
        vendor=vendor,
        siteid=siteid
    )





# --------------------------------------------------
# PURCHASE ORDER ACTIONS
# --------------------------------------------------

@mcp.tool()
def create_purchase_order(
    vendor: str,
    siteid: str,
    description: str
):
    return maximo_service.create_purchase_order(
        vendor=vendor,
        siteid=siteid,
        description=description
    )

@mcp.tool()
def list_itemsets():
    return get_object(
        object_name="MXAPIITEMSET",
        page_size=20
    )


@mcp.tool()
def search_pr(prnum: str):
    return get_pr(prnum)



# --------------------------------------------------
# LABOR ASSIGNMENT
# --------------------------------------------------

@mcp.tool()
def assign_labor(
    wonum: str,
    laborcode: str
):
    return maximo_service.assign_labor(
        wonum,
        laborcode
    )


# --------------------------------------------------
# MCP NOTIFICATIONS
# --------------------------------------------------
@mcp.tool()
def send_approval_summary():

    summary = build_approval_summary()

    send_teams_message(summary)

    return {
        "success": True,
        "message": "Approval summary sent"
    }


@mcp.tool()
def get_pending_approvals():

    return build_approval_summary()

@mcp.tool()
def get_pending_po_approvals():

    return get_object(
        object_name="MXAPIPO",
        where='status="WAPPR"',
        page_size=100,
        select=(
            "ponum,"
            "vendor,"
            "status,"
            "description"
        )
    )

@mcp.tool()
def get_pending_pr_approvals():

    return get_object(
        object_name="MXAPIPR",
        where='status="WAPPR"',
        page_size=100,
        select=(
            "prnum,"
            "status,"
            "description,"
            "requestedby"
        )
    )

@mcp.tool()
def get_open_service_requests():

    return get_object(
        object_name="MXAPISR",
        where='status!="RESOLVED"',
        page_size=100
    )

@mcp.tool()
def send_daily_maintenance_digest():

    open_wo = get_object_count(
        "MXAPIWO",
        where='status!="CLOSE"'
    )

    emergency = get_object_count(
        "MXAPIWO",
        where='worktype="EM"'
    )

    priority1 = get_object_count(
        "MXAPIWO",
        where='wopriority=1'
    )

    message = f"""
Maintenance Digest

Open Work Orders: {open_wo}

Priority 1 Work Orders: {priority1}

Emergency Work Orders: {emergency}
"""

    send_teams_message(message)

    return {
        "success": True,
        "message": "Maintenance digest sent"
    }



@mcp.tool()
def approve_po(
    ponum: str
):
    """
    Approve a Purchase Order.

    Example:
    - Approve PO 1106
    """

    return maximo_service.approve_po(
        ponum
    )





# --------------------------------------------------
# SERVER
# --------------------------------------------------


if __name__ == "__main__":
    print("========== MCP SERVER STARTING ==========")
    print("REGISTERED MCP TOOLS:")
    print(dir())
    mcp.run()