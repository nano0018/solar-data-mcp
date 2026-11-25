"""get_incentivos_fncer: static table of Ley 1715 / Ley 2099 tax incentives."""

from solar_mcp_core import units
from solar_mcp_core.envelope import SourceRef, ToolResult, utc_now_iso

from solar_mcp_economics_co import incentivos


async def get_incentivos_fncer() -> ToolResult:
    return ToolResult(
        data={"incentivos": incentivos.incentivos()},
        units={
            "incentivos[].nombre": units.LABEL,
            "incentivos[].descripcion": units.LABEL,
            "incentivos[].quien_aplica": units.LABEL,
            "incentivos[].requisito": units.LABEL,
            "incentivos[].citation": units.LABEL,
            "incentivos[].tratamiento_en_estimate_roi_co": units.LABEL,
        },
        source=SourceRef(
            name="Ley 1715 de 2014 / Ley 2099 de 2021 (tabla estatica)",
            url=incentivos.SOURCE_URL,
            retrieved_at=utc_now_iso(),
            license="Normas publicas colombianas; resumen estatico mantenido en este repositorio",
        ),
        assumptions=[f"tabla estatica: {incentivos.CITATION}"],
        warnings=[incentivos.TAX_WARNING],
    )
