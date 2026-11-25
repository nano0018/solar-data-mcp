"""CHEC current tariff (datos.gov.co dataset c698-wqig): pure helpers + `latest_chec`.

CHEC (Central Hidroelectrica de Caldas) publishes its monthly CU and tariff per class of
service on datos.gov.co, current to the latest month. Everything except `latest_chec` is
HTTP-free so it is unit-testable; `latest_chec` is the reusable lookup other tools call.

Value domains (verified live): mercados CHEC (1234) and PEREIRA (1218); tipomed S/HP/HM;
nivel 1 has modalidadcobro_propiedad '0% OR'/'50% OR'/'100% OR', levels 2-4 only '0% OR';
claseservicio_codigo RS = residential (estrato in claseservicio_estrato), CR comercial,
ID industrial, OF oficial, ...; rangoconsumo 1 = consumption up to subsistence (estratos 1-3)
or the only range (everything else), rangoconsumo 2 = consumption ABOVE subsistence of
estratos 1-3 (billed at CU, subsidy 0). valor_tarifa = CU * (1 + subcon); subcon < 0 is a
subsidy, > 0 a contribution.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_core.http import FetchedResponse, SolarHttpClient

from solar_mcp_economics_co.models import bogota_today
from solar_mcp_economics_co.sui import format_period, months_behind, num

DATASET_CHEC = "c698-wqig"
MERCADOS = {"CHEC": "1234", "PEREIRA": "1218"}
DEFAULT_MERCADO = "CHEC"
DEFAULT_NIVEL = 1
DEFAULT_PROPIEDAD = 100
PROPIEDAD_VALUES = (0, 50, 100)
TIPOMED_SENCILLA = "S"
STALE_MONTHS = 3
RESIDENCIAL = "RS"

# user-facing clase -> claseservicio_codigo (filtering by code avoids the dataset's
# mojibake in claseservicio_descri)
CLASES = {
    "comercial": "CR",
    "industrial": "ID",
    "oficial": "OF",
    "provisional": "PR",
    "alumbrado_publico": "AP",
    "area_comun": "AC",
    "especial_educativo": "EE",
    "especial_asistencial": "EA",
}

COMPONENT_COLUMNS = {
    "g": "costounitariotarifa_generacion",
    "t": "costounitariotarifa_transmision",
    "d": "costounitariotarifa_distribucion",
    "c": "costounitariotarifa_comercializacion",
    "pr": "costounitariotarifa_perdidas",
    "r": "costounitariotarifa_restricciones",
}

SELECT = ",".join(
    [
        "claseservicio_codigo",
        "claseservicio_estrato",
        "costounitariotarifa_rangoconsumo",
        "costounitariotarifa_cu",
        "costounitariotarifa_subcon",
        "costounitariotarifa_valor_tarifa",
        *COMPONENT_COLUMNS.values(),
    ]
)

CU_TOLERANCE = 0.01  # COP/kWh; rows of one (market, nivel, modalidad, period) share the CU


def normalize_mercado(mercado: str) -> str:
    key = mercado.strip().upper()
    if key not in MERCADOS:
        raise BadInput(field="mercado", value=mercado, allowed="'CHEC' or 'PEREIRA'")
    return key


def modalidad_for(nivel: int, propiedad: int | None) -> str:
    """modalidadcobro_propiedad code: nivel 1 -> '{p}% OR'; levels 2-4 only exist as '0% OR'."""
    if nivel != 1:
        return "0% OR"
    return f"{DEFAULT_PROPIEDAD if propiedad is None else propiedad}% OR"


def validate_inputs(
    *,
    mercado: str,
    nivel_tension: int,
    propiedad: int | None,
    anio: int | None,
    mes: int | None,
    estrato: int | None,
    clase: str | None,
) -> str:
    """Validate everything before any HTTP; returns the normalized mercado name."""
    name = normalize_mercado(mercado)
    if nivel_tension not in (1, 2, 3, 4):
        raise BadInput(field="nivel_tension", value=nivel_tension, allowed="1 to 4")
    if propiedad is not None:
        if nivel_tension != 1:
            raise BadInput(
                field="propiedad_activos_pct",
                value=propiedad,
                allowed="only applies to nivel_tension 1 (levels 2-4 are published as 0% OR)",
            )
        if propiedad not in PROPIEDAD_VALUES:
            raise BadInput(
                field="propiedad_activos_pct",
                value=propiedad,
                allowed="0, 50 or 100 (% of the network assets owned by the operador de red)",
            )
    if (anio is None) != (mes is None):
        raise BadInput(
            field="anio/mes", value=f"{anio}/{mes}", allowed="both anio and mes, or neither"
        )
    if anio is not None and not 2008 <= anio <= 2100:
        raise BadInput(field="anio", value=anio, allowed="2008 to 2100")
    if mes is not None and not 1 <= mes <= 12:
        raise BadInput(field="mes", value=mes, allowed="1 to 12")
    if estrato is not None and clase is not None:
        raise BadInput(
            field="estrato/clase", value=f"{estrato}/{clase}", allowed="only one of them"
        )
    if estrato is not None and not 1 <= estrato <= 6:
        raise BadInput(field="estrato", value=estrato, allowed="1 to 6 (residential estratos)")
    if clase is not None and clase.strip().lower() not in CLASES:
        raise BadInput(field="clase", value=clase, allowed=", ".join(sorted(CLASES)))
    return name


def parse_periods(rows: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Distinct (year, month) pairs, sorted numerically (the columns are TEXT)."""
    periods: set[tuple[int, int]] = set()
    for row in rows:
        try:
            periods.add((int(row["costounitariotarifa_ano"]), int(row["costounitariotarifa_mes"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(periods)


def consistent_cu(rows: list[dict[str, Any]]) -> tuple[float | None, bool]:
    """(CU, consistent): the CU must not depend on class/estrato, so rows should agree."""
    values = [v for v in (num(r.get("costounitariotarifa_cu")) for r in rows) if v is not None]
    if not values:
        return None, True
    return values[0], max(values) - min(values) <= CU_TOLERANCE


def components(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    """First non-null value of each component across rows (some rows omit fields)."""
    out: dict[str, float | None] = {}
    for key, column in COMPONENT_COLUMNS.items():
        out[key] = next((v for v in (num(r.get(column)) for r in rows) if v is not None), None)
    return out


def tarifa_row(rows: list[dict[str, Any]], rango: str) -> dict[str, Any] | None:
    return next(
        (r for r in rows if str(r.get("costounitariotarifa_rangoconsumo", "")).strip() == rango),
        None,
    )


@dataclass
class ChecSnapshot:
    mercado: str
    mercado_codigo: str
    nivel_tension: int
    modalidad: str
    anio: int
    mes: int
    cu_cop_kwh: float
    cv_cop_kwh: float | None
    componentes: dict[str, float | None]
    rows: list[dict[str, Any]]
    cu_consistent: bool
    selected_period: bool  # True when the caller chose the period, False = latest
    months_behind: int
    fetched: FetchedResponse
    warnings: list[str] = field(default_factory=list)

    @property
    def periodo(self) -> str:
        return format_period(self.anio, self.mes)


def _path() -> str:
    return f"/resource/{DATASET_CHEC}.json"


def _where(mercado: str, nivel: int, modalidad: str) -> str:
    return (
        f"mercado_nombre='{mercado}' AND nivel_tension_codigo='{nivel}' "
        f"AND modalidadcobro_propiedad='{modalidad}' "
        f"AND costounitariotarifa_tipomed='{TIPOMED_SENCILLA}'"
    )


async def _list(client: SolarHttpClient, params: dict[str, Any]) -> tuple[list[Any], Any]:
    fetched = await client.get_json(_path(), params)
    if not isinstance(fetched.data, list):
        raise SourceUnavailable(client.config.name, f"unexpected response for {DATASET_CHEC}")
    return fetched.data, fetched


async def latest_chec(
    client: SolarHttpClient,
    *,
    mercado: str = DEFAULT_MERCADO,
    nivel_tension: int = DEFAULT_NIVEL,
    propiedad_activos_pct: int | None = None,
    anio: int | None = None,
    mes: int | None = None,
    estrato: int | None = None,
    clase: str | None = None,
    today: date | None = None,
) -> ChecSnapshot:
    """CU, Cv and components of CHEC's published tariff (default: latest month).

    Reusable lookup (no envelope; the caller owns `assumptions`). With `estrato`/`clase`
    the returned `rows` are that class's rows; otherwise all rows of the period.
    Raises BadInput / SourceUnavailable.
    """
    name = validate_inputs(
        mercado=mercado,
        nivel_tension=nivel_tension,
        propiedad=propiedad_activos_pct,
        anio=anio,
        mes=mes,
        estrato=estrato,
        clase=clase,
    )
    modalidad = modalidad_for(nivel_tension, propiedad_activos_pct)
    base = _where(name, nivel_tension, modalidad)
    now = today if today is not None else bogota_today()

    period_rows, _ = await _list(
        client,
        {
            "$select": "costounitariotarifa_ano,costounitariotarifa_mes",
            "$where": base,
            "$group": "costounitariotarifa_ano,costounitariotarifa_mes",
            "$limit": 1000,
        },
    )
    periods = parse_periods(period_rows)
    if not periods:
        raise SourceUnavailable(
            client.config.name,
            f"no CHEC tariff rows for {name} nivel {nivel_tension} ({modalidad})",
        )
    if anio is not None and mes is not None:
        if (anio, mes) not in periods:
            raise BadInput(
                field="anio/mes",
                value=f"{anio}/{mes}",
                allowed=(
                    f"a period available for {name}: {format_period(*periods[0])} "
                    f"to {format_period(*periods[-1])}"
                ),
            )
        year, month = anio, mes
    else:
        year, month = periods[-1]

    where = f"{base} AND costounitariotarifa_ano='{year}' AND costounitariotarifa_mes='{month}'"
    what = ""
    if estrato is not None:
        where += f" AND claseservicio_codigo='{RESIDENCIAL}' AND claseservicio_estrato='{estrato}'"
        what = f" estrato {estrato}"
    elif clase is not None:
        where += f" AND claseservicio_codigo='{CLASES[clase.strip().lower()]}'"
        what = f" clase {clase}"
    rows, fetched = await _list(client, {"$select": SELECT, "$where": where, "$limit": 200})
    cu, consistent = consistent_cu(rows)
    if cu is None:
        raise SourceUnavailable(
            client.config.name,
            f"no CU published for {name} {format_period(year, month)} nivel {nivel_tension} "
            f"({modalidad}){what}",
        )
    comps = components(rows)
    warnings: list[str] = []
    if not consistent:
        warnings.append(
            "Las filas del mismo mercado/periodo reportan CU distintos; se usa el primero. "
            "Verifique el CU con la factura."
        )
    behind = months_behind(year, month, now)
    if behind > STALE_MONTHS:
        warnings.append(
            f"El ultimo periodo publicado de CHEC es {format_period(year, month)}, "
            f"{behind} meses atras (mas de {STALE_MONTHS}); las tarifas pueden haber cambiado."
        )
    return ChecSnapshot(
        mercado=name,
        mercado_codigo=MERCADOS[name],
        nivel_tension=nivel_tension,
        modalidad=modalidad,
        anio=year,
        mes=month,
        cu_cop_kwh=cu,
        cv_cop_kwh=comps["c"],
        componentes=comps,
        rows=rows,
        cu_consistent=consistent,
        selected_period=anio is not None,
        months_behind=behind,
        fetched=fetched,
        warnings=warnings,
    )
