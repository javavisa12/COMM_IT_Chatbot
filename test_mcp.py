import asyncio
import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


MAXIMO_MCP_URL = (
    "https://web-mcp.manage.demo.apps.mas9.eam-commit.com/mcp"
)


async def main():

    print(
        "CONNECTING TO:",
        MAXIMO_MCP_URL
    )

    http_client = httpx.AsyncClient(
        verify=False
    )

    async with streamable_http_client(
        MAXIMO_MCP_URL,
        http_client=http_client
    ) as (
        read_stream,
        write_stream,
        _
    ):

        async with ClientSession(
            read_stream,
            write_stream
        ) as session:

            print("INITIALIZING...")

            await session.initialize()

            print("CONNECTED")

            tools = await session.list_tools()

            print(
                f"TOOLS FOUND: {len(tools.tools)}"
            )

            print("\n================")
            print("AVAILABLE TOOLS")
            print("================\n")

            for tool in tools.tools:

                print(
                    f"NAME: {tool.name}"
                )

                if hasattr(tool, "description"):
                    print(
                        f"DESCRIPTION: {tool.description}"
                    )

                print("-" * 60)


asyncio.run(main())