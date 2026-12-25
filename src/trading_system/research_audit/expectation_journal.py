"""Immutable pre-frozen personal expectation journal (IDEA-005 Branch B2-b).

Pure standard-library port of the IDEA-005 V2 personal expectation journal
(Batch 5 · PR-B5-1).

Rules enforced here:
* Append-only with revision chain (``entry_id``, ``revision``, ``supersedes_id``).
* Every entry carries ``frozen_at`` (ISO date/datetime) and ``entry_sha256``.
* Strict PIT: when evaluating at ``as_of_date``, any entry with
  ``frozen_at > as_of_date`` is excluded (no post-hoc backfill allowed).
* Integrity check: modifying a stored record without creating a new revision
  breaks ``entry_sha256`` and is rejected.
* Explicit provenance: ``USER_SIGNED`` vs ``SYNTHETIC_DEMO_TEMPLATE`` are never
  mixed; synthetic templates never masquerade as user-signed forecasts.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from trading_system.research_audit.expectation_engine import InputContractError

__all__ = [
    "ALLOWED_METRIC_TYPES",
    "ALLOWED_ORIGIN",
    "JOURNAL_SCHEMA",
    "FrozenExpectationEntry",
    "OriginType",
    "append_journal_entry",
    "build_frozen_entry",
    "evaluate_frozen_expectations",
    "load_journal",
    "save_journal",
    "verify_entry_integrity",
]

JOURNAL_SCHEMA = "idea005.user-expectation-journal@0.1"
ALLOWED_ORIGIN = frozenset({"USER_SIGNED", "SYNTHETIC_DEMO_TEMPLATE"})
ALLOWED_METRIC_TYPES = frozenset(
    {"NET_PROFIT_YOY", "EPS_GROWTH_5Y", "REVENUE_YOY", "SUSTAINABLE_ROE"}
)

OriginType = Literal["USER_SIGNED", "SYNTHETIC_DEMO_TEMPLATE"]


def _norm_date(value: str) -> str:
    text = value.strip()
    if len(text) < 10:
        raise InputContractError(f"invalid ISO date/datetime: {value!r}")
    return date.fromisoformat(text[:10]).isoformat()


def _canonical_hash_payload(record: Mapping[str, Any]) -> str:
    filtered = {k: v for k, v in record.items() if k != "entry_sha256"}
    blob = json.dumps(filtered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()


@dataclass(frozen=True)
class FrozenExpectationEntry:
    entry_id: str
    symbol: str
    name: str
    revision: int
    supersedes_id: str | None
    frozen_at: str  # YYYY-MM-DD or ISO datetime
    target_period: str  # e.g. "2026FY", "2026-2030_5Y"
    metric_type: str  # NET_PROFIT_YOY / EPS_GROWTH_5Y / REVENUE_YOY / SUSTAINABLE_ROE
    expected_low: float  # decimal ratio
    expected_high: float  # decimal ratio
    thesis_drivers: tuple[str, ...]
    falsifiers: tuple[str, ...]
    crowding_note: str
    origin: OriginType
    entry_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "symbol": self.symbol,
            "name": self.name,
            "revision": self.revision,
            "supersedes_id": self.supersedes_id,
            "frozen_at": self.frozen_at,
            "target_period": self.target_period,
            "metric_type": self.metric_type,
            "expected_low": self.expected_low,
            "expected_high": self.expected_high,
            "thesis_drivers": list(self.thesis_drivers),
            "falsifiers": list(self.falsifiers),
            "crowding_note": self.crowding_note,
            "origin": self.origin,
            "entry_sha256": self.entry_sha256,
        }


def build_frozen_entry(
    *,
    entry_id: str,
    symbol: str,
    name: str,
    frozen_at: str,
    target_period: str,
    metric_type: str,
    expected_low: float,
    expected_high: float,
    thesis_drivers: Sequence[str],
    falsifiers: Sequence[str],
    crowding_note: str = "",
    origin: OriginType = "USER_SIGNED",
    revision: int = 1,
    supersedes_id: str | None = None,
) -> FrozenExpectationEntry:
    if origin not in ALLOWED_ORIGIN:
        raise InputContractError(f"unsupported origin: {origin!r}")
    if metric_type not in ALLOWED_METRIC_TYPES:
        raise InputContractError(f"unsupported metric_type: {metric_type!r}")
    _norm_date(frozen_at)
    if not (math.isfinite(expected_low) and math.isfinite(expected_high)):
        raise InputContractError("expected_low and expected_high must be finite")
    if expected_low > expected_high:
        raise InputContractError("expected_low must be <= expected_high")
    if revision < 1:
        raise InputContractError("revision must be >= 1")
    if not thesis_drivers or not falsifiers:
        raise InputContractError("thesis_drivers and falsifiers must be non-empty")

    raw: dict[str, Any] = {
        "entry_id": entry_id,
        "symbol": symbol,
        "name": name,
        "revision": revision,
        "supersedes_id": supersedes_id,
        "frozen_at": frozen_at,
        "target_period": target_period,
        "metric_type": metric_type,
        "expected_low": round(float(expected_low), 6),
        "expected_high": round(float(expected_high), 6),
        "thesis_drivers": [str(x).strip() for x in thesis_drivers if str(x).strip()],
        "falsifiers": [str(x).strip() for x in falsifiers if str(x).strip()],
        "crowding_note": str(crowding_note).strip(),
        "origin": origin,
    }
    sha = _canonical_hash_payload(raw)
    return FrozenExpectationEntry(
        entry_id=str(raw["entry_id"]),
        symbol=str(raw["symbol"]),
        name=str(raw["name"]),
        revision=int(raw["revision"]),
        supersedes_id=raw["supersedes_id"],
        frozen_at=str(raw["frozen_at"]),
        target_period=str(raw["target_period"]),
        metric_type=str(raw["metric_type"]),
        expected_low=float(raw["expected_low"]),
        expected_high=float(raw["expected_high"]),
        thesis_drivers=tuple(str(item) for item in raw["thesis_drivers"]),
        falsifiers=tuple(str(item) for item in raw["falsifiers"]),
        crowding_note=str(raw["crowding_note"]),
        origin=origin,
        entry_sha256=sha,
    )


def verify_entry_integrity(raw: Mapping[str, Any]) -> bool:
    stored = raw.get("entry_sha256")
    if not isinstance(stored, str) or len(stored) != 64:
        return False
    return _canonical_hash_payload(raw) == stored


def load_journal(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("entries") if isinstance(payload, Mapping) else None
    if not isinstance(entries, list):
        return []
    return [dict(entry) for entry in entries if isinstance(entry, Mapping)]


def save_journal(path: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    payload = {
        "schema": JOURNAL_SCHEMA,
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "live_execution_blocked": True,
        "note": (
            "个人事前冻结预期本（只允许追加新版本，严禁事后回填或篡改历史记录）；"
            "SYNTHETIC_DEMO_TEMPLATE 仅用于链路演示，绝不冒充用户签认预期。"
        ),
        "entry_count": len(entries),
        "entries": [dict(e) for e in entries],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def append_journal_entry(path: Path, entry: FrozenExpectationEntry) -> list[dict[str, Any]]:
    existing = load_journal(path)
    for item in existing:
        if not verify_entry_integrity(item):
            raise InputContractError(f"existing journal entry tampered: {item.get('entry_id')}")
        if item.get("entry_id") == entry.entry_id:
            raise InputContractError(
                f"duplicate entry_id {entry.entry_id!r}; append a new revision instead of mutating"
            )
    updated = [*existing, entry.to_dict()]
    save_journal(path, updated)
    return updated


def evaluate_frozen_expectations(
    entries: Sequence[Mapping[str, Any]],
    *,
    symbol: str,
    as_of_date: str,
    implied_interval: tuple[float, float] | None = None,
    actual_value: float | None = None,
    allow_demo_templates: bool = False,
) -> dict[str, Any]:
    """Evaluate PIT-valid pre-frozen personal expectations for one symbol.

    * Rejects tampered entries (broken ``entry_sha256``).
    * Excludes entries with ``frozen_at > as_of_date`` (anti-lookahead).
    * Keeps ``USER_SIGNED`` strictly separated from ``SYNTHETIC_DEMO_TEMPLATE``.
    """

    cutoff = _norm_date(as_of_date)
    tampered_ids: list[str] = []
    pit_excluded_ids: list[str] = []
    demo_entries: list[dict[str, Any]] = []
    user_entries: list[dict[str, Any]] = []

    for raw in entries:
        if raw.get("symbol") != symbol:
            continue
        eid = str(raw.get("entry_id") or "UNKNOWN")
        if not verify_entry_integrity(raw):
            tampered_ids.append(eid)
            continue
        try:
            f_date = _norm_date(str(raw.get("frozen_at") or ""))
        except InputContractError, ValueError:
            tampered_ids.append(eid)
            continue
        if f_date > cutoff:
            pit_excluded_ids.append(eid)
            continue
        origin = str(raw.get("origin") or "")
        if origin == "USER_SIGNED":
            user_entries.append(dict(raw))
        elif origin == "SYNTHETIC_DEMO_TEMPLATE":
            demo_entries.append(dict(raw))

    def _latest(items: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not items:
            return None
        ordered = sorted(
            items,
            key=lambda x: (str(x.get("frozen_at") or ""), int(x.get("revision") or 0)),
        )
        return ordered[-1]

    active = _latest(user_entries)
    active_mode = "USER_SIGNED_ACTIVE"
    if active is None:
        if allow_demo_templates and demo_entries:
            active = _latest(demo_entries)
            active_mode = "DEMO_TEMPLATE_ONLY"
        else:
            active_mode = "NO_USER_FROZEN_FORECAST"

    comparison_vs_implied: dict[str, Any] | None = None
    comparison_vs_actual: dict[str, Any] | None = None
    if active is not None:
        lo = float(active["expected_low"])
        hi = float(active["expected_high"])
        mid = (lo + hi) / 2.0
        if implied_interval is not None and active.get("metric_type") in {
            "EPS_GROWTH_5Y",
            "NET_PROFIT_YOY",
            "SUSTAINABLE_ROE",
        }:
            imp_lo, imp_hi = min(implied_interval), max(implied_interval)
            if hi < imp_lo:
                relation = "SELF_BELOW_IMPLIED_BAND"
            elif lo > imp_hi:
                relation = "SELF_ABOVE_IMPLIED_BAND"
            else:
                relation = "OVERLAPPING_INCONCLUSIVE"
            comparison_vs_implied = {
                "relation": relation,
                "self_interval": [lo, hi],
                "implied_interval": [imp_lo, imp_hi],
                "note": (
                    "个人预期区间与股价可行带重合时一律标 OVERLAPPING_INCONCLUSIVE，"
                    "不作为错价结论。"
                ),
            }
        if actual_value is not None and math.isfinite(actual_value):
            diff_vs_mid = actual_value - mid
            within_range = lo <= actual_value <= hi
            comparison_vs_actual = {
                "actual_value": actual_value,
                "self_midpoint": mid,
                "signed_error_actual_minus_self": diff_vs_mid,
                "abs_error": abs(diff_vs_mid),
                "within_frozen_interval": within_range,
                "status": (
                    "WITHIN_INTERVAL"
                    if within_range
                    else ("ACTUAL_ABOVE_SELF" if actual_value > hi else "ACTUAL_BELOW_SELF")
                ),
            }

    return {
        "status": active_mode,
        "user_signed_count": len(user_entries),
        "demo_template_count": len(demo_entries),
        "pit_excluded_count": len(pit_excluded_ids),
        "tampered_rejected_count": len(tampered_ids),
        "tampered_ids": tampered_ids,
        "active_entry": active,
        "comparison_vs_implied": comparison_vs_implied,
        "comparison_vs_actual": comparison_vs_actual,
        "note": (
            "暂无用户签认的事前冻结预期；可在本地预期本追加你的真实判断，财报落地后自动对比。"
            if active_mode == "NO_USER_FROZEN_FORECAST"
            else (
                "当前展示为链路演示模板（SYNTHETIC_DEMO_TEMPLATE），非用户真实签认预期。"
                if active_mode == "DEMO_TEMPLATE_ONLY"
                else "已加载经完整性与严格 PIT 校验的用户事前冻结预期。"
            )
        ),
    }
