"""sync_boletin_tarifario: load a user-downloaded Superservicios Boletin Tarifario PDF."""

import asyncio
import hashlib
from collections.abc import Callable
from pathlib import Path

from solar_mcp_core import units
from solar_mcp_core.bulk import BulkStore, sync_result
from solar_mcp_core.envelope import ToolResult
from solar_mcp_core.errors import BadInput, SourceUnavailable
from solar_mcp_core.localfile import resolve_local_file

from solar_mcp_economics_co.boletin_parse import MAX_PAGES, parse_boletin
from solar_mcp_economics_co.boletin_store import DATASET_PREFIX, store_boletin

MIN_BYTES = 1024
MAX_BYTES = 50 * 1024**2
SOURCE_URL = "https://www.superservicios.gov.co"
LICENSE_NOTE = "Superservicios (SSPD) public bulletin; PDF downloaded by the user"

Extractor = Callable[[Path], list[str]]


def extract_pdf_pages(path: Path) -> list[str]:
    """Text of every page via pypdf; BadInput when the file is not a readable PDF."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise BadInput(field="path", value=path.name, allowed="an unencrypted PDF")
        if len(reader.pages) > MAX_PAGES:
            raise BadInput(
                field="path",
                value=path.name,
                allowed=f"a PDF of at most {MAX_PAGES} pages (this one has {len(reader.pages)})",
            )
        return [page.extract_text() or "" for page in reader.pages]
    except BadInput:
        raise
    except Exception as exc:
        raise BadInput(
            field="path", value=path.name, allowed=f"a readable PDF ({type(exc).__name__})"
        ) from exc


async def sync_boletin_tarifario(
    store: BulkStore | None, *, path: str, extractor: Extractor | None = None
) -> ToolResult:
    if store is None:
        raise SourceUnavailable("bulk store", "no BulkStore configured")
    resolved = resolve_local_file(
        path,
        suffixes=(".pdf",),
        field="path",
        min_bytes=MIN_BYTES,
        max_bytes=MAX_BYTES,
        magic=b"%PDF-",
    )
    sha256 = hashlib.sha256(resolved.read_bytes()).hexdigest()
    pages = await asyncio.to_thread(extractor or extract_pdf_pages, resolved)
    parsed = parse_boletin(pages, resolved.name)  # raises before anything is stored
    async with store.write_lock:
        vintage = await asyncio.to_thread(
            store_boletin, store, parsed, file_name=resolved.name, sha256=sha256
        )
    counts = {
        "n_mercados_cu": len(parsed.cu_rows),
        "n_filas_cv": len(parsed.cv_rows),
        "n_comercializadores": len(parsed.comercializadores),
    }
    result = sync_result(
        dataset=DATASET_PREFIX + parsed.quarter.label,
        rows_loaded=sum(counts.values()),
        vintage=vintage,
        source_name=f"Superservicios - Boletin Tarifario Energia Electrica {parsed.quarter.label}",
        source_url=SOURCE_URL,
        license_note=LICENSE_NOTE,
        assumptions=[
            f"period {parsed.quarter.label} (representative month {parsed.quarter.month}) read "
            f"from the cover and the column headers; the previous quarter "
            f"{parsed.previous.label} is stored from the same bulletin",
            "'0,00' and '-' values are treated as not reported (stored empty)",
            "sigla vs razon social in Tablas 3-6 separated heuristically: repeated sigla, "
            "known two-word siglas, else the first token",
            f"re-syncing {parsed.quarter.label} replaces it; other quarters are kept",
        ],
        extra_data={
            "trimestre": parsed.quarter.label,
            "mes_representativo": parsed.quarter.month,
            "trimestre_anterior": parsed.previous.label,
            "archivo": resolved.name,
            "sha256": sha256,
        },
    )
    result.data.update(counts)
    for key in counts:
        result.units[key] = units.COUNT
    result.warnings.extend(parsed.warnings)
    return result
