"""Pure finance helpers over annual cash flows (index 0 = year 0, the investment).

No I/O. Rates are percentages (12.0 means 12%).
"""

from collections.abc import Sequence

IRR_LO = -0.99
IRR_HI = 10.0
IRR_ITERATIONS = 200


def npv(rate_pct: float, flows: Sequence[float]) -> float:
    r = rate_pct / 100
    return sum(f / (1 + r) ** n for n, f in enumerate(flows))


def irr_pct(flows: Sequence[float]) -> float | None:
    """Internal rate of return (%) via bisection.

    None when there is no investment (flows[0] >= 0) or the undiscounted sum never
    recovers it: a deeply negative root always exists as the rate nears -100%, but it
    is meaningless for a go/no-go decision, so none is reported.
    """
    if not flows or flows[0] >= 0 or sum(flows) < 0:
        return None
    lo, hi = IRR_LO, IRR_HI
    f_lo, f_hi = npv(lo * 100, flows), npv(hi * 100, flows)
    if f_lo * f_hi > 0:
        return None
    for _ in range(IRR_ITERATIONS):
        mid = (lo + hi) / 2
        f_mid = npv(mid * 100, flows)
        if abs(f_mid) < 1e-9:
            lo = hi = mid
            break
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return round(((lo + hi) / 2) * 100, 4)


def _crossing(flows: Sequence[float]) -> float | None:
    """Years until the cumulative sum reaches 0, interpolating linearly in the year."""
    cumulative = flows[0] if flows else 0.0
    if cumulative >= 0:
        return 0.0
    for n in range(1, len(flows)):
        previous = cumulative
        cumulative += flows[n]
        if cumulative >= 0:
            return (n - 1) + (-previous) / flows[n]
    return None


def payback_years(flows: Sequence[float]) -> float | None:
    """Simple nominal payback in years; None if the cumulative flow never reaches 0."""
    return _crossing(flows)


def discounted_payback_years(rate_pct: float, flows: Sequence[float]) -> float | None:
    r = rate_pct / 100
    return _crossing([f / (1 + r) ** n for n, f in enumerate(flows)])


def lcoe(
    rate_pct: float, costs_by_year: Sequence[float], energy_by_year: Sequence[float]
) -> float | None:
    """Levelised cost = PV(costs) / PV(energy); None if the discounted energy is 0."""
    pv_energy = npv(rate_pct, energy_by_year)
    if pv_energy <= 0:
        return None
    return npv(rate_pct, costs_by_year) / pv_energy
