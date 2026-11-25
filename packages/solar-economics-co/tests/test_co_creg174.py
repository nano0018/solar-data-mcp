"""Pure CREG 174 engine tests against hand-computed cases (no HTTP, no mocks)."""

import pytest
from solar_mcp_economics_co import creg174
from solar_mcp_economics_co.creg174 import Tariff, balance_month


def tariff(f: float) -> Tariff:
    return Tariff(cu_cop_kwh=1000, cv_cop_kwh=100, precio_tipo2_cop_kwh=300, f_autoconsumo=f)


def test_no_generation() -> None:
    m = balance_month(1, 0, 100, tariff(0.35))
    assert (m.autoconsumo_kwh, m.exportacion_kwh, m.importacion_kwh) == (0, 0, 100)
    assert m.ahorro_cop == 0
    assert m.factura_sin_fv_cop == m.factura_con_fv_cop == 100_000


def test_generation_above_consumption_is_tipo2_and_negative_bill() -> None:
    m = balance_month(2, 200, 100, tariff(0.5))
    assert m.autoconsumo_kwh == 100 and m.importacion_kwh == 0
    assert m.excedentes_tipo1_kwh == 0 and m.excedentes_tipo2_kwh == 100
    assert m.ahorro_cop == 130_000
    assert m.factura_con_fv_cop == -30_000  # not clamped


def test_f_zero_all_exported_credit_against_imports() -> None:
    m = balance_month(3, 50, 100, tariff(0))
    assert m.autoconsumo_kwh == 0
    assert m.excedentes_tipo1_kwh == 50 and m.excedentes_tipo2_kwh == 0
    assert m.ahorro_cop == 45_000  # 50 * (1000 - 100)
    assert m.factura_con_fv_cop == 55_000


def test_f_one_everything_self_consumed() -> None:
    m = balance_month(4, 50, 100, tariff(1))
    assert m.autoconsumo_kwh == 50 and m.exportacion_kwh == 0
    assert m.ahorro_cop == 50_000 and m.factura_con_fv_cop == 50_000


def test_exports_less_than_imports() -> None:
    m = balance_month(5, 100, 200, tariff(0.35))
    assert m.autoconsumo_kwh == pytest.approx(35)
    assert m.exportacion_kwh == pytest.approx(65) and m.importacion_kwh == pytest.approx(165)
    assert m.excedentes_tipo1_kwh == pytest.approx(65) and m.excedentes_tipo2_kwh == 0
    assert m.ahorro_cop == pytest.approx(93_500)
    assert m.factura_con_fv_cop == pytest.approx(106_500)


def test_exports_more_than_imports() -> None:
    m = balance_month(6, 200, 100, tariff(0.2))
    assert m.autoconsumo_kwh == pytest.approx(40)
    assert m.importacion_kwh == pytest.approx(60) and m.exportacion_kwh == pytest.approx(160)
    assert m.excedentes_tipo1_kwh == pytest.approx(60)
    assert m.excedentes_tipo2_kwh == pytest.approx(100)
    assert m.ahorro_cop == pytest.approx(124_000)
    assert m.factura_con_fv_cop == pytest.approx(-24_000)


def test_saving_equals_bill_difference_and_year_totals() -> None:
    months = creg174.balance_year([100] * 12, [200] * 12, tariff(0.35))
    assert len(months) == 12 and months[-1].mes == 12
    for m in months:
        assert m.factura_sin_fv_cop - m.factura_con_fv_cop == pytest.approx(m.ahorro_cop)
    totals = creg174.annual_totals(months)
    assert totals["generacion_kwh"] == pytest.approx(1200)
    assert totals["ahorro_cop"] == pytest.approx(12 * 93_500)


def test_balance_year_requires_twelve_values() -> None:
    with pytest.raises(ValueError, match="12"):
        creg174.balance_year([1.0] * 11, [1.0] * 12, tariff(0.5))
