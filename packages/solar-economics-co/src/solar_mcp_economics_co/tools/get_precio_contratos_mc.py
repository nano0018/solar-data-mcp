"""get_precio_contratos_mc: costo promedio ponderado en contratos de largo plazo MC (SiMEM)."""

from typing import Any

from pydantic import ValidationError
from solar_mcp_core import units
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.errors import SourceUnavailable
from solar_mcp_core.http import SolarHttpClient, freshness_warnings, source_ref

from solar_mcp_economics_co import api
from solar_mcp_economics_co.models import (
    MAX_MONTHLY_CHUNK_DAYS,
    PrecioContratosQuery,
    pick_final_versions,
    to_bad_input,
)

CREG_WARNING = (
    "This MC price is the reference used by CREG 101 072 de 2025 for AGPE excedentes above the "
    "energy credit; a transition period applies, so check the resolution before applying it to a "
    "specific installation."
)


async def get_precio_contratos_mc(
    client: SolarHttpClient,
    *,
    start_month: str,
    end_month: str | None = None,
) -> ToolResult:
    assumptions: list[str] = []
    if end_month is None:
        end_month = start_month
        assumptions.append("end_month not provided; defaulted to start_month (a single month)")
    raw = {"start_month": start_month, "end_month": end_month}
    try:
        query = PrecioContratosQuery.model_validate(raw)
    except ValidationError as exc:
        raise to_bad_input(exc, raw) from exc

    result = await api.fetch_dataset(
        client,
        dataset_id=api.DATASET_CONTRATOS_MC,
        start=query.start_date,
        end=query.end_date,
        max_chunk_days=MAX_MONTHLY_CHUNK_DAYS,
    )
    chosen = pick_final_versions(result.records)
    if not chosen:
        raise SourceUnavailable(
            client.config.name, f"no MC contract price records for {start_month}..{end_month}"
        )

    rows = sorted(chosen.values(), key=lambda r: r.timestamp or "")
    series = [
        {"mes": (r.timestamp or "")[:7], "valor_cop_kwh": r.Valor, "version": r.Version}
        for r in rows
    ]
    values = [r.Valor for r in rows]
    versions = sorted({r.Version for r in rows})
    data: dict[str, Any] = {
        "start_month": start_month,
        "end_month": end_month,
        "ultimo_mes": series[-1]["mes"],
        "ultimo_valor_cop_kwh": values[-1],
        "promedio_cop_kwh": round(sum(values) / len(values), 4),
        "n_meses": len(values),
        "serie": series,
    }
    warnings = list(freshness_warnings(result.fetched))
    if result.any_stale and not warnings:
        warnings.append("Part of the series was served from an expired cache entry.")
    if len(versions) > 1:
        warnings.append(
            f"Mixed settlement versions in one result ({', '.join(versions)}): recent months "
            "usually carry a preliminary version that XM may revise."
        )
    warnings.append(CREG_WARNING)
    return ToolResult(
        data=data,
        units={
            "start_month": units.LABEL,
            "end_month": units.LABEL,
            "ultimo_mes": units.LABEL,
            "ultimo_valor_cop_kwh": units.COP_PER_KWH,
            "promedio_cop_kwh": units.COP_PER_KWH,
            "n_meses": units.COUNT,
            "serie[].mes": units.LABEL,
            "serie[].valor_cop_kwh": units.COP_PER_KWH,
            "serie[].version": units.LABEL,
        },
        source=source_ref(f"XM SiMEM — {result.name}", result.fetched, client.config.license_note),
        assumptions=[
            *assumptions,
            "per month, the most final settlement version available is kept "
            "(precedence TXF > TXR > TX3 > TX2 > TX1); version used per month is in "
            f"serie[].version (versions present: {', '.join(versions)})",
        ],
        warnings=warnings,
    )
