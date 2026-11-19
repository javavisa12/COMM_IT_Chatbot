import httpx
import dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
import os
from dotenv import MAXIMO_MCP_URL

dotenv.load_dotenv()
MAXIMO_MCP_URL = os.getenv("MAXIMO_MCP_URL")


class MaximoMCPClient:

    async def list_tools(self):

        http_client = httpx.AsyncClient(
            verify=False
        )

        async with streamablehttp_client(
            MAXIMO_MCP_URL,
            httpx_client=http_client
        ) as (
            read_stream,
            write_stream,
            _
        ):

            async with ClientSession(
                read_stream,
                write_stream
            ) as session:

                await session.initialize()

                return await session.list_tools()

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict
    ):

        http_client = httpx.AsyncClient(
            verify=False
        )

        async with streamablehttp_client(
            MAXIMO_MCP_URL,
            httpx_client=http_client
        ) as (
            read_stream,
            write_stream,
            _
        ):

            async with ClientSession(
                read_stream,
                write_stream
            ) as session:

                await session.initialize()

                return await session.call_tool(
                    tool_name,
                    arguments
                )