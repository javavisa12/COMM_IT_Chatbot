import asyncio
import concurrent.futures
import sys
import threading
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = str(Path(__file__).resolve().parent / "mcp_server.py")


class MaximoMCPClient:
    """Persistent stdio MCP client with automatic reconnect."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop = None
        self._thread = None
        self._stdio_cm = None
        self._session_cm = None
        self._session = None

    def _server_params(self):
        # sys.executable = the same Python/venv that runs this client
        # absolute path    = works no matter which folder you start from
        return StdioServerParameters(
            command=sys.executable,
            args=[SERVER_PATH],
        )

    def _ensure_loop(self):
        if self._loop is not None and self._thread is not None and self._thread.is_alive():
            return self._loop

        ready = threading.Event()

        def run_loop():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(
            target=run_loop,
            name="maximo-mcp-loop",
            daemon=True,
        )
        self._thread.start()
        ready.wait(timeout=10)
        return self._loop

    async def _ensure_session(self):
        if self._session is not None:
            return self._session

        self._stdio_cm = stdio_client(self._server_params())
        reader, writer = await self._stdio_cm.__aenter__()
        self._session_cm = ClientSession(reader, writer)
        session = await self._session_cm.__aenter__()
        await session.initialize()
        self._session = session
        return session

    async def _reset_session(self):
        session_cm, self._session_cm = self._session_cm, None
        stdio_cm, self._stdio_cm = self._stdio_cm, None
        self._session = None

        if session_cm is not None:
            try:
                await session_cm.__aexit__(None, None, None)
            except Exception:
                pass
        if stdio_cm is not None:
            try:
                await stdio_cm.__aexit__(None, None, None)
            except Exception:
                pass

    async def _invoke_on_worker(self, method_name: str, *args):
        last_error = None
        for attempt in range(2):
            try:
                session = await self._ensure_session()
                method = getattr(session, method_name)
                result = await method(*args)
                if method_name == "call_tool" and getattr(result, "isError", False):
                    print(
                        f"[MCP] Tool '{args[0]}' failed:",
                        result.content,
                        file=sys.stderr,
                    )
                return result
            except Exception as error:
                last_error = error
                await self._reset_session()
                if attempt == 1:
                    raise
        raise last_error

    def _run_on_worker(self, method_name: str, *args):
        with self._lock:
            loop = self._ensure_loop()
            future: concurrent.futures.Future = asyncio.run_coroutine_threadsafe(
                self._invoke_on_worker(method_name, *args),
                loop,
            )
            return future.result(timeout=120)

    async def call_tool(self, tool_name: str, arguments: dict):
        return await asyncio.to_thread(
            self._run_on_worker,
            "call_tool",
            tool_name,
            arguments,
        )

    async def list_tools(self):
        return await asyncio.to_thread(
            self._run_on_worker,
            "list_tools",
        )

    def close(self):
        with self._lock:
            if self._loop is None:
                return
            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._reset_session(),
                    self._loop,
                )
                future.result(timeout=5)
            except Exception:
                pass
            try:
                self._loop.call_soon_threadsafe(self._loop.stop)
            except Exception:
                pass
            self._loop = None
            self._thread = None
