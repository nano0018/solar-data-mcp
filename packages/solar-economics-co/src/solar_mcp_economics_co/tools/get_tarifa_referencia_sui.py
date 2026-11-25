"""get_tarifa_referencia_sui: historical CU/Cv reference from Superservicios SUI tariffs.

Source: datos.gov.co (Socrata). The datasets stop in 2023-06, so every result is a stale
REFERENCE that the user's invoice must override.
"""

from datetime import date
from typing import Any

from solar_mcp_core import units
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_core.http import FetchedResponse, SolarHttpClient, freshness_warnings, source_ref

from solar_mcp_economics_co import sui
from solar_mcp_economics_co.models import bogota_today


def _path(dataset: str) -> str:
    return f"/resource/{dataset}.json"


async def _rows(
    client: SolarHttpClient, dataset: str, params: dict[str, Any]
) -> tuple[list[dict[str, Any]], FetchedResponse]:
    fetched = await client.get_json(_path(dataset), params)
    if not isinstance(fetched.data, list):
        raise SourceUnavailable(client.config.name, f"unexpected response for dataset {dataset}")
    return fetched.data, fetched


async def get_tarifa_referencia_sui(
    client: SolarHttpClient,
    *,
    comercializador: str,
    nivel_tension: int | None = None,
    id_mercado: str | int | None = None,
    estrato: int | None = None,
    anio: int | None = None,
    periodo: int | None = None,
    propiedad_activos_pct: int | None = None,
    today: date | None = None,
) -> ToolResult:
    assumptions: list[str] = []
    mercado_filter = None if id_mercado is None else str(id_mercado)
    nivel = nivel_tension
    if nivel is None:
        nivel = sui.DEFAULT_NIVEL
        assumptions.append(f"nivel_tension not provided; defaulted to 1 ({sui.NIVEL_1_DEFINICION})")
    sui.validate_inputs(
        comercializador=comercializador,
        nivel_tension=nivel,
        id_mercado=mercado_filter,
        estrato=estrato,
        anio=anio,
        periodo=periodo,
        propiedad=propiedad_activos_pct,
    )
    propiedad = propiedad_activos_pct
    if nivel == 1 and propiedad is None:
        propiedad = sui.DEFAULT_PROPIEDAD
        assumptions.append(
            "propiedad_activos_pct not provided; defaulted to 100 (the operador de red "
            "owns the network assets, the usual residential case; nt_prop 1-100)"
        )
    now = today if today is not None else bogota_today()

    # 1. Resolve the empresa against the (small) list of reporting companies.
    empresa_rows, _ = await _rows(
        client,
        sui.DATASET_CU,
        {
            "$select": "id_empresa,empresa",
            "$where": f"carg_horar='{sui.CARGO_UNICO}'",
            "$group": "id_empresa,empresa",
            "$limit": 500,
        },
    )
    matches = sui.match_empresas(comercializador, empresa_rows)
    if not matches:
        raise BadInput(
            field="comercializador",
            value=comercializador,
            allowed="a name (or part of one) of a comercializador reporting to the SUI; no match",
        )
    if len(matches) > 1:
        shown = ", ".join(name for _id, name in matches[: sui.MAX_CANDIDATES])
        more = (
            f" (and {len(matches) - sui.MAX_CANDIDATES} more)"
            if len(matches) > sui.MAX_CANDIDATES
            else ""
        )
        raise BadInput(
            field="comercializador",
            value=comercializador,
            allowed=f"a more specific name; {len(matches)} companies match: {shown}{more}. "
            "Ask the user which one is on their invoice",
        )
    id_empresa, empresa = matches[0]

    nt_prop = sui.nt_prop_for(nivel, propiedad if propiedad is not None else 100)
    base_where = (
        f"id_empresa='{id_empresa}' AND carg_horar='{sui.CARGO_UNICO}' AND nt_prop='{nt_prop}'"
    )

    # 2. Pick the period.
    period_rows, _ = await _rows(
        client,
        sui.DATASET_CU,
        {
            "$select": "car_carg_ano,car_carg_periodo",
            "$where": base_where,
            "$group": "car_carg_ano,car_carg_periodo",
            "$limit": 500,
        },
    )
    periods = sui.parse_periods(period_rows)
    if not periods:
        raise SourceUnavailable(
            client.config.name,
            f"no all-day (cargo único) tariff rows for {empresa} at nivel {nivel}",
        )
    if anio is not None and periodo is not None:
        if (anio, periodo) not in periods:
            raise BadInput(
                field="anio/periodo",
                value=f"{anio}/{periodo}",
                allowed=(
                    f"a period available for {empresa}: "
                    f"{sui.format_period(*periods[0])} to {sui.format_period(*periods[-1])}"
                ),
            )
        year, month = anio, periodo
    else:
        year, month = sui.latest_period(periods)
        assumptions.append(
            f"anio/periodo not provided; used the latest period available for {empresa}: "
            f"{sui.format_period(year, month)}"
        )
    periodo_txt = sui.format_period(year, month)

    # 3. CU / Cv rows for that period.
    where = f"{base_where} AND car_carg_ano='{year}' AND car_carg_periodo='{month}'"
    if mercado_filter is not None:
        where += f" AND car_t1669_id_mercado='{mercado_filter}'"
    cu_rows, fetched = await _rows(
        client,
        sui.DATASET_CU,
        {
            "$select": "car_t1669_id_mercado,gm,tm,prnm,dnm,cvm,rm,cuvm",
            "$where": where,
            "$limit": 500,
        },
    )
    mercados = sui.parse_mercados(cu_rows)
    if not mercados:
        raise BadInput(
            field="id_mercado",
            value=mercado_filter,
            allowed=f"a market id where {empresa} reports tariffs in {periodo_txt}",
        )
    assumptions.append(
        "tariff = the all-day single charge (carg_horar 4, 00:00-23:59, cargo único/monomio) of "
        f"dataset {sui.DATASET_CU} (Superservicios 'Costo Unitario'); cu = cuvm, cv = cvm "
        f"(margen de comercialización variable); nt_prop {nt_prop}"
    )

    warnings = list(freshness_warnings(fetched))
    warnings.append(
        f"Tarifa de referencia del SUI con datos a {periodo_txt}: las tarifas han cambiado desde "
        "entonces. Use el CU y el Cv de la factura más reciente cuando estén disponibles."
    )
    behind = sui.months_behind(year, month, now)
    if behind > sui.STALE_MONTHS:
        warnings.append(
            f"Los datos del SUI tienen {behind} meses de antigüedad (más de {sui.STALE_MONTHS}); "
            "trátelos solo como orden de magnitud."
        )

    data: dict[str, Any] = {
        "empresa": empresa,
        "id_empresa": id_empresa,
        "periodo": periodo_txt,
        "nivel_tension": nivel,
    }
    unit_map: dict[str, str] = {
        "empresa": units.LABEL,
        "id_empresa": units.LABEL,
        "id_mercado": units.LABEL,
        "periodo": units.ISO_DATE,
        "nivel_tension": units.LABEL,
        "cu_cop_kwh": units.COP_PER_KWH,
        "cv_cop_kwh": units.COP_PER_KWH,
    }
    for comp in ("gm", "tm", "dnm", "prnm", "rm", "cvm"):
        unit_map[f"componentes.{comp}"] = units.COP_PER_KWH

    single = mercados[0] if len(mercados) == 1 else None
    if single is not None:
        data["id_mercado"] = single["id_mercado"]
        data["cu_cop_kwh"] = single["cu_cop_kwh"]
        data["cv_cop_kwh"] = single["cv_cop_kwh"]
        data["componentes"] = single["componentes"]
    else:
        data["id_mercado"] = None
        data["cu_cop_kwh"] = None
        data["cv_cop_kwh"] = None
        data["componentes"] = None
        data["mercados"] = mercados
        for key in ("id_mercado", "cu_cop_kwh", "cv_cop_kwh"):
            unit_map[f"mercados[].{key}"] = unit_map[key]
        for comp in ("gm", "tm", "dnm", "prnm", "rm", "cvm"):
            unit_map[f"mercados[].componentes.{comp}"] = units.COP_PER_KWH
        listing = ", ".join(m["id_mercado"] for m in mercados)
        warnings.append(
            f"{empresa} reporta {len(mercados)} mercados de comercialización en {periodo_txt} "
            f"({listing}); no se elige uno por usted. Pase id_mercado (aparece en la factura o "
            "depende de la ciudad) para obtener un único CU y Cv."
        )

    # 4. Optional estrato lookup (needs one resolved mercado).
    if estrato is not None:
        if single is None:
            warnings.append(
                "estrato omitido: hay varios mercados; indique id_mercado para consultar la tarifa "
                "por estrato."
            )
        else:
            await _add_estrato(
                client,
                data=data,
                unit_map=unit_map,
                assumptions=assumptions,
                warnings=warnings,
                id_empresa=id_empresa,
                mercado=single["id_mercado"],
                year=year,
                month=month,
                nivel=nivel,
                propiedad=propiedad if propiedad is not None else 100,
                estrato=estrato,
            )

    return ToolResult(
        data=data,
        units=unit_map,
        source=source_ref(
            f"datos.gov.co — Superservicios SUI {sui.DATASET_CU}",
            fetched,
            client.config.license_note,
        ),
        assumptions=assumptions,
        warnings=warnings,
    )


async def _add_estrato(
    client: SolarHttpClient,
    *,
    data: dict[str, Any],
    unit_map: dict[str, str],
    assumptions: list[str],
    warnings: list[str],
    id_empresa: str,
    mercado: str,
    year: int,
    month: int,
    nivel: int,
    propiedad: int,
    estrato: int,
) -> None:
    tarifa_col, pct_col = sui.tarifa_columns(nivel, propiedad)
    select = ["tarifa_cfjm", tarifa_col] + ([pct_col] if pct_col else [])
    rows, _ = await _rows(
        client,
        sui.DATASET_TARIFAS,
        {
            "$select": ",".join(select),
            "$where": (
                f"id_empresa='{id_empresa}' AND car_t1668_id_mercado='{mercado}' "
                f"AND car_carg_ano='{year}' AND car_carg_periodo='{month}' "
                f"AND cargo_horario='{sui.CARGO_UNICO}' AND estrato_sector='{estrato}'"
            ),
            "$limit": 5,
        },
    )
    data["estrato"] = estrato
    unit_map["estrato"] = units.LABEL
    unit_map["tarifa_estrato_cop_kwh"] = units.COP_PER_KWH
    unit_map["porcentaje_subsidio_contribucion"] = units.PERCENT
    unit_map["cargo_fijo_cop_mes"] = units.COP
    tarifa = sui.num(rows[0].get(tarifa_col)) if rows else None
    data["tarifa_estrato_cop_kwh"] = tarifa if tarifa else None
    data["porcentaje_subsidio_contribucion"] = (
        sui.num(rows[0].get(pct_col)) if rows and pct_col else None
    )
    cfjm = sui.num(rows[0].get("tarifa_cfjm")) if rows else None
    data["cargo_fijo_cop_mes"] = cfjm if cfjm else None
    if not rows:
        warnings.append(
            f"Sin tarifa publicada para el estrato/sector {estrato} en "
            f"{sui.format_period(year, month)} "
            "(franja de todo el día)."
        )
        return
    if not tarifa:
        warnings.append(
            f"La tarifa del estrato {estrato} viene en cero/vacía en el SUI (no reportada); "
            "no se usa."
        )
    assumptions.append(
        f"tarifa por estrato = column {tarifa_col} of dataset {sui.DATASET_TARIFAS} (all-day "
        "franja, cargo_horario 4)"
        + (
            f"; porcentaje = {pct_col} (positive = subsidio, contribución where applicable)"
            if pct_col
            else "; no subsidy column exists for nivel 2-4, so porcentaje is omitted"
        )
        + "; cargo_fijo_cop_mes = tarifa_cfjm, the base commercialization cost in COP per invoice "
        "(monthly)"
    )
    if estrato in (1, 2, 3):
        warnings.append(
            "Las tarifas de los estratos 1, 2 y 3 aplican hasta el consumo de subsistencia; "
            "el consumo adicional se factura al CU."
        )
    if estrato >= 7:
        warnings.append(
            f"El código {estrato} es un sector no residencial del SUI cuyo nombre no está "
            "documentado en el dataset; confirme el sector con la factura."
        )
