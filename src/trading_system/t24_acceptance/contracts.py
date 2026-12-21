"""Strict contracts for the T24 V1 acceptance matrix and governance boundaries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MatrixItemId = Literal[
    "PIT_REPLAY",
    "CORRECTED_DATA_REPLAY",
    "MIGRATION_UPGRADE",
    "PROVIDER_FAILURE",
    "SECRET_LEAKAGE",
    "MODE_ISOLATION",
    "CORPORATE_ACTION_FAIL_CLOSED",
    "RECOVERY_MATRIX",
    "BYD_PROD_SHADOW_CLOSURE",
]

MatrixItemStatus = Literal["PASS", "FAIL", "NOT_RUN"]
TechnicalVerdict = Literal["TECHNICAL_MATRIX_PASSED", "INCOMPLETE", "FAILED"]
SignoffStatus = Literal["PENDING_USER_SIGNOFF"]

MATRIX_ITEM_IDS: tuple[MatrixItemId, ...] = (
    "PIT_REPLAY",
    "CORRECTED_DATA_REPLAY",
    "MIGRATION_UPGRADE",
    "PROVIDER_FAILURE",
    "SECRET_LEAKAGE",
    "MODE_ISOLATION",
    "CORPORATE_ACTION_FAIL_CLOSED",
    "RECOVERY_MATRIX",
    "BYD_PROD_SHADOW_CLOSURE",
)

MATRIX_ITEM_TITLES: dict[MatrixItemId, str] = {
    "PIT_REPLAY": "PIT 历史重放",
    "CORRECTED_DATA_REPLAY": "修正数据后的独立重放",
    "MIGRATION_UPGRADE": "迁移与升级链",
    "PROVIDER_FAILURE": "外部供应商故障降级",
    "SECRET_LEAKAGE": "秘密材料零泄漏",
    "MODE_ISOLATION": "PROD+SHADOW 模式隔离",
    "CORPORATE_ACTION_FAIL_CLOSED": "公司行动 fail-closed 停手",
    "RECOVERY_MATRIX": "备份、恢复与迁移放行",
    "BYD_PROD_SHADOW_CLOSURE": "比亚迪 PROD+SHADOW 闭环",
}


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
    )

    @classmethod
    def model_construct(  # type: ignore[override]
        cls,
        _fields_set: set[str] | None = None,
        **values: Any,
    ) -> Self:
        """Keep even model_construct from bypassing frozen safety rules."""

        del _fields_set
        return cls.model_validate(values)

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        """Validate updates instead of allowing model_copy to forge locked fields."""

        if update is None:
            return super().model_copy(deep=deep)
        merged = self.model_dump()
        merged.update(update)
        return self.__class__.model_validate(merged)


class T24GovernancePolicy(_StrictFrozenModel):
    corporate_action_source: Literal["CNINFO_OFFICIAL_NOTICE_MANUAL_FAIL_CLOSED"] = (
        "CNINFO_OFFICIAL_NOTICE_MANUAL_FAIL_CLOSED"
    )
    held_fill_disposition_authority: Literal["HUMAN_ONLY_EXPLICIT_REASON"] = (
        "HUMAN_ONLY_EXPLICIT_REASON"
    )
    designated_human_operator: str = Field(default="tanghulu", min_length=1)
    broker_connected: Literal[False] = False
    paper_live_enabled: Literal[False] = False
    investment_value: Literal["UNKNOWN"] = "UNKNOWN"


class T24MatrixItem(_StrictFrozenModel):
    item_id: MatrixItemId
    title: str
    status: MatrixItemStatus
    evidence: tuple[str, ...]
    caveats: tuple[str, ...] = ()


class Pg18HardeningAudit(_StrictFrozenModel):
    cluster_root: str
    pg_running: bool
    database: str | None
    app_user: str | None
    alembic_version: tuple[str, ...]
    alembic_ok: bool
    triggers_count: int = Field(ge=0)
    triggers_ok: bool
    grants_append_only_ok: bool
    non_shadow_rows: int = Field(ge=0)
    t19_passed_run_id: str | None
    t19_receipt_sha256: str | None
    t23_maturity: str | None
    t23_succeeded_runs: int = Field(ge=0)
    errors: tuple[str, ...] = ()


def pg18_audit_hard_violation(audit: Pg18HardeningAudit) -> bool:
    """Hard red lines that can never be softened into an incomplete verdict."""

    return audit.non_shadow_rows > 0 or not audit.grants_append_only_ok or not audit.triggers_ok


def pg18_audit_ready(audit: Pg18HardeningAudit) -> bool:
    """Return whether a live snapshot satisfies every V1 PG18 closure condition."""

    return (
        audit.pg_running
        and audit.database is not None
        and audit.app_user is not None
        and audit.alembic_version == ("0026_scheduler",)
        and audit.alembic_ok
        and audit.triggers_count == 12
        and audit.triggers_ok
        and audit.grants_append_only_ok
        and audit.non_shadow_rows == 0
        and audit.t19_passed_run_id is not None
        and audit.t19_receipt_sha256 is not None
        and audit.t23_maturity == "PROD_SHADOW_AUTOMATED"
        and audit.t23_succeeded_runs > 0
        and not audit.errors
    )


def expected_technical_verdict(
    items: Sequence[T24MatrixItem],
    pg18_audit: Pg18HardeningAudit | None,
) -> TechnicalVerdict:
    """Compute the only verdict allowed for the given matrix and PG18 snapshot."""

    if any(item.status == "FAIL" for item in items) or (
        pg18_audit is not None and pg18_audit_hard_violation(pg18_audit)
    ):
        return "FAILED"
    if pg18_audit is not None and not pg18_audit_ready(pg18_audit):
        return "INCOMPLETE"
    if len(items) == len(MATRIX_ITEM_IDS) and all(item.status == "PASS" for item in items):
        return "TECHNICAL_MATRIX_PASSED"
    return "INCOMPLETE"


class T24AcceptanceReport(_StrictFrozenModel):
    schema_version: Literal["t24.v1-acceptance@1"] = "t24.v1-acceptance@1"
    evaluated_at: datetime
    git_head: str = Field(min_length=1)
    policy: T24GovernancePolicy
    items: tuple[T24MatrixItem, ...]
    passed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    not_run_count: int = Field(ge=0)
    technical_verdict: TechnicalVerdict
    signoff_status: SignoffStatus = "PENDING_USER_SIGNOFF"
    pg18_audit: Pg18HardeningAudit | None = None
    report_sha256: str

    @field_validator("evaluated_at")
    @classmethod
    def _require_aware_evaluated_at(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("evaluated_at must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _validate_matrix_integrity(self) -> T24AcceptanceReport:
        item_ids = [item.item_id for item in self.items]
        missing = [item_id for item_id in MATRIX_ITEM_IDS if item_id not in item_ids]
        duplicates = sorted({item_id for item_id in item_ids if item_ids.count(item_id) > 1})
        if len(item_ids) != len(MATRIX_ITEM_IDS) or missing or duplicates:
            raise ValueError(
                "V1 acceptance matrix must cover exactly all 9 items without duplicates; "
                f"missing={missing}, duplicates={duplicates}"
            )

        expected_counts = (
            sum(item.status == "PASS" for item in self.items),
            sum(item.status == "FAIL" for item in self.items),
            sum(item.status == "NOT_RUN" for item in self.items),
        )
        actual_counts = (self.passed_count, self.failed_count, self.not_run_count)
        if actual_counts != expected_counts:
            raise ValueError(
                "V1 acceptance counts do not match item statuses; "
                f"expected={expected_counts}, actual={actual_counts}"
            )

        expected_verdict = expected_technical_verdict(self.items, self.pg18_audit)
        if self.technical_verdict != expected_verdict:
            raise ValueError(
                "V1 technical_verdict does not match matrix and PG18 audit; "
                f"expected={expected_verdict}, actual={self.technical_verdict}"
            )
        return self
