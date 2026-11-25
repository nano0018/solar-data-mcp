"""Static FNCER incentives table and tool."""

import pytest
from solar_mcp_economics_co.tools.get_incentivos_fncer import get_incentivos_fncer

from conftest import assert_envelope


@pytest.mark.anyio
async def test_table() -> None:
    result = await get_incentivos_fncer()
    assert_envelope(result)
    items = result.data["incentivos"]
    assert len(items) == 4
    assert all(i["requisito"] == "certificado UPME" and i["citation"] for i in items)
    assert items[0]["tratamiento_en_estimate_roi_co"] == "aplicado en el flujo"
    assert "no aplicado en v1" in items[3]["tratamiento_en_estimate_roi_co"]
    assert any("Ley 2277 de 2022" in w for w in result.warnings)
