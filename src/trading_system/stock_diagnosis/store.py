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
from collections.abc import Mapping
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


__all__ = ["DiagnosisHistoryStore", "compare_diagnosis_dicts"]
