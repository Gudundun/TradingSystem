"""Append-only local history store for diagnosis reports.

Frozen reports live in ``runs/<diag_run_id>.json`` and are never overwritten.
AI interpretations, user notes/action tags and linked review ids are stored in
an independent sidecar ``annotations/<diag_run_id>.json`` so the frozen report
content (and its deterministic SHA-256) stays intact.  Reading a run merges the
sidecar and self-checks the frozen payload integrity.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from trading_system.stock_diagnosis.contracts import (
    ANNOTATIONS_SCHEMA,
    HISTORY_INDEX_SCHEMA,
    compute_deterministic_sha256,
)

_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9_.-]+$")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _validate_run_id(diag_run_id: str) -> str:
    text = diag_run_id.strip()
    if not text or not _SAFE_RUN_ID.match(text):
        raise ValueError(f"invalid diag_run_id: {diag_run_id!r}")
    return text


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return cast(dict[str, Any], payload)


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    tmp_path.write_text(text + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def _default_annotations(diag_run_id: str) -> dict[str, Any]:
    return {
        "schema": ANNOTATIONS_SCHEMA,
        "diag_run_id": diag_run_id,
        "ai_interpretations": [],
        "user_action_tag": None,
        "user_note": "",
        "linked_review_entry_id": None,
        "user_note_updated_at": None,
    }


def _compare_numeric_metric(value_a: Any, value_b: Any) -> tuple[bool, float | None, float | None]:
    if isinstance(value_a, bool) or isinstance(value_b, bool):
        return False, None, None
    if isinstance(value_a, int | float) and isinstance(value_b, int | float):
        return True, float(value_a), float(value_b)
    return False, None, None


def compare_diagnosis_dicts(run_a: Mapping[str, Any], run_b: Mapping[str, Any]) -> dict[str, Any]:
    """Pure comparison of two diagnosis dicts (layer status, price, metrics, conflicts)."""

    def _layers_by_id(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        raw_layers = payload.get("layers")
        if isinstance(raw_layers, list):
            for item in raw_layers:
                if isinstance(item, Mapping):
                    layer = cast(Mapping[str, Any], item)
                    layer_id = str(layer.get("layer_id", ""))
                    result[layer_id] = dict(layer)
        return result

    layers_a = _layers_by_id(run_a)
    layers_b = _layers_by_id(run_b)
    ordered_ids = list(dict.fromkeys([*layers_a.keys(), *layers_b.keys()]))
    layer_order = {layer_id: index for index, layer_id in enumerate(ordered_ids)}
    ordered_ids.sort(key=lambda layer_id: layer_order.get(layer_id, 999))

    layer_status_changes: list[dict[str, Any]] = []
    metric_deltas: dict[str, dict[str, Any]] = {}
    added_metrics: list[str] = []
    removed_metrics: list[str] = []

    for layer_id in ordered_ids:
        layer_a = layers_a.get(layer_id, {})
        layer_b = layers_b.get(layer_id, {})
        status_a = layer_a.get("status")
        status_b = layer_b.get("status")
        layer_status_changes.append(
            {
                "layer_id": layer_id,
                "title": layer_b.get("title") or layer_a.get("title"),
                "status_a": status_a,
                "status_b": status_b,
                "changed": status_a != status_b,
            }
        )
        metrics_a = layer_a.get("metrics") if isinstance(layer_a.get("metrics"), Mapping) else {}
        metrics_b = layer_b.get("metrics") if isinstance(layer_b.get("metrics"), Mapping) else {}
        map_a = cast(Mapping[str, Any], metrics_a)
        map_b = cast(Mapping[str, Any], metrics_b)
        keys = sorted(set(map_a.keys()) | set(map_b.keys()))
        for key in keys:
            metric_key = f"{layer_id}.{key}"
            if key not in map_a:
                added_metrics.append(metric_key)
                continue
            if key not in map_b:
                removed_metrics.append(metric_key)
                continue
            value_a = map_a[key]
            value_b = map_b[key]
            is_num, num_a, num_b = _compare_numeric_metric(value_a, value_b)
            if is_num and num_a is not None and num_b is not None:
                if abs(num_b - num_a) > 1e-12:
                    metric_deltas[metric_key] = {
                        "a": round(num_a, 6),
                        "b": round(num_b, 6),
                        "delta": round(num_b - num_a, 6),
                    }
            elif value_a != value_b and not isinstance(value_a, (list, dict)):
                metric_deltas[metric_key] = {"a": value_a, "b": value_b, "delta": None}

    def _conflicts(payload: Mapping[str, Any]) -> dict[str, str]:
        result: dict[str, str] = {}
        raw = payload.get("conflicts")
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, Mapping):
                    conflict = cast(Mapping[str, Any], item)
                    cid = str(conflict.get("conflict_id", ""))
                    if cid:
                        result[cid] = str(conflict.get("title", cid))
        return result

    def _risks(payload: Mapping[str, Any]) -> list[str]:
        summary = payload.get("summary")
        if isinstance(summary, Mapping):
            raw_risks = cast(Mapping[str, Any], summary).get("risks")
            if isinstance(raw_risks, list):
                return [str(item) for item in raw_risks]
        return []

    def _stance(payload: Mapping[str, Any]) -> Any:
        summary = payload.get("summary")
        if isinstance(summary, Mapping):
            return cast(Mapping[str, Any], summary).get("overall_stance")
        return None

    def _metric(layers: Mapping[str, dict[str, Any]], layer_id: str, key: str) -> Any:
        layer = layers.get(layer_id)
        if not layer:
            return None
        metrics = layer.get("metrics")
        if isinstance(metrics, Mapping):
            return cast(Mapping[str, Any], metrics).get(key)
        return None

    price_from = _metric(layers_a, "L6", "last_close")
    price_to = _metric(layers_b, "L6", "last_close")
    price_pct: float | None = None
    if (
        isinstance(price_from, int | float)
        and isinstance(price_to, int | float)
        and not isinstance(price_from, bool)
        and not isinstance(price_to, bool)
        and float(price_from) != 0
    ):
        price_pct = round((float(price_to) / float(price_from) - 1.0), 6)

    conflicts_a = _conflicts(run_a)
    conflicts_b = _conflicts(run_b)
    new_conflicts = [
        {"conflict_id": cid, "title": conflicts_b[cid]}
        for cid in sorted(set(conflicts_b) - set(conflicts_a))
    ]
    resolved_conflicts = [
        {"conflict_id": cid, "title": conflicts_a[cid]}
        for cid in sorted(set(conflicts_a) - set(conflicts_b))
    ]

    risks_a = _risks(run_a)
    risks_b = _risks(run_b)
    new_risks = [risk for risk in risks_b if risk not in risks_a]
    resolved_risks = [risk for risk in risks_a if risk not in risks_b]

    sha_a = run_a.get("deterministic_sha256")
    sha_b = run_b.get("deterministic_sha256")
    stance_a = _stance(run_a)
    stance_b = _stance(run_b)

    changed = any(
        (
            sha_a != sha_b,
            str(run_a.get("as_of_date")) != str(run_b.get("as_of_date")),
            price_from != price_to,
            any(item["changed"] for item in layer_status_changes),
            bool(metric_deltas),
            bool(added_metrics),
            bool(removed_metrics),
            bool(new_conflicts),
            bool(resolved_conflicts),
            bool(new_risks),
            bool(resolved_risks),
            stance_a != stance_b,
        )
    )
    return {
        "run_a": run_a.get("diag_run_id"),
        "run_b": run_b.get("diag_run_id"),
        "code": run_b.get("code") or run_a.get("code"),
        "code_match": run_a.get("code") == run_b.get("code"),
        "as_of_a": run_a.get("as_of_date"),
        "as_of_b": run_b.get("as_of_date"),
        "engine_version_a": run_a.get("engine_version"),
        "engine_version_b": run_b.get("engine_version"),
        "sha256_a": sha_a,
        "sha256_b": sha_b,
        "changed": changed,
        "overall_stance": {"a": stance_a, "b": stance_b},
        "price_change": {
            "from": price_from,
            "to": price_to,
            "pct": price_pct,
            "price_basis": run_b.get("price_basis") or run_a.get("price_basis"),
        },
        "layer_status_changes": layer_status_changes,
        "metric_deltas": metric_deltas,
        "added_metrics": added_metrics,
        "removed_metrics": removed_metrics,
        "new_conflicts": new_conflicts,
        "resolved_conflicts": resolved_conflicts,
        "new_risks": new_risks,
        "resolved_risks": resolved_risks,
    }


# --------------------------------------------------------------------------- #
# V3 index helpers & version calibration summary
# --------------------------------------------------------------------------- #
def _extract_layer_statuses(payload: Mapping[str, Any]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    existing = payload.get("layer_statuses")
    if isinstance(existing, Mapping):
        for layer_id, status in cast(Mapping[str, Any], existing).items():
            key = str(layer_id).strip()
            if key:
                statuses[key] = str(status).strip().upper() if status is not None else "UNKNOWN"
    layers = payload.get("layers")
    if isinstance(layers, list | tuple):
        for item in cast(Sequence[Any], layers):
            if not isinstance(item, Mapping):
                continue
            layer = cast(Mapping[str, Any], item)
            layer_id = str(layer.get("layer_id") or "").strip()
            if not layer_id:
                continue
            status = layer.get("status")
            statuses[layer_id] = str(status).strip().upper() if status is not None else "UNKNOWN"
    return {key: statuses[key] for key in sorted(statuses)}


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace("%", "").replace(",", "")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _extract_return_metrics(run: Mapping[str, Any]) -> dict[str, float | None]:
    raw_backfill = run.get("backfill")
    backfill_map: Mapping[str, Any] = (
        cast(Mapping[str, Any], raw_backfill) if isinstance(raw_backfill, Mapping) else {}
    )
    raw_returns = run.get("returns")
    returns_map: Mapping[str, Any] = (
        cast(Mapping[str, Any], raw_returns) if isinstance(raw_returns, Mapping) else {}
    )
    sources: tuple[Mapping[str, Any], ...] = (run, backfill_map, returns_map)

    def find(*keys: str) -> Any:
        for source in sources:
            for key in keys:
                if key in source and source[key] is not None:
                    return source[key]
        return None

    return {
        "t5": _as_float(find("t5_return", "T+5", "t_plus_5_return", "return_t5", "ret_t5", "t5")),
        "t20": _as_float(
            find("t20_return", "T+20", "t_plus_20_return", "return_t20", "ret_t20", "t20")
        ),
        "t60": _as_float(
            find("t60_return", "T+60", "t_plus_60_return", "return_t60", "ret_t60", "t60")
        ),
        "max_drawdown": _as_float(
            find("max_drawdown", "max_drawdown_pct", "max_dd", "mdd", "drawdown")
        ),
    }


def _extract_stop_triggered(run: Mapping[str, Any]) -> bool | None:
    raw_backfill = run.get("backfill")
    backfill_map: Mapping[str, Any] = (
        cast(Mapping[str, Any], raw_backfill) if isinstance(raw_backfill, Mapping) else {}
    )
    for source in (run, backfill_map):
        for key in (
            "stop_loss_triggered",
            "stop_triggered",
            "stop_triggered_flag",
            "stop_loss_hit",
        ):
            if key in source and source[key] is not None:
                value = source[key]
                if isinstance(value, bool):
                    return value
                if isinstance(value, int | float):
                    return bool(value)
                if isinstance(value, str):
                    lowered = value.strip().lower()
                    if lowered in {"1", "true", "yes", "y"}:
                        return True
                    if lowered in {"0", "false", "no", "n"}:
                        return False
    return None


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 6)


def _aggregate_calibration_bucket(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    t5_values: list[float] = []
    t20_values: list[float] = []
    t60_values: list[float] = []
    mdd_values: list[float] = []
    stop_known = 0
    stop_triggered = 0
    backfilled_count = 0
    for run in runs:
        metrics = _extract_return_metrics(run)
        t5 = metrics["t5"]
        t20 = metrics["t20"]
        t60 = metrics["t60"]
        mdd = metrics["max_drawdown"]
        stop_flag = _extract_stop_triggered(run)
        if t5 is not None:
            t5_values.append(t5)
        if t20 is not None:
            t20_values.append(t20)
        if t60 is not None:
            t60_values.append(t60)
        if mdd is not None:
            mdd_values.append(mdd)
        if stop_flag is not None:
            stop_known += 1
            if stop_flag:
                stop_triggered += 1
        explicit_backfilled = run.get("backfilled")
        if isinstance(explicit_backfilled, bool):
            has_backfill = explicit_backfilled
        else:
            has_backfill = any(value is not None for value in (t5, t20, t60, mdd, stop_flag))
        if has_backfill:
            backfilled_count += 1
    stop_rate = round(stop_triggered / stop_known, 6) if stop_known > 0 else None
    return {
        "run_count": len(runs),
        "backfilled_count": backfilled_count,
        "avg_t5_return": _mean(t5_values),
        "avg_t20_return": _mean(t20_values),
        "avg_t60_return": _mean(t60_values),
        "avg_max_drawdown": _mean(mdd_values),
        "stop_loss_trigger_rate": stop_rate,
        "stop_loss_known_count": stop_known,
        "stop_loss_triggered_count": stop_triggered,
    }


def _run_overall_stance(run: Mapping[str, Any]) -> str:
    direct = run.get("overall_stance")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    summary = run.get("summary")
    if isinstance(summary, Mapping):
        value = cast(Mapping[str, Any], summary).get("overall_stance")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "UNKNOWN"


def _run_layer_groups(run: Mapping[str, Any], statuses: Mapping[str, str]) -> list[str]:
    groups: list[str] = ["ALL"]
    l2 = statuses.get("L2", "UNKNOWN")
    l4 = statuses.get("L4", "UNKNOWN")
    l5 = statuses.get("L5", "UNKNOWN")
    l6 = statuses.get("L6", "UNKNOWN")
    l7 = statuses.get("L7", "UNKNOWN")
    if l6 == "PASS":
        groups.append("L6=PASS")
    if l2 == "BLOCK":
        groups.append("L2=BLOCK")
    if l6 == "PASS" and l2 == "BLOCK":
        groups.append("L6=PASS_L2=BLOCK")
    if l4 == "BLOCK":
        groups.append("L4=BLOCK")
    if l5 == "BLOCK":
        groups.append("L5=BLOCK")
    if l7 == "BLOCK":
        groups.append("L7=BLOCK")
    high_conflict = False
    raw_conflicts = run.get("conflicts")
    if isinstance(raw_conflicts, list | tuple):
        for item in cast(Sequence[Any], raw_conflicts):
            if (
                isinstance(item, Mapping)
                and str(cast(Mapping[str, Any], item).get("severity") or "").upper() == "HIGH"
            ):
                high_conflict = True
                break
    if high_conflict:
        groups.append("HIGH_CONFLICT")
    if l7 == "BLOCK" or any(status == "BLOCK" for status in (l2, l4, l5, l7)):
        groups.append("CONFLICT_OR_BLOCK_GROUP")
    return list(dict.fromkeys(groups))


def build_version_calibration_summary(
    runs_with_backfill: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Summarize forward-performance calibration by engine version / stance / layers.

    Every output is advisory research metadata (``status="PROPOSED"``,
    ``auto_apply=False``); it never mutates thresholds automatically.
    """

    runs = [dict(run) for run in runs_with_backfill if isinstance(run, Mapping)]
    by_version: dict[str, list[Mapping[str, Any]]] = {}
    by_stance: dict[str, list[Mapping[str, Any]]] = {}
    by_layer_group: dict[str, list[Mapping[str, Any]]] = {}
    by_version_stance: dict[str, list[Mapping[str, Any]]] = {}

    for run in runs:
        version = str(run.get("engine_version") or "UNKNOWN").strip() or "UNKNOWN"
        stance = _run_overall_stance(run)
        statuses = _extract_layer_statuses(run)
        by_version.setdefault(version, []).append(run)
        by_stance.setdefault(stance, []).append(run)
        by_version_stance.setdefault(f"{version}::{stance}", []).append(run)
        for group in _run_layer_groups(run, statuses):
            by_layer_group.setdefault(group, []).append(run)

    version_buckets = {
        key: _aggregate_calibration_bucket(by_version[key]) for key in sorted(by_version)
    }
    stance_buckets = {
        key: _aggregate_calibration_bucket(by_stance[key]) for key in sorted(by_stance)
    }
    layer_buckets = {
        key: _aggregate_calibration_bucket(by_layer_group[key]) for key in sorted(by_layer_group)
    }
    version_stance_buckets = {
        key: _aggregate_calibration_bucket(by_version_stance[key])
        for key in sorted(by_version_stance)
    }
    overall = _aggregate_calibration_bucket(runs)

    iteration_candidates: list[dict[str, Any]] = []

    def _consider_candidate(
        *,
        scope: str,
        group_key: str,
        bucket: Mapping[str, Any],
        suggestion: str,
    ) -> None:
        backfilled = int(bucket.get("backfilled_count") or 0)
        if backfilled <= 0:
            return
        avg_t20 = bucket.get("avg_t20_return")
        avg_t60 = bucket.get("avg_t60_return")
        stop_rate = bucket.get("stop_loss_trigger_rate")
        weak = (
            (isinstance(avg_t20, int | float) and avg_t20 <= 0.0)
            or (isinstance(avg_t60, int | float) and avg_t60 <= 0.0)
            or (isinstance(stop_rate, int | float) and stop_rate >= 0.5)
        )
        if not weak:
            return
        iteration_candidates.append(
            {
                "candidate_id": f"RULE_REVIEW::{scope}::{group_key}",
                "scope": scope,
                "group_key": group_key,
                "status": "PROPOSED",
                "authority": False,
                "advisory_only": True,
                "auto_apply": False,
                "requires_human_review": True,
                "observed": {
                    "run_count": bucket.get("run_count"),
                    "backfilled_count": backfilled,
                    "avg_t5_return": bucket.get("avg_t5_return"),
                    "avg_t20_return": avg_t20,
                    "avg_t60_return": avg_t60,
                    "avg_max_drawdown": bucket.get("avg_max_drawdown"),
                    "stop_loss_trigger_rate": stop_rate,
                },
                "suggestion": suggestion,
            }
        )

    for key, bucket in version_buckets.items():
        _consider_candidate(
            scope="ENGINE_VERSION",
            group_key=key,
            bucket=bucket,
            suggestion=(
                f"引擎版本 {key} 已回填样本的 T+20/T+60 平均收益偏弱或止损触发率偏高，"
                "建议人工复审该版本规则阈值与分层权重（不自动改阈值）。"
            ),
        )
    for key, bucket in layer_buckets.items():
        if key == "ALL":
            continue
        _consider_candidate(
            scope="LAYER_STATUS_GROUP",
            group_key=key,
            bucket=bucket,
            suggestion=(
                f"分层状态组 {key} 已回填样本表现偏弱或止损触发率偏高，"
                "建议人工复审对应分层/冲突规则的阈值（不自动改阈值）。"
            ),
        )
    for key, bucket in stance_buckets.items():
        _consider_candidate(
            scope="OVERALL_STANCE",
            group_key=key,
            bucket=bucket,
            suggestion=(
                f"综合立场 {key} 已回填样本表现偏弱，建议人工复审立场映射规则（不自动改阈值）。"
            ),
        )

    return {
        "schema": "stock.diagnosis.version_calibration_summary@1",
        "status": "PROPOSED",
        "authority": False,
        "investment_value": "UNKNOWN",
        "advisory_only": True,
        "auto_threshold_change_allowed": False,
        "total_runs": len(runs),
        "backfilled_runs": overall["backfilled_count"],
        "unbackfilled_runs": len(runs) - int(overall["backfilled_count"]),
        "overall": overall,
        "by_engine_version": version_buckets,
        "by_overall_stance": stance_buckets,
        "by_layer_status_group": layer_buckets,
        "by_engine_version_and_stance": version_stance_buckets,
        "iteration_candidates": iteration_candidates,
        "notes": [
            "Multi-version calibration summary is advisory research metadata only "
            "(status=PROPOSED).",
            "T+N returns / max drawdown / stop-loss trigger rate are aggregated only "
            "from backfilled runs.",
            "Iteration candidates require human review; no threshold is changed automatically.",
        ],
    }


class DiagnosisHistoryStore:
    """Append-only local store: ``index.json`` + immutable ``runs`` + ``annotations``."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.index_path = self.root_dir / "index.json"
        self.runs_dir = self.root_dir / "runs"
        self.annotations_dir = self.root_dir / "annotations"

    def _run_file(self, diag_run_id: str) -> Path:
        return self.runs_dir / f"{_validate_run_id(diag_run_id)}.json"

    def _annotation_file(self, diag_run_id: str) -> Path:
        return self.annotations_dir / f"{_validate_run_id(diag_run_id)}.json"

    def _load_index(self) -> dict[str, Any]:
        existing = _read_json(self.index_path)
        if existing is not None:
            runs = existing.get("runs")
            if not isinstance(runs, list):
                existing["runs"] = []
            existing["schema"] = HISTORY_INDEX_SCHEMA
            return existing
        return {"schema": HISTORY_INDEX_SCHEMA, "runs": []}

    def _write_index(self, index: Mapping[str, Any]) -> None:
        _write_json_atomic(self.index_path, index)

    def _load_annotations(self, diag_run_id: str) -> dict[str, Any]:
        sidecar = _read_json(self._annotation_file(diag_run_id))
        if sidecar is None:
            return _default_annotations(diag_run_id)
        base = _default_annotations(diag_run_id)
        base.update(sidecar)
        if not isinstance(base.get("ai_interpretations"), list):
            base["ai_interpretations"] = []
        return base

    def _write_annotations(self, diag_run_id: str, annotations: Mapping[str, Any]) -> None:
        _write_json_atomic(self._annotation_file(diag_run_id), annotations)

    def save_run(self, report_dict: Mapping[str, Any]) -> dict[str, Any]:
        """Persist a frozen report once. Identical re-save is idempotent; no overwrite."""

        diag_run_id_raw = report_dict.get("diag_run_id")
        if not isinstance(diag_run_id_raw, str) or not diag_run_id_raw.strip():
            raise ValueError("report_dict requires a non-empty string diag_run_id")
        diag_run_id = _validate_run_id(diag_run_id_raw)
        stored_sha = report_dict.get("deterministic_sha256")
        if not isinstance(stored_sha, str) or not stored_sha:
            raise ValueError("report_dict requires deterministic_sha256")
        recomputed = compute_deterministic_sha256(report_dict)
        if recomputed != stored_sha:
            raise ValueError(
                "deterministic_sha256 mismatch: payload was modified or not produced by engine"
            )

        run_file = self._run_file(diag_run_id)
        existing = _read_json(run_file)
        if existing is not None:
            if existing.get("deterministic_sha256") == stored_sha:
                return self._index_entry(existing)
            raise FileExistsError(
                f"diagnosis run {diag_run_id} is immutable and "
                "already exists with different content"
            )

        payload = dict(report_dict)
        _write_json_atomic(run_file, payload)
        entry = self._index_entry(payload)
        index = self._load_index()
        runs = [item for item in cast(list[Any], index.get("runs", [])) if isinstance(item, dict)]
        filtered = [item for item in runs if item.get("diag_run_id") != diag_run_id]
        filtered.append(entry)
        index["runs"] = filtered
        self._write_index(index)
        return entry

    @staticmethod
    def _index_entry(report: Mapping[str, Any]) -> dict[str, Any]:
        summary = report.get("summary")
        stance = (
            cast(Mapping[str, Any], summary).get("overall_stance")
            if isinstance(summary, Mapping)
            else None
        )
        return {
            "diag_run_id": report.get("diag_run_id"),
            "code": report.get("code"),
            "canonical": report.get("canonical"),
            "name": report.get("name"),
            "asset_type": report.get("asset_type"),
            "as_of_date": report.get("as_of_date"),
            "engine_version": report.get("engine_version"),
            "schema": report.get("schema"),
            "price_basis": report.get("price_basis"),
            "overall_stance": stance,
            "layer_statuses": _extract_layer_statuses(report),
            "deterministic_sha256": report.get("deterministic_sha256"),
            "created_at": report.get("created_at"),
        }

    def get_run(self, diag_run_id: str) -> dict[str, Any] | None:
        """Return frozen run merged with sidecar annotations plus integrity self-check."""

        run_id = _validate_run_id(diag_run_id)
        frozen = _read_json(self._run_file(run_id))
        if frozen is None:
            return None
        expected_sha = frozen.get("deterministic_sha256")
        actual_sha = compute_deterministic_sha256(frozen)
        integrity_ok = isinstance(expected_sha, str) and expected_sha == actual_sha
        annotations = self._load_annotations(run_id)
        merged = dict(frozen)
        merged["annotations"] = {
            "user_action_tag": annotations.get("user_action_tag"),
            "user_note": annotations.get("user_note"),
            "linked_review_entry_id": annotations.get("linked_review_entry_id"),
            "user_note_updated_at": annotations.get("user_note_updated_at"),
        }
        merged["ai_interpretations"] = list(
            cast(list[Any], annotations.get("ai_interpretations", []))
        )
        merged["integrity_ok"] = integrity_ok
        merged["integrity_detail"] = {
            "expected_sha256": expected_sha,
            "recomputed_sha256": actual_sha,
        }
        return merged

    def list_runs(
        self,
        *,
        code: str | None = None,
        asset_type: str | None = None,
        engine_version: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        index = self._load_index()
        rows: list[dict[str, Any]] = []
        for item in cast(list[Any], index.get("runs", [])):
            if not isinstance(item, Mapping):
                continue
            row = dict(cast(Mapping[str, Any], item))
            if code is not None and row.get("code") != code:
                continue
            if asset_type is not None and row.get("asset_type") != asset_type:
                continue
            if engine_version is not None and row.get("engine_version") != engine_version:
                continue
            rows.append(row)
        rows.sort(
            key=lambda row: (str(row.get("created_at") or ""), str(row.get("diag_run_id") or "")),
            reverse=True,
        )
        return rows[:limit]

    def append_ai_interpretation(
        self, diag_run_id: str, ai_payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        run_id = _validate_run_id(diag_run_id)
        if not self._run_file(run_id).exists():
            raise FileNotFoundError(f"diagnosis run {run_id} does not exist")
        annotations = self._load_annotations(run_id)
        records = list(cast(list[Any], annotations.get("ai_interpretations", [])))
        record = dict(ai_payload)
        record.setdefault("appended_at", _now_iso())
        records.append(record)
        annotations["ai_interpretations"] = records
        self._write_annotations(run_id, annotations)
        return annotations

    def update_user_note(
        self,
        diag_run_id: str,
        *,
        action_tag: str | None = None,
        note: str | None = None,
        linked_review_entry_id: str | None = None,
    ) -> dict[str, Any]:
        run_id = _validate_run_id(diag_run_id)
        if not self._run_file(run_id).exists():
            raise FileNotFoundError(f"diagnosis run {run_id} does not exist")
        annotations = self._load_annotations(run_id)
        if action_tag is not None:
            annotations["user_action_tag"] = action_tag
        if note is not None:
            annotations["user_note"] = note
        if linked_review_entry_id is not None:
            annotations["linked_review_entry_id"] = linked_review_entry_id
        annotations["user_note_updated_at"] = _now_iso()
        self._write_annotations(run_id, annotations)
        return annotations

    def compare_runs(self, run_id_a: str, run_id_b: str) -> dict[str, Any]:
        run_a = self.get_run(run_id_a)
        if run_a is None:
            raise KeyError(f"diagnosis run {run_id_a} does not exist")
        run_b = self.get_run(run_id_b)
        if run_b is None:
            raise KeyError(f"diagnosis run {run_id_b} does not exist")
        return compare_diagnosis_dicts(run_a, run_b)


__all__ = [
    "DiagnosisHistoryStore",
    "build_version_calibration_summary",
    "compare_diagnosis_dicts",
]
