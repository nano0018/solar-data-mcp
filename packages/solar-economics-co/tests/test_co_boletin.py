"""Boletin Tarifario: parsers (real text excerpts), sync pipeline (tiny real PDF) and lookup."""

import re
from pathlib import Path

import pytest
from solar_mcp_core.bulk import BulkStore
from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_economics_co.boletin import (
    Quarter,
    fold,
    parse_comercializadores,
    parse_cu_mercado,
    parse_cv,
    parse_quarter_label,
    parse_title_quarter,
    split_mercados,
    vocabulary_of,
)
from solar_mcp_economics_co.boletin_parse import parse_boletin
from solar_mcp_economics_co.boletin_store import (
    T_CU,
    boletin_lookup,
    list_boletines,
    select_boletin,
)
from solar_mcp_economics_co.tools.get_tarifa_boletin import get_tarifa_boletin
from solar_mcp_economics_co.tools.sync_boletin_tarifario import sync_boletin_tarifario

from conftest import assert_envelope

DATA = Path(__file__).parent / "data"


def text(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def make_pdf(pages: list[list[str]]) -> bytes:
    """Minimal multi-page PDF (Helvetica, WinAnsi) whose text pypdf can extract."""
    objects: list[bytes] = []
    n_pages = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n_pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    font_obj = 3 + 2 * n_pages
    for i, lines in enumerate(pages):
        ops = ["BT", "/F1 7 Tf", "8 TL", "20 820 Td"]
        for line in lines:
            if not line.strip():
                continue
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("cp1252", errors="replace")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {font_obj} 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def _bump(match: re.Match[str]) -> str:
    """Shift a 'TRIMESTRE n AAAA' header one quarter forward (4 2025 -> 1 2026 -> 2 2026)."""
    q, year = int(match.group(1)), int(match.group(2))
    q, year = (1, year + 1) if q == 4 else (q + 1, year)
    return f"TRIMESTRE {q} {year}"


def mini_pages() -> list[list[str]]:
    return [
        text(n).splitlines()
        for n in ("boletin_title.txt", "boletin_comerc.txt", "boletin_t13.txt", "boletin_cv.txt")
    ]


@pytest.fixture
def pdf_path(tmp_path: Path) -> Path:
    path = tmp_path / "Boletin-Tarifario-mini-2026.pdf"
    path.write_bytes(make_pdf(mini_pages()))
    return path


@pytest.fixture
def store() -> BulkStore:
    return BulkStore(":memory:")


# ----------------------------------------------------------------------------- parsers


def test_fold_and_quarter_helpers() -> None:
    assert fold("  Bogotá-Cundinamarca ") == "bogota-cundinamarca"
    q = Quarter(2026, 1)
    assert (q.label, q.month, q.previous().label) == ("2026-T1", "2026-03", "2025-T4")
    assert parse_quarter_label("2026-t2").month == "2026-06"
    with pytest.raises(BadInput, match="trimestre"):
        parse_quarter_label("2026-Q1")


def test_title_quarter() -> None:
    assert parse_title_quarter(text("boletin_title.txt")) == Quarter(2026, 1)
    assert parse_title_quarter("sin titulo") is None
    assert parse_title_quarter("Primer Trimestre sin ano") is None
    assert parse_title_quarter("Segundo trimestre de 2027") == Quarter(2027, 2)


def test_cu_mercado_wrapped_names_headers_and_noise() -> None:
    parsed = parse_cu_mercado(text("boletin_t13.txt"))
    by_name = {r.mercado: r for r in parsed.rows}
    assert len(parsed.rows) == 26
    assert parsed.quarters == [(Quarter(2025, 4), Quarter(2026, 1))] * 2
    assert by_name["NORTE DE SANTANDER"].add == "CENTRO"  # wrapped name
    assert by_name["CALI - YUMBO - PUERTO TEJADA"].cu_curr == 735.59  # wrapped, 3 lines
    assert by_name["BOGOTÁ-CUNDINAMARCA"].cu_prev == 802.16  # hyphen wrap joined tight
    assert by_name["HUILA"].cu_prev == 1018.35  # dot thousands
    assert by_name["BAJO PUTUMAYO"].add == "SUR"  # ADD as prefix of the first row
    assert by_name["CARIBE MAR"].add == "SIN ADD"
    assert by_name["CALDAS"].variacion_pct == -1.40
    assert parsed.unparsed == []  # chart axis numbers / footer are noise, not errors


def test_cu_mercado_malformed_row_and_missing_values() -> None:
    sample = "\n".join(
        [
            "Tabla 13. Costo Unitario (CU)",
            "ADD MERCADO",
            "TRIMESTRE 4 2025 TRIMESTRE 1 2026 VARIACION",
            "CENTRO",
            "CALDAS 862,22 850,19 -1,40%",
            "BROKEN 12,5 abc",
            "NADA - 900,00 -",
            "ORIENTE",
            "*Nota: fin",
        ]
    )
    parsed = parse_cu_mercado(sample)
    assert [r.mercado for r in parsed.rows] == ["CALDAS", "NADA"]
    assert parsed.rows[1].cu_prev is None and parsed.rows[1].cu_curr == 900.0
    assert any("BROKEN" in line for line in parsed.unparsed)


def test_comercializadores_siglas_and_multiline_mercados() -> None:
    parsed = parse_comercializadores(text("boletin_comerc.txt"))
    by_sigla = {r.sigla: r for r in parsed.rows}
    assert len(parsed.rows) == 34 and parsed.unparsed == []
    assert by_sigla["ENEL COLOMBIA"].id_empresa == "597"
    assert by_sigla["ENEL COLOMBIA"].razon_social == "ENEL COLOMBIA S.A. E.S.P."
    assert by_sigla["Enel X Colombia"].id_empresa == "62071"  # repeated sigla, mixed case
    assert by_sigla["EE PUTUMAYO"].razon_social.startswith("EMPRESA DE ENERG")  # 2-word sigla
    assert by_sigla["ASC INGENIERIA"].id_empresa == "3372"
    assert by_sigla["VATIA"].razon_social == "GENERCAUCA - VATIA"
    assert by_sigla["EMEESA"].id_empresa == "694"  # '694*' with data on the next lines
    assert by_sigla["EMEESA"].razon_social.endswith("S.A - E.S.P.")
    assert by_sigla["CETSA"].id_empresa == "637"  # 'N' alone on the previous line
    assert (
        by_sigla["CETSA"].mercados_raw
        == "Tolima Tulua".replace("Tulua", "Tuluá") + " Valle del Cauca"
    )
    assert by_sigla["EEP"].mercados_raw.endswith("Valle del Cauca")  # wrap across the page break
    assert by_sigla["ENELAR"].mercados_raw == "Arauca"  # razon without E.S.P. marker
    assert by_sigla["EPM"].grupo == 1 and by_sigla["CEO"].grupo == 2


def test_split_mercados_known_and_unknown() -> None:
    vocab = vocabulary_of(["Cali - Yumbo - Puerto Tejada", "Tolima", "Valle del Cauca"])
    raw = "Cali - Yumbo - Puerto Tejada Tolima Valle Del Cauca Otro Lugar"
    assert split_mercados(raw, vocab) == [
        "Cali - Yumbo - Puerto Tejada",
        "Tolima",
        "Valle Del Cauca",
        "Otro Lugar",
    ]
    assert split_mercados("", vocab) == []


def _siglas_vocab() -> tuple[list[str], set[tuple[str, ...]]]:
    com = parse_comercializadores(text("boletin_comerc.txt"))
    cu = parse_cu_mercado(text("boletin_t13.txt"))
    return [c.sigla for c in com.rows], vocabulary_of([r.mercado for r in cu.rows] + ["Todos"])


def test_cv_sigla_blocks_wrapped_siglas_and_inline_rows() -> None:
    siglas, vocab = _siglas_vocab()
    parsed = parse_cv(text("boletin_cv.txt"), siglas, vocab)
    rows = {(r.sigla, r.mercado): r for r in parsed.rows}
    assert len(parsed.rows) == 50 and parsed.unparsed == []
    assert parsed.quarters and set(parsed.quarters) == {(Quarter(2025, 4), Quarter(2026, 1))}
    assert rows[("CELSIA COLOMBIA", "Tolima")].cv_curr == 207.57  # wrapped sigla
    assert rows[("EPM", "Antioquia")].cv_prev == 114.34  # sigla alone on its line
    assert rows[("CHEC", "Pereira")].cv_curr == 24.47  # two rows on one text line
    assert rows[("ENELAR", "Arauca")].cv_curr is None  # 0,00 = not reported
    assert rows[("ENELAR", "Arauca")].cv_prev == 189.85
    assert rows[("ENELAR", "Arauca")].variacion_pct == -100.0
    assert rows[("Enel X Colombia", "Todos")].tipo == "C-PURO"
    assert rows[("EE PUTUMAYO", "Putumayo")].tipo == "C-OR"
    assert rows[("CETSA", "Valle Del Cauca")].grupo == 3


def test_cv_malformed_unknown_sigla_and_dash_values() -> None:
    sample = "\n".join(
        [
            "Tabla 34. Variación Componente de Comercialización - Grupo 1",
            "SIGLA MERCADO TRIMESTRE 4 2025 TRIMESTRE 1 2026 Variación trimestral (%)",
            "Página | 75",
            "AIRE Caribe Sol 178,55 171,51 -3,94%",
            "NUEVA Cauca - 12,00 -",
            "ROTA Cauca xx 12,00",
            "123,45 678,90 1,00%",
            "Fuente: x",
            "AIRE Caribe Sol 1,00 1,00 1,00%",  # outside the table: ignored
        ]
    )
    parsed = parse_cv(sample, ["AIRE"], vocabulary_of(["Cauca", "Caribe Sol"]))
    assert [(r.sigla, r.mercado) for r in parsed.rows] == [
        ("AIRE", "Caribe Sol"),
        ("NUEVA", "Cauca"),
    ]
    assert parsed.rows[1].cv_prev is None and parsed.rows[1].cv_curr == 12.0
    assert len(parsed.unparsed) == 2  # malformed row + numbers with no name


# ----------------------------------------------------------------------- parse_boletin


def test_parse_boletin_full_excerpt() -> None:
    pages = ["\n".join(p) for p in mini_pages()]
    parsed = parse_boletin(pages, "mini.pdf")
    assert (parsed.quarter.label, parsed.previous.label) == ("2026-T1", "2025-T4")
    assert (len(parsed.cu_rows), len(parsed.cv_rows), len(parsed.comercializadores)) == (26, 50, 34)
    assert any("ENELAR/Arauca" in w for w in parsed.warnings)
    chec = next(c for c in parsed.comercializadores if c.sigla == "CHEC")
    assert chec.merc == ["Caldas"]


def _pages_with(replacements: dict[str, str]) -> list[str]:
    pages = ["\n".join(p) for p in mini_pages()]
    for old, new in replacements.items():
        pages = [p.replace(old, new) for p in pages]
    return pages


def test_guard_too_few_cu_mercados() -> None:
    pages = ["\n".join(p) for p in mini_pages()]
    t13 = [line for line in pages[2].splitlines() if not line.endswith("%") or "SUR" in line]
    pages[2] = "\n".join(
        t13[:12] + [ln for ln in t13 if ln.startswith(("*Nota", "Página", "Tabla", "ADD"))]
    )
    with pytest.raises(BadInput, match="Tabla 13 yielded"):
        parse_boletin(pages)


def test_guard_cu_out_of_range_dropped_and_counted() -> None:
    pages = _pages_with({"CALDAS 862,22 850,19": "CALDAS 8,22 50,19"})
    parsed = parse_boletin(pages)
    caldas = next(r for r in parsed.cu_rows if r.mercado == "CALDAS")
    assert caldas.cu_curr is None
    assert any("CALDAS" in w and "dropped" in w for w in parsed.warnings)


def test_guard_cv_too_few_rows() -> None:
    pages = ["\n".join(p) for p in mini_pages()]
    lines = pages[3].splitlines()
    pages[3] = "\n".join(lines[:14] + [ln for ln in lines if ln.startswith("Fuente")])
    with pytest.raises(BadInput, match="Tablas 34-37 yielded"):
        parse_boletin(pages)


def test_guard_cv_value_out_of_range_dropped() -> None:
    pages = _pages_with({"AIRE Caribe Sol 178,55 171,51": "AIRE Caribe Sol 178,55 971,51"})
    parsed = parse_boletin(pages)
    aire = next(r for r in parsed.cv_rows if r.sigla == "AIRE")
    assert aire.cv_curr is None and aire.cv_prev == 178.55


def test_guard_unmapped_siglas_warn_or_fail() -> None:
    # a Cv row for a sigla absent from Tablas 3-6 (1 of 17 siglas -> warning, not error)
    pages = ["\n".join(p) for p in mini_pages()]
    pages[3] = pages[3].replace("Fuente:", "NUEVA Cauca 100,00 101,00 1,00%\nFuente:", 1)
    parsed = parse_boletin(pages)
    assert any("NUEVA" in w for w in parsed.warnings)
    # drop most comercializadores from Tablas 3-6 -> too many unmapped siglas
    pages = ["\n".join(p) for p in mini_pages()]
    keep = [
        ln
        for ln in pages[1].splitlines()
        if not ln.startswith(("1 524", "2 536", "3 564", "4 597", "5 2438", "6 48305", "7 48307"))
    ]
    pages[1] = "\n".join(keep)
    with pytest.raises(BadInput, match="without a comercializador"):
        parse_boletin(pages)


def test_guard_period_mismatch_and_missing_headers() -> None:
    with pytest.raises(BadInput, match="cover says"):
        parse_boletin(_pages_with({"Primer Trimestre": "Segundo Trimestre"}))
    with pytest.raises(BadInput, match="not consecutive"):
        parse_boletin(
            [re.sub(r"TRIMESTRE\s+4\s+2025", "TRIMESTRE 2 2025", p) for p in _pages_with({})]
        )
    with pytest.raises(BadInput, match="no 'TRIMESTRE"):
        parse_boletin(["nada", "de interes"])


def test_guard_inconsistent_headers() -> None:
    pages = ["\n".join(p) for p in mini_pages()]
    pages[3] = pages[3].replace(
        "TRIMESTRE 4 2025 TRIMESTRE 1 2026", "TRIMESTRE 3 2025 TRIMESTRE 4 2025", 1
    )
    with pytest.raises(BadInput, match="inconsistent quarter headers"):
        parse_boletin(pages)


def test_title_missing_only_warns() -> None:
    pages = _pages_with({"Primer Trimestre": "Boletin"})
    parsed = parse_boletin(pages)
    assert any("cover title" in w for w in parsed.warnings)


# --------------------------------------------------------------------------- sync tool


@pytest.mark.anyio
async def test_sync_full_path_real_pdf_into_store(pdf_path: Path, store: BulkStore) -> None:
    result = await sync_boletin_tarifario(store, path=str(pdf_path))
    assert_envelope(result)
    assert result.data["trimestre"] == "2026-T1"
    assert result.data["mes_representativo"] == "2026-03"
    assert result.data["n_mercados_cu"] == 26
    assert len(result.data["sha256"]) == 64
    assert "sha256:" in result.data["vintage"] and pdf_path.name in result.data["vintage"]
    assert store.vintage("co_boletin:2026-T1") is not None
    infos = list_boletines(store)
    assert [(i.boletin, i.anterior, i.mes_anterior) for i in infos] == [
        ("2026-T1", "2025-T4", "2025-12")
    ]
    # two data points per row: current and previous quarter
    rows = store.query(f"SELECT count(*) FROM {T_CU} WHERE mercado = 'CALDAS'")
    assert rows[0][0] == 2


@pytest.mark.anyio
async def test_resync_replaces_same_quarter_and_keeps_others(
    pdf_path: Path, store: BulkStore, tmp_path: Path
) -> None:
    await sync_boletin_tarifario(store, path=str(pdf_path))
    await sync_boletin_tarifario(store, path=str(pdf_path))
    assert store.query(f"SELECT count(*) FROM {T_CU} WHERE boletin='2026-T1'")[0][0] == 52
    # a second bulletin (2026-T2) coexists
    pages = [
        re.sub(r"TRIMESTRE\s+(\d)\s+(\d{4})", _bump, "\n".join(p))
        .replace("Primer Trimestre", "Segundo Trimestre")
        .replace("MARZO I 2026", "JUNIO II 2026")
        for p in mini_pages()
    ]
    second = tmp_path / "t2.pdf"
    second.write_bytes(make_pdf(mini_pages()))
    result = await sync_boletin_tarifario(store, path=str(second), extractor=lambda _p: pages)
    assert result.data["trimestre"] == "2026-T2"
    assert [i.boletin for i in list_boletines(store)] == ["2026-T1", "2026-T2"]
    assert store.query(f"SELECT count(*) FROM {T_CU} WHERE boletin='2026-T1'")[0][0] == 52
    assert select_boletin(store, None)[0].boletin == "2026-T2"


@pytest.mark.anyio
async def test_sync_guard_failure_stores_nothing(tmp_path: Path, store: BulkStore) -> None:
    pages = mini_pages()
    pages[2] = pages[2][:14]  # truncated Tabla 13 -> guard fails
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(make_pdf(pages))
    with pytest.raises(BadInput, match="Tabla 13"):
        await sync_boletin_tarifario(store, path=str(bad))
    assert not store.has_table(T_CU)
    assert list_boletines(store) == []
    assert store.vintage("co_boletin:2026-T1") is None


@pytest.mark.anyio
async def test_sync_local_file_guards(tmp_path: Path, store: BulkStore) -> None:
    with pytest.raises(BadInput, match="existing file"):
        await sync_boletin_tarifario(store, path=str(tmp_path / "nope.pdf"))
    with pytest.raises(BadInput, match="regular file"):
        await sync_boletin_tarifario(store, path=str(tmp_path))
    txt = tmp_path / "boletin.txt"
    txt.write_bytes(b"%PDF-1.7" + b"x" * 2000)
    with pytest.raises(BadInput, match="ending in"):
        await sync_boletin_tarifario(store, path=str(txt))
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"<html>Incapsula</html>" + b"x" * 2000)
    with pytest.raises(BadInput, match="wrong format"):
        await sync_boletin_tarifario(store, path=str(fake))
    tiny = tmp_path / "tiny.pdf"
    tiny.write_bytes(b"%PDF-1.4")
    with pytest.raises(BadInput, match="bytes"):
        await sync_boletin_tarifario(store, path=str(tiny))
    with pytest.raises(BadInput, match="http"):
        await sync_boletin_tarifario(store, path="https://www.superservicios.gov.co/x.pdf")
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\n" + b"garbage " * 400)
    with pytest.raises(BadInput, match="readable PDF"):
        await sync_boletin_tarifario(store, path=str(broken))
    with pytest.raises(SourceUnavailable):
        await sync_boletin_tarifario(None, path=str(broken))


@pytest.mark.anyio
async def test_sync_injected_extractor_seam(pdf_path: Path, store: BulkStore) -> None:
    pages = ["\n".join(p) for p in mini_pages()]
    result = await sync_boletin_tarifario(store, path=str(pdf_path), extractor=lambda _p: pages)
    assert result.data["n_filas_cv"] == 50


# ---------------------------------------------------------------------------- lookup


@pytest.fixture
async def synced(pdf_path: Path, store: BulkStore) -> BulkStore:
    pages = ["\n".join(p) for p in mini_pages()]  # extraction itself is covered above
    await sync_boletin_tarifario(store, path=str(pdf_path), extractor=lambda _p: pages)
    return store


@pytest.mark.anyio
async def test_lookup_single_mercado_comercializador(synced: BulkStore) -> None:
    result = await get_tarifa_boletin(synced, comercializador="Enel Colombia")
    assert_envelope(result)
    d = result.data
    assert (d["periodo"], d["mes_representativo"], d["periodo_previo"]) == (
        "2026-T1",
        "2026-03",
        "2025-T4",
    )
    assert d["cv_cop_kwh"] == 78.38 and d["cv_previo"]["cop_kwh"] == 76.83
    assert d["cu_cop_kwh"] == 786.38 and d["cu_previo"]["mes"] == "2025-12"
    assert d["mercado_tabla_13"] == "BOGOTÁ-CUNDINAMARCA"
    assert any("latest synced bulletin" in a for a in result.assumptions)
    assert any("NOT specific to the comercializador" in a for a in result.assumptions)
    assert any("only mercado" in a for a in result.assumptions)
    assert result.warnings == []


@pytest.mark.anyio
async def test_lookup_multi_mercado_lists_and_does_not_guess(synced: BulkStore) -> None:
    result = await get_tarifa_boletin(synced, comercializador="chec")
    d = result.data
    assert d["cv_cop_kwh"] is None and d["cu_cop_kwh"] is None
    assert [m["mercado"] for m in d["mercados"]] == ["Caldas", "Pereira"]
    assert d["mercados"][1]["cv_cop_kwh"] == 24.47 and d["mercados"][1]["cu_cop_kwh"] == 802.08
    assert any("Several mercados" in w for w in result.warnings)
    chosen = await get_tarifa_boletin(
        synced, comercializador="CHEC", mercado="caldas", trimestre="2026-T1"
    )
    assert chosen.data["cu_cop_kwh"] == 850.19 and chosen.data["cv_cop_kwh"] == 185.29
    assert not any("latest synced" in a for a in chosen.assumptions)


@pytest.mark.anyio
async def test_lookup_accent_insensitive_mercado_and_id(synced: BulkStore) -> None:
    result = await get_tarifa_boletin(synced, id_empresa="2073", mercado="quindio")
    assert result.data["cv_cop_kwh"] == 28.38 and result.data["cu_cop_kwh"] == 834.74
    # id wins even with the '*' used in the bulletin
    assert (await get_tarifa_boletin(synced, id_empresa="502*", mercado="Caldas")).data[
        "comercializador"
    ]["sigla"] == "CHEC"


@pytest.mark.anyio
async def test_lookup_unmatched_mercado_gives_null_cu_with_warning(synced: BulkStore) -> None:
    result = await get_tarifa_boletin(synced, comercializador="vatia")
    assert result.data["mercado"] == "Todos"
    assert result.data["cv_cop_kwh"] == 57.71 and result.data["cu_cop_kwh"] is None
    assert any("Tabla 13 mercados" in w for w in result.warnings)
    assert any("aggregate" in w for w in result.warnings)


@pytest.mark.anyio
async def test_lookup_reports_not_reported_cv(synced: BulkStore) -> None:
    result = await get_tarifa_boletin(synced, comercializador="enelar")
    assert result.data["cv_cop_kwh"] is None and result.data["cv_previo"]["cop_kwh"] == 189.85
    assert any("not reported" in w for w in result.warnings)
    assert result.data["cu_cop_kwh"] is None  # ARAUCA is not in Tabla 13


@pytest.mark.anyio
async def test_lookup_ambiguity_and_errors(synced: BulkStore) -> None:
    with pytest.raises(BadInput, match="ambiguous") as ambiguous:
        await get_tarifa_boletin(synced, comercializador="enel")
    assert "ENEL COLOMBIA" in str(ambiguous.value) and "Enel X Colombia" in str(ambiguous.value)
    with pytest.raises(BadInput, match="comercializador"):
        await get_tarifa_boletin(synced, comercializador="zzz")
    with pytest.raises(BadInput, match="id_empresa"):
        await get_tarifa_boletin(synced, id_empresa="1")
    with pytest.raises(BadInput, match="mercado"):
        await get_tarifa_boletin(synced, comercializador="chec", mercado="narnia")
    with pytest.raises(BadInput, match="trimestre"):
        await get_tarifa_boletin(synced, comercializador="chec", trimestre="2030-T1")
    with pytest.raises(BadInput, match="at least one"):
        await get_tarifa_boletin(synced)
    with pytest.raises(SourceUnavailable):
        await get_tarifa_boletin(None, comercializador="chec")


@pytest.mark.anyio
async def test_lookup_by_mercado_only(synced: BulkStore) -> None:
    result = await get_tarifa_boletin(synced, mercado="Huila")
    assert result.data["cu_cop_kwh"] == 968.88 and result.data["add"] == "ORIENTE"
    with pytest.raises(BadInput, match="Tabla 13"):
        await get_tarifa_boletin(synced, mercado="narnia")
    helper = boletin_lookup(synced, mercado="huila")
    assert helper["mercados"][0].cu is not None


@pytest.mark.anyio
async def test_not_synced_tells_agent_how(store: BulkStore) -> None:
    with pytest.raises(SourceUnavailable, match="sync_boletin_tarifario"):
        await get_tarifa_boletin(store, comercializador="chec")


@pytest.mark.anyio
async def test_tools_over_mcp_session(pdf_path: Path, client_for) -> None:  # type: ignore[no-untyped-def]
    from mcp.shared.memory import create_connected_server_and_client_session
    from solar_mcp_core.config import NREL, SIMEM
    from solar_mcp_economics_co.server import AppContext, create_server

    server = create_server(
        context_factory=lambda: AppContext(
            simem=client_for(SIMEM),
            nrel=client_for(NREL),
            store=BulkStore(":memory:"),
        )
    )
    async with create_connected_server_and_client_session(
        server._mcp_server, raise_exceptions=False
    ) as session:
        early = await session.call_tool("get_tarifa_boletin", {"comercializador": "chec"})
        assert early.isError and "sync_boletin_tarifario" in str(early.content)
        synced_ok = await session.call_tool("sync_boletin_tarifario", {"path": str(pdf_path)})
        assert not synced_ok.isError
        got = await session.call_tool(
            "get_tarifa_boletin", {"comercializador": "chec", "mercado": "Caldas"}
        )
        assert not got.isError and "850.19" in str(got.content)
