"""Pure helpers for the Superservicios SUI tariff datasets on datos.gov.co (Socrata).

Everything here is HTTP-free so it is unit-testable: empresa matching, period
arithmetic, nivel de tension / propiedad mapping, estrato codes and row parsing.
"""

import re
import unicodedata
from datetime import date
from typing import Any

from solar_mcp_core.errors import BadInput

DATASET_CU = "td8k-vhq9"  # Costo Unitario de Prestacion del Servicio (T7-T8)
DATASET_TARIFAS = "4is2-3nif"  # Tarifas Publicadas Energia (T3-T4)

# carg_horar / cargo_horario 4 = the single all-day charge (00:00-23:59, "monomio"); 1-3 are
# hourly-band charges. Confirmed in the live data: cargo_horario 4 carries 00:00-23:59.
CARGO_UNICO = "4"

PROPIEDAD_VALUES = (0, 50, 100)
DEFAULT_PROPIEDAD = 100
DEFAULT_NIVEL = 1

NIVEL_1_DEFINICION = "nivel 1 = usuarios residenciales y pequeños comerciales en baja tensión"

# Estratos 1-6 are residential. Codes 7-10 are non-residential sectors, but the SUI
# does not document which code is which and the published values do not disambiguate
# them, so they are exposed as raw SUI codes rather than guessed names.
MIN_ESTRATO, MAX_ESTRATO = 1, 10
MAX_CANDIDATES = 10
STALE_MONTHS = 12

_MARKET_RE = re.compile(r"^\d{1,6}$")

Empresa = tuple[str, str]  # (id_empresa, empresa)


def fold(text: str) -> str:
    """Lowercase and strip accents so 'Públicas' matches 'publicas'."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold().strip()


def match_empresas(query: str, rows: list[dict[str, Any]]) -> list[Empresa]:
    """Distinct empresas (by id) whose name contains `query` (case/accent-insensitive).

    An exact name match wins over longer substring matches, so a query equal to one
    full name never reports ambiguity with names that merely contain it.
    """
    needle = fold(query)
    by_id: dict[str, str] = {}
    for row in rows:
        id_empresa, name = str(row.get("id_empresa", "")), str(row.get("empresa", ""))
        if id_empresa and name and needle in fold(name):
            by_id.setdefault(id_empresa, name)
    matches = sorted(by_id.items(), key=lambda kv: fold(kv[1]))
    exact = [m for m in matches if fold(m[1]) == needle]
    return exact if len(exact) == 1 else matches


def latest_period(periods: list[tuple[int, int]]) -> tuple[int, int]:
    return max(periods)


def format_period(anio: int, periodo: int) -> str:
    return f"{anio:04d}-{periodo:02d}"


def months_behind(anio: int, periodo: int, today: date) -> int:
    """Whole months between the period and `today`'s month (0 = same month)."""
    return (today.year - anio) * 12 + (today.month - periodo)


def nt_prop_for(nivel: int, propiedad: int) -> str:
    """td8k-vhq9 nt_prop code: '1-100'/'1-50'/'1-0' for nivel 1, else '2'/'3'/'4'."""
    return f"1-{propiedad}" if nivel == 1 else str(nivel)


def tarifa_columns(nivel: int, propiedad: int) -> tuple[str, str | None]:
    """(tarifa column, porcentaje column) in 4is2-3nif.

    Nivel 1 has one tariff per asset-ownership case (tarifa_nivel1_{100|50|00}_or) with a
    matching subsidy percentage. Levels 2-4 have a single tariff and no subsidy column.
    """
    if nivel == 1:
        suffix = "00" if propiedad == 0 else str(propiedad)
        return f"tarifa_nivel1_{suffix}_or", f"porcentaje_sub{suffix}_or"
    return f"tarifa_nivel{nivel}", None


def validate_inputs(
    *,
    comercializador: str,
    nivel_tension: int,
    id_mercado: str | None,
    estrato: int | None,
    anio: int | None,
    periodo: int | None,
    propiedad: int | None,
) -> None:
    if not comercializador or not comercializador.strip():
        raise BadInput(
            field="comercializador", value=comercializador, allowed="a non-empty company name"
        )
    if nivel_tension not in (1, 2, 3, 4):
        raise BadInput(
            field="nivel_tension",
            value=nivel_tension,
            allowed=f"1 to 4 ({NIVEL_1_DEFINICION})",
        )
    if id_mercado is not None and not _MARKET_RE.match(id_mercado):
        raise BadInput(
            field="id_mercado", value=id_mercado, allowed="a numeric SUI market id (e.g. 158)"
        )
    if estrato is not None and not MIN_ESTRATO <= estrato <= MAX_ESTRATO:
        raise BadInput(
            field="estrato",
            value=estrato,
            allowed=(
                "1 to 6 (residential estratos) or SUI sector codes 7 to 10 "
                "(non-residential; the SUI does not document which code is which sector)"
            ),
        )
    if (anio is None) != (periodo is None):
        raise BadInput(
            field="anio/periodo",
            value=f"{anio}/{periodo}",
            allowed="both anio and periodo, or neither",
        )
    if anio is not None and not 2000 <= anio <= 2100:
        raise BadInput(field="anio", value=anio, allowed="2000 to 2100")
    if periodo is not None and not 1 <= periodo <= 12:
        raise BadInput(field="periodo", value=periodo, allowed="1 to 12 (month)")
    if propiedad is not None:
        if nivel_tension != 1:
            raise BadInput(
                field="propiedad_activos_pct",
                value=propiedad,
                allowed="only applies to nivel_tension 1",
            )
        if propiedad not in PROPIEDAD_VALUES:
            raise BadInput(
                field="propiedad_activos_pct",
                value=propiedad,
                allowed="0, 50 or 100 (% of the network assets owned by the operador de red)",
            )


def num(value: Any) -> float | None:
    """Socrata returns numbers as strings; missing/invalid values become None."""
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def parse_periods(rows: list[dict[str, Any]]) -> list[tuple[int, int]]:
    periods: set[tuple[int, int]] = set()
    for row in rows:
        try:
            periods.add((int(row["car_carg_ano"]), int(row["car_carg_periodo"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(periods)


def parse_mercados(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per distinct mercado (first row wins), sorted by numeric id."""
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        mercado = str(row.get("car_t1669_id_mercado", "")).strip()
        if not mercado or mercado in seen:
            continue
        seen[mercado] = {
            "id_mercado": mercado,
            "cu_cop_kwh": num(row.get("cuvm")),
            "cv_cop_kwh": num(row.get("cvm")),
            "componentes": {k: num(row.get(k)) for k in ("gm", "tm", "dnm", "prnm", "rm", "cvm")},
        }
    return sorted(seen.values(), key=lambda m: (len(m["id_mercado"]), m["id_mercado"]))
