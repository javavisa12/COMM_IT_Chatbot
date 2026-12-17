# Maximo Assistant – MCP Server

An MCP (Model Context Protocol) server that lets an AI chatbot read from and act on IBM Maximo Manage (MAS 9) using the Maximo REST/OSLC API. It ships with a small stdio client and a rule-based action planner that turns plain-English commands into tool calls.

> Covers `mcp_server.py`, `mcp_client.py` and `agent_service.py`. The functions in `maximo_service.py` (the module that actually calls the Maximo API) were not reviewed, because a copy of that file wasn't available.

---

## 1. Architecture

`mcp_server.py` is a **gateway MCP server**. The chatbot, and any other agent such as a Teams or Copilot Studio bot or Claude, connects only to the gateway. The gateway fronts both IBM's Maximo MCP server and the custom logic:

```
Chatbot (FastAPI)            Teams / Copilot Studio / Claude
   │ stdio (MCP_PROVIDER=gateway)        │ HTTP + bearer token
   └──────────────► mcp_server.py ◄──────┘     (Maximo Gateway)
                        │
                        ├── IBM Maximo MCP tools   proxied live from MAXIMO_MCP_URL (e.g. apischema)
                        ├── Custom analytics       backend/services/analytics.py
                        ├── Recommendation engine  backend/services/recommendations.py
                        ├── Approval predictions   backend/services/approval_predictions.py
                        ├── Business rules         backend/services/business_rules.py
                        └── Chatbot Maximo tools   search_* / create_* / update_* → maximo_service.py
```

- **IBM tools** are discovered at runtime and listed with the prefix `[IBM Maximo MCP]`, so tools IBM adds later show up without code changes. If IBM's server is down, the gateway keeps serving its own tools.
- **Custom tools** are registered once, in `backend/services/gateway_tools.py`, and listed in the table below. The same registry feeds the older in-process path (`MCP_PROVIDER=hybrid`), so both paths behave the same.

| Group | Tools |
|---|---|
| Analytics | `maintenance_dashboard`, `work_order_backlog_aging`, `pm_compliance`, `top_assets_by_corrective_work`, `supervisor_morning_brief`, `asset_history`, `storeroom_check` |
| Recommendations | `recommend_asset_actions`, `recommend_maintenance_priorities` (rule-based; thresholds in `RULES`; every suggestion shows its evidence) |
| Approval predictions | `predict_po_approval`, `predict_pr_approval`, `predict_pending_approvals` (history + amount + business rules, with each factor explained) |
| Business rules | `validate_po_approval`, `validate_work_order` |

**Gateway settings (.env)**

| Variable | Default | Meaning |
|---|---|---|
| `MCP_PROVIDER` | `gateway` | `gateway`: the chatbot uses `mcp_server.py`. `hybrid`: the old in-process IBM + overlay client. |
| `MCP_GATEWAY_TOKEN` | (none) | Required for HTTP mode. Clients send `Authorization: Bearer <token>`. |
| `MCP_GATEWAY_HOST` / `MCP_GATEWAY_PORT` | `127.0.0.1` / `8765` | HTTP listen address. |
| `MCP_GATEWAY_PROXY_IBM` | `true` | Set to `false` to stop proxying IBM's tools. |
| `MCP_SCHEMA_VALIDATION` | `true` | Check write-tool arguments against IBM's `apischema` before sending them to Maximo. |
| `ENFORCE_BUSINESS_RULES` | `false` | `true`: `approve_po` refuses POs that have blocking findings. |
| `PO_APPROVAL_LIMIT` | (none) | For example `10000`. POs above this amount are flagged for second-level approval. |

**How the chatbot uses IBM's Maximo MCP server** (`backend/services/maximo_schema.py`). IBM's server currently offers one tool, `apischema`, which returns the live data model of any object structure. The chatbot uses it in two ways:
- **Data-model questions** go to `apischema` through the gateway. Examples: "what fields does a work order have?", "what does wopriority mean?", "which asset fields are about cost?", "which fields are required to create a service request?".
- **Pre-write checks:** before `create_*` and `update_*` tools run, the gateway checks their values against IBM's schema: unknown field (with a "did you mean"), wrong type, too long, or out of range. If a check fails, the request is not sent to Maximo. If IBM's server is unreachable, the check is skipped, so writes still work.

**Serve the gateway to other agents over HTTP:**
```bash
MCP_GATEWAY_TOKEN=<long-random-secret> python mcp_server.py --http --host 0.0.0.0 --port 8765
# MCP endpoint: http://<server>:8765/mcp   (streamable HTTP)
```

| File | Role |
|---|---|
| `mcp_server.py` | The gateway: a `FastMCP` subclass (`GatewayMCP`) that proxies IBM's tools and registers the chatbot tools plus the gateway tools. Runs over stdio by default, or over HTTP with `--http`. Sends every `print()` to stderr, because stdout carries the MCP protocol. |
| `mcp_client.py` | `MaximoMCPClient`: spawns the server with the same Python interpreter (`sys.executable`) and an absolute path, then exposes `call_tool()` and `list_tools()`. When a tool fails (`isError=True`), it logs the error to stderr. |
| `agent_service.py` | `plan_action(question)`: deterministic regex parser that maps commands such as "close wo 1104" or "create PO for bearings vendor DATACHIP" to a tool name and arguments, or returns a `message` asking for missing details. |
| `maximo_service.py` | (not reviewed) The functions that call Maximo, e.g. `get_asset`, `create_work_order` and `get_object`. |

---

## 2. Setup

**Requirements:** Python 3.10+ (the code uses `str | None` type hints), the `mcp` package (`pip install mcp`), and network access to the Maximo Manage API.

**Run the server on its own:**
```bash
python mcp_server.py
```

**Call it from Python:**
```python
import asyncio
from mcp_client import MaximoMCPClient

async def main():
    client = MaximoMCPClient()
    tools = await client.list_tools()
    result = await client.call_tool("search_work_order", {"wonum": "1104"})
    print(result.content)

asyncio.run(main())
```

**Configuration:** Maximo host, credentials and API key are handled inside `maximo_service.py`. Keep them in environment variables or a secrets store, never in the source or in chat.

---

## 3. Tool reference (33 tools)

### 3.1 Lookups (read-only)

| Tool | Parameters | What it does |
|---|---|---|
| `search_asset` | `assetnum` | Asset details |
| `search_work_order` | `wonum` | Work order details |
| `search_contract` | `contractnum` | Contract details |
| `search_tool` | `itemnum` | Tool item details |
| `search_inventory_item` | `itemnum` | Inventory item details |
| `search_sr` | `ticketid` | Service request details |
| `search_pr` | `prnum` | Purchase requisition details |
| `search_po` | `ponum` | Purchase order details |
| `search_location` | `location` | Location details |
| `search_site` | `siteid` | Queries `MXAPISITE` where `siteid="…"` (5 rows max) |
| `search_person` | `personid` | Person record |
| `search_pm` | `pmnum` | Preventive maintenance record |
| `search_master_pm` | `pmnum` | Master PM record |
| `list_itemsets` | none | First 20 rows of `MXAPIITEMSET` |
| `query_maximo_object` | `object_name`, `page_size=10`, `where?`, `select?`, `order_by?` | Generic OSLC query on **any** object structure |
| `count_maximo_records` | `object_name`, `where?` | Returns `{"object", "count"}` |

### 3.2 Work orders

| Tool | Parameters | What it does |
|---|---|---|
| `create_work_order` | `description`, `siteid`, `location?`, `assetnum?`, `wopriority=3` | Creates a new WO |
| `update_work_order` | `wonum`, `siteid`, `fields: dict` | Updates any fields on an existing WO |
| `change_work_order_status` | `wonum`, `status` | Changes status (e.g. INPRG, COMP, CLOSE, CAN) |
| `add_work_log` | `wonum`, `text` | Adds a work log entry |
| `assign_labor` | `wonum`, `laborcode` | Assigns a labor code to a WO |

### 3.3 Assets

| Tool | Parameters | What it does |
|---|---|---|
| `create_asset` | `assetnum`, `description`, `siteid`, `location?`, `parent?` | Creates an asset (assetnum is required) |
| `update_asset` | `assetnum`, `fields: dict` | Updates any fields on an asset |
| `change_asset_status` | `assetnum`, `status` | e.g. OPERATING, NOT READY, DECOMMISSIONED |

### 3.4 Preventive maintenance

| Tool | Parameters | What it does |
|---|---|---|
| `create_pm` | `description`, `siteid`, `assetnum?`, `location?`, `frequency?`, `frequnit?` (DAYS/WEEKS/MONTHS/YEARS), `pmnum?`, `jpnum?` | Creates a PM |
| `update_pm` | `pmnum`, `fields: dict` | Updates any fields on a PM |

### 3.5 Tools (tool inventory)

| Tool | Parameters | What it does |
|---|---|---|
| `create_tool` | `itemnum`, `description`, `itemsetid="SET1"`, `siteid?`, `location?` | Creates a tool item. With `siteid` + `location` it is also stocked in that storeroom |
| `change_tool_status` | `itemnum`, `status` | Changes the tool's status |

### 3.6 Procurement and contracts

| Tool | Parameters | What it does |
|---|---|---|
| `create_sr` | `description`, `siteid`, `reportedby?`, `priority?` | Creates a service request |
| `create_pr` | `description`, `siteid`, `requestedby?` | Creates a purchase requisition |
| `create_po` | `description`, `vendor`, `siteid` | Creates a purchase order |
| `create_purchase_order` | `vendor`, `siteid`, `description` | Creates a purchase order (same as `create_po`) |
| `create_contract` | `contractnum`, `description`, `contracttype="PURCHASE"`, `vendor?`, `orgid?`, `startdate?`, `enddate?` (ISO) | Creates a contract (PURCHASE, LEASE, LABOR, WARRANTY, PRICE, SERVICE) |

---

## 4. Planner commands (`agent_service.plan_action`)

| Intent | Example input | Routed to |
|---|---|---|
| Change WO status | `change status of wo 1104 to in progress`, `set work order 1104 to approved` | `change_work_order_status` |
| Complete / close / cancel WO | `complete wo 1104`, `close work order 1104`, `cancel wo 1104` | `change_work_order_status` (COMP / CLOSE / CAN) |
| Work log | `add work log to wo 1234 waiting for parts` | `add_work_log` |
| Assign labor | `assign labor VISAGAN to wo 1234` | `assign_labor` |
| Create asset | `create asset COMP001 Air Compressor 5 location PUMPROOM parent 13145` | `create_asset` |
| Create tool | `create tool DRILL-05 Cordless Drill in storeroom CENTRAL` | `create_tool` |
| Create contract | `create contract C-1001 Pump lease type LEASE vendor ACME org EAGLENA` | `create_contract` |
| Create PM | `create pm Compressor inspection for asset 13145 every 30 days` | `create_pm` |
| Create WO | `create work order leaking pump` | `create_work_order` |
| Create SR | `create SR roof leak reported by JSMITH priority 2` | `create_sr` |
| Create PR | `create PR pump seals requested by JSMITH` | `create_pr` |
| Create PO | `create PO for bearings vendor DATACHIP` | `create_po` |

The planner also strips polite openers ("please", "can you", "I'd like to"), maps status words to Maximo codes (`in progress`→INPRG, `completed`→COMP, `cancelled`→CAN, `waiting approval`→WAPPR, `approved`→APPR), and defaults the site to **BEDFORD**.

## Work-order lifecycle and workflow

Statuses are read from Maximo's `WOSTATUS` domain, so site synonyms are understood
(on this system `WPCOND` counts as `APPR`). Work orders inside a Maximo workflow
(e.g. `GB_WO`) are approved by **routing the workflow**, never by a raw status
change, so assignments are not left stranded in someone's inbox.

| Ask the chatbot | What happens |
|---|---|
| `show my inbox` / `workflow assignments` | Active assignments for the Maximo user the gateway signs in as; duplicates folded, stranded ones (record already COMP/CLOSE/CAN) flagged |
| `approve work order 2006 [at BEDFORD]` | Status change to APPR after a check, or a workflow route if the WO is in a workflow |
| `route WO SG1-W00017` / `reject WO … memo wrong asset` | Completes the active assignment (`wsmethod:completeAssignment`), positive or negative action |
| reply `1`, `2`, … | Picks an option when the workflow reaches an input node |
| `who approved WO 1000` / `status history of WO …` | Status changes with who, when and memo |
| `next steps for WO …` | Current status, workflow state and the allowed next actions as buttons |
| `cancel` | Drops any pending action |

Gateway tools: `workflow_inbox`, `work_order_status_history`, `work_order_next_steps`
(read-only) and `approve_work_order`, `route_workflow`, `choose_workflow_option` (writes,
always confirmed with YES in the chat).
