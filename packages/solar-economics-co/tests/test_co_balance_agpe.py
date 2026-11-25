"""estimate_balance_agpe: fixture-replay tool tests and validation (no live HTTP)."""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from solar_mcp_core.config import NREL, SIMEM, SourceConfig
from solar_mcp_core.errors import BadInput
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co.tools.estimate_balance_agpe import estimate_balance_agpe

from conftest import assert_envelope

ClientFor = Callable[[SourceConfig], SolarHttpClient]
TODAY = date(2026, 11, 25)
BOGOTA: dict[str, Any] = {
    "lat": 4.71,
    "lon": -74.07,
    "system_capacity_kw": 5.0,
    "annual_consumption_kwh": 3600.0,
    "cu_cop_kwh": 900.0,
    "cv_cop_kwh": 90.0,
}


async def run(client_for: ClientFor, **overrides: Any) -> Any:
    kwargs = {**BOGOTA, **overrides}
    return await estimate_balance_agpe(client_for(NREL), client_for(SIMEM), today=TODAY, **kwargs)


def check_common(result: Any) -> None:
    assert_envelope(result)
    data = result.data
    assert [r["mes"] for r in data["mensual"]] == list(range(1, 13))
    anual = data["anual"]
    assert anual["consumo_kwh"] == pytest.approx(3600)
    assert anual["ahorro_cop"] == pytest.approx(
        sum(r["ahorro_cop"] for r in data["mensual"]), abs=1
    )
    assert 0 < anual["pct_autoconsumo_real"] <= 100
    assert anual["pct_cobertura"] == pytest.approx(100 * anual["generacion_kwh"] / 3600, abs=0.01)
    assert {e["component"] for e in data["audit_trail"]} == {
        "production",
        "precio_tipo2",
        "tarifa_cu_cv",
    }
    assert any("Estimación de pre-factibilidad" in w for w in result.warnings)
    assert any("CREG 101 072" in w for w in result.warnings)
    assert any(a.startswith("production:") for a in result.assumptions)
    assert result.units["mensual[].ahorro_cop"] == "COP"
    assert result.units["anual.precio_tipo2_cop_kwh"] == "COP/kWh"


@pytest.mark.anyio
async def test_mc_default(client_for: ClientFor) -> None:
    result = await run(client_for)
    check_common(result)
    anual = result.data["anual"]
    assert anual["valoracion_tipo2"] == "mc"
    assert anual["precio_tipo2_cop_kwh"] > 0
    assert any("valoracion_tipo2 not provided" in a for a in result.assumptions)
    assert any("MC (SiMEM A8F4C0)" in a for a in result.assumptions)
    assert any("sector not provided" in a for a in result.assumptions)
    assert any("screening heuristic" in a and "35%" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_bolsa_mode(client_for: ClientFor) -> None:
    result = await run(client_for, valoracion_tipo2="bolsa")
    check_common(result)
    assert result.data["anual"]["valoracion_tipo2"] == "bolsa"
    assert any("daytime proxy" in a for a in result.assumptions)
    assert not any("valoracion_tipo2 not provided" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_user_price_skips_simem(client_for: ClientFor) -> None:
    result = await run(client_for, precio_tipo2_cop_kwh=250.0, autoconsumo_pct=50.0)
    assert result.data["anual"]["valoracion_tipo2"] == "usuario"
    assert result.data["anual"]["precio_tipo2_cop_kwh"] == 250.0
    sources = {e["component"]: e["source"] for e in result.data["audit_trail"]}
    assert sources["precio_tipo2"] == "user-provided"
    assert not any("screening heuristic" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_monthly_consumption_and_oversize_warning(client_for: ClientFor) -> None:
    result = await run(
        client_for,
        annual_consumption_kwh=None,
        monthly_consumption_kwh=[100.0] * 12,
        precio_tipo2_cop_kwh=250.0,
        sector="comercial",
    )
    assert not any("spread evenly" in a for a in result.assumptions)
    assert any("70%" in a for a in result.assumptions)
    assert any("exceeds annual consumption" in w for w in result.warnings)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"system_capacity_kw": 150.0}, "system_capacity_kw"),
        ({"system_capacity_kw": 0.01}, "system_capacity_kw"),
        ({"annual_consumption_kwh": None}, "annual_consumption_kwh"),
        ({"monthly_consumption_kwh": [1.0] * 12}, "annual_consumption_kwh"),
        ({"annual_consumption_kwh": 0.0}, "annual_consumption_kwh"),
        ({"annual_consumption_kwh": None, "monthly_consumption_kwh": [1.0] * 5}, "monthly"),
        ({"annual_consumption_kwh": None, "monthly_consumption_kwh": [0.0] * 12}, "monthly"),
        ({"cu_cop_kwh": 0.0}, "cu_cop_kwh"),
        ({"cv_cop_kwh": 900.0}, "cv_cop_kwh"),
        ({"cv_cop_kwh": -1.0}, "cv_cop_kwh"),
        ({"autoconsumo_pct": 101.0}, "autoconsumo_pct"),
        ({"sector": "industrial"}, "sector"),
        ({"valoracion_tipo2": "spot"}, "valoracion_tipo2"),
        ({"precio_tipo2_cop_kwh": -5.0}, "precio_tipo2_cop_kwh"),
    ],
)
async def test_validation_before_http(
    client_for: ClientFor, overrides: dict[str, Any], field: str
) -> None:
    # An unrecorded request would raise AssertionError, so BadInput proves no HTTP happened.
    with pytest.raises(BadInput) as exc:
        await run(client_for, **overrides)
    assert field in str(exc.value)


@pytest.mark.anyio
async def test_over_100kw_message(client_for: ClientFor) -> None:
    with pytest.raises(BadInput, match="not implemented in v1"):
        await run(client_for, system_capacity_kw=101.0)
