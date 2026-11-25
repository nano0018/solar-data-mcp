"""CREG 174 de 2021 monthly billing engine for AGPE con FNCER <= 0,1 MW (arts. 23 y 25).

Pure module: no I/O, dataclasses in and out. Per billing month:

- A  autoconsumo = min(G * f_autoconsumo, C), valued at the full tariff CU
- E  exportaciones = G - A;  I  importaciones = C - A
- excedentes tipo 1 = min(E, I): energy credit (1:1 permuta against imports); each kWh
  avoids CU but the comercializador keeps the comercializacion cost Cv, so it is worth
  (CU - Cv)
- excedentes tipo 2 = E - tipo 1: sold at the tipo-2 price
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Tariff:
    cu_cop_kwh: float
    cv_cop_kwh: float
    precio_tipo2_cop_kwh: float
    f_autoconsumo: float  # fraction 0..1 of generation consumed instantaneously


@dataclass(frozen=True)
class MonthBalance:
    mes: int
    generacion_kwh: float
    consumo_kwh: float
    autoconsumo_kwh: float
    importacion_kwh: float
    exportacion_kwh: float
    excedentes_tipo1_kwh: float
    excedentes_tipo2_kwh: float
    factura_sin_fv_cop: float
    factura_con_fv_cop: float  # may be negative: net credit for the month
    ahorro_cop: float


_SUM_FIELDS = (
    "generacion_kwh",
    "consumo_kwh",
    "autoconsumo_kwh",
    "importacion_kwh",
    "exportacion_kwh",
    "excedentes_tipo1_kwh",
    "excedentes_tipo2_kwh",
    "factura_sin_fv_cop",
    "factura_con_fv_cop",
    "ahorro_cop",
)


def balance_month(
    mes: int, generation_kwh: float, consumption_kwh: float, t: Tariff
) -> MonthBalance:
    """CREG 174 balance for one billing month."""
    g, c = generation_kwh, consumption_kwh
    autoconsumo = min(g * t.f_autoconsumo, c)
    exportacion = g - autoconsumo
    importacion = c - autoconsumo
    tipo1 = min(exportacion, importacion)
    tipo2 = exportacion - tipo1
    net_tipo1 = t.cu_cop_kwh - t.cv_cop_kwh
    factura_sin = c * t.cu_cop_kwh
    factura_con = importacion * t.cu_cop_kwh - tipo1 * net_tipo1 - tipo2 * t.precio_tipo2_cop_kwh
    ahorro = autoconsumo * t.cu_cop_kwh + tipo1 * net_tipo1 + tipo2 * t.precio_tipo2_cop_kwh
    return MonthBalance(
        mes=mes,
        generacion_kwh=g,
        consumo_kwh=c,
        autoconsumo_kwh=autoconsumo,
        importacion_kwh=importacion,
        exportacion_kwh=exportacion,
        excedentes_tipo1_kwh=tipo1,
        excedentes_tipo2_kwh=tipo2,
        factura_sin_fv_cop=factura_sin,
        factura_con_fv_cop=factura_con,
        ahorro_cop=ahorro,
    )


def balance_year(
    generation_kwh: list[float], consumption_kwh: list[float], t: Tariff
) -> list[MonthBalance]:
    """Twelve monthly balances; both lists must have 12 values."""
    if len(generation_kwh) != 12 or len(consumption_kwh) != 12:
        raise ValueError("generation and consumption must each have 12 monthly values")
    return [
        balance_month(i + 1, g, c, t)
        for i, (g, c) in enumerate(zip(generation_kwh, consumption_kwh, strict=True))
    ]


def annual_totals(months: list[MonthBalance]) -> dict[str, float]:
    """Sum every additive field over the months."""
    return {f: sum(getattr(m, f) for m in months) for f in _SUM_FIELDS}
