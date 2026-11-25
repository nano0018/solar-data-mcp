"""Pure-logic tests: version precedence, date chunking, input validation (no HTTP)."""

from collections.abc import Callable
from datetime import date, timedelta

import pytest
from solar_mcp_core.config import SIMEM, SourceConfig
from solar_mcp_core.errors import BadInput
from solar_mcp_core.http import SolarHttpClient
from solar_mcp_economics_co.models import (
    PrecioContratosQuery,
    SimemRecord,
    chunk_dates,
    pick_final_versions,
    version_rank,
)
from solar_mcp_economics_co.tools.get_precio_bolsa import get_precio_bolsa
from solar_mcp_economics_co.tools.get_precio_contratos_mc import get_precio_contratos_mc

ClientFor = Callable[[SourceConfig], SolarHttpClient]


def rec(version: str, valor: float, ts: str = "2026-10-01", var: str = "X") -> SimemRecord:
    return SimemRecord(CodigoVariable=var, Version=version, Valor=valor, FechaInicio=ts)


def test_version_precedence_order() -> None:
    ranks = [version_rank(v) for v in ("TXF", "TXR", "TX3", "TX2", "TX1", "ZZ")]
    assert ranks == sorted(ranks, reverse=True)
    assert version_rank("ZZ") == -1


def test_pick_final_versions_keeps_most_final_per_key() -> None:
    chosen = pick_final_versions(
        [
            rec("TX1", 1),
            rec("TXF", 4),
            rec("TXR", 3),
            rec("TX2", 2),
            rec("TX1", 10, ts="2026-11-01"),
            rec("ZZ", 11, ts="2026-11-01"),
            rec("TX1", 20, var="Y"),
        ]
    )
    assert chosen[("X", "2026-10-01")].Valor == 4
    assert chosen[("X", "2026-11-01")].Version == "TX1"  # unknown ranks lowest
    assert chosen[("Y", "2026-10-01")].Valor == 20


def test_pick_final_versions_skips_records_without_timestamp() -> None:
    bare = SimemRecord(CodigoVariable="X", Version="TXF", Valor=1.0)
    assert pick_final_versions([bare]) == {}


def test_chunk_dates() -> None:
    d = date(2026, 1, 1)
    assert chunk_dates(d, d, 31) == [(d, d)]
    chunks = chunk_dates(d, d + timedelta(days=61), 31)  # 62 days
    assert len(chunks) == 2
    assert chunks[0] == (d, d + timedelta(days=30))
    assert chunks[1][0] == d + timedelta(days=31)
    assert chunks[-1][1] == d + timedelta(days=61)
    assert len(chunk_dates(d, d + timedelta(days=62), 31)) == 3
    with pytest.raises(ValueError):
        chunk_dates(d, d - timedelta(days=1), 31)


def test_contract_query_month_bounds() -> None:
    q = PrecioContratosQuery.model_validate({"start_month": "2024-02", "end_month": "2024-12"})
    assert q.start_date == date(2024, 2, 1)
    assert q.end_date == date(2024, 12, 31)
    q2 = PrecioContratosQuery.model_validate({"start_month": "2024-02", "end_month": "2024-02"})
    assert q2.end_date == date(2024, 2, 29)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"start_date": "20-11-2026"}, "start_date"),
        ({"start_date": "2026-11-20", "end_date": "nope"}, "end_date"),
        ({"start_date": "2026-11-20", "end_date": "2026-11-19"}, "start_date"),
        ({"start_date": "2026-11-20", "end_date": "2999-01-01"}, "end_date"),
        ({"start_date": "2024-01-01", "end_date": "2025-06-01"}, "end_date"),
        ({"start_date": "2026-11-20", "variable": "PB_X"}, "variable"),
    ],
)
async def test_bolsa_validation_before_http(
    client_for: ClientFor, kwargs: dict[str, str], field: str
) -> None:
    with pytest.raises(BadInput, match=field):
        await get_precio_bolsa(client_for(SIMEM), **kwargs)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"start_month": "2026-13"}, "start_month"),
        ({"start_month": "2026-10", "end_month": "2026-9"}, "end_month"),
        ({"start_month": "2026-10", "end_month": "2026-09"}, "start_month"),
        ({"start_month": "2026-10", "end_month": "2999-01"}, "end_month"),
    ],
)
async def test_contratos_validation_before_http(
    client_for: ClientFor, kwargs: dict[str, str], field: str
) -> None:
    with pytest.raises(BadInput, match=field):
        await get_precio_contratos_mc(client_for(SIMEM), **kwargs)
