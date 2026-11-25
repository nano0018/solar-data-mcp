"""Server-level test over an in-memory MCP session (no subprocess, no network)."""

from collections.abc import AsyncIterator, Callable

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from solar_mcp_core.config import NREL, SIMEM, SourceConfig
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co.server import AppContext, create_server, default_context

from conftest import assert_tool_docs

ClientFor = Callable[[SourceConfig], SolarHttpClient]


@pytest.fixture
async def session(client_for: ClientFor) -> AsyncIterator[object]:
    server = create_server(
        context_factory=lambda: AppContext(simem=client_for(SIMEM), nrel=client_for(NREL))
    )
    async with create_connected_server_and_client_session(
        server._mcp_server, raise_exceptions=True
    ) as client_session:
        yield client_session


@pytest.mark.anyio
async def test_lists_tools_with_docs_and_resources(session) -> None:  # type: ignore[no-untyped-def]
    tools = await session.list_tools()
    assert {t.name for t in tools.tools} == {
        "get_precio_bolsa",
        "get_precio_contratos_mc",
        "estimate_balance_agpe",
        "estimate_roi_co",
        "get_incentivos_fncer",
    }
    assert_tool_docs(tools.tools)
    resources = await session.list_resources()
    uris = {str(r.uri) for r in resources.resources}
    assert uris == {"source://simem/license", "source://solar-economics-co/coverage"}
    for uri in uris:
        assert (await session.read_resource(uri)).contents


@pytest.mark.anyio
async def test_call_tool_end_to_end(session) -> None:  # type: ignore[no-untyped-def]
    result = await session.call_tool(
        "get_precio_contratos_mc", {"start_month": "2026-09", "end_month": "2026-10"}
    )
    assert not result.isError


@pytest.mark.anyio
async def test_default_context_builds_and_closes() -> None:
    context = default_context()
    await context.aclose()
