# COMM_IT AI – Maximo Chatbot Architecture

## 1. System diagram

```mermaid
flowchart LR
    subgraph Browser
        UI["frontend/index.html<br/>js/app.js · css/style.css"]
    end

    subgraph API["FastAPI app – app.py (port 8000)"]
        R["backend/routers.py<br/>endpoints + _route_message()"]
        CORE["backend/core.py<br/>in-memory session state"]
        AG["services/agent_service.py<br/>plan_action() regex planner"]
        FS["services/file_service.py<br/>upload, parse, spreadsheet answers"]
        RAG["services/rag_service.py<br/>SQLite FTS5 index + search"]
        LLMC["services/llm_service.py<br/>HTTP client to model server"]
        CS["services/chat_service.py<br/>system prompt + generate_response()"]
        FMT["services/answer_formatter.py<br/>tables / lists for the UI"]
        HIST["backend/chat_history.py<br/>saved chats"]
        AW["notifications/approval_watcher.py<br/>background job"]
        MAIL["notifications/mail_sender.py<br/>Graph or SMTP"]
    end

    subgraph MCP["MCP layer (stdio subprocess)"]
        MCPC["mcp_client.py<br/>MaximoMCPClient"]
        MCPS["mcp_server.py<br/>FastMCP 'Maximo Assistant' tools"]
    end

    MS["maximo_service.py<br/>Maximo REST/OSLC wrapper"]
    MAX[("IBM Maximo Manage<br/>MAS 9 REST API")]
    LLM["runmodel.py (port 8001)<br/>Qwen2.5-Coder-7B · transformers"]

    KDB[("knowledge/knowledge.sqlite3")]
    CDB[("chats/chat_history.db")]
    NDB[("data/approval_notifications.db")]
    AUD[("audit.log")]
    UP[("uploads/")]
    M365(["Admin mailbox"])

    UI -- "/chat/stream, /upload,<br/>/save-chat, /history" --> R
    R --> CORE
    R -- "action request" --> AG
    R -- "YES → execute plan" --> MCPC --> MCPS --> MS
    R -- "read-only lookups,<br/>KPIs, dashboards" --> MS
    MS --> MAX
    R -- "write actions" --> AUD
    R --> FS --> RAG --> KDB
    FS --> UP
    R -- "fallback prompt" --> LLMC --> LLM
    R --> CS --> LLMC
    R --> FMT
    R --> HIST --> CDB
    AW -- "WAPPR WO/PO/PR" --> MS
    AW --> NDB
    AW --> MAIL --> M365
```

## 2. How a chat message flows

Every message goes to `POST /chat/stream`, or `POST /chat` for a non-streaming answer. Both endpoints call **`_route_message()`** in `backend/routers.py`. It runs these checks in order and returns at the first match:

| # | Check | What happens | Files involved |
|---|---|---|---|
| 0 | Reply to a pending question ("which tool?") | Finishes the earlier tool-status or tool-lookup conversation | `routers.py` |
| 1 | Message is `YES` | Runs the stored plan through MCP, writes it to `audit.log` and formats the result | `routers.py` → `mcp_client.py` → `mcp_server.py` → `maximo_service.py` |
| 2 | Tool status change ("set tool X to …") | Runs the MCP tool `change_tool_status` and writes it to `audit.log` | `routers.py` → `mcp_client.py` → `mcp_server.py` → `maximo_service.py` |
| 3 | Action request (create/update/close/approve …) | `plan_action()` turns the text into `{tool, arguments}`. The plan is stored and the user is asked to **Reply YES** | `agent_service.py`, `routers.py` |
| 4 | Explicit record (WO number, asset, PM, PR, SR, PO, location …) | Reads the record directly from Maximo and formats it | `routers.py`, `maximo_service.py` |
| 5 | KPIs, downloads, dashboards, hotspots, trends, "most …" questions, grouped counts | Rule-based answers built from Maximo collection queries. Downloads return a `/download/...` link that streams a CSV or Excel file | `routers.py`, `maximo_service.py` |
| 6 | Pending PO/PR approvals | Calls the MCP tools `get_pending_po_approvals` and `get_pending_pr_approvals` | `mcp_server.py` |
| 7 | Questions about an uploaded spreadsheet (counts, status, location …) | Computed exactly from the file. The LLM is not used | `file_service.py` |
| 8 | **Nothing matched** | `build_prompt()` combines the chat summary, recent messages, RAG snippets from uploaded files and any Maximo record into one prompt, then sends it to the local LLM | `routers.py`, `file_service.py`, `rag_service.py`, `llm_service.py` → `runmodel.py` |

Every answer then goes through `answer_formatter.format_answer()` (or `format_answer_stream()` for the LLM stream). `record_exchange()` adds the exchange to `core.RECENT_MESSAGES` and regularly asks the LLM to update `core.CHAT_SUMMARY` (`update_summary()` uses `chat_service.generate_response`).

**Main design rule:** reads go straight to `maximo_service.py`. Writes from chat go through an **MCP tool and the audit log**. Most writes also need a **plan and the user's YES** first. Tool-status changes run without a YES once the tool is identified. The `/mcp/workorder/*` and `/mcp/tool/status` endpoints call MCP directly, without any confirmation.

## 3. Other workflows

**File upload / RAG**
`frontend/js/app.js` → `POST /upload` → `file_service.save_uploaded_file()` saves the file to `uploads/` and parses it with `load_file()` (PDF, Excel, CSV …). `rag_service.index_file()` then splits it into chunks and indexes them in the SQLite FTS5 table in `knowledge/knowledge.sqlite3`. At question time, `search_context()` finds matching chunks with BM25 ranking and they are added to the LLM prompt. `/rebuild-rag`, `/knowledge/stats` and `/knowledge/explorer` maintain and inspect this index.

**Chat history**
`/save-chat`, `/history` and `/history/{file}` (GET or DELETE) → `backend/chat_history.py` → `chats/chat_history.db`. `/new-chat` calls `core.reset_chat_state()`, which clears the in-memory state and the RAG session.

**Approval email notifications (background)**
The `app.py` lifespan hook starts `approval_watcher.start_scheduler()`. Every `APPROVAL_NOTIFY_INTERVAL_MINUTES`, `run_once()` does the following:
1. Queries MXAPIWO, MXAPIPO and MXAPIPR for `status=WAPPR` through `maximo_service.get_object`.
2. Skips records already notified, using `data/approval_notifications.db`.
3. Sends one HTML digest through `mail_sender.send_mail()` (`MAIL_TRANSPORT=graph` or `smtp`).
4. Marks the records as notified only after the email is sent.

It is enabled with `APPROVAL_NOTIFY_ENABLED=true`. Run uvicorn with a single worker, or each worker sends its own copy of the email.

**Chat sessions (one per browser)**
`session_middleware.py` gives each browser a random `chat_session` cookie (HttpOnly, SameSite=Lax, 30 days) and makes that session current for the request. `core.py` keeps one `ChatSession` per cookie and holds:
- pending YES plans (`PENDING_ACTIONS`, `PENDING_TOOL_LOOKUP`) and the last work-order list (`LAST_WO_FILTER`)
- conversation memory (`RECENT_MESSAGES`, `CHAT_SUMMARY`)
- uploaded files: `uploads/<session key>/`, knowledge context ids prefixed with the session key

The old module-level names still work and resolve to the caller's session; outside a request they use a single "local" session. Sessions live in memory (idle ones are dropped after `CHAT_SESSION_IDLE_HOURS`, default 12). A restart loses pending plans and memory, but each browser gets its uploaded files back. Saved views and saved chat history are still shared by everyone until user sign-in is added. Background threads must carry the request context (`contextvars.copy_context().run`), as `maybe_update_summary` does.

**Follow-ups about the last record ("approve this")**
`services/focus_record.py` wraps `_route_message`. After an answer about one record, it remembers that record per browser session (type, id, site). A later message that names no record is rewritten before routing:
- "approve this" → "approve work order 1114 at BEDFORD"
- "what is its status" → "what is the status of work order 1114 at BEDFORD"
- "show its asset" and "show its location" are looked up on the work order (`_work_order_related`)
- "show its open work orders" works for an asset or location

A list answer, a not-found answer, or 30 minutes without use clears the remembered record. Writes still need the confirmation table and YES.

**Field-technician actuals**
`services/field_actions.py`, exposed as gateway tools `report_labor`, `record_material`, `record_meter_reading` and `record_failure_report`:
- "report 2.5 hours for WILSON on WO 1001", "WILSON worked 3h on work order 1001"
- "used 2 of item 0-0001 from CENTRAL on WO 1001"
- "meter reading 1234 for RUNHOURS on asset 11430"
- "complete WO 1001 with problem LEAK cause WORN remedy REPLACE (failure class PUMPS)"

`agent_service.plan_field_action` parses these messages. `_field_action_confirmation` looks the record up and pins its site, then shows the change. If an asset has several meters, it offers them as buttons. Labour is created as a new `MXAPILABTRANS` record with `refwo` set to the work order. The labtrans child of `MXAPIWODETAIL` returns 200 but is silently ignored on this system. If no craft is given, the labour's default craft from `MXAPILABORCRAFTRATE` is used. Materials and failure reports are PATCH/MERGE writes on the `MXAPIWODETAIL` href, because `MXAPIWO` has no matusetrans or failurereport children. Meter readings go to `MXAPIASSET.assetmeter`. Maximo can accept a write and change nothing, so every write is read back. If the new labour transaction, material line, failure codes or meter reading is not there, the chat reports "not completed", never "done". Work orders that are closed or cancelled are refused before anything is sent.

**Launching from Maximo**
A Maximo Launch in Context entry opens `https://<chatbot>/?mx=<type>&id={key}&site={siteid}`. `runMaximoLaunch()` in `frontend/js/app.js` turns that into a fixed read-only question ("show work order 2006 at BEDFORD") and sends it. The types are `workorder`, `asset`, `location`, `po`, `pr` and `sr`, and the id and site must match a short pattern. Free text is never taken from the URL, so a link cannot send YES or a change request. `app.py` sends `Content-Security-Policy: frame-ancestors 'self' <Maximo origin>` (override with `FRAME_ANCESTORS`), so only Maximo may embed the page.

**Saved views and scheduled digests**
`services/saved_views.py`, started from the `app.py` lifespan hook (turn off with `SAVED_VIEW_DIGESTS_ENABLED=false`). It is driven from chat (step 1b of `_route_message`):
- "every morning send me overdue priority 1 work orders at BEDFORD" (or "… to Teams", "… to a@b.com", "every weekday at 7:30", "every monday", "only if there are any")
- after a work-order list: **Save this view** / **Email me this every morning** buttons, "save this view as …"
- "list my saved views", "show view …", "send digest … now", "pause / resume digest …", "delete view …"

A view stores the *questions* that built the list (the first question plus any "only priority 1" follow-ups), not the filter. They are parsed again at every run, so "overdue" and "this month" use the date of the run. A tick runs every minute and sends each digest once per scheduled slot. A failed send is retried every 15 minutes, and a slot is skipped if it was missed by more than 6 hours. Email goes through `mail_sender.send_mail()` and Teams through `teams_notifier.send_teams_card()` (an Adaptive Card to `TEAMS_WEBHOOK_URL`). State is kept in `data/saved_views.db`. Views are shared by everyone using the chatbot, because the app has no user logins. Settings: `DIGEST_DEFAULT_TO` (who "me" is), `DIGEST_DEFAULT_CHANNEL`, `DIGEST_ALLOWED_DOMAINS` (default: the domain of `MAIL_FROM`), `DIGEST_MORNING_TIME` (07:00), `DIGEST_TIMEZONE`, `DIGEST_MAX_ROWS` (50). REST: `GET /saved-views`, `POST /saved-views/{id}/send`, `DELETE /saved-views/{id}`.

**LLM server**
`runmodel.py` is a separate FastAPI process on port 8001. It loads Qwen2.5-Coder-7B-Instruct from `models/` with Hugging Face transformers and serves `/chat` and `/chat/stream`. `llm_service.LLMClient` is the only code that calls it. It sends **only the last message's content**, so all context must already be in that prompt (which is what `build_prompt()` does).

## 4. File responsibility map

| Layer | File | Responsibility |
|---|---|---|
| Entry | `app.py` | Creates the FastAPI app, mounts static files, includes the router and starts/stops the approval watcher |
| Frontend | `frontend/index.html`, `js/app.js`, `css/style.css` | Chat UI, streaming reader, upload, history sidebar |
| Routing | `backend/routers.py` | All HTTP endpoints, intent detection, deterministic Maximo answers, download/export, prompt building, approval flow, audit log |
| State | `backend/core.py` | Global in-memory session: files, recent messages, summary, context ID |
| Services | `services/agent_service.py` | Regex planner: natural-language command → MCP tool + arguments |
| | `services/chat_service.py` | Maximo system prompt and non-streaming LLM call |
| | `services/llm_service.py` | HTTP client for the model server on port 8001 |
| | `services/file_service.py` | Upload handling, file parsing, exact spreadsheet answers, file context for prompts |
| | `services/rag_service.py` | SQLite FTS5 knowledge store: index, search, stats |
| | `services/answer_formatter.py` | Turns text into aligned tables and lists for display |
| | `backend/chat_history.py` | SQLite persistence of saved chats |
| Maximo | `maximo_service.py` | Every REST call to Maximo: get/query/count, create WO/asset/PM/SR/PR/PO, status changes, PO approve/reject |
| MCP | `mcp_server.py` | Exposes `maximo_service` functions as MCP tools over stdio |
| | `mcp_client.py` | Starts `mcp_server.py` as a subprocess for each call and invokes a tool |
| Notifications | `notifications/approval_watcher.py` | Scheduled WAPPR detection, deduplication and email digest |
| | `notifications/mail_sender.py` | Sends email through Microsoft Graph or SMTP |
| | `session_middleware.py` | Per-browser session cookie; activates the caller's `core.ChatSession` |
| | `services/focus_record.py` | Resolves "this" / "it" / "its asset" to the record discussed just before |
| | `services/field_actions.py` | Labour hours, materials used, meter readings, failure codes (gateway tools) |
| | `services/saved_views.py` | Saved work-order views, digest schedules, email/Teams digest sender |
| | `notification_engine.py`, `teams_notifier.py`, `telegram_notifier.py`, `approval_service.py` | Approval summary and Teams/Telegram senders, used by the `send_approval_summary` MCP tool and `scheduler.py` |
| LLM | `runmodel.py` | Local Qwen model server (port 8001) |

### Not part of the live request path
- `main.py`, `main2.py`: older llama-cpp console and Gradio prototypes with Windows `.gguf` paths.
- `scheduler.py`: standalone Teams approval job that runs every 30 minutes. `app.py` does not start it.
- `maximo_mcp_client.py`: client for the remote Maximo MCP server (`apischema` schema lookups). No other module imports it yet.
- `list_tools*.py`, `list_maximo_apis.py`, `search_po_schema.py`, `test_*.py`: developer and debugging scripts. Unit tests are in `tests/`.

## 5. Running it

```bash
python runmodel.py   # terminal 1 – LLM server on :8001 (needs GPU)
python app.py        # terminal 2 – chatbot on :8000 (UI at /, Swagger at /docs)
```
The configuration (Maximo API key, MCP URL, notification and mail settings) is in `.env`.
