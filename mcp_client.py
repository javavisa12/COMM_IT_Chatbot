import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = str(Path(__file__).resolve().parent / "mcp_server.py")


class MaximoMCPClient:

    def _server_params(self):
        # sys.executable = the same Python/venv that runs this client
        # absolute path    = works no matter which folder you start from
        return StdioServerParameters(
            command=sys.executable,
            args=[SERVER_PATH]
        )

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict
    ):

        async with stdio_client(self._server_params()) as (reader, writer):

            async with ClientSession(reader, writer) as session:

                await session.initialize()

                result = await session.call_tool(
                    tool_name,
                    arguments
                )

                # Tool exceptions (e.g. a Maximo 400) do not raise here;
                # MCP returns them with isError=True. Surface them in the log.
                if getattr(result, "isError", False):
                    print(
                        f"[MCP] Tool '{tool_name}' failed:",
                        result.content,
                        file=sys.stderr
                    )

                return result

    async def list_tools(self):

        async with stdio_client(self._server_params()) as (reader, writer):

            async with ClientSession(reader, writer) as session:

                await session.initialize()

                return await session.list_tools()