"""Opt-in live MCP integration test retained from the upstream project.

Set MCP_SERVER_URL to enable it. The default unit suite uses a mocked Rust bridge and
an in-process MCP server instead, and never requires a listening server.
"""

import asyncio
import os

import pytest

SERVER_URL = os.environ.get("MCP_SERVER_URL")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not SERVER_URL, reason="MCP_SERVER_URL is not explicitly configured"),
]


def test_server():
    fastmcp = pytest.importorskip("fastmcp", reason="optional MCP dependencies are not installed")

    async def check():
        async with fastmcp.Client(SERVER_URL) as client:
            tools = await client.list_tools()
            assert "search_subsidies" in {tool.name for tool in tools}
            await client.call_tool("search_subsidies", {"keyword": "IT"})
            resources = await client.list_resources()
            assert any(str(resource.uri) == "jgrants://guidelines" for resource in resources)
            await client.read_resource("jgrants://guidelines")
            prompts = await client.list_prompts()
            assert "subsidy_search_guide" in {prompt.name for prompt in prompts}
            await client.get_prompt("subsidy_search_guide")

    asyncio.run(check())
