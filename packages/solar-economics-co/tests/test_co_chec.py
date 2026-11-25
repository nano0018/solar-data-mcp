"""get_tarifa_chec / latest_chec: pure helpers, fixture replay and scripted edge cases."""

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from solar_mcp_core.config import DATOS_GOV_CO, SourceConfig
from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co import chec
from solar_mcp_economics_co.tools.get_tarifa_chec import get_tarifa_chec

from conftest import assert_envelope, build_client

ClientFor = Callable[[SourceConfig], SolarHttpClient]
TODAY = date(2026, 11, 25)


def valid_kwargs(**override: Any) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "mercado": "CHEC",
        "nivel_tension": 1,
        "propiedad": None,
        "anio": None,
        "mes": None,
        "estrato": None,
        "clase": None,
    }
    kw.update(override)
    return kw


# ---- pure helpers ---------------------------------------------------------------------------


def test_validate_inputs_ok_and_normalizes_mercado() -> None:
    assert chec.validate_inputs(**valid_kwargs(mercado=" pereira ")) == "PEREIRA"


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"mercado": "BOGOTA"}, "mercado"),
        ({"nivel_tension": 5}, "nivel_tension"),
        ({"nivel_tension": 2, "propiedad": 100}, "propiedad_activos_pct"),
        ({"propiedad": 70}, "propiedad_activos_pct"),
        ({"anio": 2026}, "anio/mes"),
        ({"anio": 1990, "mes": 1}, "anio"),
        ({"anio": 2026, "mes": 13}, "mes"),
        ({"estrato": 7}, "estrato"),
        ({"clase": "xx"}, "clase"),
        ({"estrato": 4, "clase": "comercial"}, "estrato/clase"),
    ],
)
def test_validate_inputs_rejects(override: dict[str, Any], field: str) -> None:
    with pytest.raises(BadInput) as excinfo:
        chec.validate_inputs(**valid_kwargs(**override))
    assert excinfo.value.field == field


def test_modalidad_and_periods_sorted_numerically() -> None:
    assert chec.modalidad_for(1, None) == "100% OR"
    assert chec.modalidad_for(1, 50) == "50% OR"
    assert chec.modalidad_for(3, None) == "0% OR"
    rows = [
        {"costounitariotarifa_ano": "2026", "costounitariotarifa_mes": "10"},
        {"costounitariotarifa_ano": "2026", "costounitariotarifa_mes": "9"},
        {"costounitariotarifa_ano": "2008", "costounitariotarifa_mes": "2"},
        {"costounitariotarifa_ano": "bad", "costounitariotarifa_mes": "2"},
        {},
    ]
    assert chec.parse_periods(rows) == [(2008, 2), (2026, 9), (2026, 10)]


def test_consistent_cu_components_and_rows() -> None:
    assert chec.consistent_cu([]) == (None, True)
    assert chec.consistent_cu([{"costounitariotarifa_cu": None}]) == (None, True)
    ok = [{"costounitariotarifa_cu": "900.0"}, {"costounitariotarifa_cu": "900.001"}]
    assert chec.consistent_cu(ok) == (900.0, True)
    assert chec.consistent_cu([*ok, {"costounitariotarifa_cu": "950"}])[1] is False
    rows: list[dict[str, Any]] = [
        {"costounitariotarifa_generacion": None, "costounitariotarifa_rangoconsumo": "2"},
        {"costounitariotarifa_generacion": "300", "costounitariotarifa_rangoconsumo": "1"},
    ]
    assert chec.components(rows)["g"] == 300.0
    assert chec.components(rows)["t"] is None
    assert chec.tarifa_row(rows, "1") is rows[1]
    assert chec.tarifa_row(rows, "9") is None


# ---- fixture replay -------------------------------------------------------------------------


@pytest.mark.anyio
async def test_chec_default_latest_estrato_4(client_for: ClientFor) -> None:
    result = await get_tarifa_chec(client_for(DATOS_GOV_CO), estrato=4, today=TODAY)
    assert_envelope(result)
    d = result.data
    assert d["mercado"] == "CHEC"
    assert d["mercado_codigo"] == "1234"
    assert d["periodo"] == "2026-10"
    assert d["cu_cop_kwh"] == pytest.approx(951.8601)
    assert d["cv_cop_kwh"] == pytest.approx(121.9034)
    assert set(d["componentes"]) == {"g", "t", "d", "c", "pr", "r"}
    assert d["tarifa_cop_kwh"] == pytest.approx(951.8601)
    assert d["factor_subsidio_contribucion"] == 0.0
    assert "tarifa_sobre_subsistencia_cop_kwh" not in d
    assert any(a.startswith("mercado not provided") for a in result.assumptions)
    assert any(a.startswith("nivel_tension not provided") for a in result.assumptions)
    assert any(a.startswith("anio/mes not provided") for a in result.assumptions)
    assert not result.warnings


@pytest.mark.anyio
async def test_chec_estrato_2_subsidy_and_subsistence(client_for: ClientFor) -> None:
    result = await get_tarifa_chec(client_for(DATOS_GOV_CO), estrato=2, today=TODAY)
    d = result.data
    assert d["factor_subsidio_contribucion"] < 0
    expected = d["cu_cop_kwh"] * (1 + d["factor_subsidio_contribucion"])
    assert d["tarifa_cop_kwh"] == pytest.approx(expected, rel=1e-3)
    assert d["tarifa_sobre_subsistencia_cop_kwh"] == pytest.approx(d["cu_cop_kwh"])
    assert any("subsistencia" in w for w in result.warnings)


@pytest.mark.anyio
async def test_chec_clase_comercial_pereira_explicit_period(client_for: ClientFor) -> None:
    result = await get_tarifa_chec(
        client_for(DATOS_GOV_CO),
        mercado="pereira",
        nivel_tension=1,
        propiedad_activos_pct=100,
        anio=2026,
        mes=9,
        clase="Comercial",
        today=TODAY,
    )
    d = result.data
    assert (d["mercado"], d["mercado_codigo"], d["periodo"]) == ("PEREIRA", "1218", "2026-09")
    assert d["clase"] == "comercial"
    assert d["factor_subsidio_contribucion"] == pytest.approx(0.2)
    assert d["tarifa_cop_kwh"] == pytest.approx(d["cu_cop_kwh"] * 1.2, rel=1e-3)
    assert not any(a.startswith("anio/mes not provided") for a in result.assumptions)


@pytest.mark.anyio
async def test_chec_nivel_3_without_class(client_for: ClientFor) -> None:
    result = await get_tarifa_chec(client_for(DATOS_GOV_CO), nivel_tension=3, today=TODAY)
    assert result.data["nivel_tension"] == 3
    assert "tarifa_cop_kwh" not in result.data
    assert not any(a.startswith("propiedad_activos_pct") for a in result.assumptions)


@pytest.mark.anyio
async def test_chec_period_not_available(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await get_tarifa_chec(client_for(DATOS_GOV_CO), anio=2030, mes=1, today=TODAY)
    assert excinfo.value.field == "anio/mes"
    assert "2026-10" in excinfo.value.allowed


@pytest.mark.anyio
async def test_chec_stale_warning(client_for: ClientFor) -> None:
    result = await get_tarifa_chec(client_for(DATOS_GOV_CO), today=date(2027, 3, 1))
    assert any("meses atras" in w for w in result.warnings)


@pytest.mark.anyio
async def test_latest_chec_is_reusable(client_for: ClientFor) -> None:
    snap = await chec.latest_chec(client_for(DATOS_GOV_CO), today=TODAY)
    assert snap.periodo == "2026-10"
    assert snap.cu_consistent
    assert snap.months_behind == 1


@pytest.mark.anyio
async def test_chec_validates_before_http(tmp_path: Path) -> None:
    class Boom(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise AssertionError("HTTP made before validation")

    client = build_client(DATOS_GOV_CO, Boom(), tmp_path)
    with pytest.raises(BadInput):
        await get_tarifa_chec(client, estrato=9)


# ---- scripted edge cases ---------------------------------------------------------------------


def _json(body: Any) -> httpx.Response:
    return httpx.Response(200, json=body)


PERIOD = [{"costounitariotarifa_ano": "2026", "costounitariotarifa_mes": "10"}]


@pytest.mark.anyio
async def test_inconsistent_cu_warns(tmp_path: Path) -> None:
    rows = [
        {"costounitariotarifa_cu": "900", "costounitariotarifa_comercializacion": None},
        {"costounitariotarifa_cu": "950", "costounitariotarifa_comercializacion": "30"},
    ]
    client = build_client(DATOS_GOV_CO, [_json(PERIOD), _json(rows)], tmp_path)
    result = await get_tarifa_chec(client, today=TODAY)
    assert result.data["cu_cop_kwh"] == 900.0
    assert result.data["cv_cop_kwh"] == 30.0  # first non-null across rows
    assert any("CU distintos" in w for w in result.warnings)


@pytest.mark.anyio
async def test_missing_cu_and_empty_periods_raise(tmp_path: Path) -> None:
    client = build_client(
        DATOS_GOV_CO, [_json(PERIOD), _json([{"costounitariotarifa_cu": None}])], tmp_path
    )
    with pytest.raises(SourceUnavailable, match="no CU published"):
        await get_tarifa_chec(client, estrato=4, today=TODAY)
    (tmp_path / "b").mkdir()
    client = build_client(DATOS_GOV_CO, [_json([])], tmp_path / "b")
    with pytest.raises(SourceUnavailable, match="no CHEC tariff rows"):
        await get_tarifa_chec(client, today=TODAY)
    (tmp_path / "c").mkdir()
    client = build_client(DATOS_GOV_CO, [_json({"error": "x"})], tmp_path / "c")
    with pytest.raises(SourceUnavailable, match="unexpected response"):
        await get_tarifa_chec(client, today=TODAY)


@pytest.mark.anyio
async def test_estrato_without_published_tariff_warns(tmp_path: Path) -> None:
    rows = [{"costounitariotarifa_cu": "900", "costounitariotarifa_rangoconsumo": "2"}]
    client = build_client(DATOS_GOV_CO, [_json(PERIOD), _json(rows)], tmp_path)
    result = await get_tarifa_chec(client, estrato=1, today=TODAY)
    assert result.data["tarifa_cop_kwh"] is None
    assert any("Sin tarifa publicada" in w for w in result.warnings)


@pytest.mark.anyio
async def test_clase_without_row_values_warns(tmp_path: Path) -> None:
    rows = [{"costounitariotarifa_cu": "900"}]
    client = build_client(DATOS_GOV_CO, [_json(PERIOD), _json(rows)], tmp_path)
    result = await get_tarifa_chec(client, clase="oficial", today=TODAY)
    assert result.data["tarifa_cop_kwh"] is None
    assert any("clase oficial" in w for w in result.warnings)
