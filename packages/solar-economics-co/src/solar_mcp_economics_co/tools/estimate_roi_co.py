"""estimate_roi_co: investment metrics for a Colombian AGPE solar system.

Chains estimate_balance_agpe (imported as a library) with the pure finanzas module
and the FNCER deduction (Ley 1715 / Ley 2099) into a 25-year screening cash flow.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any

from solar_mcp_core import units
from solar_mcp_core.envelope import ToolResult, composite_source_ref, user_audit_entry
from solar_mcp_core.errors import BadInput
from solar_mcp_core.http import SolarHttpClient

from solar_mcp_economics_co import finanzas, incentivos
from solar_mcp_economics_co.tools.estimate_balance_agpe import estimate_balance_agpe

ANOS_ANALISIS = 25
DEFAULT_ESCALACION_PCT = 4.0
DEFAULT_TASA_DESCUENTO_PCT = 12.0
DEFAULT_DEGRADACION_PCT = 0.5
DEFAULT_OM_PCT_CAPEX = 1.0
DEFAULT_ANOS_DEDUCCION = 1
DEDUCCION_FRACCION = 0.5

SCREENING_CAVEAT = (
    "Estimación de pre-factibilidad, no es una cotización ni una evaluación financiera "
    "formal; no modela financiación, reemplazo de inversor, impuestos sobre el ahorro ni "
    "cambios regulatorios."
)
RENTA_WARNING = (
    "Deducción de renta aplicada: NO se verifica el tope anual del 50% de la renta líquida "
    "y requiere el certificado UPME; confirme con un asesor tributario."
)


@dataclass(frozen=True)
class CashFlow:
    flujo: list[dict[str, float]]
    flows: list[float]
    costs: list[float]
    energy: list[float]
    beneficio_renta_total: float


def beneficio_renta_anual(
    capex: float, tarifa_renta_pct: float | None, anos_deduccion: int
) -> float:
    """Annual tax saving: 50% of CAPEX deducted at the renta rate, spread evenly."""
    if tarifa_renta_pct is None:
        return 0.0
    return DEDUCCION_FRACCION * capex * tarifa_renta_pct / 100 / anos_deduccion


def build_cash_flow(
    *,
    capex: float,
    ahorro_y1: float,
    generacion_y1: float,
    escalacion_pct: float,
    degradacion_pct: float,
    om_pct_capex: float,
    tarifa_renta_pct: float | None,
    anos_deduccion: int,
) -> CashFlow:
    """Pure 25-year cash flow; row 0 is the investment."""
    esc, deg = 1 + escalacion_pct / 100, 1 - degradacion_pct / 100
    om_y1 = capex * om_pct_capex / 100
    renta = beneficio_renta_anual(capex, tarifa_renta_pct, anos_deduccion)
    rows: list[dict[str, float]] = [
        {
            "anio": 0,
            "generacion_kwh": 0.0,
            "ahorro_cop": 0.0,
            "om_cop": 0.0,
            "beneficio_renta_cop": 0.0,
            "flujo_neto_cop": -capex,
            "acumulado_cop": -capex,
        }
    ]
    flows, costs, energy = [-capex], [capex], [0.0]
    accumulated = -capex
    for n in range(1, ANOS_ANALISIS + 1):
        gen = generacion_y1 * deg ** (n - 1)
        ahorro = ahorro_y1 * deg ** (n - 1) * esc ** (n - 1)
        om = om_y1 * esc ** (n - 1)
        beneficio = renta if n <= anos_deduccion else 0.0
        net = ahorro - om + beneficio
        accumulated += net
        rows.append(
            {
                "anio": n,
                "generacion_kwh": gen,
                "ahorro_cop": ahorro,
                "om_cop": om,
                "beneficio_renta_cop": beneficio,
                "flujo_neto_cop": net,
                "acumulado_cop": accumulated,
            }
        )
        flows.append(net)
        costs.append(om)
        energy.append(gen)
    total_renta = sum(row["beneficio_renta_cop"] for row in rows)
    return CashFlow(
        flujo=rows, flows=flows, costs=costs, energy=energy, beneficio_renta_total=total_renta
    )


def _check(field: str, value: float, lo: float, hi: float) -> None:
    if not lo <= value <= hi:
        raise BadInput(field=field, value=value, allowed=f"{lo:g} to {hi:g}")


def _validate(
    *,
    costo_instalacion_cop: float | None,
    costo_cop_por_wp: float | None,
    escalacion: float,
    tasa: float,
    degradacion: float,
    om_pct: float,
    tarifa_renta_pct: float | None,
    anos_deduccion: int | None,
) -> None:
    if (costo_instalacion_cop is None) == (costo_cop_por_wp is None):
        raise BadInput(
            field="costo_instalacion_cop/costo_cop_por_wp",
            value=f"{costo_instalacion_cop}/{costo_cop_por_wp}",
            allowed=(
                "exactly one of costo_instalacion_cop or costo_cop_por_wp (> 0); ask the "
                "user for their installer quote"
            ),
        )
    if costo_instalacion_cop is not None and costo_instalacion_cop <= 0:
        raise BadInput(field="costo_instalacion_cop", value=costo_instalacion_cop, allowed="> 0")
    if costo_cop_por_wp is not None and costo_cop_por_wp <= 0:
        raise BadInput(field="costo_cop_por_wp", value=costo_cop_por_wp, allowed="> 0")
    _check("escalacion_tarifa_pct", escalacion, -20, 50)
    _check("tasa_descuento_pct", tasa, 0, 100)
    _check("degradacion_pct", degradacion, 0, 10)
    _check("om_pct_capex", om_pct, 0, 20)
    if tarifa_renta_pct is not None:
        _check("tarifa_renta_pct", tarifa_renta_pct, 0, 50)
    if anos_deduccion is not None:
        if tarifa_renta_pct is None:
            raise BadInput(
                field="anos_deduccion",
                value=anos_deduccion,
                allowed="only together with tarifa_renta_pct",
            )
        if not 1 <= anos_deduccion <= 15:
            raise BadInput(field="anos_deduccion", value=anos_deduccion, allowed="1 to 15")


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


async def estimate_roi_co(
    nrel_client: SolarHttpClient,
    simem_client: SolarHttpClient,
    *,
    lat: float,
    lon: float,
    system_capacity_kw: float,
    cu_cop_kwh: float | None = None,
    cv_cop_kwh: float | None = None,
    comercializador: str | None = None,
    nivel_tension: int | None = None,
    id_mercado: str | int | None = None,
    sui_client: SolarHttpClient | None = None,
    costo_instalacion_cop: float | None = None,
    costo_cop_por_wp: float | None = None,
    tilt_deg: float | None = None,
    azimuth_deg: float | None = None,
    annual_consumption_kwh: float | None = None,
    monthly_consumption_kwh: list[float] | None = None,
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
    today: date | None = None,
) -> ToolResult:
    assumptions: list[str] = []
    warnings: list[str] = [SCREENING_CAVEAT]

    if escalacion_tarifa_pct is None:
        escalacion_tarifa_pct = DEFAULT_ESCALACION_PCT
        assumptions.append(
            f"escalacion_tarifa_pct not provided; defaulted to {escalacion_tarifa_pct:g}%/yr "
            "(screening heuristic: Colombian tariffs have historically grown at or above "
            "inflation); applied alike to CU, Cv-net and the tipo-2 price (simplification)"
        )
    if tasa_descuento_pct is None:
        tasa_descuento_pct = DEFAULT_TASA_DESCUENTO_PCT
        assumptions.append(
            f"tasa_descuento_pct not provided; defaulted to {tasa_descuento_pct:g}% "
            "(nominal COP screening rate)"
        )
    if degradacion_pct is None:
        degradacion_pct = DEFAULT_DEGRADACION_PCT
        assumptions.append(
            f"degradacion_pct not provided; defaulted to {degradacion_pct:g}%/yr; degradation "
            "scales the whole year-1 savings proportionally (the autoconsumo/tipo1/tipo2 "
            "split is not re-solved each year)"
        )
    if om_pct_capex is None:
        om_pct_capex = DEFAULT_OM_PCT_CAPEX
        assumptions.append(
            f"om_pct_capex not provided; defaulted to {om_pct_capex:g}%/yr of CAPEX, "
            "escalating with escalacion_tarifa_pct"
        )
    assumptions.append(f"anos_analisis fixed at {ANOS_ANALISIS} years (constant)")

    _validate(
        costo_instalacion_cop=costo_instalacion_cop,
        costo_cop_por_wp=costo_cop_por_wp,
        escalacion=escalacion_tarifa_pct,
        tasa=tasa_descuento_pct,
        degradacion=degradacion_pct,
        om_pct=om_pct_capex,
        tarifa_renta_pct=tarifa_renta_pct,
        anos_deduccion=anos_deduccion,
    )
    if tarifa_renta_pct is not None and anos_deduccion is None:
        anos_deduccion = DEFAULT_ANOS_DEDUCCION
        assumptions.append(
            f"anos_deduccion not provided; defaulted to {anos_deduccion} year (the deduction "
            "may be spread over up to 15 years)"
        )
    if tarifa_renta_pct is None:
        assumptions.append(
            "deducción especial de renta NOT applied: not a renta declarant or "
            "tarifa_renta_pct not provided"
        )
    deduccion_anos = anos_deduccion if anos_deduccion is not None else DEFAULT_ANOS_DEDUCCION

    balance = await estimate_balance_agpe(
        nrel_client,
        simem_client,
        lat=lat,
        lon=lon,
        system_capacity_kw=system_capacity_kw,
        cu_cop_kwh=cu_cop_kwh,
        cv_cop_kwh=cv_cop_kwh,
        comercializador=comercializador,
        nivel_tension=nivel_tension,
        id_mercado=id_mercado,
        sui_client=sui_client,
        tilt_deg=tilt_deg,
        azimuth_deg=azimuth_deg,
        annual_consumption_kwh=annual_consumption_kwh,
        monthly_consumption_kwh=monthly_consumption_kwh,
        autoconsumo_pct=autoconsumo_pct,
        sector=sector,
        valoracion_tipo2=valoracion_tipo2,
        precio_tipo2_cop_kwh=precio_tipo2_cop_kwh,
        today=today,
    )
    assumptions.extend(f"balance: {line}" for line in balance.assumptions)
    warnings.extend(f"balance: {w}" for w in balance.warnings)
    anual = balance.data["anual"]
    ahorro_y1 = float(anual["ahorro_cop"])
    generacion_y1 = float(anual["generacion_kwh"])

    if costo_instalacion_cop is not None:
        capex = float(costo_instalacion_cop)
        assumptions.append(f"CAPEX = costo_instalacion_cop provided by the user ({capex:,.0f} COP)")
    else:
        assert costo_cop_por_wp is not None
        capex = float(costo_cop_por_wp) * system_capacity_kw * 1000
        assumptions.append(
            f"CAPEX = costo_cop_por_wp ({costo_cop_por_wp:g} COP/Wp) x {system_capacity_kw:g} kW "
            f"x 1000 = {capex:,.0f} COP"
        )

    cf = build_cash_flow(
        capex=capex,
        ahorro_y1=ahorro_y1,
        generacion_y1=generacion_y1,
        escalacion_pct=escalacion_tarifa_pct,
        degradacion_pct=degradacion_pct,
        om_pct_capex=om_pct_capex,
        tarifa_renta_pct=tarifa_renta_pct,
        anos_deduccion=deduccion_anos,
    )
    if tarifa_renta_pct is not None:
        assumptions.append(
            f"deducción de renta: 0.5 x CAPEX x {tarifa_renta_pct:g}% = "
            f"{cf.beneficio_renta_total:,.0f} COP, repartida en partes iguales en "
            f"{deduccion_anos} año(s) desde el año 1"
        )
        warnings.append(RENTA_WARNING)
        warnings.append(incentivos.TAX_WARNING)

    payback = finanzas.payback_years(cf.flows)
    if payback is None:
        warnings.append(
            f"savings do not recover the cost within {ANOS_ANALISIS} years "
            "(el ahorro no recupera la inversión en 25 años)"
        )
    flujo = [
        {k: (int(v) if k == "anio" else round(v, 2)) for k, v in row.items()} for row in cf.flujo
    ]
    data: dict[str, Any] = {
        "payback_anos": _r(payback),
        "payback_descontado_anos": _r(
            finanzas.discounted_payback_years(tasa_descuento_pct, cf.flows)
        ),
        "vpn_cop": round(finanzas.npv(tasa_descuento_pct, cf.flows), 2),
        "tir_pct": _r(finanzas.irr_pct(cf.flows)),
        "lcoe_cop_kwh": _r(finanzas.lcoe(tasa_descuento_pct, cf.costs, cf.energy)),
        "cu_cop_kwh": float(balance.data["cu_cop_kwh"]),
        "cv_cop_kwh": float(balance.data["cv_cop_kwh"]),
        "capex_cop": round(capex, 2),
        "beneficio_renta_total_cop": round(cf.beneficio_renta_total, 2),
        "ahorro_anio1_cop": round(ahorro_y1, 2),
        "flujo": flujo,
        "balance_anual": anual,
        "incentivos": incentivos.incentivos(),
        "audit_trail": [*balance.data["audit_trail"], user_audit_entry("costo_instalacion")],
    }
    unit_map = {
        "payback_anos": units.YEARS,
        "payback_descontado_anos": units.YEARS,
        "vpn_cop": units.COP,
        "tir_pct": units.PERCENT,
        "lcoe_cop_kwh": units.COP_PER_KWH,
        "cu_cop_kwh": units.COP_PER_KWH,
        "cv_cop_kwh": units.COP_PER_KWH,
        "capex_cop": units.COP,
        "beneficio_renta_total_cop": units.COP,
        "ahorro_anio1_cop": units.COP,
        "flujo[].anio": units.YEARS,
        "flujo[].generacion_kwh": units.KWH,
        "flujo[].ahorro_cop": units.COP,
        "flujo[].om_cop": units.COP,
        "flujo[].beneficio_renta_cop": units.COP,
        "flujo[].flujo_neto_cop": units.COP,
        "flujo[].acumulado_cop": units.COP,
        "incentivos[].nombre": units.LABEL,
        "incentivos[].descripcion": units.LABEL,
        "incentivos[].quien_aplica": units.LABEL,
        "incentivos[].requisito": units.LABEL,
        "incentivos[].citation": units.LABEL,
        "incentivos[].tratamiento_en_estimate_roi_co": units.LABEL,
        "audit_trail[].component": units.LABEL,
        "audit_trail[].retrieved_at": units.ISO_DATE,
    }
    for key, unit in balance.units.items():
        if key.startswith("anual."):
            unit_map[f"balance_anual.{key[len('anual.') :]}"] = unit
    return ToolResult(
        data=data,
        units=unit_map,
        source=composite_source_ref(),
        assumptions=assumptions,
        warnings=warnings,
    )
