"""Typed call to the SiMEM PublicData endpoint, chunked to XM's per-request limits."""

from dataclasses import dataclass
from datetime import date

from solar_mcp_core.errors import SourceUnavailable
from solar_mcp_core.http import FetchedResponse, SolarHttpClient

from solar_mcp_economics_co.models import SimemRecord, SimemResponse, chunk_dates

PUBLIC_DATA_PATH = "/backend-files/api/PublicData"
DATASET_PRECIO_BOLSA = "EC6945"
DATASET_CONTRATOS_MC = "A8F4C0"


@dataclass
class DatasetResult:
    name: str
    records: list[SimemRecord]
    fetched: FetchedResponse  # last chunk's fetch (url/retrieved_at/stale)
    any_stale: bool


async def fetch_dataset(
    client: SolarHttpClient,
    *,
    dataset_id: str,
    start: date,
    end: date,
    max_chunk_days: int,
) -> DatasetResult:
    """Sequentially fetch [start, end] in chunks; raise SourceUnavailable on failure."""
    name = ""
    records: list[SimemRecord] = []
    fetched: FetchedResponse | None = None
    any_stale = False
    for chunk_start, chunk_end in chunk_dates(start, end, max_chunk_days):
        fetched = await client.get_json(
            PUBLIC_DATA_PATH,
            {
                "datasetid": dataset_id,
                "startdate": chunk_start.isoformat(),
                "enddate": chunk_end.isoformat(),
            },
        )
        response = SimemResponse.model_validate(fetched.data)
        if not response.success or response.result is None:
            raise SourceUnavailable(
                client.config.name, f"SiMEM reported failure for dataset {dataset_id}"
            )
        name = response.result.name
        records.extend(response.result.records)
        any_stale = any_stale or fetched.stale
    assert fetched is not None  # chunk_dates yields >=1 chunk for a valid range
    return DatasetResult(name=name, records=records, fetched=fetched, any_stale=any_stale)
