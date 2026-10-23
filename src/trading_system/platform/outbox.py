from typing import Protocol


class OutboxWriter(Protocol):
    """Future adapter must append in the owning business transaction.

    T01 defines a port only; no delivery, consumer or Workflow runtime exists.
    """

    def append(self, *, event_id: str, topic: str, payload: bytes) -> None: ...
