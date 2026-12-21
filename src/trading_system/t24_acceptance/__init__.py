"""T24 V1 hardening and acceptance verification contracts."""

from trading_system.t24_acceptance.contracts import (
    MATRIX_ITEM_IDS,
    MatrixItemId,
    MatrixItemStatus,
    Pg18HardeningAudit,
    T24AcceptanceReport,
    T24GovernancePolicy,
    T24MatrixItem,
)
from trading_system.t24_acceptance.verifier import (
    build_default_matrix_from_audit,
    compute_report_sha256,
    evaluate_v1_acceptance_matrix,
    inspect_prod_shadow_pg18,
)

__all__ = [
    "MATRIX_ITEM_IDS",
    "MatrixItemId",
    "MatrixItemStatus",
    "Pg18HardeningAudit",
    "T24AcceptanceReport",
    "T24GovernancePolicy",
    "T24MatrixItem",
    "build_default_matrix_from_audit",
    "compute_report_sha256",
    "evaluate_v1_acceptance_matrix",
    "inspect_prod_shadow_pg18",
]
