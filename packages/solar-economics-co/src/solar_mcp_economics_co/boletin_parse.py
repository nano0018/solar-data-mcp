"""Assemble and validate a parsed Boletin Tarifario from page texts (pure, no I/O)."""

from dataclasses import dataclass, field

from solar_mcp_core.errors import BadInput

from solar_mcp_economics_co.boletin import (
    Comercializador,
    CuRow,
    CvRow,
    Quarter,
    fold,
    parse_comercializadores,
    parse_cu_mercado,
    parse_cv,
    parse_title_quarter,
    split_mercados,
    vocabulary_of,
)

CU_RANGE = (300.0, 2000.0)  # COP/kWh sanity band for the NT1 CU
CV_MAX = 500.0  # COP/kWh; 0 / '-' = not reported
MIN_CU_MERCADOS = 15
MIN_CV_ROWS = 20
MAX_UNMAPPED_FRACTION = 0.10
MAX_PAGES = 400


@dataclass
class ParsedBoletin:
    quarter: Quarter
    previous: Quarter
    cu_rows: list[CuRow]
    cv_rows: list[CvRow]
    comercializadores: list[Comercializador]
    warnings: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


def _fail(problem: str, file_name: str) -> BadInput:
    return BadInput(
        field="path",
        value=file_name,
        allowed=f"a Superservicios 'Boletin Tarifario Energia Electrica' PDF; {problem}",
    )


def parse_boletin(pages: list[str], file_name: str = "boletin.pdf") -> ParsedBoletin:
    """Parse + validate; raises BadInput (store nothing) when a guard fails."""
    full = "\n".join(pages)
    warnings: list[str] = []
    com = parse_comercializadores(full)
    cu = parse_cu_mercado(full)
    base_vocab = vocabulary_of([r.mercado for r in cu.rows] + ["Todos"])
    cv = parse_cv(full, [c.sigla for c in com.rows], base_vocab)

    pairs = set(cu.quarters) | set(cv.quarters)
    if not pairs:
        raise _fail(
            "no 'TRIMESTRE n AAAA' column headers found in Tabla 13 / Tablas 34-37", file_name
        )
    if len(pairs) > 1:
        raise _fail(f"inconsistent quarter headers across tables: {sorted(pairs)}", file_name)
    previous, quarter = next(iter(pairs))
    if previous != quarter.previous():
        raise _fail(
            f"column headers {previous.label} -> {quarter.label} are not consecutive", file_name
        )
    title = parse_title_quarter(pages[0])
    if title is None:
        warnings.append("cover title quarter not found; period taken from the column headers")
    elif title != quarter:
        raise _fail(f"cover says {title.label} but column headers say {quarter.label}", file_name)

    cu_rows = _check_cu(cu.rows, warnings, file_name)
    cv_rows = _check_cv(cv.rows, warnings, file_name)

    vocab = vocabulary_of([r.mercado for r in cu_rows] + [r.mercado for r in cv_rows] + ["Todos"])
    for rec in com.rows:
        rec.merc = split_mercados(rec.mercados_raw, vocab)  # now a list of mercado names
    _check_sigla_mapping(com.rows, cv_rows, warnings, file_name)
    unparsed = com.unparsed + cu.unparsed + cv.unparsed
    if unparsed:
        warnings.append(f"{len(unparsed)} bulletin line(s) could not be parsed and were skipped")
    return ParsedBoletin(quarter, previous, cu_rows, cv_rows, com.rows, warnings, unparsed)


def _check_cu(rows: list[CuRow], warnings: list[str], file_name: str) -> list[CuRow]:
    lo, hi = CU_RANGE
    for row in rows:
        for attr in ("cu_prev", "cu_curr"):
            value = getattr(row, attr)
            if value is not None and not lo <= value <= hi:
                warnings.append(
                    f"Tabla 13 {row.mercado}: {attr}={value} outside {lo}-{hi}; dropped"
                )
                setattr(row, attr, None)
    valid = [r for r in rows if r.cu_curr is not None]
    if len(valid) < MIN_CU_MERCADOS:
        raise _fail(
            f"Tabla 13 yielded {len(valid)} mercados with CU in {lo:.0f}-{hi:.0f} COP/kWh "
            f"(need >= {MIN_CU_MERCADOS}); the layout may have changed",
            file_name,
        )
    return rows


def _check_cv(rows: list[CvRow], warnings: list[str], file_name: str) -> list[CvRow]:
    for row in rows:
        for attr in ("cv_prev", "cv_curr"):
            value = getattr(row, attr)
            if value is not None and not 0 < value <= CV_MAX:
                warnings.append(
                    f"Cv {row.sigla}/{row.mercado}: {attr}={value} outside 0-{CV_MAX}; dropped"
                )
                setattr(row, attr, None)
    valid = [r for r in rows if r.cv_curr is not None]
    if len(valid) < MIN_CV_ROWS:
        raise _fail(
            f"Tablas 34-37 yielded {len(valid)} comercializacion rows with values in "
            f"0-{CV_MAX:.0f} COP/kWh (need >= {MIN_CV_ROWS}); the layout may have changed",
            file_name,
        )
    missing = [f"{r.sigla}/{r.mercado}" for r in rows if r.cv_curr is None]
    if missing:
        warnings.append(f"Cv not reported for the current quarter: {', '.join(missing)}")
    return rows


def _check_sigla_mapping(
    com: list[Comercializador], cv_rows: list[CvRow], warnings: list[str], file_name: str
) -> None:
    if not com:
        raise _fail("Tablas 3-6 (comercializadores) yielded no rows", file_name)
    known = {fold(c.sigla) for c in com}
    siglas = {r.sigla for r in cv_rows}
    unmapped = sorted(s for s in siglas if fold(s) not in known)
    if unmapped:
        message = f"comercializacion siglas without a comercializador in Tablas 3-6: {unmapped}"
        if len(unmapped) / len(siglas) >= MAX_UNMAPPED_FRACTION:
            raise _fail(message, file_name)
        warnings.append(message)
