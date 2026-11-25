from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from trading_system.platform.cas import IntegrityError


def verified_timestamp(recorded: object, actual: datetime | str) -> str:
    """Keep published spelling only after proving the underlying aware instant."""
    if not isinstance(recorded, str):
        raise IntegrityError("Published timestamp missing or invalid")
    try:
        stored_time = datetime.fromisoformat(recorded)
        actual_time = datetime.fromisoformat(actual) if isinstance(actual, str) else actual
    except ValueError as exc:
        raise IntegrityError("Published timestamp invalid") from exc
    if (
        stored_time.utcoffset() is None
        or actual_time.utcoffset() is None
        or stored_time.astimezone(UTC) != actual_time.astimezone(UTC)
    ):
        raise IntegrityError("Published timestamp does not match authoritative instant")
    return recorded


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True)
class FixedClock:
    instant: datetime

    def __post_init__(self) -> None:
        if self.instant.tzinfo is None or self.instant.utcoffset() is None:
            raise ValueError("Clock requires a timezone-aware instant")

    def now(self) -> datetime:
        return self.instant
