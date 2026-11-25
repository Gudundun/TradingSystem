"""T03 RAW evidence intake contract. No financial extraction or PIT promotion."""

import re
from datetime import date, datetime
from typing import Any, Literal, Protocol, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFINITION = "t03.byd-raw@1"
OPERATION = "de.receive-byd-raw@1"


class MarketSnapshotReader(Protocol):
    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Source(FrozenModel):
    source_id: Literal["SZSE", "CNINFO"]
    role: Literal["PRIMARY", "VERIFICATION"]
    url: str

    @model_validator(mode="after")
    def identity(self) -> Self:
        expected = {"SZSE": ("PRIMARY", "szse.cn"), "CNINFO": ("VERIFICATION", "cninfo.com.cn")}
        role, domain = expected[self.source_id]
        parsed = urlsplit(self.url)
        host = parsed.hostname or ""
        if (
            self.role != role
            or parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 443}
            or not parsed.path
            or parsed.fragment
            or not (host == domain or host.endswith("." + domain))
        ):
            raise ValueError("Source identity/role/official URL mismatch")
        return self


class SourceUsage(FrozenModel):
    # Versioned, supplied evidence is required; these assertions are not a legal determination.
    basis_kind: Literal["SYNTHETIC_FIXTURE", "REVIEWED_SOURCE_USAGE"]
    actor: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    jurisdiction: str = Field(min_length=1)
    recipient: Literal["LOCAL_ONLY"]
    retention: str = Field(min_length=1)
    deletion: str = Field(min_length=1)
    reviewed_by: str = Field(min_length=1)
    reviewed_at: datetime
    allowed_uses: tuple[Literal["RECEIVE", "STORE", "METADATA", "LOCAL_DISPLAY"], ...]

    @model_validator(mode="after")
    def scope(self) -> Self:
        if self.reviewed_at.utcoffset() is None or set(self.allowed_uses) != {
            "RECEIVE",
            "STORE",
            "METADATA",
            "LOCAL_DISPLAY",
        }:
            raise ValueError("Explicit local use permissions and aware review time required")
        return self


class Submission(FrozenModel):
    contract_version: Literal["t03.raw-intake@1"]
    instrument: Literal["002594.SZ"]
    report: Literal["2026Q1"]
    announcement: Literal["2026-019"]
    fixture: bool
    identity_attested_by: str = Field(min_length=1)
    sources: tuple[Source, ...]
    usage: SourceUsage
    published_at: str | None = None
    published_precision: Literal["UNKNOWN", "DATE", "MINUTE", "SECOND"] = "UNKNOWN"
    published_timezone_known: bool | None = None
    first_observed_at: datetime | None = None
    cutoff: datetime | None = None

    @model_validator(mode="after")
    def semantics(self) -> Self:
        ids = [s.source_id for s in self.sources]
        if "SZSE" not in ids or len(ids) != len(set(ids)):
            raise ValueError("Exactly one Primary and at most one Verification required")
        if self.fixture != (self.usage.basis_kind == "SYNTHETIC_FIXTURE"):
            raise ValueError("Fixture must never be promoted to real input")
        for value in (self.first_observed_at, self.cutoff):
            if value is not None and value.utcoffset() is None:
                raise ValueError("Aware time required")
        if self.published_precision == "UNKNOWN":
            if self.published_at is not None or self.published_timezone_known is not None:
                raise ValueError("Unknown publication time must be null")
        elif self.published_precision == "DATE":
            if (
                self.published_at is None
                or date.fromisoformat(self.published_at).isoformat() != self.published_at
                or self.published_timezone_known is not None
            ):
                raise ValueError("Date-only publication must retain date precision")
        else:
            seconds = r":\d{2}" if self.published_precision == "SECOND" else ""
            pattern = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}" + seconds + r"(?:Z|[+-]\d{2}:\d{2})?"
            if self.published_at is None or not re.fullmatch(pattern, self.published_at):
                raise ValueError("Keep the actual publication precision; do not infer units")
            parsed = datetime.fromisoformat(self.published_at)
            if self.published_timezone_known is not (parsed.utcoffset() is not None):
                raise ValueError("Explicitly preserve whether the source timezone is known")
        return self
