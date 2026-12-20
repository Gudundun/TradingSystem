"""Immutable contracts for the T23 automated production shadow scheduler."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CatchUpPolicy = Literal["RUN_LATEST", "RUN_ALL", "SKIP", "RECONCILE"]
ScheduleState = Literal["ACTIVE", "PAUSED"]
RunTiming = Literal[
    "ON_TIME",
    "CATCH_UP",
    "MANUAL",
    "SKIPPED_CLOSED",
    "SKIPPED_PAUSED",
    "EXPIRED",
]
TriggerSource = Literal["WORKBENCH_AUTO", "MANUAL_TICK", "TASK_SCHEDULER", "CLI"]
T23Maturity = Literal[
    "BLOCKED_T19_PREREQUISITE",
    "PROD_SHADOW_MANUAL_READY_FOR_T23",
    "PROD_SHADOW_AUTOMATED",
]

_SYMBOL_PATTERN = re.compile(r"^[0-9]{6}\.(?:SH|SZ|BJ)$")
_DUE_TIME_PATTERN = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"


class T23PrerequisiteError(RuntimeError):
    """Raised when a verified T19 PROD_SHADOW_MANUAL_PASSED run is absent."""


class T23SafetyError(ValueError):
    """Raised when a caller attempts to weaken the permanently locked shadow mode."""


def _assert_shadow_lock(data: Mapping[Any, Any]) -> None:
    if data.get("portfolio_mode", "SHADOW") != "SHADOW":
        raise T23SafetyError("T23 portfolio_mode is permanently locked to SHADOW")
    if data.get("execution_mode", "SHADOW") != "SHADOW":
        raise T23SafetyError("T23 execution_mode is permanently locked to SHADOW")
    if data.get("broker_connected", False) is not False:
        raise T23SafetyError("T23 broker_connected must remain False")
    if data.get("auto_order_execution", False) is not False:
        raise T23SafetyError("T23 auto_order_execution must remain False")
    if data.get("human_approval_required_for_action", True) is not True:
        raise T23SafetyError("T23 human_approval_required_for_action must remain True")


class _FrozenContract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
    )


class T23Mode(_FrozenContract):
    """Safety mode that structurally excludes PAPER, LIVE, and broker connectivity."""

    environment: Literal["PROD", "TEST"] = "PROD"
    portfolio_mode: Literal["SHADOW"] = "SHADOW"
    execution_mode: Literal["SHADOW"] = "SHADOW"
    broker_connected: Literal[False] = False
    auto_order_execution: Literal[False] = False
    human_approval_required_for_action: Literal[True] = True

    def __init__(self, **data: Any) -> None:
        _assert_shadow_lock(data)
        super().__init__(**data)

    @classmethod
    def model_validate(
        cls,
        obj: Any,
        *,
        strict: bool | None = None,
        extra: Any = None,
        from_attributes: bool | None = None,
        context: Any | None = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> T23Mode:
        if isinstance(obj, Mapping):
            _assert_shadow_lock(obj)
        return super().model_validate(
            obj,
            strict=strict,
            extra=extra,
            from_attributes=from_attributes,
            context=context,
            by_alias=by_alias,
            by_name=by_name,
        )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> T23Mode:
        if update is None:
            return super().model_copy(deep=deep)
        merged = self.model_dump()
        merged.update(update)
        return T23Mode(**merged)

    @model_validator(mode="before")
    @classmethod
    def _reject_unsafe_mode(cls, value: Any) -> Any:
        if isinstance(value, Mapping):
            data = dict(value)
            _assert_shadow_lock(data)
            return data
        return value


class T19PrerequisiteProof(_FrozenContract):
    run_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    report_period: str = Field(min_length=1)
    status: Literal["PROD_SHADOW_MANUAL_PASSED"]
    final_receipt_sha256: str = Field(min_length=1)
    approved_gates: tuple[str, ...]
    verified_at: datetime


class T23ScheduleSpec(_FrozenContract):
    schema_version: Literal["t23.schedule@1"] = "t23.schedule@1"
    schedule_id: str = Field(min_length=1)
    version: int = Field(gt=0)
    created_at: datetime
    mode: T23Mode = Field(default_factory=T23Mode)
    symbols: tuple[str, ...] = ("002594.SZ",)
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    local_due_time: str = Field(default="15:30", pattern=_DUE_TIME_PATTERN)
    on_time_seconds: int = Field(default=3600, ge=1, le=86400)
    catch_up_days: int = Field(default=7, ge=1, le=30)
    catch_up_policy: CatchUpPolicy = "RUN_LATEST"
    prerequisite_t19_run_id: str = Field(min_length=1)
    prerequisite_t19_receipt_sha256: str = Field(min_length=1)
    notes: str = ""

    @field_validator("symbols")
    @classmethod
    def _validate_symbols(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("T23 requires at least one symbol")
        if any(_SYMBOL_PATTERN.fullmatch(symbol) is None for symbol in value):
            raise ValueError("T23 symbols must be six digits followed by .SH, .SZ, or .BJ")
        if len(set(value)) != len(value):
            raise ValueError("T23 symbols must be unique")
        return value


class T23StateEvent(_FrozenContract):
    event_id: str = Field(min_length=1)
    schedule_id: str = Field(min_length=1)
    state: ScheduleState
    operator: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    recorded_at: datetime


class T23HealthCheckItem(_FrozenContract):
    name: str = Field(min_length=1)
    status: Literal["PASS", "WARN", "FAIL"]
    detail: str


class T23SymbolObservation(_FrozenContract):
    symbol: str = Field(min_length=1)
    quote_status: Literal["OK", "UNAVAILABLE"]
    last_price: float | None
    pre_close: float | None
    change_pct: float | None
    quote_at: str | None
    announcements_checked: bool
    recent_announcements_count: int = Field(ge=0)
    latest_announcement_title: str | None
    latest_announcement_date: str | None
    reevaluation_suggested: bool
    reevaluation_reasons: tuple[str, ...]

    @field_validator("last_price", "pre_close", "change_pct")
    @classmethod
    def _finite_float(cls, value: float | None) -> float | None:
        if value is not None and not (-float("inf") < value < float("inf")):
            raise ValueError("T23 observations require finite numeric values")
        return value


class T23ShadowRunRecord(_FrozenContract):
    schema_version: Literal["t23.shadow-run@1"] = "t23.shadow-run@1"
    run_id: str = Field(min_length=1)
    schedule_id: str = Field(min_length=1)
    logical_date: date
    timing: RunTiming
    trigger_source: TriggerSource
    started_at: datetime
    finished_at: datetime
    mode: T23Mode
    calendar_status: Literal["OPEN", "CLOSED", "UNKNOWN"]
    calendar_provider: str
    health_ok: bool
    health_checks: tuple[T23HealthCheckItem, ...]
    observations: tuple[T23SymbolObservation, ...]
    reevaluation_required: bool
    reevaluation_summary: str
    outcome: Literal["SUCCEEDED", "SKIPPED", "DEGRADED", "FAILED"]
    dry_run: bool = False
    receipt_sha256: str = Field(min_length=1)
    notes: str = ""


class T23DuePlan(_FrozenContract):
    as_of: datetime
    today: date
    today_calendar_status: Literal["OPEN", "CLOSED", "UNKNOWN"]
    today_due_at: datetime
    is_due_today: bool
    pending_catchup_dates: tuple[date, ...]
    target_dates_to_run: tuple[date, ...]
    next_open_date: date | None
    next_due_at: datetime | None
    reason: str


class T23StatusSnapshot(_FrozenContract):
    maturity: T23Maturity
    mode: T23Mode
    prerequisite_verified: bool
    prerequisite_error: str | None
    prerequisite_proof: T19PrerequisiteProof | None
    schedule: T23ScheduleSpec | None
    current_state: ScheduleState | None
    state_events: tuple[T23StateEvent, ...]
    due_plan: T23DuePlan | None
    total_runs: int = Field(ge=0)
    succeeded_runs: int = Field(ge=0)
    recent_runs: tuple[T23ShadowRunRecord, ...]
    latest_health_ok: bool | None
    broker_connected: Literal[False] = False
