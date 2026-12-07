"""Closed TEST MarketBehavior declarations; thresholds belong to the Producer."""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trading_system.de.application import ExactRef
from trading_system.portfolio.contracts import PortfolioStateRef


class TriggerHistoryReader(Protocol):
    def read_in(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


class TriggerReader(TriggerHistoryReader, Protocol):
    def eligible(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


def encoded(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def aware(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("Aware monitoring time required")
    return value


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class MonitoringSpec(Record):
    contract_version: Literal["monitoring.spec@1"]
    context: Literal["MarketBehavior"]
    producer: Literal["TEST:portfolio-operator"]
    rule_id: str = Field(min_length=1, max_length=100)
    version: str = Field(pattern=r"^[1-9][0-9]*$")
    environment: Literal["TEST"]
    portfolio_mode: Literal["SHADOW"]
    portfolio_id: str = Field(min_length=1, max_length=200)
    instrument: Literal["002594.SZ"]
    currency: Literal["CNY"]
    price_basis: Literal["UNADJUSTED"]
    session_close: Literal["15:00:00"]
    threshold: Decimal = Field(gt=0, allow_inf_nan=False)
    max_age_seconds: int = Field(gt=0)
    effective_at: datetime
    expires_at: datetime

    _times = field_validator("effective_at", "expires_at")(aware)

    @field_validator("threshold", mode="before")
    @classmethod
    def exact_price(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
            raise ValueError("Exact threshold required")
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("Exact threshold required") from exc

    @model_validator(mode="after")
    def validity(self) -> Self:
        if self.effective_at >= self.expires_at:
            raise ValueError("Invalid rule validity")
        return self

    def content(self) -> dict[str, Any]:
        body = self.model_dump(mode="json")
        price = format(self.threshold, "f")
        body["threshold"] = price.rstrip("0").rstrip(".") if "." in price else price
        body["effective_at"] = self.effective_at.astimezone(UTC).isoformat()
        body["expires_at"] = self.expires_at.astimezone(UTC).isoformat()
        return body

    def ref(self) -> dict[str, str]:
        return {
            "producer": self.producer,
            "rule_id": self.rule_id,
            "version": self.version,
            "content_hash": digest(self.content()),
        }


class ObservationCommand(Record):
    rule_ref: dict[str, str]
    previous: ExactRef | None
    current: ExactRef | None
    state_ref: PortfolioStateRef | None
    cutoff_at: datetime

    _time = field_validator("cutoff_at")(aware)


class ProducerRegistry(Record):
    """Explicit versioned composition input, never accepted in an Observation."""

    contract_version: Literal["portfolio.monitoring-producers@1"]
    environment: Literal["TEST"]
    portfolio_mode: Literal["SHADOW"]
    portfolio_id: str
    rules: tuple[MonitoringSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def bindings(self) -> Self:
        if any(r.portfolio_id != self.portfolio_id for r in self.rules):
            raise ValueError("Producer registry portfolio mismatch")
        if len({(r.producer, r.rule_id, r.version) for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate registered rule identity")
        return self
