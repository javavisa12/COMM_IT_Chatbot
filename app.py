"""Start the FastAPI application and serve the chatbot frontend."""

import logging
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from maximo_service import get_object
from backend.routers import mcp_client, router
from backend.notifications import approval_watcher
from backend.services import saved_views
from backend.session_middleware import SessionMiddleware

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")

API_AUTH_TOKEN = os.getenv("API_AUTH_TOKEN", "").strip()
_PUBLIC_PATHS = {"/", "/health", "/docs", "/openapi.json", "/redoc"}


@asynccontextmanager
async def lifespan(_app):
    # Emails admins about new WAPPR WOs/POs/PRs when APPROVAL_NOTIFY_ENABLED=true.
    # Run uvicorn with a single worker, or every worker sends its own copy.
    approval_watcher.start_scheduler()
    # Scheduled saved-view digests (email/Teams). Same single-worker rule applies.
    saved_views.start_scheduler()
    try:
        yield
    finally:
        saved_views.stop_scheduler()
        approval_watcher.stop_scheduler()
        mcp_client.close()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def optional_token_auth(request: Request, call_next):
    """Enforce bearer/header token auth when API_AUTH_TOKEN is configured."""
    if not API_AUTH_TOKEN:
        return await call_next(request)

    path = request.url.path
    if path in _PUBLIC_PATHS or path.startswith(("/css/", "/js/")):
        return await call_next(request)

    auth_header = request.headers.get("Authorization", "")
    token = (
        auth_header[7:].strip()
        if auth_header.lower().startswith("bearer ")
        else request.headers.get("X-API-Token", "").strip()
    )
    if not token or not secrets.compare_digest(token, API_AUTH_TOKEN):
        return JSONResponse(status_code=401, content={"detail": "Unauthorized"})

    return await call_next(request)



def _frame_ancestors():
    """Who may show this app inside a frame: itself and the Maximo server.

    FRAME_ANCESTORS in .env overrides it (space separated origins).
    """
    configured = os.getenv("FRAME_ANCESTORS", "").strip()
    if configured:
        return configured
    from urllib.parse import urlsplit
    from maximo_service import BASE_URL
    parts = urlsplit(BASE_URL)
    maximo_origin = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""
    return " ".join(filter(None, ["'self'", maximo_origin]))


_CSP_FRAME = f"frame-ancestors {_frame_ancestors()}"


@app.middleware("http")
async def frame_policy(request: Request, call_next):
    """Stop other websites from framing the chat (clickjacking a YES)."""
    response = await call_next(request)
    response.headers.setdefault("Content-Security-Policy", _CSP_FRAME)
    return response

# One chat session per browser (cookie). Added last, so it wraps everything.
app.add_middleware(SessionMiddleware)

app.mount(
    "/css",
    StaticFiles(directory="frontend/css"),
    name="css"
)

app.mount(
    "/js",
    StaticFiles(directory="frontend/js"),
    name="js"
)

app.include_router(router)


if __name__ == "__main__":

    HOST = "0.0.0.0"
    PORT = 8000

    print("\n" + "=" * 60)
    print("COMM_IT AI STARTED")
    print(f"Frontend : http://localhost:{PORT}")
    print(f"Swagger  : http://localhost:{PORT}/docs")
    print(f"Health   : http://localhost:{PORT}/health")
    print("=" * 60 + "\n")

    uvicorn.run(
        app,
        host=HOST,
        port=PORT
    )
