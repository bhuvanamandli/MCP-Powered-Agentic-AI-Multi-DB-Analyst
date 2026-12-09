import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = str(Path(__file__).resolve().parent / "mcp_server.py")


async def _run_mcp_tool(tool_name: str, arguments: dict | None = None) -> str:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[SERVER_PATH],
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments or {})
            return result.content[0].text


def _run_on_proactor_loop(coro):
    if sys.platform == "win32":
        loop = asyncio.ProactorEventLoop()
        try:
            asyncio.set_event_loop(loop)
            return loop.run_until_complete(coro)
        finally:
            loop.close()
    return asyncio.run(coro)


def call_mcp_tool_sync(tool_name: str, arguments: dict | None = None) -> str:
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_run_on_proactor_loop, _run_mcp_tool(tool_name, arguments))
        return future.result()