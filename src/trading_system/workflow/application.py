"""Bounded runtime use case. Persistence and capability adapters remain replaceable."""

from datetime import datetime
from typing import Any, Protocol

from trading_system.workflow.contracts import Claim


class RuntimeStore(Protocol):
    def recover(self, now: datetime) -> list[str]: ...
    def claim(self, run_id: str, now: datetime) -> Claim | None: ...
    def publish(self, claim: Claim, now: datetime) -> str: ...
    def complete(self, claim: Claim, now: datetime) -> None: ...


class StopSignal(Protocol):
    def is_set(self) -> bool: ...


class Runtime:
    def __init__(self, store: RuntimeStore) -> None:
        self.store = store
        self.active_claim: Claim | None = None

    def tick(self, run_id: str, now: datetime, stop: StopSignal) -> Claim | None:
        # This field is diagnostic context only; recovery uses durable records.
        self.active_claim = None
        # Recovery always precedes dispatch; no in-memory retry queue or timer.
        self.store.recover(now)
        if stop.is_set():
            return None
        claim = self.store.claim(run_id, now)
        if claim is not None:
            self.active_claim = claim
            self.store.publish(claim, now)
            self.store.complete(claim, now)
        return claim


class LocalCapability(Protocol):
    """Explicit local durable-artifact + DB capability, not an external-effect handler.

    The composition root registers an owner adapter. Transaction is opaque here;
    only infrastructure adapters interpret it. validate must reconcile durable
    inputs before recovery is allowed to infer absence of a DB publication.
    """

    environment: str
    definition: str

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None: ...
    def publication(self, transaction: object, completion_id: str) -> str | None: ...
    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str: ...
