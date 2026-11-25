"""Replay tests for the SiMEM tools against recorded fixtures."""

from collections.abc import Callable

import pytest
from solar_mcp_core.config import SIMEM, SourceConfig
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co.tools.get_precio_bolsa import get_precio_bolsa
from solar_mcp_economics_co.tools.get_precio_contratos_mc import get_precio_contratos_mc

from conftest import assert_envelope

ClientFor = Callable[[SourceConfig], SolarHttpClient]


@pytest.mark.anyio
async def test_precio_bolsa_one_day(client_for: ClientFor) -> None:
    result = await get_precio_bolsa(client_for(SIMEM), start_date="2026-11-20")
    assert_envelope(result)
    data = result.data
    assert data["variable"] == "PB_Nal"
    assert data["n_horas"] == len(data["serie"]) == 24
    assert data["minimo_cop_kwh"] <= data["promedio_cop_kwh"] <= data["maximo_cop_kwh"]
    stamps = [row["fecha_hora"] for row in data["serie"]]
    assert stamps == sorted(stamps)
    assert all(row["version"] == "TX2" for row in data["serie"])  # TX2 beats TX1
    assert any("PB_Nal" in a for a in result.assumptions)
    assert any("end_date" in a for a in result.assumptions)
    assert result.source.name.startswith("XM SiMEM")
    assert result.units["promedio_cop_kwh"] == "COP/kWh"


@pytest.mark.anyio
async def test_precio_bolsa_other_variable_not_defaulted(client_for: ClientFor) -> None:
    result = await get_precio_bolsa(
        client_for(SIMEM), start_date="2026-11-20", end_date="2026-11-20", variable="PB_Int"
    )
    assert result.data["variable"] == "PB_Int"
    assert not any("variable not provided" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_precio_contratos_two_months(client_for: ClientFor) -> None:
    result = await get_precio_contratos_mc(
        client_for(SIMEM), start_month="2026-09", end_month="2026-10"
    )
    assert_envelope(result)
    data = result.data
    assert [row["mes"] for row in data["serie"]] == ["2026-09", "2026-10"]
    assert [row["version"] for row in data["serie"]] == ["TXF", "TXF"]
    assert data["ultimo_mes"] == "2026-10"
    assert data["ultimo_valor_cop_kwh"] == pytest.approx(332.215)
    assert data["promedio_cop_kwh"] == pytest.approx((329.0901 + 332.215) / 2, abs=1e-3)
    assert any("CREG 101 072" in w for w in result.warnings)
