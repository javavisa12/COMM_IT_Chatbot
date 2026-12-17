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
from backend.services.use_cases import (
    format_daily_maintenance_digest,
    format_pending_po_approvals,
    format_pending_pr_approvals,
)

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
    approve_po,
    change_po_status,
    change_pr_status
    
)


from backend.notifications.notification_engine import (
    build_approval_summary
)

from backend.notifications.teams_notifier import (
    send_teams_message
)


import asyncio
import os

from mcp.types import CallToolResult, TextContent, Tool as MCPTool

from backend.services import business_rules
from backend.services.maximo_schema import WRITE_TOOL_API, validate_tool_arguments
from backend.services import field_actions
from backend.services.gateway_tools import GATEWAY_TOOLS

IBM_TOOL_PREFIX = "[IBM Maximo MCP] "


class GatewayMCP(FastMCP):
    """One MCP server in front of everything the chatbot (or any agent) needs.

        Chatbot / Teams / Copilot Studio / Claude
            -> this gateway
                 |- IBM Maximo MCP tools (proxied live from MAXIMO_MCP_URL)
                 |- custom analytics, recommendations, approval predictions
                 |- business rules
                 '- the chatbot's own Maximo tools (search/create/update ...)

    IBM tools are discovered at runtime, so new tools IBM adds to its MCP
    server appear here automatically. If IBM's server is unreachable the
    gateway keeps serving its own tools.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._remote = None
        url = os.getenv("MAXIMO_MCP_URL", "").strip()
        if url and os.getenv("MCP_GATEWAY_PROXY_IBM", "true").split()[0].lower() not in ("false", "0", "no"):
            from maximo_mcp_client import RemoteMaximoMCPClient
            self._remote = RemoteMaximoMCPClient(url=url)

    async def _remote_tools(self) -> list[MCPTool]:
        if self._remote is None:
            return []
        try:
            result = await asyncio.wait_for(self._remote.list_tools(), timeout=20)
            return list(result.tools)
        except Exception as error:  # noqa: BLE001 - IBM down must not take the gateway down
            print(f"[Gateway] IBM Maximo MCP unavailable: {error}")
            return []

    async def list_tools(self) -> list[MCPTool]:
        local = await super().list_tools()
        local_names = {tool.name for tool in local}
        proxied = []
        for tool in await self._remote_tools():
            if tool.name in local_names:
                continue  # a local tool of the same name wins
            proxied.append(tool.model_copy(update={
                "description": IBM_TOOL_PREFIX + (tool.description or ""),
            }))
        return proxied + local

    async def _schema_check(self, name, arguments):
        """Check a write tool's arguments against IBM's apischema before Maximo sees them.

        Returns a list of problems ([] = OK). If IBM's server is unavailable the
        check is skipped, so writes are never blocked by an IBM outage.
        """

        api = WRITE_TOOL_API.get(name)
        if api is None or self._remote is None:
            return []
        if os.getenv("MCP_SCHEMA_VALIDATION", "true").split()[0].lower() in ("false", "0", "no"):
            return []
        try:
            schema = await asyncio.wait_for(self._remote.get_schema(api), timeout=20)
        except Exception as error:  # noqa: BLE001
            print(f"[Gateway] schema check for {name} skipped: {error}")
            return []
        return validate_tool_arguments(name, arguments, schema)

    async def call_tool(self, name, arguments):
        problems = await self._schema_check(name, arguments or {})
        if problems:
            text = "\n".join(
                [f"Not sent to Maximo: {name} failed the IBM Maximo MCP schema check.", ""]
                + [f"- {p}" for p in problems]
            )
            return CallToolResult(content=[TextContent(type="text", text=text)], isError=True)

        if self._tool_manager.get_tool(name) is None and self._remote is not None:
            remote_names = {tool.name for tool in await self._remote_tools()}
            if name in remote_names:
                try:
                    result = await self._remote.call_tool(name, arguments or {})
                    return CallToolResult(
                        content=result.content,
                        structuredContent=getattr(result, "structuredContent", None),
                        isError=bool(getattr(result, "isError", False)),
                    )
                except Exception as error:  # noqa: BLE001
                    return CallToolResult(
                        content=[TextContent(type="text", text=f"IBM Maximo MCP tool '{name}' failed: {error}")],
                        isError=True,
                    )
        return await super().call_tool(name, arguments)


mcp = GatewayMCP(
    "Maximo Gateway",
    instructions=(
        "Gateway to IBM Maximo. Tools prefixed [IBM Maximo MCP] come from IBM's "
        "MCP server; the rest add analytics, maintenance recommendations, approval "
        "predictions and business-rule checks. Prefer the report tools "
        "(maintenance_dashboard, supervisor_morning_brief, ...) over raw queries; "
        "run validate_* before write actions."
    ),
)
print("=== MAXIMO GATEWAY MCP SERVER ===")

# --------------------------------------------------
# GATEWAY TOOLS: analytics, recommendations, predictions, business rules
# --------------------------------------------------

for _tool in GATEWAY_TOOLS:
    mcp.tool()(_tool)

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
# FIELD-TECHNICIAN ACTUALS (backend/services/field_actions.py)
# --------------------------------------------------

@mcp.tool()
def report_labor(wonum: str, laborcode: str, hours: float, siteid: str | None = None,
                 craft: str | None = None):
    """Report labour hours (a labour actual) on a work order, e.g. 2.5 hours for WILSON on WO 1001."""
    return field_actions.report_labor(wonum, laborcode, hours, siteid=siteid, craft=craft)


@mcp.tool()
def record_material(wonum: str, itemnum: str, quantity: float, siteid: str | None = None,
                    storeloc: str | None = None):
    """Issue an item from a storeroom to a work order (material actual)."""
    return field_actions.record_material(wonum, itemnum, quantity, siteid=siteid, storeloc=storeloc)


@mcp.tool()
def record_meter_reading(assetnum: str, reading: str, metername: str | None = None,
                         siteid: str | None = None):
    """Enter a new reading on one of an asset's meters."""
    return field_actions.record_meter_reading(assetnum, reading, metername=metername, siteid=siteid)


@mcp.tool()
def record_failure_report(wonum: str, problem: str, cause: str | None = None, remedy: str | None = None,
                          failurecode: str | None = None, siteid: str | None = None,
                          complete: bool = False):
    """Record problem / cause / remedy failure codes on a work order; optionally complete it."""
    return field_actions.record_failure_report(wonum, problem, cause=cause, remedy=remedy,
                                               failurecode=failurecode, siteid=siteid, complete=complete)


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

    result = get_object(
        object_name="MXAPIPO",
        where='status="WAPPR"',
        page_size=100,
        select="ponum,vendor,status,siteid,description"
    )
    return format_pending_po_approvals(result.get("member", []))

@mcp.tool()
def get_pending_pr_approvals():

    result = get_object(
        object_name="MXAPIPR",
        where='status="WAPPR"',
        page_size=100,
        select="prnum,requestedby,status,siteid,description"
    )
    return format_pending_pr_approvals(result.get("member", []))

@mcp.tool()
def get_open_service_requests():

    return get_object(
        object_name="MXAPISR",
        where='status!="RESOLVED"',
        page_size=100
    )

@mcp.tool()
def send_daily_maintenance_digest():

    message = format_daily_maintenance_digest()

    send_teams_message(message)

    return {
        "success": True,
        "message": "Maintenance digest sent"
    }



@mcp.tool()
def approve_work_order(
    wonum: str,
    siteid: str = ""
):
    """
    Approve a work order (change WAPPR -> APPR).

    Checks first that the work order exists, is at one site (give siteid when
    the number exists at several sites) and is waiting for approval.

    Example:
    - Approve work order 2006
    - Approve WO 2006 at BEDFORD
    """

    return maximo_service.approve_work_order(wonum, siteid or None)


@mcp.tool()
def route_workflow(
    wonum: str,
    siteid: str = "",
    accept: bool = True,
    memo: str = ""
):
    """
    Route a work order's active Maximo workflow assignment: accept (positive
    action) or reject (negative action), with an optional memo.

    Use this instead of a status change when the work order is in a workflow.
    If the next node is an input node, the result has needs_choice=true and
    options; answer with choose_workflow_option.
    """

    return maximo_service.route_workflow(wonum, siteid or None, bool(accept), memo or "")


@mcp.tool()
def choose_workflow_option(
    wonum: str,
    siteid: str,
    location: str,
    actionid: str,
    memo: str = ""
):
    """
    Pick one option at a workflow input node, after route_workflow returned
    needs_choice=true (use its location and one of its option actionids).
    """

    return maximo_service.choose_workflow_option(wonum, siteid, location, actionid, memo or "")


@mcp.tool()
def approve_po(
    ponum: str
):
    """
    Approve a Purchase Order.

    Example:
    - Approve PO 1106
    """

    if business_rules.enforcement_enabled():
        findings = business_rules.check_po_approval(ponum)
        if business_rules.has_blockers(findings):
            return business_rules.format_findings(
                f"PO {ponum} was NOT approved", findings
            )

    return maximo_service.approve_po(
        ponum
    )


@mcp.tool()
def change_po_status(
    ponum: str,
    status: str
):
    return maximo_service.change_po_status(
        ponum,
        status
    )

@mcp.tool()
def change_pr_status(
    prnum: str,
    status: str
):
    return maximo_service.change_pr_status(
        prnum,
        status
    )







# --------------------------------------------------
# SERVER
# --------------------------------------------------


def _run_http(host: str, port: int):
    """Serve the gateway over streamable HTTP for external agents.

    Requires MCP_GATEWAY_TOKEN; clients send ``Authorization: Bearer <token>``.
    """

    import hmac

    import uvicorn
    from starlette.responses import JSONResponse

    token = os.getenv("MCP_GATEWAY_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set MCP_GATEWAY_TOKEN before serving the gateway over HTTP.")

    mcp.settings.host = host
    mcp.settings.port = port
    if host not in ("127.0.0.1", "localhost", "::1"):
        # FastMCP only trusts localhost Host headers by default; when exposed on
        # the network the bearer token is the access control instead.
        from mcp.server.transport_security import TransportSecuritySettings
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        )
    app = mcp.streamable_http_app()

    expected = f"Bearer {token}".encode()

    async def require_token(scope, receive, send):
        # Plain ASGI wrapper (not BaseHTTPMiddleware) so streamed MCP responses pass through untouched.
        if scope["type"] == "http":
            supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, expected):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await app(scope, receive, send)

    print(f"Maximo gateway MCP listening on http://{host}:{port}{mcp.settings.streamable_http_path}")
    uvicorn.run(require_token, host=host, port=port, log_level="info")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Maximo gateway MCP server")
    parser.add_argument("--http", action="store_true", help="serve over streamable HTTP instead of stdio")
    parser.add_argument("--host", default=os.getenv("MCP_GATEWAY_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MCP_GATEWAY_PORT", "8765")))
    cli = parser.parse_args()

    if cli.http:
        _run_http(cli.host, cli.port)
    else:
        mcp.run()
