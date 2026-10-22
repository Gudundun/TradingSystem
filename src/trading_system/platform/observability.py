import json
from dataclasses import asdict, dataclass
from typing import TextIO

from trading_system.platform.clock import Clock
from trading_system.platform.secrets import SecretRedactor


@dataclass(frozen=True)
class TraceContext:
    trace_id: str
    workflow_run_id: str | None = None
    request_id: str | None = None
    attempt_id: str | None = None


class StructuredLogger:
    """Runtime diagnostics only; this is not authoritative audit persistence."""

    def __init__(self, stream: TextIO, clock: Clock, redactor: SecretRedactor) -> None:
        self.stream = stream
        self.clock = clock
        self.redactor = redactor

    def emit(
        self,
        module: str,
        operation: str,
        context: TraceContext,
        *,
        failure_category: str | None = None,
        duration: float = 0,
        details: object = None,
    ) -> None:
        record = dict(
            timestamp=self.clock.now().isoformat(),
            module=module,
            operation=operation,
            **asdict(context),
            failure_category=failure_category,
            duration=duration,
            details=details,
        )
        self.stream.write(json.dumps(self.redactor.redact(record), ensure_ascii=False) + "\n")
        self.stream.flush()
