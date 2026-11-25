"""get_precio_bolsa: precio de bolsa horario (XM SiMEM dataset EC6945)."""

from datetime import date
from typing import Any

from pydantic import ValidationError
from solar_mcp_core import units
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.errors import SourceUnavailable
from solar_mcp_core.http import SolarHttpClient, freshness_warnings, source_ref

from solar_mcp_economics_co import api
from solar_mcp_economics_co.models import (
    DEFAULT_VARIABLE,
    MAX_HOURLY_CHUNK_DAYS,
    PrecioBolsaQuery,
    pick_final_versions,
    to_bad_input,
)


async def get_precio_bolsa(
    client: SolarHttpClient,
    *,
    start_date: str,
    end_date: str | None = None,
    variable: str | None = None,
) -> ToolResult:
    assumptions: list[str] = []
    if variable is None:
        variable = DEFAULT_VARIABLE
        assumptions.append(f"variable not provided; defaulted to {DEFAULT_VARIABLE} (national)")
    if end_date is None:
        end_date = start_date
        assumptions.append("end_date not provided; defaulted to start_date (a single day)")
    raw = {"start_date": start_date, "end_date": end_date, "variable": variable}
    try:
        query = PrecioBolsaQuery.model_validate(raw)
    except ValidationError as exc:
        raise to_bad_input(exc, raw) from exc

    result = await api.fetch_dataset(
        client,
        dataset_id=api.DATASET_PRECIO_BOLSA,
        start=query.start_date,
        end=query.end_date,
        max_chunk_days=MAX_HOURLY_CHUNK_DAYS,
    )
    chosen = pick_final_versions([r for r in result.records if r.CodigoVariable == variable])
    if not chosen:
        raise SourceUnavailable(
            client.config.name,
            f"no {variable} records between {query.start_date} and {query.end_date}",
        )

    rows = sorted(chosen.values(), key=lambda r: r.timestamp or "")
    series = [
        {"fecha_hora": r.timestamp, "valor_cop_kwh": r.Valor, "version": r.Version} for r in rows
    ]
    values = [r.Valor for r in rows]
    versions = sorted({r.Version for r in rows})
    data: dict[str, Any] = {
        "variable": variable,
        "start_date": query.start_date.isoformat(),
        "end_date": query.end_date.isoformat(),
        "promedio_cop_kwh": round(sum(values) / len(values), 4),
        "minimo_cop_kwh": min(values),
        "maximo_cop_kwh": max(values),
        "n_horas": len(values),
        "serie": series,
    }
    warnings = list(freshness_warnings(result.fetched))
    if result.any_stale and not warnings:
        warnings.append("Part of the series was served from an expired cache entry.")
    if len(versions) > 1:
        warnings.append(
            f"Mixed settlement versions in one result ({', '.join(versions)}): recent hours "
            "usually carry a preliminary version that XM may revise."
        )
    if query.end_date >= date.today():
        warnings.append("End date is today: the day's hours may be incomplete or unpublished.")
    return ToolResult(
        data=data,
        units={
            "variable": units.LABEL,
            "start_date": units.ISO_DATE,
            "end_date": units.ISO_DATE,
            "promedio_cop_kwh": units.COP_PER_KWH,
            "minimo_cop_kwh": units.COP_PER_KWH,
            "maximo_cop_kwh": units.COP_PER_KWH,
            "n_horas": units.COUNT,
            "serie[].fecha_hora": units.ISO_DATE,
            "serie[].valor_cop_kwh": units.COP_PER_KWH,
            "serie[].version": units.LABEL,
        },
        source=source_ref(f"XM SiMEM — {result.name}", result.fetched, client.config.license_note),
        assumptions=[
            *assumptions,
            "per hour, the most final settlement version available is kept "
            "(precedence TXF > TXR > TX3 > TX2 > TX1); version used per hour is in "
            f"serie[].version (versions present: {', '.join(versions)})",
        ],
        warnings=warnings,
    )
