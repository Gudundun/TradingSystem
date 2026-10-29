"""Read-only Owner port for approval inputs; no synthetic permission defaults."""

from typing import Any, Protocol


class PlanReader(Protocol):
    def approval_input(
        self, transaction: object, ref: dict[str, Any], *, historical: bool = False
    ) -> dict[str, Any]: ...
