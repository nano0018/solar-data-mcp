"""Input validation and response models for the SiMEM (XM) endpoints.

Inputs are validated with pydantic BEFORE any HTTP call; `ValidationError`s are
re-raised as core's `BadInput` naming the offending field. Pure helpers here
(`pick_final_versions`, `chunk_dates`) carry the version-precedence and
request-chunking rules so they are unit-testable without HTTP.
"""

import re
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator
from solar_mcp_core.errors import BadInput

Variable = Literal["PB_Nal", "PB_Int", "PB_Tie"]
DEFAULT_VARIABLE: Variable = "PB_Nal"

MAX_BOLSA_DAYS = 366
MAX_HOURLY_CHUNK_DAYS = 31  # XM limit per request for Horaria/Diaria datasets
MAX_MONTHLY_CHUNK_DAYS = 731  # XM limit per request for Semanal/Mensual datasets

# Most final first. TX3 is not in the brief but appears in live MC data as an
# intermediate settlement run; it ranks between TXR and TX2.
VERSION_PRECEDENCE = ("TXF", "TXR", "TX3", "TX2", "TX1")

BOGOTA = ZoneInfo("America/Bogota")

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def bogota_today() -> date:
    """Today's date in Colombian local time (SiMEM publishes by Bogota calendar day)."""
    return datetime.now(tz=BOGOTA).date()


def version_rank(version: str) -> int:
    """Higher is more final; unknown versions rank lowest (-1)."""
    if version in VERSION_PRECEDENCE:
        return len(VERSION_PRECEDENCE) - VERSION_PRECEDENCE.index(version)
    return -1


class SimemRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    CodigoVariable: str
    Version: str
    Valor: float
    UnidadMedida: str | None = None
    FechaHora: str | None = None  # hourly datasets
    FechaInicio: str | None = None  # monthly datasets

    @property
    def timestamp(self) -> str | None:
        return self.FechaHora or self.FechaInicio


class SimemResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = "SiMEM dataset"
    records: list[SimemRecord] = []


class SimemResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    success: bool
    result: SimemResult | None = None


def pick_final_versions(
    records: list[SimemRecord],
) -> dict[tuple[str, str], SimemRecord]:
    """Keep the most final version per (variable, timestamp).

    Records without a timestamp are skipped.
    """
    chosen: dict[tuple[str, str], SimemRecord] = {}
    for rec in records:
        ts = rec.timestamp
        if ts is None:
            continue
        key = (rec.CodigoVariable, ts)
        current = chosen.get(key)
        if current is None or version_rank(rec.Version) > version_rank(current.Version):
            chosen[key] = rec
    return chosen


def chunk_dates(start: date, end: date, max_days: int) -> list[tuple[date, date]]:
    """Split inclusive [start, end] into consecutive windows of <= max_days days."""
    if end < start:
        raise ValueError("end before start")
    chunks: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=max_days - 1), end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def _parse_iso(value: Any) -> date:
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError("must be an ISO date string YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("must be an ISO date YYYY-MM-DD") from None


class PrecioBolsaQuery(BaseModel):
    start_date: date
    end_date: date
    variable: Variable

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _iso(cls, value: Any) -> date:
        return _parse_iso(value)

    @model_validator(mode="after")
    def _range(self) -> "PrecioBolsaQuery":
        if self.start_date > self.end_date:
            raise ValueError("start_date must be on or before end_date")
        if self.end_date > bogota_today():
            raise ValueError("end_date must not be in the future")
        if (self.end_date - self.start_date).days + 1 > MAX_BOLSA_DAYS:
            raise ValueError(f"end_date: range must be at most {MAX_BOLSA_DAYS} days")
        return self


def _parse_month(value: Any) -> date:
    if not isinstance(value, str) or not _MONTH_RE.match(value):
        raise ValueError("must be a month YYYY-MM")
    return date(int(value[:4]), int(value[5:7]), 1)


class PrecioContratosQuery(BaseModel):
    start_month: date
    end_month: date

    @field_validator("start_month", "end_month", mode="before")
    @classmethod
    def _month(cls, value: Any) -> date:
        return _parse_month(value)

    @model_validator(mode="after")
    def _range(self) -> "PrecioContratosQuery":
        if self.start_month > self.end_month:
            raise ValueError("start_month must be on or before end_month")
        today = bogota_today()
        if self.end_month > date(today.year, today.month, 1):
            raise ValueError("end_month must not be in the future")
        return self

    @property
    def start_date(self) -> date:
        return self.start_month

    @property
    def end_date(self) -> date:
        first_of_next = date(
            self.end_month.year + self.end_month.month // 12,
            self.end_month.month % 12 + 1,
            1,
        )
        return first_of_next - timedelta(days=1)


def to_bad_input(exc: ValidationError, values: dict[str, Any]) -> BadInput:
    """Convert the first pydantic error into core's BadInput naming the field.

    Model-level validators carry no field location; their messages name the
    field they concern ("end_date must not be ...").
    """
    err = exc.errors()[0]
    msg = str(err["msg"]).removeprefix("Value error, ")
    field = str(err["loc"][0]) if err["loc"] else ""
    if field not in values:
        field = next((k for k in values if msg.startswith(k)), next(iter(values)))
    return BadInput(field=field, value=values.get(field), allowed=msg)
