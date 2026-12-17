"""Clients for IBM Maximo's MCP server, plus the in-process hybrid fallback.

* ``RemoteMaximoMCPClient`` talks to IBM's MCP server (``MAXIMO_MCP_URL``). The
  gateway MCP server (``mcp_server.py``) uses it to proxy IBM's tools.
* ``HybridMaximoMCPClient`` is the older in-process path, used only when
  ``MCP_PROVIDER=hybrid``: IBM's tools first, then the local overlay tools
  (including the gateway's analytics/recommendation/prediction tools).

The default, ``MCP_PROVIDER=gateway``, makes the chatbot talk only to the
gateway MCP server; see ``mcp_server.py``.
"""

import asyncio
import concurrent.futures
import json
import os
import time
from types import SimpleNamespace

import dotenv
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

import maximo_service
from backend.services.use_cases import (
    format_daily_maintenance_digest,
    format_pending_po_approvals,
    format_pending_pr_approvals,
)
from backend.services.gateway_tools import GATEWAY_TOOL_HANDLERS
from backend.notifications.notification_engine import build_approval_summary
from backend.notifications.teams_notifier import send_teams_message

dotenv.load_dotenv()

MAXIMO_MCP_URL = os.getenv("MAXIMO_MCP_URL", "").strip()
MAXIMO_API_KEY = os.getenv("MAXIMO_API_KEY", "").strip()
MCP_PROVIDER = (os.getenv("MCP_PROVIDER", "gateway").split() or ["gateway"])[0].lower()
# .env values may carry trailing comments, so only look at the first token.
_VERIFY_SSL = (os.getenv("MCP_VERIFY_SSL", "true").split() or ["true"])[0].lower() \
    not in ("false", "0", "no")

SCHEMA_CACHE_TTL_SECONDS = 3600
TOOLS_CACHE_TTL_SECONDS = 300

# Custom attribute aliases / extensions overlaid when Maximo's MCP apischema
# does not define a chatbot-facing attribute name directly.
CUSTOM_ATTRIBUTE_OVERLAYS = {
    "mxapisr": {
        "priority": {
            "maps_to": "reportedpriority",
            "type": "integer",
            "description": "Chatbot priority alias mapped to Maximo reportedpriority.",
        }
    },
    "mxapiwo": {
        "custom_summary": {
            "maps_to": None,
            "type": "string",
            "description": "Chatbot-computed summary overlay.",
        }
    },
}


class RemoteMaximoMCPClient:

    def __init__(self, url=None, api_key=None, verify_ssl=_VERIFY_SSL, timeout=60):
        self.url = url or MAXIMO_MCP_URL
        self.api_key = api_key or MAXIMO_API_KEY
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self._schema_cache = {}
        self._tools_cache = None

        if not self.url:
            raise ValueError("MAXIMO_MCP_URL is not set")

    def _http_client(self):
        headers = {"apikey": self.api_key} if self.api_key else {}
        return httpx.AsyncClient(
            verify=self.verify_ssl,
            headers=headers,
            timeout=self.timeout
        )

    async def _with_session(self, fn):
        async with self._http_client() as http_client:
            async with streamable_http_client(
                self.url,
                http_client=http_client
            ) as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    return await fn(session)

    async def list_tools(self, refresh: bool = False):
        if (
            self._tools_cache is not None
            and not refresh
            and time.monotonic() - self._tools_cache[0] < TOOLS_CACHE_TTL_SECONDS
        ):
            return self._tools_cache[1]
        tools = await self._with_session(lambda s: s.list_tools())
        self._tools_cache = (time.monotonic(), tools)
        return tools

    async def call_tool(self, tool_name: str, arguments: dict):
        return await self._with_session(
            lambda s: s.call_tool(tool_name, arguments)
        )

    async def get_schema(self, api: str, nested: bool = False, refresh: bool = False):
        """Return the JSON schema (dict) for an object structure, cached for an hour."""

        key = (api.lower(), bool(nested))
        cached = self._schema_cache.get(key)
        if cached and not refresh and time.monotonic() - cached[0] < SCHEMA_CACHE_TTL_SECONDS:
            return cached[1]

        arguments = {"api": api.lower()}
        if nested:
            arguments["nested"] = True

        result = await self.call_tool("apischema", arguments)
        text = "".join(
            getattr(part, "text", "") for part in result.content
        )

        if result.isError:
            raise RuntimeError(f"apischema({api}) failed: {text[:500]}")

        schema = result.structuredContent or json.loads(text)
        self._schema_cache[key] = (time.monotonic(), schema)
        return schema

    async def get_fields(self, api: str):
        """Return {attribute_name: property_schema} for an object structure."""

        schema = await self.get_schema(api)
        return schema.get("properties", {})

    async def get_merged_fields(self, api: str, custom_attributes: dict | None = None):
        """Return remote Maximo MCP fields merged with any custom overlay attributes."""

        remote_fields = dict(await self.get_fields(api))
        merged = {
            name: {"source": "remote_mcp", "schema": prop}
            for name, prop in remote_fields.items()
        }
        overlays = dict(CUSTOM_ATTRIBUTE_OVERLAYS.get(api.lower(), {}))
        if custom_attributes:
            overlays.update(custom_attributes)

        for attr_name, attr_spec in overlays.items():
            if attr_name not in merged:
                merged[attr_name] = {"source": "overlay", "schema": attr_spec}
        return merged

    async def validate_payload(self, api: str, payload: dict):
        """Return top-level payload keys missing from both remote schema and overlays."""

        fields = {name.lower() for name in await self.get_fields(api)}
        overlays = {
            name.lower()
            for name in CUSTOM_ATTRIBUTE_OVERLAYS.get(api.lower(), {})
        }
        allowed = fields | overlays
        return [
            key for key in payload
            if not key.startswith("_")
            and key.lower() != "href"
            and key.lower() not in allowed
        ]


def _wrap_mcp_result(data, is_error: bool = False):
    """Wrap a Python return value into an MCP CallToolResult-compatible object."""

    if isinstance(data, str):
        text = data
    else:
        text = json.dumps(data, indent=2, default=str)
    return SimpleNamespace(
        content=[SimpleNamespace(text=text)],
        isError=is_error,
        structuredContent=data if isinstance(data, dict) else None,
    )


def _overlay_pending_po_approvals():
    result = maximo_service.get_object(
        object_name="MXAPIPO",
        where='status="WAPPR"',
        page_size=100,
        select="ponum,vendor,status,siteid,description",
    )
    return format_pending_po_approvals(result.get("member", []))


def _overlay_pending_pr_approvals():
    result = maximo_service.get_object(
        object_name="MXAPIPR",
        where='status="WAPPR"',
        page_size=100,
        select="prnum,requestedby,status,siteid,description",
    )
    return format_pending_pr_approvals(result.get("member", []))


def _overlay_send_approval_summary():
    summary = build_approval_summary()
    send_teams_message(summary)
    return {"success": True, "message": "Approval summary sent"}


def _overlay_send_daily_maintenance_digest():
    message = format_daily_maintenance_digest()
    send_teams_message(message)
    return {"success": True, "message": "Maintenance digest sent"}


# Overlay catalog used when the remote Maximo MCP server doesn't expose a tool
# or when custom chatbot attributes are added on top of Maximo's MCP schema.
OVERLAY_TOOL_HANDLERS = {
    "search_asset": lambda args: maximo_service.get_asset(args["assetnum"]),
    "search_work_order": lambda args: maximo_service.get_work_order(args["wonum"]),
    "search_contract": lambda args: maximo_service.get_contract(args["contractnum"]),
    "search_tool": lambda args: maximo_service.get_tool(args["itemnum"]),
    "search_sr": lambda args: maximo_service.get_sr(args["ticketid"]),
    "search_inventory_item": lambda args: maximo_service.get_item(args["itemnum"]),
    "search_site": lambda args: maximo_service.get_object(
        object_name="MXAPISITE",
        where=f'siteid="{args["siteid"]}"',
        page_size=5,
    ),
    "search_po": lambda args: maximo_service.get_purchase_order(args["ponum"]),
    "search_location": lambda args: maximo_service.get_location(args["location"]),
    "search_person": lambda args: maximo_service.get_person(args["personid"]),
    "search_pm": lambda args: maximo_service.get_pm(args["pmnum"]),
    "search_master_pm": lambda args: maximo_service.get_master_pm(args["pmnum"]),
    "search_pr": lambda args: maximo_service.get_pr(args["prnum"]),
    "list_itemsets": lambda _args: maximo_service.get_object(
        object_name="MXAPIITEMSET", page_size=20
    ),
    "query_maximo_object": lambda args: maximo_service.get_object(**args),
    "count_maximo_records": lambda args: {
        "object": args["object_name"],
        "count": maximo_service.get_object_count(
            args["object_name"], where=args.get("where")
        ),
    },
    "create_work_order": lambda args: maximo_service.create_work_order(**args),
    "update_work_order": lambda args: maximo_service.update_work_order(**args),
    "change_work_order_status": lambda args: maximo_service.change_work_order_status(
        args["wonum"], args["status"]
    ),
    "add_work_log": lambda args: maximo_service.add_work_log(
        args["wonum"], args["text"]
    ),
    "assign_labor": lambda args: maximo_service.assign_labor(
        args["wonum"], args["laborcode"]
    ),
    "change_tool_status": lambda args: maximo_service.change_tool_status(**args),
    "create_pm": lambda args: maximo_service.create_pm(**args),
    "update_pm": lambda args: maximo_service.update_pm(args["pmnum"], args["fields"]),
    "create_asset": lambda args: maximo_service.create_asset(**args),
    "update_asset": lambda args: maximo_service.update_asset(
        args["assetnum"], args["fields"]
    ),
    "change_asset_status": lambda args: maximo_service.change_asset_status(
        args["assetnum"], args["status"]
    ),
    "create_tool": lambda args: maximo_service.create_tool(**args),
    "create_contract": lambda args: maximo_service.create_contract(**args),
    "create_sr": lambda args: maximo_service.create_sr(**args),
    "create_pr": lambda args: maximo_service.create_pr(**args),
    "create_po": lambda args: maximo_service.create_po(**args),
    "create_purchase_order": lambda args: maximo_service.create_purchase_order(**args),
    "route_workflow": lambda args: maximo_service.route_workflow(
        args["wonum"], args.get("siteid") or None, bool(args.get("accept", True)), args.get("memo") or ""
    ),
    "choose_workflow_option": lambda args: maximo_service.choose_workflow_option(
        args["wonum"], args.get("siteid"), args["location"], args["actionid"], args.get("memo") or ""
    ),
    "approve_work_order": lambda args: maximo_service.approve_work_order(
        args["wonum"], args.get("siteid") or None
    ),
    "approve_po": lambda args: maximo_service.approve_po(args["ponum"]),
    "change_po_status": lambda args: maximo_service.change_po_status(
        args["ponum"], args["status"]
    ),
    "change_pr_status": lambda args: maximo_service.change_pr_status(
        args["prnum"], args["status"]
    ),
    "get_pending_approvals": lambda _args: build_approval_summary(),
    "get_pending_po_approvals": lambda _args: _overlay_pending_po_approvals(),
    "get_pending_pr_approvals": lambda _args: _overlay_pending_pr_approvals(),
    "get_open_service_requests": lambda _args: maximo_service.get_object(
        object_name="MXAPISR", where='status!="RESOLVED"', page_size=100
    ),
    "send_approval_summary": lambda _args: _overlay_send_approval_summary(),
    "send_daily_maintenance_digest": lambda _args: _overlay_send_daily_maintenance_digest(),
    # Analytics, recommendations, approval predictions and business rules: the
    # same tools the gateway MCP server exposes.
    **GATEWAY_TOOL_HANDLERS,
}


class HybridMaximoMCPClient:
    """Use IBM Maximo's MCP Server first and overlay custom tools/attributes on top.

    Keeps the local ``mcp_server.py`` subprocess on hold unless ``MCP_PROVIDER=local``.
    """

    def __init__(self, remote_client: RemoteMaximoMCPClient | None = None):
        self.remote = remote_client or (
            RemoteMaximoMCPClient() if MAXIMO_MCP_URL else None
        )
        self.provider = MCP_PROVIDER
        self._remote_tool_names: set[str] | None = None
        self._remote_tools_checked_at = 0.0

    async def _discover_remote_tools(self, refresh: bool = False) -> set[str]:
        if self.remote is None or self.provider == "local":
            return set()
        if (
            self._remote_tool_names is not None
            and not refresh
            and time.monotonic() - self._remote_tools_checked_at < TOOLS_CACHE_TTL_SECONDS
        ):
            return self._remote_tool_names

        try:
            tools_result = await self.remote.list_tools(refresh=refresh)
            names = {tool.name for tool in getattr(tools_result, "tools", [])}
            self._remote_tool_names = names
            self._remote_tools_checked_at = time.monotonic()
            return names
        except Exception as error:
            print(f"[Remote Maximo MCP] Discovery skipped/failed: {error}")
            return self._remote_tool_names or set()

    async def list_tools(self):
        remote_names = await self._discover_remote_tools()
        tools = [SimpleNamespace(name=name, source="remote_maximo_mcp") for name in sorted(remote_names)]
        for name in sorted(OVERLAY_TOOL_HANDLERS):
            if name not in remote_names:
                tools.append(SimpleNamespace(name=name, source="overlay"))
        return SimpleNamespace(tools=tools)

    async def call_tool(self, tool_name: str, arguments: dict | None = None):
        args = dict(arguments or {})
        remote_names = await self._discover_remote_tools()

        # 1. Try the official remote Maximo MCP Server when it exposes the tool.
        if self.remote is not None and tool_name in remote_names:
            try:
                return await self.remote.call_tool(tool_name, args)
            except Exception as error:
                if tool_name not in OVERLAY_TOOL_HANDLERS:
                    return _wrap_mcp_result(
                        f"Remote Maximo MCP tool '{tool_name}' failed: {error}",
                        is_error=True,
                    )

        # 2. Overlay custom tools / missing attributes on top of Maximo's MCP layer.
        handler = OVERLAY_TOOL_HANDLERS.get(tool_name)
        if handler is None:
            return _wrap_mcp_result(
                f"Tool '{tool_name}' is not available on Remote Maximo MCP or overlay.",
                is_error=True,
            )

        # For SR creation, normalize priority against remote apischema when available.
        if tool_name == "create_sr" and "priority" in args and self.remote is not None:
            try:
                sr_fields = await self.remote.get_fields("mxapisr")
                if "priority" not in sr_fields and "reportedpriority" in sr_fields:
                    print("[Remote Maximo MCP] Mapping SR 'priority' -> 'reportedpriority' via apischema")
            except Exception:
                pass

        try:
            result = await asyncio.to_thread(handler, args)
            return _wrap_mcp_result(result, is_error=False)
        except Exception as error:
            return _wrap_mcp_result(str(error), is_error=True)

    async def get_schema_with_overlay(self, api: str, custom_attributes: dict | None = None):
        if self.remote is None:
            overlays = dict(CUSTOM_ATTRIBUTE_OVERLAYS.get(api.lower(), {}))
            if custom_attributes:
                overlays.update(custom_attributes)
            return {
                "api": api.lower(),
                "remote_mcp_available": False,
                "remote_attribute_count": 0,
                "overlay_attributes": overlays,
                "attributes": {
                    name: {"source": "overlay", "schema": spec}
                    for name, spec in overlays.items()
                },
            }

        merged = await self.remote.get_merged_fields(api, custom_attributes=custom_attributes)
        remote_count = sum(1 for item in merged.values() if item["source"] == "remote_mcp")
        overlay_attrs = {
            name: item["schema"]
            for name, item in merged.items()
            if item["source"] == "overlay"
        }
        return {
            "api": api.lower(),
            "remote_mcp_available": True,
            "remote_attribute_count": remote_count,
            "overlay_attributes": overlay_attrs,
            "attributes": merged,
        }

    def status(self) -> dict:
        remote_names = sorted(self._remote_tool_names or [])
        return {
            "provider": self.provider,
            "remote_url": self.remote.url if self.remote else None,
            "local_mcp_on_hold": self.provider != "local",
            "remote_tools": remote_names,
            "overlay_tool_count": len(OVERLAY_TOOL_HANDLERS),
            "custom_attribute_overlays": {
                api: list(attrs.keys())
                for api, attrs in CUSTOM_ATTRIBUTE_OVERLAYS.items()
            },
        }

    def close(self):
        return None


def run_sync(coro):
    """Run a coroutine from sync code, even if an event loop is already running."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


remote_mcp_client = RemoteMaximoMCPClient() if MAXIMO_MCP_URL else None
hybrid_mcp_client = HybridMaximoMCPClient(remote_mcp_client)


if __name__ == "__main__":
    import sys

    api = sys.argv[1] if len(sys.argv) > 1 else "mxapiwo"
    client = RemoteMaximoMCPClient()

    tools = run_sync(client.list_tools())
    print("TOOLS:", [tool.name for tool in tools.tools])

    fields = run_sync(client.get_fields(api))
    print(f"{api}: {len(fields)} fields")
    for name in list(fields)[:20]:
        print("  -", name)
