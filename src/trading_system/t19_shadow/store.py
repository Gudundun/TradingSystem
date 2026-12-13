"""Append-only immutable SQLite + LocalCAS store for T19 4-gate shadow runs."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from trading_system.platform.cas import LocalCAS
from trading_system.t19_shadow.contracts import (
    Gate1EvidencePayload,
    Gate2ResearchPayload,
    Gate3DecisionPlanPayload,
    Gate4ActionLedgerPayload,
    GateDecisionRecord,
    GateName,
    GateVerdict,
    RunStatus,
    T19Mode,
    T19ShadowRunSnapshot,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS t19_runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    environment TEXT NOT NULL CHECK (environment IN ('PROD', 'TEST', 'DEV')),
    portfolio_mode TEXT NOT NULL CHECK (portfolio_mode = 'SHADOW'),
    execution_mode TEXT NOT NULL CHECK (execution_mode = 'SHADOW'),
    approval_path TEXT NOT NULL CHECK (approval_path = 'HUMAN'),
    symbol TEXT NOT NULL,
    initial_cash_cny TEXT NOT NULL,
    report_period TEXT NOT NULL,
    announcement_no TEXT NOT NULL,
    pdf_filename TEXT NOT NULL,
    pdf_sha256 TEXT NOT NULL,
    pdf_cas_key TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS t19_gate_artifacts (
    artifact_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES t19_runs(run_id),
    gate TEXT NOT NULL CHECK (
        gate IN (
            'GATE_1_EVIDENCE',
            'GATE_2_RESEARCH',
            'GATE_3_DECISION_PLAN',
            'GATE_4_ACTION_LEDGER'
        )
    ),
    created_at TEXT NOT NULL,
    payload_cas_key TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (run_id, gate)
);

CREATE TABLE IF NOT EXISTS t19_gate_decisions (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES t19_runs(run_id),
    gate TEXT NOT NULL CHECK (
        gate IN (
            'GATE_1_EVIDENCE',
            'GATE_2_RESEARCH',
            'GATE_3_DECISION_PLAN',
            'GATE_4_ACTION_LEDGER'
        )
    ),
    verdict TEXT NOT NULL CHECK (verdict IN ('APPROVE', 'REJECT')),
    reviewer TEXT NOT NULL,
    notes TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL,
    UNIQUE (run_id, gate)
);

CREATE TRIGGER IF NOT EXISTS trg_t19_runs_no_update
BEFORE UPDATE ON t19_runs
BEGIN
    SELECT RAISE(ABORT, 't19_runs is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t19_runs_no_delete
BEFORE DELETE ON t19_runs
BEGIN
    SELECT RAISE(ABORT, 't19_runs is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t19_artifacts_no_update
BEFORE UPDATE ON t19_gate_artifacts
BEGIN
    SELECT RAISE(ABORT, 't19_gate_artifacts is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t19_artifacts_no_delete
BEFORE DELETE ON t19_gate_artifacts
BEGIN
    SELECT RAISE(ABORT, 't19_gate_artifacts is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t19_decisions_no_update
BEFORE UPDATE ON t19_gate_decisions
BEGIN
    SELECT RAISE(ABORT, 't19_gate_decisions is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_t19_decisions_no_delete
BEFORE DELETE ON t19_gate_decisions
BEGIN
    SELECT RAISE(ABORT, 't19_gate_decisions is append-only');
END;
"""


def canonical_json(payload: Any) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_iso(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


class T19ShadowStore:
    """Append-only persistence for T19 4-gate runs and human verification decisions."""

    def __init__(self, db_path: Path, cas: LocalCAS) -> None:
        self.db_path = db_path
        self.cas = cas
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def create_run_with_gate1(
        self,
        *,
        run_id: str,
        created_at: datetime,
        mode: T19Mode,
        symbol: str,
        initial_cash_cny: str,
        report_period: str,
        announcement_no: str,
        pdf_filename: str,
        pdf_sha256: str,
        pdf_cas_key: str,
        artifact_id: str,
        gate1_payload: dict[str, Any],
    ) -> tuple[str, str]:
        """Atomically persist the run header and Gate 1 artifact in a single transaction."""
        encoded = canonical_json(gate1_payload)
        digest = sha256_text(encoded)
        cas_key = self.cas.put_bytes(encoded.encode("utf-8"))
        ts = utc_iso(created_at)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO t19_runs (
                    run_id, created_at, environment, portfolio_mode, execution_mode,
                    approval_path, symbol, initial_cash_cny, report_period,
                    announcement_no, pdf_filename, pdf_sha256, pdf_cas_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    ts,
                    mode.environment,
                    mode.portfolio_mode,
                    mode.execution_mode,
                    mode.approval_path,
                    symbol,
                    initial_cash_cny,
                    report_period,
                    announcement_no,
                    pdf_filename,
                    pdf_sha256,
                    pdf_cas_key,
                ),
            )
            conn.execute(
                """
                INSERT INTO t19_gate_artifacts (
                    artifact_id, run_id, gate, created_at,
                    payload_cas_key, payload_sha256, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact_id,
                    run_id,
                    "GATE_1_EVIDENCE",
                    ts,
                    cas_key,
                    digest,
                    encoded,
                ),
            )
        return cas_key, digest

    def create_run(
        self,
        *,
        run_id: str,
        created_at: datetime,
        mode: T19Mode,
        symbol: str,
        initial_cash_cny: str,
        report_period: str,
        announcement_no: str,
        pdf_filename: str,
        pdf_sha256: str,
        pdf_cas_key: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO t19_runs (
                    run_id, created_at, environment, portfolio_mode, execution_mode,
                    approval_path, symbol, initial_cash_cny, report_period,
                    announcement_no, pdf_filename, pdf_sha256, pdf_cas_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    utc_iso(created_at),
                    mode.environment,
                    mode.portfolio_mode,
                    mode.execution_mode,
                    mode.approval_path,
                    symbol,
                    initial_cash_cny,
                    report_period,
                    announcement_no,
                    pdf_filename,
                    pdf_sha256,
                    pdf_cas_key,
                ),
            )

    def put_gate_artifact(
        self,
        *,
        artifact_id: str,
        run_id: str,
        gate: GateName,
        created_at: datetime,
        payload: dict[str, Any],
    ) -> tuple[str, str]:
        encoded = canonical_json(payload)
        digest = sha256_text(encoded)
        cas_key = self.cas.put_bytes(encoded.encode("utf-8"))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO t19_gate_artifacts (
                    artifact_id, run_id, gate, created_at,
                    payload_cas_key, payload_sha256, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact_id,
                    run_id,
                    gate,
                    utc_iso(created_at),
                    cas_key,
                    digest,
                    encoded,
                ),
            )
        return cas_key, digest

    def put_decision(self, record: GateDecisionRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO t19_gate_decisions (
                    event_id, run_id, gate, verdict, reviewer, notes,
                    decided_at, artifact_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.run_id,
                    record.gate,
                    record.verdict,
                    record.reviewer,
                    record.notes,
                    utc_iso(record.decided_at),
                    record.artifact_sha256,
                ),
            )

    def put_decision_and_artifact(
        self,
        record: GateDecisionRecord,
        *,
        artifact_id: str,
        next_gate: GateName,
        created_at: datetime,
        payload: dict[str, Any],
    ) -> tuple[str, str]:
        """Atomically persist the human decision and the next gate artifact in one transaction."""
        encoded = canonical_json(payload)
        digest = sha256_text(encoded)
        cas_key = self.cas.put_bytes(encoded.encode("utf-8"))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO t19_gate_decisions (
                    event_id, run_id, gate, verdict, reviewer, notes,
                    decided_at, artifact_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.event_id,
                    record.run_id,
                    record.gate,
                    record.verdict,
                    record.reviewer,
                    record.notes,
                    utc_iso(record.decided_at),
                    record.artifact_sha256,
                ),
            )
            conn.execute(
                """
                INSERT INTO t19_gate_artifacts (
                    artifact_id, run_id, gate, created_at,
                    payload_cas_key, payload_sha256, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact_id,
                    record.run_id,
                    next_gate,
                    utc_iso(created_at),
                    cas_key,
                    digest,
                    encoded,
                ),
            )
        return cas_key, digest

    def get_artifact_sha256(self, run_id: str, gate: GateName) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_sha256 FROM t19_gate_artifacts WHERE run_id = ? AND gate = ?",
                (run_id, gate),
            ).fetchone()
            return str(row["payload_sha256"]) if row is not None else None

    def get_run(self, run_id: str) -> T19ShadowRunSnapshot:
        with self._connect() as conn:
            run_row = conn.execute(
                "SELECT * FROM t19_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run_row is None:
                raise KeyError(f"Unknown T19 shadow run: {run_id}")
            artifact_rows = conn.execute(
                "SELECT * FROM t19_gate_artifacts WHERE run_id = ? ORDER BY created_at ASC",
                (run_id,),
            ).fetchall()
            decision_rows = conn.execute(
                "SELECT * FROM t19_gate_decisions WHERE run_id = ? ORDER BY decided_at ASC",
                (run_id,),
            ).fetchall()
        return self._materialize(run_row, artifact_rows, decision_rows)

    def list_runs(self, *, limit: int = 50) -> list[T19ShadowRunSnapshot]:
        with self._connect() as conn:
            run_rows = conn.execute(
                "SELECT * FROM t19_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            snapshots: list[T19ShadowRunSnapshot] = []
            for run_row in run_rows:
                run_id = str(run_row["run_id"])
                artifact_rows = conn.execute(
                    "SELECT * FROM t19_gate_artifacts WHERE run_id = ? ORDER BY created_at ASC",
                    (run_id,),
                ).fetchall()
                decision_rows = conn.execute(
                    "SELECT * FROM t19_gate_decisions WHERE run_id = ? ORDER BY decided_at ASC",
                    (run_id,),
                ).fetchall()
                snapshots.append(self._materialize(run_row, artifact_rows, decision_rows))
        return snapshots

    def _materialize(
        self,
        run_row: sqlite3.Row,
        artifact_rows: list[sqlite3.Row],
        decision_rows: list[sqlite3.Row],
    ) -> T19ShadowRunSnapshot:
        artifacts_by_gate: dict[str, tuple[str, dict[str, Any], str]] = {}
        timestamps: list[datetime] = [datetime.fromisoformat(str(run_row["created_at"]))]
        for row in artifact_rows:
            gate = str(row["gate"])
            raw_json = str(row["payload_json"])
            sha = str(row["payload_sha256"])
            if sha256_text(raw_json) != sha:
                raise ValueError(f"Corrupted artifact digest for {gate}")
            artifacts_by_gate[gate] = (sha, json.loads(raw_json), str(row["created_at"]))
            timestamps.append(datetime.fromisoformat(str(row["created_at"])))

        decisions: list[GateDecisionRecord] = []
        decision_map: dict[str, GateDecisionRecord] = {}
        for row in decision_rows:
            rec = GateDecisionRecord(
                event_id=str(row["event_id"]),
                run_id=str(row["run_id"]),
                gate=cast(GateName, str(row["gate"])),
                verdict=cast(GateVerdict, str(row["verdict"])),
                reviewer=str(row["reviewer"]),
                notes=str(row["notes"]),
                decided_at=datetime.fromisoformat(str(row["decided_at"])),
                artifact_sha256=str(row["artifact_sha256"]),
            )
            decisions.append(rec)
            decision_map[rec.gate] = rec
            timestamps.append(rec.decided_at)

        gate1 = (
            Gate1EvidencePayload.model_validate(artifacts_by_gate["GATE_1_EVIDENCE"][1])
            if "GATE_1_EVIDENCE" in artifacts_by_gate
            else None
        )
        gate2 = (
            Gate2ResearchPayload.model_validate(artifacts_by_gate["GATE_2_RESEARCH"][1])
            if "GATE_2_RESEARCH" in artifacts_by_gate
            else None
        )
        gate3 = (
            Gate3DecisionPlanPayload.model_validate(artifacts_by_gate["GATE_3_DECISION_PLAN"][1])
            if "GATE_3_DECISION_PLAN" in artifacts_by_gate
            else None
        )
        gate4 = (
            Gate4ActionLedgerPayload.model_validate(artifacts_by_gate["GATE_4_ACTION_LEDGER"][1])
            if "GATE_4_ACTION_LEDGER" in artifacts_by_gate
            else None
        )

        status: RunStatus
        final_receipt_sha256: str | None = None
        if any(d.verdict == "REJECT" for d in decisions):
            status = "REJECTED"
        elif "GATE_4_ACTION_LEDGER" in decision_map:
            status = "PROD_SHADOW_MANUAL_PASSED"
            receipt_body = {
                "run_id": str(run_row["run_id"]),
                "pdf_sha256": str(run_row["pdf_sha256"]),
                "artifacts": {
                    g: artifacts_by_gate[g][0]
                    for g in (
                        "GATE_1_EVIDENCE",
                        "GATE_2_RESEARCH",
                        "GATE_3_DECISION_PLAN",
                        "GATE_4_ACTION_LEDGER",
                    )
                    if g in artifacts_by_gate
                },
                "decisions": [
                    {
                        "gate": d.gate,
                        "event_id": d.event_id,
                        "verdict": d.verdict,
                        "reviewer": d.reviewer,
                        "artifact_sha256": d.artifact_sha256,
                    }
                    for d in decisions
                ],
            }
            final_receipt_sha256 = sha256_text(canonical_json(receipt_body))
        elif "GATE_3_DECISION_PLAN" in decision_map:
            status = "AWAITING_GATE_4"
        elif "GATE_2_RESEARCH" in decision_map:
            status = "AWAITING_GATE_3"
        elif "GATE_1_EVIDENCE" in decision_map:
            status = "AWAITING_GATE_2"
        else:
            status = "AWAITING_GATE_1"

        mode = T19Mode(
            environment=cast(Literal["PROD", "TEST", "DEV"], str(run_row["environment"])),
            portfolio_mode="SHADOW",
            execution_mode="SHADOW",
            approval_path="HUMAN",
        )
        return T19ShadowRunSnapshot(
            run_id=str(run_row["run_id"]),
            created_at=datetime.fromisoformat(str(run_row["created_at"])),
            updated_at=max(timestamps),
            mode=mode,
            status=status,
            symbol=str(run_row["symbol"]),
            initial_cash_cny=str(run_row["initial_cash_cny"]),
            report_period=str(run_row["report_period"]),
            announcement_no=str(run_row["announcement_no"]),
            pdf_filename=str(run_row["pdf_filename"]),
            pdf_sha256=str(run_row["pdf_sha256"]),
            gate1=gate1,
            gate2=gate2,
            gate3=gate3,
            gate4=gate4,
            decisions=tuple(decisions),
            final_receipt_sha256=final_receipt_sha256,
        )
