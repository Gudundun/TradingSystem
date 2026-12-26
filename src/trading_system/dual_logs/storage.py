"""Append-only, hash-chained, physically separated storage for the dual-log stores.

Hard guarantees:
1. Store A (``investment_time_capsule``) and Store B (``engineering_ops_health``)
   live under strictly separate sibling directories and never share files.
2. All JSONL streams are strictly append-only with SHA-256 hash chaining
   (``seq``, ``prev_hash``, ``record_hash``).
3. Daily snapshot JSON files are write-once immutable: if the same ``trade_date``
   is archived again, a new revision file (``__r02.json``, ``__r03.json``, ...)
   is written via ``O_CREAT | O_EXCL`` so earlier snapshots are never overwritten.
4. Writes into protected read-only directories (``new_tdx``, ``IDEA_Research``,
   ``TradingSystem-main``) are explicitly refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from trading_system.dual_logs.models import (
    ENGINEERING_LOG_ROOT_NAME,
    INVESTMENT_LOG_ROOT_NAME,
    InvestmentTimeCapsuleRecord,
    OutcomeBackfillEntry,
    PipelineRunHealthEntry,
    QualityGateHealthEntry,
    WatchNotBoughtEntry,
)

GENESIS_HASH: Final[str] = "GENESIS"
_SAFE_DATE_RE: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PROTECTED_PATH_PARTS: Final[tuple[str, ...]] = (
    "new_tdx",
    "idea_research",
    "tradingsystem-main",
    "tradingsystem-freeze-",
)


def _assert_safe_storage_root(root: Path) -> Path:
    resolved = root.expanduser().resolve()
    lowered = str(resolved).lower().replace("\\", "/")
    for marker in _PROTECTED_PATH_PARTS:
        if f"/{marker}" in lowered or lowered.endswith(marker):
            raise ValueError(f"Refusing to write dual logs into protected directory: {resolved}")
    return resolved


def _canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _compute_record_hash(seq: int, prev_hash: str, payload: Mapping[str, Any]) -> str:
    body = f"{seq}|{prev_hash}|{_canonical_json(payload)}".encode()
    return hashlib.sha256(body).hexdigest()


def _read_jsonl_records(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                records.append(parsed)
    return records


def _append_chained_jsonl(path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Append one hash-chained envelope line to ``path`` without modifying prior lines."""

    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_jsonl_records(path)
    if existing:
        last = existing[-1]
        seq = int(last.get("seq", len(existing))) + 1
        prev_hash = str(last.get("record_hash") or GENESIS_HASH)
    else:
        seq = 1
        prev_hash = GENESIS_HASH

    payload_dict = dict(payload)
    record_hash = _compute_record_hash(seq, prev_hash, payload_dict)
    envelope = {
        "seq": seq,
        "prev_hash": prev_hash,
        "record_hash": record_hash,
        "payload": payload_dict,
    }
    line = json.dumps(envelope, ensure_ascii=False, default=str) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(path), flags, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return envelope


def _write_immutable_json(directory: Path, stem: str, payload: Mapping[str, Any]) -> Path:
    """Write an immutable JSON file, bumping ``__r02`` etc. if stem already exists."""

    directory.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n"
    data = text.encode("utf-8")
    for rev in range(1, 1000):
        name = f"{stem}.json" if rev == 1 else f"{stem}__r{rev:02d}.json"
        candidate = directory / name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(candidate), flags, 0o644)
        except FileExistsError:
            continue
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        return candidate
    raise RuntimeError(f"Exceeded immutable revision limit for {directory / stem}")


def verify_jsonl_chain(path: Path) -> dict[str, Any]:
    """Verify hash-chain continuity and tamper-evidence for an append-only JSONL stream."""

    if not path.is_file():
        return {"ok": True, "count": 0, "broken_at_seq": None, "reason": "EMPTY_OR_NOT_CREATED"}
    records = _read_jsonl_records(path)
    expected_prev = GENESIS_HASH
    for idx, rec in enumerate(records, start=1):
        seq = rec.get("seq")
        prev_hash = str(rec.get("prev_hash") or "")
        record_hash = str(rec.get("record_hash") or "")
        payload = rec.get("payload")
        if seq != idx or prev_hash != expected_prev or not isinstance(payload, dict):
            return {
                "ok": False,
                "count": len(records),
                "broken_at_seq": idx,
                "reason": "CHAIN_LINK_MISMATCH",
            }
        recomputed = _compute_record_hash(idx, prev_hash, payload)
        if recomputed != record_hash:
            return {
                "ok": False,
                "count": len(records),
                "broken_at_seq": idx,
                "reason": "RECORD_HASH_MISMATCH",
            }
        expected_prev = record_hash
    return {"ok": True, "count": len(records), "broken_at_seq": None, "reason": "VERIFIED"}


class DualLogStore:
    """Facade managing the two physically separated append-only log stores."""

    def __init__(self, base_dir: str | os.PathLike[str]) -> None:
        self.base_dir: Path = _assert_safe_storage_root(Path(base_dir))
        self.investment_dir: Path = self.base_dir / INVESTMENT_LOG_ROOT_NAME
        self.engineering_dir: Path = self.base_dir / ENGINEERING_LOG_ROOT_NAME

    # --- Store A paths (Investment Research & Decision Time Capsule) ---

    @property
    def capsules_dir(self) -> Path:
        return self.investment_dir / "capsules"

    @property
    def capsules_stream_path(self) -> Path:
        return self.investment_dir / "capsules_stream.jsonl"

    @property
    def outcomes_stream_path(self) -> Path:
        return self.investment_dir / "outcomes_backfill.jsonl"

    @property
    def watched_stream_path(self) -> Path:
        return self.investment_dir / "watched_not_bought.jsonl"

    # --- Store B paths (Engineering & Operations Health Ledger) ---

    @property
    def pipeline_runs_path(self) -> Path:
        return self.engineering_dir / "pipeline_runs.jsonl"

    @property
    def quality_gates_path(self) -> Path:
        return self.engineering_dir / "quality_gates.jsonl"

    # --- Store A writers (append-only, never overwrite) ---

    def append_investment_capsule(
        self,
        record: InvestmentTimeCapsuleRecord,
    ) -> dict[str, Any]:
        trade_date = record.trade_date.strip()
        if not _SAFE_DATE_RE.match(trade_date):
            raise ValueError(f"Invalid trade_date for time capsule: {trade_date!r}")
        payload = record.to_dict()
        snapshot_path = _write_immutable_json(
            self.capsules_dir / trade_date,
            f"capsule_{trade_date}",
            payload,
        )
        stream_payload = dict(payload)
        stream_payload["snapshot_file"] = str(snapshot_path.relative_to(self.investment_dir))
        envelope = _append_chained_jsonl(self.capsules_stream_path, stream_payload)
        return {
            "seq": envelope["seq"],
            "record_hash": envelope["record_hash"],
            "snapshot_path": str(snapshot_path),
            "stream_path": str(self.capsules_stream_path),
        }

    def append_watch_not_bought(self, entry: WatchNotBoughtEntry) -> dict[str, Any]:
        envelope = _append_chained_jsonl(self.watched_stream_path, entry.to_dict())
        return {
            "seq": envelope["seq"],
            "record_hash": envelope["record_hash"],
            "stream_path": str(self.watched_stream_path),
        }

    def append_outcome_backfill(self, entry: OutcomeBackfillEntry) -> dict[str, Any]:
        envelope = _append_chained_jsonl(self.outcomes_stream_path, entry.to_dict())
        return {
            "seq": envelope["seq"],
            "record_hash": envelope["record_hash"],
            "stream_path": str(self.outcomes_stream_path),
        }

    # --- Store B writers (append-only, strictly isolated from Store A) ---

    def append_pipeline_health(self, entry: PipelineRunHealthEntry) -> dict[str, Any]:
        envelope = _append_chained_jsonl(self.pipeline_runs_path, entry.to_dict())
        return {
            "seq": envelope["seq"],
            "record_hash": envelope["record_hash"],
            "stream_path": str(self.pipeline_runs_path),
        }

    def append_quality_gate(self, entry: QualityGateHealthEntry) -> dict[str, Any]:
        envelope = _append_chained_jsonl(self.quality_gates_path, entry.to_dict())
        return {
            "seq": envelope["seq"],
            "record_hash": envelope["record_hash"],
            "stream_path": str(self.quality_gates_path),
        }

    # --- Readers & integrity checks ---

    def read_capsules(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = [r["payload"] for r in _read_jsonl_records(self.capsules_stream_path)]
        return rows[-limit:] if limit is not None and limit > 0 else rows

    def read_watched(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = [r["payload"] for r in _read_jsonl_records(self.watched_stream_path)]
        return rows[-limit:] if limit is not None and limit > 0 else rows

    def read_outcomes(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = [r["payload"] for r in _read_jsonl_records(self.outcomes_stream_path)]
        return rows[-limit:] if limit is not None and limit > 0 else rows

    def read_pipeline_runs(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = [r["payload"] for r in _read_jsonl_records(self.pipeline_runs_path)]
        return rows[-limit:] if limit is not None and limit > 0 else rows

    def read_quality_gates(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = [r["payload"] for r in _read_jsonl_records(self.quality_gates_path)]
        return rows[-limit:] if limit is not None and limit > 0 else rows

    def latest_regime_state(self) -> dict[str, Any] | None:
        capsules = self.read_capsules(limit=1)
        if not capsules:
            return None
        state = capsules[-1].get("regime_state")
        return dict(state) if isinstance(state, Mapping) else None

    def verify_all_chains(self) -> dict[str, Any]:
        checks = {
            "investment_capsules": verify_jsonl_chain(self.capsules_stream_path),
            "investment_watched": verify_jsonl_chain(self.watched_stream_path),
            "investment_outcomes": verify_jsonl_chain(self.outcomes_stream_path),
            "engineering_pipeline_runs": verify_jsonl_chain(self.pipeline_runs_path),
            "engineering_quality_gates": verify_jsonl_chain(self.quality_gates_path),
        }
        return {
            "all_ok": all(bool(item.get("ok")) for item in checks.values()),
            "stores_physically_separated": self.investment_dir != self.engineering_dir,
            "investment_dir": str(self.investment_dir),
            "engineering_dir": str(self.engineering_dir),
            "streams": checks,
        }
