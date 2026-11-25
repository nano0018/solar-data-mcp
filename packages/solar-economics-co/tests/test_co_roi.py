"""estimate_roi_co: pure cash flow, fixture-replay tool tests, validation."""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from solar_mcp_core.config import NREL, SIMEM, SourceConfig
from solar_mcp_core.errors import BadInput
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co import finanzas
from solar_mcp_economics_co.tools.estimate_roi_co import build_cash_flow, estimate_roi_co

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


def _kwargs(overrides: dict[str, Any]) -> dict[str, Any]:
    merged = {**BOGOTA, "costo_instalacion_cop": 15_000_000, **overrides}
    return {k: v for k, v in merged.items() if v is not None}


async def run(client_for: ClientFor, **overrides: Any) -> Any:
    return await estimate_roi_co(
        client_for(NREL), client_for(SIMEM), today=TODAY, **_kwargs(overrides)
    )


def test_build_cash_flow_hand_computed() -> None:
    cf = build_cash_flow(
        capex=1000,
        ahorro_y1=200,
        generacion_y1=100,
        escalacion_pct=10,
        degradacion_pct=50,
        om_pct_capex=1,
        tarifa_renta_pct=40,
        anos_deduccion=2,
    )
    assert len(cf.flows) == 26
    assert cf.flows[0] == -1000
    assert cf.flows[1] == pytest.approx(200 - 10 + 100)  # renta 0.5*1000*0.4/2 = 100
    assert cf.flows[2] == pytest.approx(200 * 0.5 * 1.1 - 10 * 1.1 + 100)
    assert cf.flows[3] == pytest.approx(200 * 0.25 * 1.21 - 10 * 1.21)
    assert cf.energy[3] == pytest.approx(25)
    assert cf.beneficio_renta_total == pytest.approx(200)


def test_build_cash_flow_no_renta() -> None:
    cf = build_cash_flow(
        capex=1000,
        ahorro_y1=200,
        generacion_y1=100,
        escalacion_pct=0,
        degradacion_pct=0,
        om_pct_capex=0,
        tarifa_renta_pct=None,
        anos_deduccion=1,
    )
    assert cf.beneficio_renta_total == 0
    assert sum(cf.flows) == pytest.approx(-1000 + 25 * 200)


@pytest.mark.anyio
async def test_hand_check_mc(client_for: ClientFor) -> None:
    result = await run(client_for)
    assert_envelope(result)
    d = result.data
    ahorro = d["balance_anual"]["ahorro_cop"]
    flujo = d["flujo"]
    assert len(flujo) == 26 and flujo[0]["anio"] == 0
    assert flujo[0]["flujo_neto_cop"] == -15_000_000
    assert flujo[1]["flujo_neto_cop"] == pytest.approx(ahorro - 0.01 * 15e6, abs=0.01)
    flows = [r["flujo_neto_cop"] for r in flujo]
    assert d["vpn_cop"] == pytest.approx(finanzas.npv(12.0, flows), abs=1)
    assert d["capex_cop"] == 15_000_000
    assert d["beneficio_renta_total_cop"] == 0
    assert d["ahorro_anio1_cop"] == pytest.approx(ahorro)
    assert d["cu_cop_kwh"] == 900.0
    assert {e["component"] for e in d["audit_trail"]} == {
        "production",
        "precio_tipo2",
        "tarifa_cu_cv",
        "costo_instalacion",
    }
    assert any(a.startswith("balance: sector not provided") for a in result.assumptions)
    assert any("escalacion_tarifa_pct not provided" in a for a in result.assumptions)
    assert any("NOT applied" in a for a in result.assumptions)
    assert any("Estimación de pre-factibilidad, no es una cotización" in w for w in result.warnings)
    assert result.units["vpn_cop"] == "COP" and result.units["payback_anos"] == "years"
    assert len(d["incentivos"]) == 4


@pytest.mark.anyio
async def test_renta_1_and_5_years(client_for: ClientFor) -> None:
    base = await run(client_for)
    r1 = await run(client_for, tarifa_renta_pct=35)
    r5 = await run(client_for, tarifa_renta_pct=35, anos_deduccion=5)
    total = 0.5 * 15e6 * 0.35
    for r in (r1, r5):
        assert r.data["beneficio_renta_total_cop"] == pytest.approx(total)
        assert any("tope anual del 50%" in w for w in r.warnings)
        assert any("Ley 2277" in w for w in r.warnings)
        assert r.data["vpn_cop"] > base.data["vpn_cop"]
    assert r1.data["flujo"][1]["beneficio_renta_cop"] == pytest.approx(total)
    assert r5.data["flujo"][5]["beneficio_renta_cop"] == pytest.approx(total / 5)
    assert r5.data["flujo"][6]["beneficio_renta_cop"] == 0
    assert any("anos_deduccion not provided" in a for a in r1.assumptions)
    assert not any("anos_deduccion not provided" in a for a in r5.assumptions)
    assert r1.data["vpn_cop"] > r5.data["vpn_cop"]  # earlier benefit is worth more


@pytest.mark.anyio
async def test_cost_per_wp(client_for: ClientFor) -> None:
    result = await run(client_for, costo_instalacion_cop=None, costo_cop_por_wp=3000)
    assert result.data["capex_cop"] == pytest.approx(3000 * 5 * 1000)
    assert any("costo_cop_por_wp" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_bolsa_valuation(client_for: ClientFor) -> None:
    result = await run(client_for, valoracion_tipo2="bolsa")
    assert result.data["balance_anual"]["valoracion_tipo2"] == "bolsa"


@pytest.mark.anyio
async def test_never_recovers(client_for: ClientFor) -> None:
    result = await run(client_for, costo_instalacion_cop=5e9)
    d = result.data
    assert d["payback_anos"] is None and d["tir_pct"] is None
    assert d["payback_descontado_anos"] is None
    assert any("no recupera" in w for w in result.warnings)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"costo_instalacion_cop": None}, "costo_instalacion_cop/costo_cop_por_wp"),
        ({"costo_cop_por_wp": 3000}, "costo_instalacion_cop/costo_cop_por_wp"),
        ({"costo_instalacion_cop": -1}, "costo_instalacion_cop"),
        ({"costo_instalacion_cop": None, "costo_cop_por_wp": -1}, "costo_cop_por_wp"),
        ({"tarifa_renta_pct": 60}, "tarifa_renta_pct"),
        ({"tarifa_renta_pct": 35, "anos_deduccion": 16}, "anos_deduccion"),
        ({"anos_deduccion": 3}, "anos_deduccion"),
        ({"degradacion_pct": 20}, "degradacion_pct"),
    ],
)
async def test_validation_before_http(
    client_for: ClientFor, overrides: dict[str, Any], field: str
) -> None:
    with pytest.raises(BadInput) as exc:
        await estimate_roi_co(
            client_for(NREL), client_for(SIMEM), today=TODAY, **_kwargs(overrides)
        )
    assert field in str(exc.value)
