"""FastMCP server exposing the Colombian economics tools over stdio."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol, TypeVar

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.session import ServerSession
from solar_mcp_core.config import NREL, SIMEM
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.http import SolarHttpClient, configure_debug_logging

from solar_mcp_economics_co import resources
from solar_mcp_economics_co.tools.estimate_balance_agpe import estimate_balance_agpe as _balance
from solar_mcp_economics_co.tools.estimate_roi_co import estimate_roi_co as _roi
from solar_mcp_economics_co.tools.get_incentivos_fncer import (
    get_incentivos_fncer as _incentivos,
)
from solar_mcp_economics_co.tools.get_precio_bolsa import get_precio_bolsa as _bolsa
from solar_mcp_economics_co.tools.get_precio_contratos_mc import (
    get_precio_contratos_mc as _contratos,
)


@dataclass
class AppContext:
    simem: SolarHttpClient
    nrel: SolarHttpClient

    async def aclose(self) -> None:
        await self.simem.aclose()
        await self.nrel.aclose()


class EconomicsCoDeps(Protocol):
    """Context fields the tools read; a hosting server's context must provide them."""

    simem: SolarHttpClient
    nrel: SolarHttpClient


DepsT = TypeVar("DepsT", bound=EconomicsCoDeps)

ToolContext = Context[ServerSession, EconomicsCoDeps]


def default_context() -> AppContext:
    return AppContext(simem=SolarHttpClient(SIMEM), nrel=SolarHttpClient(NREL))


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

    @mcp.tool()
    async def estimate_balance_agpe(
        ctx: ToolContext,
        lat: float,
        lon: float,
        system_capacity_kw: float,
        cu_cop_kwh: float,
        cv_cop_kwh: float,
        annual_consumption_kwh: float | None = None,
        monthly_consumption_kwh: list[float] | None = None,
        tilt_deg: float | None = None,
        azimuth_deg: float | None = None,
        autoconsumo_pct: float | None = None,
        sector: str | None = None,
        valoracion_tipo2: str | None = None,
        precio_tipo2_cop_kwh: float | None = None,
    ) -> ToolResult:
        """Balance mensual y ahorro anual de un AGPE solar <= 100 kW bajo la CREG 174 de 2021.

        Use this para estimar la factura con y sin paneles de un usuario residencial o
        comercial en Colombia: autoconsumo, excedentes tipo 1 (credito de energia 1:1) y
        tipo 2 (vendidos a precio MC o bolsa). Use get_precio_bolsa / get_precio_contratos_mc
        solo para consultar precios de mercado. PIDA AL USUARIO de su factura el CU (costo
        unitario de prestacion del servicio, COP/kWh) y el componente de comercializacion Cv
        (COP/kWh), y su consumo (annual_consumption_kwh o monthly_consumption_kwh x12; uno
        solo). autoconsumo_pct default 35 (residencial) o 70 (comercial), heuristica de
        pre-factibilidad; valoracion_tipo2 "mc" (default) o "bolsa"; precio_tipo2_cop_kwh
        anula ambos. Capacidad 0.05-100 kW.

        Example: estimate_balance_agpe(lat=4.71, lon=-74.07, system_capacity_kw=5,
        annual_consumption_kwh=3600, cu_cop_kwh=900, cv_cop_kwh=90) -> mensual (12 filas),
        anual (ahorro_cop, pct_autoconsumo_real, pct_cobertura) y audit_trail.

        Units: energia en kWh; dinero en COP; precios en COP/kWh; pct_* en porcentaje.
        """
        deps = ctx.request_context.lifespan_context
        return await _balance(
            deps.nrel,
            deps.simem,
            lat=lat,
            lon=lon,
            system_capacity_kw=system_capacity_kw,
            cu_cop_kwh=cu_cop_kwh,
            cv_cop_kwh=cv_cop_kwh,
            annual_consumption_kwh=annual_consumption_kwh,
            monthly_consumption_kwh=monthly_consumption_kwh,
            tilt_deg=tilt_deg,
            azimuth_deg=azimuth_deg,
            autoconsumo_pct=autoconsumo_pct,
            sector=sector,
            valoracion_tipo2=valoracion_tipo2,
            precio_tipo2_cop_kwh=precio_tipo2_cop_kwh,
        )

    @mcp.tool()
    async def get_incentivos_fncer(ctx: ToolContext) -> ToolResult:
        """Incentivos tributarios FNCER (Ley 1715 de 2014, mod. Ley 2099 de 2021) para solar.

        Use this para listar los beneficios (deduccion especial de renta 50%, exclusion de
        IVA, exencion arancelaria, depreciacion acelerada), quien aplica, el requisito
        (certificado UPME) y como los trata estimate_roi_co. Es una tabla estatica citada,
        sin llamadas HTTP; use estimate_roi_co para cuantificar la deduccion de renta.

        Example: get_incentivos_fncer() -> 4 incentivos con nombre, descripcion,
        quien_aplica, requisito, citation y tratamiento_en_estimate_roi_co.

        Units: texto descriptivo (label); porcentajes dentro de la descripcion.
        """
        return await _incentivos()

    @mcp.tool()
    async def estimate_roi_co(
        ctx: ToolContext,
        lat: float,
        lon: float,
        system_capacity_kw: float,
        cu_cop_kwh: float,
        cv_cop_kwh: float,
        costo_instalacion_cop: float | None = None,
        costo_cop_por_wp: float | None = None,
        annual_consumption_kwh: float | None = None,
        monthly_consumption_kwh: list[float] | None = None,
        tilt_deg: float | None = None,
        azimuth_deg: float | None = None,
        autoconsumo_pct: float | None = None,
        sector: str | None = None,
        valoracion_tipo2: str | None = None,
        precio_tipo2_cop_kwh: float | None = None,
        escalacion_tarifa_pct: float | None = None,
        tasa_descuento_pct: float | None = None,
        degradacion_pct: float | None = None,
        om_pct_capex: float | None = None,
        tarifa_renta_pct: float | None = None,
        anos_deduccion: int | None = None,
    ) -> ToolResult:
        """Retorno de la inversion (payback, VPN, TIR, LCOE) de un AGPE solar <= 100 kW en Colombia.

        Use this para evaluar si la inversion se paga: encadena estimate_balance_agpe (el
        ahorro anual de la factura, CREG 174) con un flujo de caja a 25 anos. Use
        estimate_balance_agpe solo para la factura; get_incentivos_fncer para ver la tabla
        de incentivos. PIDA AL USUARIO su cotizacion: exactamente uno de
        costo_instalacion_cop (COP totales) o costo_cop_por_wp (COP/Wp); no hay costos por
        defecto. Tambien el CU y Cv de su factura y su consumo (como en
        estimate_balance_agpe). Defaults (declarados en assumptions): escalacion 4 %/ano,
        descuento 12 %, degradacion 0.5 %/ano, O&M 1 % del CAPEX/ano. tarifa_renta_pct
        (0-50, solo declarantes de renta) activa la deduccion del 50 % de la inversion
        repartida en anos_deduccion (1-15, default 1); no se verifica el tope del 50 % de
        la renta liquida.

        Example: estimate_roi_co(lat=4.71, lon=-74.07, system_capacity_kw=5,
        annual_consumption_kwh=3600, cu_cop_kwh=900, cv_cop_kwh=90,
        costo_instalacion_cop=15000000) -> payback_anos, vpn_cop, tir_pct, lcoe_cop_kwh
        (comparar con cu_cop_kwh), flujo (26 filas) y audit_trail.

        Units: dinero en COP; precios y LCOE en COP/kWh; energia en kWh; plazos en anos;
        tir_pct en porcentaje.
        """
        deps = ctx.request_context.lifespan_context
        return await _roi(
            deps.nrel,
            deps.simem,
            lat=lat,
            lon=lon,
            system_capacity_kw=system_capacity_kw,
            cu_cop_kwh=cu_cop_kwh,
            cv_cop_kwh=cv_cop_kwh,
            costo_instalacion_cop=costo_instalacion_cop,
            costo_cop_por_wp=costo_cop_por_wp,
            annual_consumption_kwh=annual_consumption_kwh,
            monthly_consumption_kwh=monthly_consumption_kwh,
            tilt_deg=tilt_deg,
            azimuth_deg=azimuth_deg,
            autoconsumo_pct=autoconsumo_pct,
            sector=sector,
            valoracion_tipo2=valoracion_tipo2,
            precio_tipo2_cop_kwh=precio_tipo2_cop_kwh,
            escalacion_tarifa_pct=escalacion_tarifa_pct,
            tasa_descuento_pct=tasa_descuento_pct,
            degradacion_pct=degradacion_pct,
            om_pct_capex=om_pct_capex,
            tarifa_renta_pct=tarifa_renta_pct,
            anos_deduccion=anos_deduccion,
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
            "(precio de bolsa) and monthly long-term contract price (MC), plus a CREG 174 "
            "AGPE (<=100 kW) solar bill-balance estimate, a 25-year ROI estimate and the FNCER "
            "tax-incentive table. Every tool returns "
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
