"""Store the parsed bulletin in the core BulkStore and look it up (no HTTP)."""

from dataclasses import dataclass
from typing import Any

from solar_mcp_core.bulk import BulkStore
from solar_mcp_core.envelope import utc_now_iso
from solar_mcp_core.errors import BadInput, SourceUnavailable

from solar_mcp_economics_co.boletin import fold, norm, parse_quarter_label
from solar_mcp_economics_co.boletin_parse import ParsedBoletin

T_META = "co_boletin_meta"
T_CU = "co_boletin_cu_mercado"
T_CV = "co_boletin_cv"
T_COM = "co_boletin_comercializadores"
DATASET_PREFIX = "co_boletin:"
MERCADO_SEP = " | "
MAX_CANDIDATES = 10

_DDL = (
    f"CREATE TABLE IF NOT EXISTS {T_META} (boletin TEXT PRIMARY KEY, trimestre_anterior TEXT, "
    "mes_representativo TEXT, file_name TEXT, sha256 TEXT, loaded_at TEXT, n_cu INTEGER, "
    "n_cv INTEGER, n_comercializadores INTEGER)",
    f"CREATE TABLE IF NOT EXISTS {T_CU} (boletin TEXT, trimestre TEXT, mes_representativo TEXT, "
    "es_actual BOOLEAN, add_name TEXT, mercado TEXT, cu_cop_kwh DOUBLE, variacion_pct DOUBLE)",
    f"CREATE TABLE IF NOT EXISTS {T_CV} (boletin TEXT, trimestre TEXT, mes_representativo TEXT, "
    "es_actual BOOLEAN, grupo INTEGER, tipo TEXT, sigla TEXT, mercado TEXT, cv_cop_kwh DOUBLE, "
    "variacion_pct DOUBLE)",
    f"CREATE TABLE IF NOT EXISTS {T_COM} (boletin TEXT, id_empresa TEXT, sigla TEXT, "
    "razon_social TEXT, grupo INTEGER, mercados TEXT)",
)


def store_boletin(store: BulkStore, parsed: ParsedBoletin, *, file_name: str, sha256: str) -> str:
    """Replace this quarter's rows atomically (other quarters are kept); return the vintage."""
    boletin, prev = parsed.quarter, parsed.previous
    loaded_at = utc_now_iso()
    vintage = f"{boletin.label} | {file_name} | sha256:{sha256} | loaded_at:{loaded_at}"
    store.execute("BEGIN TRANSACTION")
    try:
        for ddl in _DDL:
            store.execute(ddl)
        for table in (T_CU, T_CV, T_COM, T_META):
            store.execute(f"DELETE FROM {table} WHERE boletin = ?", [boletin.label])
        for cu in parsed.cu_rows:
            for q, current, value in ((boletin, True, cu.cu_curr), (prev, False, cu.cu_prev)):
                store.execute(
                    f"INSERT INTO {T_CU} VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        boletin.label,
                        q.label,
                        q.month,
                        current,
                        cu.add,
                        cu.mercado,
                        value,
                        cu.variacion_pct if current else None,
                    ],
                )
        for cv in parsed.cv_rows:
            for q, current, value in ((boletin, True, cv.cv_curr), (prev, False, cv.cv_prev)):
                store.execute(
                    f"INSERT INTO {T_CV} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        boletin.label,
                        q.label,
                        q.month,
                        current,
                        cv.grupo,
                        cv.tipo,
                        cv.sigla,
                        cv.mercado,
                        value,
                        cv.variacion_pct if current else None,
                    ],
                )
        for com in parsed.comercializadores:
            store.execute(
                f"INSERT INTO {T_COM} VALUES (?, ?, ?, ?, ?, ?)",
                [
                    boletin.label,
                    com.id_empresa,
                    com.sigla,
                    com.razon_social,
                    com.grupo,
                    MERCADO_SEP.join(com.merc),
                ],
            )
        store.execute(
            f"INSERT INTO {T_META} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                boletin.label,
                prev.label,
                boletin.month,
                file_name,
                sha256,
                loaded_at,
                len(parsed.cu_rows),
                len(parsed.cv_rows),
                len(parsed.comercializadores),
            ],
        )
        store.execute("COMMIT")
    except BaseException:
        store.execute("ROLLBACK")
        raise
    store.set_vintage(DATASET_PREFIX + boletin.label, vintage)
    return vintage


# ------------------------------------------------------------------------------ lookup


@dataclass
class BoletinInfo:
    boletin: str
    anterior: str
    mes_representativo: str
    mes_anterior: str
    file_name: str
    sha256: str
    loaded_at: str


def list_boletines(store: BulkStore) -> list[BoletinInfo]:
    if not store.has_table(T_META):
        return []
    rows = store.query(
        "SELECT boletin, trimestre_anterior, mes_representativo, file_name, sha256, loaded_at "
        f"FROM {T_META} ORDER BY boletin"
    )
    return [
        BoletinInfo(b, a, m, parse_quarter_label(a).month, f, s, ld) for b, a, m, f, s, ld in rows
    ]


def select_boletin(store: BulkStore, trimestre: str | None) -> tuple[BoletinInfo, bool]:
    """(boletin, was_defaulted). SourceUnavailable when nothing is synced."""
    available = list_boletines(store)
    if not available:
        raise SourceUnavailable(
            "Superservicios Boletin Tarifario",
            "no bulletin synced yet. Ask the user to download the quarterly 'Boletin Tarifario "
            "Energia Electrica' PDF from superservicios.gov.co in a browser (the site blocks "
            "automated downloads) and call sync_boletin_tarifario(path=<local PDF path>)",
        )
    if trimestre is None:
        return available[-1], True
    wanted = parse_quarter_label(trimestre).label
    for info in available:
        if info.boletin == wanted:
            return info, False
    raise BadInput(
        field="trimestre",
        value=trimestre,
        allowed=f"a synced bulletin quarter: {[i.boletin for i in available]}",
    )


def _candidates(rows: list[tuple[Any, ...]]) -> str:
    shown = [f"{r[1]} - {r[2]} (id_empresa {r[0]})" for r in rows[:MAX_CANDIDATES]]
    extra = f" ... (+{len(rows) - MAX_CANDIDATES} more)" if len(rows) > MAX_CANDIDATES else ""
    return "; ".join(shown) + extra


def resolve_comercializador(
    store: BulkStore, boletin: str, *, comercializador: str | None, id_empresa: str | None
) -> tuple[str, str, str, list[str]]:
    """(id_empresa, sigla, razon_social, mercados) by id, or by name/sigla (accent-insensitive;
    an exact match beats substrings; ambiguity -> BadInput with up to 10 candidates)."""
    rows = store.query(
        f"SELECT id_empresa, sigla, razon_social, mercados FROM {T_COM} WHERE boletin = ? "
        "ORDER BY sigla",
        [boletin],
    )
    if id_empresa is not None:
        wanted = id_empresa.strip().rstrip("*")
        hits = [r for r in rows if r[0] == wanted]
        if not hits:
            raise BadInput(
                field="id_empresa",
                value=id_empresa,
                allowed=f"an id_empresa in the bulletin, e.g. {_candidates(rows[:5])}",
            )
    else:
        needle = fold(comercializador or "")
        exact = [r for r in rows if needle in (fold(r[1]), fold(r[2]))]
        hits = exact or [r for r in rows if needle in fold(r[1]) or needle in fold(r[2])]
        if not hits:
            raise BadInput(
                field="comercializador",
                value=comercializador,
                allowed=f"a name or sigla present in the bulletin: {_candidates(rows)}",
            )
        if len(hits) > 1:
            raise BadInput(
                field="comercializador",
                value=comercializador,
                allowed=f"one of these (ambiguous): {_candidates(hits)}; pass id_empresa",
            )
    hit = hits[0]
    mercados = [m for m in str(hit[3]).split(MERCADO_SEP) if m]
    return str(hit[0]), str(hit[1]), str(hit[2]), mercados


@dataclass
class QuarterValue:
    periodo: str
    mes: str
    valor: float | None


@dataclass
class MercadoValues:
    mercado: str
    cv: QuarterValue | None
    cv_previo: QuarterValue | None
    cu: QuarterValue | None
    cu_previo: QuarterValue | None
    add: str | None
    mercado_cu: str | None  # the Tabla 13 name matched (accent/case-insensitive equality)


def _qv(rows: list[tuple[Any, ...]], current: bool) -> QuarterValue | None:
    for trimestre, mes, es_actual, value in rows:
        if bool(es_actual) is current:
            return QuarterValue(str(trimestre), str(mes), None if value is None else float(value))
    return None


def cu_for_mercado(
    store: BulkStore, boletin: str, mercado: str
) -> tuple[str | None, str | None, QuarterValue | None, QuarterValue | None]:
    """(Tabla 13 name, ADD, current, previous) for a mercado by folded equality, else Nones."""
    rows = store.query(
        "SELECT mercado, add_name, trimestre, mes_representativo, es_actual, cu_cop_kwh "
        f"FROM {T_CU} WHERE boletin = ?",
        [boletin],
    )
    mine = [r for r in rows if fold(r[0]) == fold(mercado)]
    if not mine:
        return None, None, None, None
    sub = [(r[2], r[3], r[4], r[5]) for r in mine]
    return str(mine[0][0]), str(mine[0][1]), _qv(sub, True), _qv(sub, False)


def cu_mercados(store: BulkStore, boletin: str) -> list[str]:
    rows = store.query(
        f"SELECT DISTINCT mercado FROM {T_CU} WHERE boletin = ? ORDER BY mercado", [boletin]
    )
    return [str(r[0]) for r in rows]


def cv_rows_for(
    store: BulkStore, boletin: str, sigla: str
) -> dict[str, tuple[QuarterValue | None, QuarterValue | None]]:
    """mercado -> (current, previous) Cv for a sigla."""
    rows = store.query(
        f"SELECT mercado, trimestre, mes_representativo, es_actual, cv_cop_kwh FROM {T_CV} "
        "WHERE boletin = ? AND sigla = ?",
        [boletin, sigla],
    )
    grouped: dict[str, list[tuple[Any, ...]]] = {}
    for mercado, *rest in rows:
        grouped.setdefault(str(mercado), []).append(tuple(rest))
    return {m: (_qv(v, True), _qv(v, False)) for m, v in grouped.items()}


def boletin_lookup(
    store: BulkStore,
    *,
    comercializador: str | None = None,
    id_empresa: str | None = None,
    mercado: str | None = None,
    trimestre: str | None = None,
) -> dict[str, Any]:
    """Pure lookup used by get_tarifa_boletin (and reusable by later estimators).

    Returns a dict with the bulletin info (`info`, `boletin_defaulted` says whether the latest
    synced quarter was chosen), the resolved `comercializador` and `mercados`: a list of
    MercadoValues (every mercado of the comercializador, or only the requested one).
    """
    if comercializador is None and id_empresa is None and mercado is None:
        raise BadInput(
            field="comercializador",
            value=None,
            allowed="at least one of comercializador, id_empresa or mercado",
        )
    info, defaulted = select_boletin(store, trimestre)
    cu_available = cu_mercados(store, info.boletin)
    out: dict[str, Any] = {
        "info": info,
        "boletin_defaulted": defaulted,
        "comercializador": None,
        "cu_mercados_disponibles": cu_available,
    }
    values: list[MercadoValues] = []
    if comercializador is None and id_empresa is None:
        assert mercado is not None
        name, add, cu, cu_prev = cu_for_mercado(store, info.boletin, mercado)
        if name is None:
            raise BadInput(
                field="mercado", value=mercado, allowed=f"one of {cu_available} (Tabla 13)"
            )
        values.append(MercadoValues(name, None, None, cu, cu_prev, add, name))
        out["mercados"] = values
        return out
    idn, sigla, razon, mercados_com = resolve_comercializador(
        store, info.boletin, comercializador=comercializador, id_empresa=id_empresa
    )
    out["comercializador"] = {
        "id_empresa": idn,
        "sigla": sigla,
        "razon_social": razon,
        "mercados_tabla_3_6": mercados_com,
    }
    cv_map = cv_rows_for(store, info.boletin, sigla)
    if not cv_map:
        raise BadInput(
            field="comercializador",
            value=sigla,
            allowed="a comercializador with comercializacion rows in Tablas 34-37 (this one has "
            "none in the bulletin, e.g. excluded for not reporting)",
        )
    names = sorted(cv_map)
    if mercado is not None:
        names = [m for m in cv_map if fold(m) == fold(mercado)]
        if not names:
            raise BadInput(
                field="mercado", value=mercado, allowed=f"one of {sorted(cv_map)} for {sigla}"
            )
    for name in names:
        cv, cv_prev = cv_map[name]
        cu_name, add, cu, cu_prev = cu_for_mercado(store, info.boletin, norm(name))
        values.append(MercadoValues(name, cv, cv_prev, cu, cu_prev, add, cu_name))
    out["mercados"] = values
    return out
