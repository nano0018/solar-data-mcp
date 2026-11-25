"""Server-level test over an in-memory MCP session (no subprocess, no network)."""

from collections.abc import AsyncIterator, Callable

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from solar_mcp_core.config import DATOS_GOV_CO, NREL, SIMEM, SourceConfig
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co.server import AppContext, create_server, default_context

from conftest import assert_tool_docs

ClientFor = Callable[[SourceConfig], SolarHttpClient]


@pytest.fixture
async def session(client_for: ClientFor) -> AsyncIterator[object]:
    server = create_server(
        context_factory=lambda: AppContext(
            simem=client_for(SIMEM),
            nrel=client_for(NREL),
            datosgovco=client_for(DATOS_GOV_CO),
        )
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
        "get_tarifa_referencia_sui",
        "get_tarifa_chec",
        "sync_boletin_tarifario",
        "get_tarifa_boletin",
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


@pytest.mark.anyio
async def test_call_sui_tool_end_to_end(session) -> None:  # type: ignore[no-untyped-def]
    result = await session.call_tool(
        "get_tarifa_referencia_sui", {"comercializador": "enel colombia"}
    )
    assert not result.isError


def test_sui_client_required() -> None:
    from solar_mcp_core.errors import SourceUnavailable
    from solar_mcp_economics_co.server import _sui_client

    ctx = AppContext(simem=None, nrel=None)  # type: ignore[arg-type]
    with pytest.raises(SourceUnavailable):
        _sui_client(ctx)
