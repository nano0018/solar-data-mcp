"""get_tarifa_boletin: CU (mercado NT1) and Cv (comercializacion) from the synced bulletin."""

from typing import Any

from solar_mcp_core import units
from solar_mcp_core.bulk import BulkStore
from solar_mcp_core.envelope import SourceRef, ToolResult
from solar_mcp_core.errors import SourceUnavailable

from solar_mcp_economics_co.boletin_store import (
    DATASET_PREFIX,
    MercadoValues,
    QuarterValue,
    boletin_lookup,
)
from solar_mcp_economics_co.tools.sync_boletin_tarifario import LICENSE_NOTE, SOURCE_URL


def _qv(value: QuarterValue | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {"periodo": value.periodo, "mes": value.mes, "cop_kwh": value.valor}


def _item(m: MercadoValues) -> dict[str, Any]:
    return {
        "mercado": m.mercado,
        "cv_cop_kwh": m.cv.valor if m.cv else None,
        "cv_previo": _qv(m.cv_previo),
        "cu_cop_kwh": m.cu.valor if m.cu else None,
        "cu_previo": _qv(m.cu_previo),
        "add": m.add,
        "mercado_tabla_13": m.mercado_cu,
    }


async def get_tarifa_boletin(
    store: BulkStore | None,
    *,
    comercializador: str | None = None,
    id_empresa: str | None = None,
    mercado: str | None = None,
    trimestre: str | None = None,
) -> ToolResult:
    if store is None:
        raise SourceUnavailable("bulk store", "no BulkStore configured")
    found = boletin_lookup(
        store,
        comercializador=comercializador,
        id_empresa=id_empresa,
        mercado=mercado,
        trimestre=trimestre,
    )
    info = found["info"]
    values: list[MercadoValues] = found["mercados"]
    com = found["comercializador"]
    cu_names: list[str] = found["cu_mercados_disponibles"]
    assumptions: list[str] = []
    warnings: list[str] = []
    if found["boletin_defaulted"]:
        assumptions.append(
            f"trimestre not provided; used the latest synced bulletin: {info.boletin}"
        )
    assumptions.append(
        "cu_cop_kwh = Tabla 13 average CU of the mercado at nivel de tension 1 for ALL its "
        "operadores de red (OR-ADD-mercado); it is NOT specific to the comercializador"
    )
    assumptions.append(
        "cv_cop_kwh = component C (comercializacion) of that comercializador in that mercado "
        "(Tablas 34-37, quarterly average of the SUI T7 format)"
    )
    data: dict[str, Any] = {
        "periodo": info.boletin,
        "mes_representativo": info.mes_representativo,
        "periodo_previo": info.anterior,
        "mes_representativo_previo": info.mes_anterior,
        "boletin_archivo": info.file_name,
        "boletin_sha256": info.sha256,
        "boletin_cargado": info.loaded_at,
    }
    unit_map: dict[str, str] = {
        "periodo": units.LABEL,
        "mes_representativo": units.ISO_DATE,
        "periodo_previo": units.LABEL,
        "mes_representativo_previo": units.ISO_DATE,
        "boletin_archivo": units.LABEL,
        "boletin_sha256": units.LABEL,
        "boletin_cargado": units.ISO_DATE,
        "cu_cop_kwh": units.COP_PER_KWH,
        "cv_cop_kwh": units.COP_PER_KWH,
    }
    if com:
        data["comercializador"] = com
        unit_map["comercializador"] = units.LABEL
    if len(values) == 1:
        item = _item(values[0])
        data.update(
            mercado=item["mercado"],
            add=item["add"],
            cv_cop_kwh=item["cv_cop_kwh"],
            cv_previo=item["cv_previo"],
            cu_cop_kwh=item["cu_cop_kwh"],
            cu_previo=item["cu_previo"],
            mercado_tabla_13=item["mercado_tabla_13"],
        )
        unit_map.update(mercado=units.LABEL, add=units.LABEL, mercado_tabla_13=units.LABEL)
        unit_map["cv_previo.cop_kwh"] = units.COP_PER_KWH
        unit_map["cu_previo.cop_kwh"] = units.COP_PER_KWH
        if mercado is None and com:
            assumptions.append(
                f"mercado not provided; {item['mercado']} is the only mercado of "
                f"{com['sigla']} in the bulletin"
            )
        if com and item["cv_cop_kwh"] is None:
            warnings.append(
                "Cv not reported for this quarter (0,00 or '-' in the bulletin); cv_cop_kwh is null"
            )
        if values[0].mercado_cu is None:
            warnings.append(
                f"mercado '{item['mercado']}' does not match a Tabla 13 mercado by name "
                "(accent/case-insensitive equality only), so cu_cop_kwh is null; Tabla 13 "
                f"mercados: {cu_names}; retry with mercado=<one of them> if applicable"
            )
        if item["mercado"].casefold() == "todos":
            warnings.append(
                "mercado 'Todos' is the aggregate over all mercados served by this comercializador "
                "puro, not a specific mercado"
            )
    else:
        data["mercados"] = [_item(v) for v in values]
        data["cv_cop_kwh"] = None
        data["cu_cop_kwh"] = None
        for key in ("cv_cop_kwh", "cu_cop_kwh", "cv_previo.cop_kwh", "cu_previo.cop_kwh"):
            unit_map[f"mercados[].{key}"] = units.COP_PER_KWH
        warnings.append(
            "Several mercados and none was requested; no single cv/cu is chosen. Ask the user "
            "which mercado they are in and repeat with mercado=<name> "
            f"({', '.join(v.mercado for v in values)})"
        )
        unmatched = [v.mercado for v in values if v.mercado_cu is None]
        if unmatched:
            warnings.append(
                f"No Tabla 13 CU for mercado(s) {unmatched} (name does not match; "
                f"available: {cu_names})"
            )
    return ToolResult(
        data=data,
        units=unit_map,
        source=SourceRef(
            name=f"Superservicios - Boletin Tarifario Energia Electrica {info.boletin} "
            f"({DATASET_PREFIX}{info.boletin}, local sync of {info.file_name})",
            url=SOURCE_URL,
            retrieved_at=info.loaded_at,
            license=LICENSE_NOTE,
        ),
        assumptions=assumptions,
        warnings=warnings,
    )
