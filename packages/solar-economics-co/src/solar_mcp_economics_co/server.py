"""FastMCP server exposing the Colombian economics tools over stdio."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol, TypeVar

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.session import ServerSession
from solar_mcp_core.config import SIMEM
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.http import SolarHttpClient, configure_debug_logging

from solar_mcp_economics_co import resources
from solar_mcp_economics_co.tools.get_precio_bolsa import get_precio_bolsa as _bolsa
from solar_mcp_economics_co.tools.get_precio_contratos_mc import (
    get_precio_contratos_mc as _contratos,
)


@dataclass
class AppContext:
    simem: SolarHttpClient

    async def aclose(self) -> None:
        await self.simem.aclose()


class EconomicsCoDeps(Protocol):
    """Context fields the tools read; a hosting server's context must provide them."""

    simem: SolarHttpClient


DepsT = TypeVar("DepsT", bound=EconomicsCoDeps)

ToolContext = Context[ServerSession, EconomicsCoDeps]


def default_context() -> AppContext:
    return AppContext(simem=SolarHttpClient(SIMEM))


def register_tools(mcp: FastMCP[DepsT]) -> None:
    @mcp.tool()
    async def get_precio_bolsa(
        ctx: ToolContext,
        start_date: str,
        end_date: str | None = None,
        variable: str | None = None,
    ) -> ToolResult:
        """Precio de bolsa horario del mercado mayorista colombiano (XM SiMEM).

        Use this para el precio spot hora a hora en un rango de fechas. Use
        get_precio_contratos_mc para el precio promedio mensual de contratos de largo
        plazo, no el spot. variable: PB_Nal (default), PB_Int o PB_Tie; end_date
        default = start_date; rango maximo 366 dias.

        Example: get_precio_bolsa(start_date="2026-11-20") -> 24 horas de PB_Nal con
        promedio, minimo y maximo.

        Units: precios en COP/kWh; fechas ISO 8601 (hora local); n_horas es conteo.
        Se usa la version de liquidacion mas final (TXF > TXR > TX3 > TX2 > TX1).
        """
        return await _bolsa(
            ctx.request_context.lifespan_context.simem,
            start_date=start_date,
            end_date=end_date,
            variable=variable,
        )

    @mcp.tool()
    async def get_precio_contratos_mc(
        ctx: ToolContext, start_month: str, end_month: str | None = None
    ) -> ToolResult:
        """Costo promedio ponderado en contratos de largo plazo del MC (XM SiMEM), mensual.

        Use this como referencia de precio de contratos del mercado mayorista; es la
        referencia MC de la CREG 101 072 de 2025 para excedentes AGPE por encima del
        credito de energia (aplica periodo de transicion). Use get_precio_bolsa para el
        precio spot horario. Meses YYYY-MM; end_month default = start_month.

        Example: get_precio_contratos_mc(start_month="2026-09", end_month="2026-10")
        -> serie mensual, ultimo valor y promedio.

        Units: precios en COP/kWh; meses YYYY-MM; n_meses es conteo.
        Se usa la version de liquidacion mas final (TXF > TXR > TX3 > TX2 > TX1).
        """
        return await _contratos(
            ctx.request_context.lifespan_context.simem,
            start_month=start_month,
            end_month=end_month,
        )


def create_server(context_factory: Callable[[], AppContext] | None = None) -> FastMCP:
    factory = context_factory if context_factory is not None else default_context

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[AppContext]:
        context = factory()
        try:
            yield context
        finally:
            await context.aclose()

    mcp: FastMCP[AppContext] = FastMCP(
        "solar-economics-co",
        instructions=(
            "Colombian wholesale electricity prices from XM SiMEM: hourly spot price "
            "(precio de bolsa) and monthly long-term contract price (MC). Every tool returns "
            "data + units + source + assumptions + warnings; read the assumptions before "
            "quoting numbers."
        ),
        lifespan=lifespan,
    )
    register_tools(mcp)
    resources.register(mcp)
    return mcp


def main() -> None:
    configure_debug_logging()
    create_server().run()


if __name__ == "__main__":
    main()
