"""estimate_balance_agpe: CREG 174 de 2021 monthly bill balance for AGPE <= 100 kW.

Chains estimate_production (NREL PVWatts, imported as a library) with the pure
creg174 engine and a tipo-2 price from SiMEM (or the user).
"""

from dataclasses import asdict
from datetime import date, timedelta
from typing import Any

from solar_mcp_core import units
from solar_mcp_core.envelope import (
    ToolResult,
    audit_entry,
    composite_source_ref,
    user_audit_entry,
)
from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_nrel.models import SystemSpec
from solar_mcp_nrel.tools.estimate_production import estimate_production

from solar_mcp_economics_co import creg174
from solar_mcp_economics_co.models import bogota_today
from solar_mcp_economics_co.tools.get_precio_bolsa import get_precio_bolsa
from solar_mcp_economics_co.tools.get_precio_contratos_mc import get_precio_contratos_mc
from solar_mcp_economics_co.tools.get_tarifa_referencia_sui import get_tarifa_referencia_sui

SCREENING_CAVEAT = (
    "Estimación de pre-factibilidad; no reemplaza un estudio de conexión ni la liquidación "
    "del comercializador. Balance mensual con autoconsumo por factor fijo; no modela tarifas "
    "horarias, contribuciones/subsidios por estrato ni impuestos."
)
CREG_101_072_WARNING = (
    "CREG 101 072 de 2025 moves tipo-2 valuation from precio de bolsa to MC with a transition "
    "period; existing installations may still be settled at bolsa — confirm with the "
    "comercializador."
)
DEFAULT_AUTOCONSUMO_PCT = {"residencial": 35.0, "comercial": 70.0}
MAX_CAPACITY_KW = 100.0
MIN_CAPACITY_KW = 0.05
DAYTIME_HOURS = range(6, 18)  # 06:00-17:59
BOLSA_WINDOW_DAYS = 30
MC_WINDOW_MONTHS = 3


def _add_months(first: date, months: int) -> date:
    idx = first.year * 12 + (first.month - 1) + months
    return date(idx // 12, idx % 12 + 1, 1)


def _validate(
    *,
    system_capacity_kw: float,
    annual_consumption_kwh: float | None,
    monthly_consumption_kwh: list[float] | None,
    autoconsumo_pct: float | None,
    sector: str,
    valoracion: str,
    precio_override: float | None,
) -> None:
    if system_capacity_kw > MAX_CAPACITY_KW:
        raise BadInput(
            field="system_capacity_kw",
            value=system_capacity_kw,
            allowed=(
                "0.05 to 100 kW; the rules for AGPE above 0,1 MW of CREG 174 de 2021 "
                "are not implemented in v1"
            ),
        )
    if system_capacity_kw < MIN_CAPACITY_KW:
        raise BadInput(
            field="system_capacity_kw", value=system_capacity_kw, allowed="0.05 to 100 kW"
        )
    if (annual_consumption_kwh is None) == (monthly_consumption_kwh is None):
        raise BadInput(
            field="annual_consumption_kwh/monthly_consumption_kwh",
            value=f"{annual_consumption_kwh}/{monthly_consumption_kwh}",
            allowed="exactly one of annual_consumption_kwh or monthly_consumption_kwh",
        )
    if annual_consumption_kwh is not None and annual_consumption_kwh <= 0:
        raise BadInput(field="annual_consumption_kwh", value=annual_consumption_kwh, allowed="> 0")
    if monthly_consumption_kwh is not None:
        if len(monthly_consumption_kwh) != 12 or any(v < 0 for v in monthly_consumption_kwh):
            raise BadInput(
                field="monthly_consumption_kwh",
                value=monthly_consumption_kwh,
                allowed="a list of exactly 12 values, each >= 0 (January to December)",
            )
        if sum(monthly_consumption_kwh) <= 0:
            raise BadInput(
                field="monthly_consumption_kwh", value=monthly_consumption_kwh, allowed="sum > 0"
            )
    if autoconsumo_pct is not None and not 0 <= autoconsumo_pct <= 100:
        raise BadInput(field="autoconsumo_pct", value=autoconsumo_pct, allowed="0 to 100")
    if sector not in DEFAULT_AUTOCONSUMO_PCT:
        raise BadInput(field="sector", value=sector, allowed="residencial or comercial")
    if valoracion not in ("mc", "bolsa"):
        raise BadInput(field="valoracion_tipo2", value=valoracion, allowed="mc or bolsa")
    if precio_override is not None and precio_override < 0:
        raise BadInput(field="precio_tipo2_cop_kwh", value=precio_override, allowed=">= 0")


def _check_tariff(cu: float | None, cv: float | None) -> None:
    """Validate whichever of CU / Cv is known; the cv < cu rule needs both."""
    if cu is not None and cu <= 0:
        raise BadInput(field="cu_cop_kwh", value=cu, allowed="> 0 (COP/kWh, from the invoice)")
    if cv is not None and cv < 0:
        raise BadInput(field="cv_cop_kwh", value=cv, allowed=">= 0 (COP/kWh)")
    if cu is not None and cv is not None and cv >= cu:
        raise BadInput(
            field="cv_cop_kwh", value=cv, allowed=f">= 0 and < cu_cop_kwh ({cu}) (COP/kWh)"
        )


async def _resolve_tariff(
    sui_client: SolarHttpClient | None,
    *,
    cu: float | None,
    cv: float | None,
    comercializador: str | None,
    nivel_tension: int | None,
    id_mercado: str | int | None,
    today: date,
    assumptions: list[str],
    warnings: list[str],
    audit: list[dict[str, str]],
) -> tuple[float, float]:
    """User-supplied CU/Cv always win; only the missing one(s) come from the SUI reference."""
    if cu is not None and cv is not None:
        audit.append(user_audit_entry("tarifa_cu_cv"))
        if comercializador is not None:
            assumptions.append("comercializador ignored: cu_cop_kwh and cv_cop_kwh were provided")
        return cu, cv
    if comercializador is None or not comercializador.strip():
        raise BadInput(
            field="cu_cop_kwh/cv_cop_kwh/comercializador",
            value=f"{cu}/{cv}/{comercializador}",
            allowed=(
                "provide cu_cop_kwh and cv_cop_kwh from the invoice, or comercializador to use "
                "the SUI 2023 reference"
            ),
        )
    if sui_client is None:
        raise SourceUnavailable("datosgovco", "no datos.gov.co client configured for SUI lookup")
    ref = await get_tarifa_referencia_sui(
        sui_client,
        comercializador=comercializador,
        nivel_tension=nivel_tension,
        id_mercado=id_mercado,
        today=today,
    )
    if ref.data["id_mercado"] is None:
        listing = ", ".join(m["id_mercado"] for m in ref.data["mercados"])
        raise BadInput(
            field="id_mercado",
            value=id_mercado,
            allowed=(
                f"one of the mercados of {ref.data['empresa']}: {listing} "
                "(ask the user for their market or use the invoice CU and Cv)"
            ),
        )
    where = f"for {ref.data['empresa']}, {ref.data['periodo']}"
    assumptions.extend(f"tarifa: {line}" for line in ref.assumptions)
    warnings.extend(w for w in ref.warnings if w not in warnings)
    values: list[float] = []
    for name, given, component in (
        ("cu_cop_kwh", cu, "tarifa_cu"),
        ("cv_cop_kwh", cv, "tarifa_cv"),
    ):
        if given is not None:
            audit.append(user_audit_entry(component))
            values.append(given)
            continue
        ref_value = ref.data[name]
        if ref_value is None:
            raise SourceUnavailable("datosgovco", f"SUI has no {name} value {where}")
        values.append(float(ref_value))
        assumptions.append(f"{name} not provided; using SUI reference {float(ref_value):g} {where}")
        audit.append(audit_entry(component, ref.source))
    return values[0], values[1]


async def estimate_balance_agpe(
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
    tilt_deg: float | None = None,
    azimuth_deg: float | None = None,
    annual_consumption_kwh: float | None = None,
    monthly_consumption_kwh: list[float] | None = None,
    autoconsumo_pct: float | None = None,
    sector: str | None = None,
    valoracion_tipo2: str | None = None,
    precio_tipo2_cop_kwh: float | None = None,
    today: date | None = None,
) -> ToolResult:
    assumptions: list[str] = []
    warnings: list[str] = [SCREENING_CAVEAT, CREG_101_072_WARNING]
    audit: list[dict[str, str]] = []

    if sector is None:
        sector = "residencial"
        assumptions.append("sector not provided; defaulted to residencial")
    if valoracion_tipo2 is None:
        valoracion_tipo2 = "mc"
        assumptions.append("valoracion_tipo2 not provided; defaulted to mc")
    _validate(
        system_capacity_kw=system_capacity_kw,
        annual_consumption_kwh=annual_consumption_kwh,
        monthly_consumption_kwh=monthly_consumption_kwh,
        autoconsumo_pct=autoconsumo_pct,
        sector=sector,
        valoracion=valoracion_tipo2,
        precio_override=precio_tipo2_cop_kwh,
    )
    _check_tariff(cu_cop_kwh, cv_cop_kwh)
    now = today if today is not None else bogota_today()
    cu_cop_kwh, cv_cop_kwh = await _resolve_tariff(
        sui_client,
        cu=cu_cop_kwh,
        cv=cv_cop_kwh,
        comercializador=comercializador,
        nivel_tension=nivel_tension,
        id_mercado=id_mercado,
        today=now,
        assumptions=assumptions,
        warnings=warnings,
        audit=audit,
    )
    _check_tariff(cu_cop_kwh, cv_cop_kwh)
    if autoconsumo_pct is None:
        autoconsumo_pct = DEFAULT_AUTOCONSUMO_PCT[sector]
        assumptions.append(
            f"autoconsumo_pct not provided; defaulted to {autoconsumo_pct:g}% for sector "
            f"{sector} (screening heuristic: the share of PV generation consumed "
            "instantaneously; a load profile would refine it)"
        )
    if monthly_consumption_kwh is None:
        assert annual_consumption_kwh is not None
        consumption = [annual_consumption_kwh / 12] * 12
        assumptions.append(
            "annual_consumption_kwh spread evenly across 12 months (no seasonality); "
            "pass monthly_consumption_kwh for a real profile"
        )
    else:
        consumption = [float(v) for v in monthly_consumption_kwh]

    # 1. Production (as a library).
    production = await estimate_production(
        nrel_client,
        SystemSpec(lat=lat, lon=lon, tilt_deg=tilt_deg, azimuth_deg=azimuth_deg),
        system_capacity_kw,
    )
    generation = [float(v) for v in production.data["ac_monthly"]]
    audit.append(audit_entry("production", production.source))
    assumptions.extend(f"production: {line}" for line in production.assumptions)
    warnings.extend(w for w in production.warnings if w not in warnings)

    # 2. Tipo-2 price.
    if precio_tipo2_cop_kwh is not None:
        price = float(precio_tipo2_cop_kwh)
        audit.append(user_audit_entry("precio_tipo2"))
        assumptions.append(f"precio tipo 2 provided by the user ({price:g} COP/kWh); no SiMEM call")
        valoracion_label = "usuario"
    else:
        price, price_lines, price_audit = await _simem_price(simem_client, valoracion_tipo2, now)
        assumptions.extend(price_lines)
        audit.append(price_audit)
        valoracion_label = valoracion_tipo2

    # 3. Engine.
    tariff = creg174.Tariff(
        cu_cop_kwh=cu_cop_kwh,
        cv_cop_kwh=cv_cop_kwh,
        precio_tipo2_cop_kwh=price,
        f_autoconsumo=autoconsumo_pct / 100,
    )
    months = creg174.balance_year(generation, consumption, tariff)
    totals = creg174.annual_totals(months)
    g_total, c_total = totals["generacion_kwh"], totals["consumo_kwh"]
    if g_total > c_total:
        warnings.append(
            f"Annual generation ({g_total:.0f} kWh) exceeds annual consumption ({c_total:.0f} "
            "kWh): excedentes tipo 2 dominate and sizing above consumption lowers the value "
            "per kWh generated."
        )

    mensual: list[dict[str, Any]] = [
        {k: (v if k == "mes" else round(v, 2)) for k, v in asdict(m).items()} for m in months
    ]
    anual: dict[str, Any] = {k: round(v, 2) for k, v in totals.items()}
    anual["pct_autoconsumo_real"] = (
        round(100 * totals["autoconsumo_kwh"] / g_total, 2) if g_total else 0.0
    )
    anual["pct_cobertura"] = round(100 * g_total / c_total, 2)
    anual["precio_tipo2_cop_kwh"] = round(price, 4)
    anual["valoracion_tipo2"] = valoracion_label

    row_units = {
        "generacion_kwh": units.KWH,
        "consumo_kwh": units.KWH,
        "autoconsumo_kwh": units.KWH,
        "importacion_kwh": units.KWH,
        "exportacion_kwh": units.KWH,
        "excedentes_tipo1_kwh": units.KWH,
        "excedentes_tipo2_kwh": units.KWH,
        "factura_sin_fv_cop": units.COP,
        "factura_con_fv_cop": units.COP,
        "ahorro_cop": units.COP,
    }
    unit_map = {"mensual[].mes": units.LABEL}
    unit_map.update({f"mensual[].{k}": v for k, v in row_units.items()})
    unit_map.update({f"anual.{k}": v for k, v in row_units.items()})
    unit_map.update(
        {
            "anual.pct_autoconsumo_real": units.PERCENT,
            "anual.pct_cobertura": units.PERCENT,
            "anual.precio_tipo2_cop_kwh": units.COP_PER_KWH,
            "anual.valoracion_tipo2": units.LABEL,
            "cu_cop_kwh": units.COP_PER_KWH,
            "cv_cop_kwh": units.COP_PER_KWH,
            "audit_trail[].component": units.LABEL,
            "audit_trail[].retrieved_at": units.ISO_DATE,
        }
    )
    return ToolResult(
        data={
            "mensual": mensual,
            "anual": anual,
            "cu_cop_kwh": cu_cop_kwh,
            "cv_cop_kwh": cv_cop_kwh,
            "audit_trail": audit,
        },
        units=unit_map,
        source=composite_source_ref(),
        assumptions=assumptions,
        warnings=warnings,
    )


async def _simem_price(
    client: SolarHttpClient, valoracion: str, today: date
) -> tuple[float, list[str], dict[str, str]]:
    if valoracion == "mc":
        end_first = _add_months(date(today.year, today.month, 1), -1)
        start_first = _add_months(end_first, -(MC_WINDOW_MONTHS - 1))
        mc = await get_precio_contratos_mc(
            client,
            start_month=start_first.strftime("%Y-%m"),
            end_month=end_first.strftime("%Y-%m"),
        )
        value = float(mc.data["ultimo_valor_cop_kwh"])
        return (
            value,
            [
                "precio tipo 2 = MC (SiMEM A8F4C0) of the latest available month "
                f"({mc.data['ultimo_mes']}): {value:g} COP/kWh"
            ],
            audit_entry("precio_tipo2", mc.source),
        )
    end = today - timedelta(days=1)
    start = end - timedelta(days=BOLSA_WINDOW_DAYS - 1)
    bolsa = await get_precio_bolsa(
        client, start_date=start.isoformat(), end_date=end.isoformat(), variable="PB_Nal"
    )
    vals = [
        float(r["valor_cop_kwh"])
        for r in bolsa.data["serie"]
        if int(str(r["fecha_hora"])[11:13]) in DAYTIME_HOURS
    ]
    value = sum(vals) / len(vals)  # get_precio_bolsa guarantees 24h per day, so non-empty
    return (
        value,
        [
            "precio tipo 2 = mean PB_Nal (precio de bolsa) for hours 06:00-17:59 over "
            f"{start.isoformat()}..{end.isoformat()} ({len(vals)} hours): {value:.2f} COP/kWh; "
            "a daytime proxy for solar export hours, not a generation-weighted average"
        ],
        audit_entry("precio_tipo2", bolsa.source),
    )
