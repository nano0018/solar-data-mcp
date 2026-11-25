"""get_tarifa_referencia_sui + SUI fallback in the estimators (fixture replay, no live HTTP)."""

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from solar_mcp_core.config import DATOS_GOV_CO, NREL, SIMEM, SourceConfig
from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co import sui
from solar_mcp_economics_co.tools.estimate_balance_agpe import estimate_balance_agpe
from solar_mcp_economics_co.tools.estimate_roi_co import estimate_roi_co
from solar_mcp_economics_co.tools.get_tarifa_referencia_sui import get_tarifa_referencia_sui

from conftest import assert_envelope

ClientFor = Callable[[SourceConfig], SolarHttpClient]
TODAY = date(2026, 11, 25)
BOGOTA: dict[str, Any] = {
    "lat": 4.71,
    "lon": -74.07,
    "system_capacity_kw": 5.0,
    "annual_consumption_kwh": 3600.0,
}
STALE_PREFIX = "Tarifa de referencia del SUI con datos a 2023-06"


# ---- pure helpers ---------------------------------------------------------------------------

EMPRESAS = [
    {"id_empresa": "597", "empresa": "ENEL COLOMBIA S.A. E.S.P."},
    {"id_empresa": "62071", "empresa": "Enel X Colombia SAS ESP"},
    {"id_empresa": "564", "empresa": "EMPRESAS PÚBLICAS DE MEDELLIN E.S.P."},
    {"id_empresa": "564", "empresa": "EMPRESAS PÚBLICAS DE MEDELLIN E.S.P."},
    {"id_empresa": "", "empresa": "no id"},
]


def test_match_empresas_substring_accent_and_dedupe() -> None:
    assert [i for i, _ in sui.match_empresas("enel", EMPRESAS)] == ["597", "62071"]
    assert [i for i, _ in sui.match_empresas("PUBLICAS de medellin", EMPRESAS)] == ["564"]
    assert sui.match_empresas("zzz", EMPRESAS) == []


def test_match_empresas_exact_name_wins() -> None:
    rows = [
        {"id_empresa": "1", "empresa": "Enel"},
        {"id_empresa": "2", "empresa": "Enel X"},
    ]
    assert sui.match_empresas("enel", rows) == [("1", "Enel")]


def test_period_helpers() -> None:
    assert sui.latest_period([(2023, 6), (2022, 12), (2023, 10)]) == (2023, 10)
    assert sui.format_period(2023, 6) == "2023-06"
    assert sui.months_behind(2023, 6, date(2026, 11, 25)) == 41
    assert sui.months_behind(2023, 6, date(2023, 6, 30)) == 0
    rows = [
        {"car_carg_ano": "2023", "car_carg_periodo": "10"},
        {"car_carg_ano": "2023", "car_carg_periodo": "6"},
        {"car_carg_ano": "x", "car_carg_periodo": "6"},
        {"car_carg_ano": "2023"},
    ]
    assert sui.parse_periods(rows) == [(2023, 6), (2023, 10)]


def test_nt_prop_and_columns() -> None:
    assert sui.nt_prop_for(1, 100) == "1-100"
    assert sui.nt_prop_for(1, 0) == "1-0"
    assert sui.nt_prop_for(3, 100) == "3"
    assert sui.tarifa_columns(1, 100) == ("tarifa_nivel1_100_or", "porcentaje_sub100_or")
    assert sui.tarifa_columns(1, 50) == ("tarifa_nivel1_50_or", "porcentaje_sub50_or")
    assert sui.tarifa_columns(1, 0) == ("tarifa_nivel1_00_or", "porcentaje_sub00_or")
    assert sui.tarifa_columns(2, 100) == ("tarifa_nivel2", None)


def test_num_and_parse_mercados() -> None:
    assert sui.num("12.5") == 12.5
    assert sui.num(None) is None
    assert sui.num("abc") is None
    rows: list[dict[str, Any]] = [
        {"car_t1669_id_mercado": "159", "cuvm": "700", "cvm": "25", "gm": "300"},
        {"car_t1669_id_mercado": "99", "cuvm": "600", "cvm": None},
        {"car_t1669_id_mercado": "159", "cuvm": "1"},
        {"cuvm": "5"},
    ]
    parsed = sui.parse_mercados(rows)
    assert [m["id_mercado"] for m in parsed] == ["99", "159"]
    assert parsed[1]["cu_cop_kwh"] == 700.0
    assert parsed[0]["cv_cop_kwh"] is None
    assert parsed[1]["componentes"]["gm"] == 300.0


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"comercializador": "  "}, "comercializador"),
        ({"nivel_tension": 5}, "nivel_tension"),
        ({"id_mercado": "abc"}, "id_mercado"),
        ({"estrato": 0}, "estrato"),
        ({"estrato": 11}, "estrato"),
        ({"anio": 2023}, "anio/periodo"),
        ({"anio": 1990, "periodo": 1}, "anio"),
        ({"anio": 2023, "periodo": 13}, "periodo"),
        ({"propiedad": 100, "nivel_tension": 2}, "propiedad_activos_pct"),
        ({"propiedad": 70}, "propiedad_activos_pct"),
    ],
)
def test_validate_inputs_rejects(overrides: dict[str, Any], field: str) -> None:
    kwargs: dict[str, Any] = {
        "comercializador": "enel",
        "nivel_tension": 1,
        "id_mercado": None,
        "estrato": None,
        "anio": None,
        "periodo": None,
        "propiedad": None,
        **overrides,
    }
    with pytest.raises(BadInput) as excinfo:
        sui.validate_inputs(**kwargs)
    assert excinfo.value.field == field


# ---- get_tarifa_referencia_sui (replay) ------------------------------------------------------


async def tarifa(client_for: ClientFor, **kwargs: Any) -> Any:
    return await get_tarifa_referencia_sui(client_for(DATOS_GOV_CO), today=TODAY, **kwargs)


@pytest.mark.anyio
async def test_single_mercado(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="enel colombia")
    assert_envelope(result)
    data = result.data
    assert data["empresa"].startswith("ENEL COLOMBIA")
    assert data["id_empresa"] == "597"
    assert data["periodo"] == "2023-06"
    assert data["nivel_tension"] == 1
    assert 300 < data["cu_cop_kwh"] < 2000
    assert 0 < data["cv_cop_kwh"] < data["cu_cop_kwh"]
    assert set(data["componentes"]) == {"gm", "tm", "dnm", "prnm", "rm", "cvm"}
    assert data["componentes"]["cvm"] == data["cv_cop_kwh"]
    assert "mercados" not in data
    assert result.units["cu_cop_kwh"] == "COP/kWh"
    assert any(w.startswith(STALE_PREFIX) for w in result.warnings)
    assert any("meses de antigüedad" in w for w in result.warnings)
    assert any("nivel_tension not provided" in a for a in result.assumptions)
    assert any("propiedad_activos_pct not provided" in a for a in result.assumptions)
    assert any("latest period" in a for a in result.assumptions)
    assert any("carg_horar 4" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_not_stale_when_today_is_close(client_for: ClientFor) -> None:
    result = await get_tarifa_referencia_sui(
        client_for(DATOS_GOV_CO), comercializador="enel colombia", today=date(2023, 9, 1)
    )
    assert not any("meses de antigüedad" in w for w in result.warnings)
    assert any(w.startswith(STALE_PREFIX) for w in result.warnings)


@pytest.mark.anyio
async def test_explicit_period_and_unavailable_period(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="enel colombia", anio=2023, periodo=5)
    assert result.data["periodo"] == "2023-05"
    assert not any("latest period" in a for a in result.assumptions)
    with pytest.raises(BadInput) as excinfo:
        await tarifa(client_for, comercializador="enel colombia", anio=2030, periodo=1)
    assert excinfo.value.field == "anio/periodo"


@pytest.mark.anyio
async def test_ambiguous_name_lists_candidates(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await tarifa(client_for, comercializador="enel")
    message = str(excinfo.value)
    assert excinfo.value.field == "comercializador"
    assert "ENEL COLOMBIA" in message
    assert "Enel X Colombia" in message


@pytest.mark.anyio
async def test_no_match(client_for: ClientFor) -> None:
    with pytest.raises(BadInput, match="no match"):
        await tarifa(client_for, comercializador="zzzz inexistente")


@pytest.mark.anyio
async def test_multi_mercado_returns_list_without_guessing(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="vatia")
    assert_envelope(result)
    data = result.data
    assert data["cu_cop_kwh"] is None
    assert data["cv_cop_kwh"] is None
    assert data["id_mercado"] is None
    assert len(data["mercados"]) > 1
    assert all(m["cu_cop_kwh"] for m in data["mercados"])
    assert result.units["mercados[].cu_cop_kwh"] == "COP/kWh"
    assert any("id_mercado" in w and "mercados" in w for w in result.warnings)


@pytest.mark.anyio
async def test_multi_mercado_with_estrato_defers_estrato(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="vatia", estrato=3)
    assert "tarifa_estrato_cop_kwh" not in result.data
    assert any("estrato omitido" in w for w in result.warnings)


@pytest.mark.anyio
async def test_estrato_with_subsidy_and_fixed_charge(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="vatia", id_mercado="158", estrato=3)
    assert_envelope(result)
    data = result.data
    assert data["id_mercado"] == "158"
    assert data["estrato"] == 3
    assert data["tarifa_estrato_cop_kwh"] == pytest.approx(116.79954)
    assert data["porcentaje_subsidio_contribucion"] == pytest.approx(15.0)
    assert data["cargo_fijo_cop_mes"] == pytest.approx(13504.668)
    assert result.units["tarifa_estrato_cop_kwh"] == "COP/kWh"
    assert result.units["porcentaje_subsidio_contribucion"] == "%"
    assert any("subsistencia" in w for w in result.warnings)
    assert any("tarifa_nivel1_100_or" in a for a in result.assumptions)


@pytest.mark.anyio
async def test_estrato_zero_tariff_is_not_used(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="vatia", id_mercado="158", estrato=1)
    assert result.data["tarifa_estrato_cop_kwh"] is None
    assert any("cero" in w for w in result.warnings)


@pytest.mark.anyio
async def test_estrato_non_residential_code_warns(client_for: ClientFor) -> None:
    result = await tarifa(client_for, comercializador="vatia", id_mercado="158", estrato=8)
    assert result.data["tarifa_estrato_cop_kwh"] == pytest.approx(778.6636)
    assert any("no residencial" in w for w in result.warnings)


@pytest.mark.anyio
async def test_unknown_mercado(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await tarifa(client_for, comercializador="vatia", id_mercado="999999")
    assert excinfo.value.field == "id_mercado"


# ---- estimators with SUI fallback ------------------------------------------------------------


async def balance(client_for: ClientFor, **overrides: Any) -> Any:
    return await estimate_balance_agpe(
        client_for(NREL),
        client_for(SIMEM),
        sui_client=client_for(DATOS_GOV_CO),
        today=TODAY,
        **{**BOGOTA, **overrides},
    )


@pytest.mark.anyio
async def test_balance_cu_given_cv_from_sui(client_for: ClientFor) -> None:
    result = await balance(client_for, cu_cop_kwh=900.0, comercializador="enel colombia")
    assert_envelope(result)
    assert result.data["cu_cop_kwh"] == 900.0
    cv = result.data["cv_cop_kwh"]
    assert 0 < cv < 100
    assert any(
        a.startswith("cv_cop_kwh not provided; using SUI reference") and "ENEL COLOMBIA" in a
        for a in result.assumptions
    )
    assert not any(a.startswith("cu_cop_kwh not provided") for a in result.assumptions)
    audit = {e["component"]: e for e in result.data["audit_trail"]}
    assert audit["tarifa_cu"]["source"] == "user-provided"
    assert audit["tarifa_cv"]["source"].startswith("datos.gov.co")
    assert audit["tarifa_cv"]["retrieved_at"] != "n/a"
    assert any(w.startswith(STALE_PREFIX) for w in result.warnings)


@pytest.mark.anyio
async def test_balance_neither_given_uses_sui_for_both(client_for: ClientFor) -> None:
    result = await balance(client_for, comercializador="enel colombia")
    assert_envelope(result)
    assert any(a.startswith("cu_cop_kwh not provided") for a in result.assumptions)
    assert any(a.startswith("cv_cop_kwh not provided") for a in result.assumptions)
    components = {e["component"] for e in result.data["audit_trail"]}
    assert {"tarifa_cu", "tarifa_cv", "production", "precio_tipo2"} <= components
    assert result.data["cv_cop_kwh"] < result.data["cu_cop_kwh"]


@pytest.mark.anyio
async def test_balance_user_values_win_and_comercializador_ignored(client_for: ClientFor) -> None:
    result = await balance(
        client_for, cu_cop_kwh=900.0, cv_cop_kwh=90.0, comercializador="enel colombia"
    )
    assert any("comercializador ignored" in a for a in result.assumptions)
    assert {e["component"] for e in result.data["audit_trail"]} == {
        "production",
        "precio_tipo2",
        "tarifa_cu_cv",
    }


@pytest.mark.anyio
async def test_balance_missing_both_without_comercializador(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await balance(client_for)
    assert "comercializador to use the SUI 2023 reference" in str(excinfo.value)
    with pytest.raises(BadInput):
        await balance(client_for, cu_cop_kwh=900.0)


@pytest.mark.anyio
async def test_balance_ambiguous_mercados_is_bad_input(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await balance(client_for, comercializador="vatia")
    assert excinfo.value.field == "id_mercado"
    assert "158" in str(excinfo.value)


@pytest.mark.anyio
async def test_balance_ambiguous_name_is_bad_input(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await balance(client_for, comercializador="enel")
    assert excinfo.value.field == "comercializador"


@pytest.mark.anyio
async def test_balance_sui_cv_still_validated_against_cu(client_for: ClientFor) -> None:
    with pytest.raises(BadInput) as excinfo:
        await balance(client_for, cu_cop_kwh=10.0, comercializador="enel colombia")
    assert excinfo.value.field == "cv_cop_kwh"


@pytest.mark.anyio
async def test_balance_without_sui_client_fails_clearly(client_for: ClientFor) -> None:
    with pytest.raises(SourceUnavailable):
        await estimate_balance_agpe(
            client_for(NREL),
            client_for(SIMEM),
            today=TODAY,
            comercializador="enel colombia",
            **BOGOTA,
        )


@pytest.mark.anyio
async def test_roi_with_sui_fallback(client_for: ClientFor) -> None:
    result = await estimate_roi_co(
        client_for(NREL),
        client_for(SIMEM),
        sui_client=client_for(DATOS_GOV_CO),
        today=TODAY,
        comercializador="enel colombia",
        cu_cop_kwh=900.0,
        costo_instalacion_cop=15_000_000,
        **BOGOTA,
    )
    assert_envelope(result)
    assert result.data["cu_cop_kwh"] == 900.0
    assert 0 < result.data["cv_cop_kwh"] < 100
    assert any("cv_cop_kwh not provided" in a for a in result.assumptions)
    assert any(STALE_PREFIX in w for w in result.warnings)


@pytest.mark.anyio
async def test_roi_missing_both_without_comercializador(client_for: ClientFor) -> None:
    with pytest.raises(BadInput):
        await estimate_roi_co(
            client_for(NREL),
            client_for(SIMEM),
            sui_client=client_for(DATOS_GOV_CO),
            today=TODAY,
            costo_instalacion_cop=15_000_000,
            **BOGOTA,
        )
