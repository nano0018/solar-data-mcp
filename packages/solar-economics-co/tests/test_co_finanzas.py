"""Pure finance helpers vs hand-computed cases (no I/O)."""

import pytest
from solar_mcp_economics_co import finanzas


def test_npv_zero_rate_is_sum() -> None:
    assert finanzas.npv(0, [-1000, 300, 400, 500]) == pytest.approx(200)


def test_npv_hand_computed() -> None:
    assert finanzas.npv(10, [-100, 110]) == pytest.approx(0, abs=1e-9)
    assert finanzas.npv(10, [-100, 0, 121]) == pytest.approx(0, abs=1e-9)


def test_irr_known_case() -> None:
    annuity = (1 - 1.1**-10) / 0.1
    level = 1000 / annuity
    assert level == pytest.approx(162.745, abs=1e-3)
    assert finanzas.irr_pct([-1000.0] + [level] * 10) == pytest.approx(10.0, abs=1e-3)
    assert 10.0 < (finanzas.irr_pct([-1000.0] + [163.75] * 10) or 0) < 10.2


def test_irr_none_cases() -> None:
    assert finanzas.irr_pct([-1000, 10, 10]) is None
    assert finanzas.irr_pct([]) is None
    assert finanzas.irr_pct([0, 0, 0]) is None
    assert finanzas.irr_pct([100, 10]) is None


def test_irr_exact_recovery_is_zero() -> None:
    assert finanzas.irr_pct([-100, 50, 50]) == pytest.approx(0.0, abs=1e-3)


def test_payback_interpolates() -> None:
    assert finanzas.payback_years([-1000, 400, 400, 400]) == pytest.approx(2.5)


def test_payback_exact_year_end() -> None:
    assert finanzas.payback_years([-1000, 500, 500]) == pytest.approx(2.0)


def test_payback_never_and_zero() -> None:
    assert finanzas.payback_years([-1000, 100, 100]) is None
    assert finanzas.payback_years([0, 0, 0]) == 0.0
    assert finanzas.payback_years([]) == 0.0


def test_discounted_payback() -> None:
    result = finanzas.discounted_payback_years(10, [-1000, 500, 500, 500])
    expected = 2 + (1000 - 500 / 1.1 - 500 / 1.21) / (500 / 1.331)
    assert result == pytest.approx(expected, abs=1e-9)
    assert finanzas.discounted_payback_years(10, [-1000, 500, 500]) is None


def test_lcoe() -> None:
    assert finanzas.lcoe(0, [100, 10, 0], [0, 50, 50]) == pytest.approx(1.1)
    assert finanzas.lcoe(10, [100, 0], [0, 110]) == pytest.approx(1.0)
    assert finanzas.lcoe(10, [100], [0]) is None
