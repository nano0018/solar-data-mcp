"""get_tarifa_chec: CHEC's current CU / Cv / tariff from datos.gov.co (dataset c698-wqig)."""

from datetime import date
from typing import Any

from solar_mcp_core import units
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.http import SolarHttpClient, freshness_warnings, source_ref

from solar_mcp_economics_co import chec
from solar_mcp_economics_co.sui import num

FRACTION = "fraction of CU"


def _estrato_block(
    snap: chec.ChecSnapshot, estrato: int, data: dict[str, Any], warnings: list[str]
) -> None:
    main = chec.tarifa_row(snap.rows, "1")
    data["estrato"] = estrato
    data["tarifa_cop_kwh"] = num(main.get("costounitariotarifa_valor_tarifa")) if main else None
    data["factor_subsidio_contribucion"] = (
        num(main.get("costounitariotarifa_subcon")) if main else None
    )
    if data["tarifa_cop_kwh"] is None:
        warnings.append(f"Sin tarifa publicada para el estrato {estrato} en {snap.periodo}.")
    if estrato <= 3:
        above = chec.tarifa_row(snap.rows, "2")
        data["tarifa_sobre_subsistencia_cop_kwh"] = (
            num(above.get("costounitariotarifa_valor_tarifa")) if above else None
        )
        warnings.append(
            f"La tarifa del estrato {estrato} aplica hasta el consumo de subsistencia; el consumo "
            "adicional se factura sin subsidio (tarifa_sobre_subsistencia_cop_kwh, igual al CU)."
        )


async def get_tarifa_chec(
    client: SolarHttpClient,
    *,
    mercado: str | None = None,
    nivel_tension: int | None = None,
    propiedad_activos_pct: int | None = None,
    anio: int | None = None,
    mes: int | None = None,
    estrato: int | None = None,
    clase: str | None = None,
    today: date | None = None,
) -> ToolResult:
    assumptions: list[str] = []
    if mercado is None:
        mercado = chec.DEFAULT_MERCADO
        assumptions.append("mercado not provided; defaulted to CHEC (mercado_codigo 1234)")
    nivel = nivel_tension
    if nivel is None:
        nivel = chec.DEFAULT_NIVEL
        assumptions.append("nivel_tension not provided; defaulted to 1 (baja tension)")
    propiedad = propiedad_activos_pct
    if nivel == 1 and propiedad is None:
        propiedad = chec.DEFAULT_PROPIEDAD
        assumptions.append(
            "propiedad_activos_pct not provided; defaulted to 100 (modalidadcobro_propiedad "
            "'100% OR': the operador de red owns the network assets, the usual residential case)"
        )
    snap = await chec.latest_chec(
        client,
        mercado=mercado,
        nivel_tension=nivel,
        propiedad_activos_pct=propiedad,
        anio=anio,
        mes=mes,
        estrato=estrato,
        clase=clase,
        today=today,
    )
    if not snap.selected_period:
        assumptions.append(
            f"anio/mes not provided; used the latest period published for {snap.mercado}: "
            f"{snap.periodo}"
        )
    assumptions.append(
        f"tariff rows = dataset {chec.DATASET_CHEC}, costounitariotarifa_tipomed 'S' (medidor "
        f"sencillo, sin discriminacion horaria), modalidadcobro_propiedad '{snap.modalidad}'; "
        "cu = costounitariotarifa_cu, cv = costounitariotarifa_comercializacion"
    )
    warnings = list(freshness_warnings(snap.fetched)) + snap.warnings
    data: dict[str, Any] = {
        "mercado": snap.mercado,
        "mercado_codigo": snap.mercado_codigo,
        "periodo": snap.periodo,
        "nivel_tension": snap.nivel_tension,
        "cu_cop_kwh": snap.cu_cop_kwh,
        "cv_cop_kwh": snap.cv_cop_kwh,
        "componentes": snap.componentes,
    }
    unit_map: dict[str, str] = {
        "mercado": units.LABEL,
        "mercado_codigo": units.LABEL,
        "periodo": units.ISO_DATE,
        "nivel_tension": units.LABEL,
        "cu_cop_kwh": units.COP_PER_KWH,
        "cv_cop_kwh": units.COP_PER_KWH,
    }
    for key in snap.componentes:
        unit_map[f"componentes.{key}"] = units.COP_PER_KWH
    if estrato is not None:
        _estrato_block(snap, estrato, data, warnings)
        unit_map["estrato"] = units.LABEL
    elif clase is not None:
        row = snap.rows[0] if snap.rows else {}
        data["clase"] = clase.strip().lower()
        data["tarifa_cop_kwh"] = num(row.get("costounitariotarifa_valor_tarifa"))
        data["factor_subsidio_contribucion"] = num(row.get("costounitariotarifa_subcon"))
        unit_map["clase"] = units.LABEL
        if data["tarifa_cop_kwh"] is None:
            warnings.append(f"Sin tarifa publicada para la clase {clase} en {snap.periodo}.")
    if "tarifa_cop_kwh" in data:
        unit_map["tarifa_cop_kwh"] = units.COP_PER_KWH
        unit_map["factor_subsidio_contribucion"] = FRACTION
        unit_map["tarifa_sobre_subsistencia_cop_kwh"] = units.COP_PER_KWH
        assumptions.append(
            "factor_subsidio_contribucion = costounitariotarifa_subcon as published "
            "(fraction of CU; negative = subsidio, positive = contribucion); "
            "tarifa = valor_tarifa = CU x (1 + factor)"
        )
    return ToolResult(
        data=data,
        units=unit_map,
        source=source_ref(
            f"datos.gov.co - CHEC tarifas {chec.DATASET_CHEC}",
            snap.fetched,
            client.config.license_note,
        ),
        assumptions=assumptions,
        warnings=warnings,
    )
