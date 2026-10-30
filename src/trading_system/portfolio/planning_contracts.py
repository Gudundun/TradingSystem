"""Portfolio-owned planning ports; exact accounting state is never market valuation."""

from datetime import datetime
from typing import Any, Protocol


class PlanningReader(Protocol):
    def create(
        self, state_ref: dict[str, Any], market_ref: dict[str, Any], as_of: datetime
    ) -> dict[str, Any]: ...

    def read_snapshot(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...

    def assert_current(self, transaction: object, ref: dict[str, Any]) -> None: ...


class ExposureReader(Protocol):
    def operational(self, transaction: object, identity: str) -> dict[str, Any]: ...


class StateProjectionReader(Protocol):
    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...
