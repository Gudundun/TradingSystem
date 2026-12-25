"""Externalized V1 diagnosis thresholds (engine + V2 F10 evaluators).

The 28 numeric thresholds that used to be hard-coded in ``engine.py`` (5) and
``v2_evaluators.py`` (23) live in ``configs/v1_diagnosis_thresholds.json`` so
they can be tuned in one place.  Defaults are identical to the previous
hard-coded constants.  Every threshold remains a research candidate
(``V1_CANDIDATE_UNCALIBRATED``); ``authority=False`` and
``investment_value=UNKNOWN``.

Read-only cache: parsed JSON is cached per (resolved path, mtime_ns, size) and
callers always receive a defensive deep copy, so mutating the returned dict
can never poison the cache or another caller.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, cast

__all__ = [
    "CONFIG_DIR",
    "DEFAULT_DIAGNOSIS_THRESHOLDS_PATH",
    "GOVERNANCE_LABELS",
    "lf_normalize",
    "lf_sha256_bytes",
    "lf_sha256_file",
    "lf_sha256_short",
    "load_diagnosis_thresholds",
]

CONFIG_DIR: Final[Path] = Path(__file__).resolve().parent / "configs"
DEFAULT_DIAGNOSIS_THRESHOLDS_PATH: Final[Path] = CONFIG_DIR / "v1_diagnosis_thresholds.json"

GOVERNANCE_LABELS: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
    "broker_connected": False,
}

_THRESHOLD_GROUPS: tuple[str, ...] = ("engine", "v2_evaluators")


def lf_normalize(data: bytes) -> bytes:
    """Normalise Windows CRLF line endings to LF."""
    return data.replace(b"\r\n", b"\n")


def lf_sha256_bytes(data: bytes) -> str:
    """Return the SHA-256 hex digest of ``data`` after LF normalisation."""
    return hashlib.sha256(lf_normalize(data)).hexdigest()


def lf_sha256_file(path: str | Path) -> str:
    """Return the LF-normalised SHA-256 hex digest of a file."""
    return lf_sha256_bytes(Path(path).read_bytes())


def lf_sha256_short(path: str | Path, *, length: int = 12) -> str:
    """Return the first ``length`` hex chars of the LF-normalised file hash."""
    return lf_sha256_file(path)[:length]


def _validate_group(payload: dict[str, Any], group: str, path: Path) -> dict[str, float | int]:
    raw = payload.get(group)
    if not isinstance(raw, dict):
        raise ValueError(f"missing threshold group {group!r} in {path}")
    validated: dict[str, float | int] = {}
    for key, value in cast(dict[str, Any], raw).items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"threshold {group}.{key} must be numeric in {path}")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"threshold {group}.{key} must be finite in {path}")
        validated[str(key)] = value
    return validated


@lru_cache(maxsize=8)
def _load_cached(path_text: str, mtime_ns: int, size: int) -> dict[str, Any]:
    path = Path(path_text)
    raw: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"expected JSON object in {path}")
    payload = {str(key): value for key, value in cast(dict[str, Any], raw).items()}
    for group in _THRESHOLD_GROUPS:
        payload[group] = _validate_group(payload, group, path)
    return payload


def load_diagnosis_thresholds(path: str | Path | None = None) -> dict[str, Any]:
    """Load the externalized diagnosis thresholds (cached read-only copy).

    ``path=None`` loads the bundled ``configs/v1_diagnosis_thresholds.json``;
    passing a custom JSON file with the same ``engine`` / ``v2_evaluators``
    groups returns the overridden values.
    """
    resolved = (Path(path) if path is not None else DEFAULT_DIAGNOSIS_THRESHOLDS_PATH).resolve()
    stat = resolved.stat()
    return copy.deepcopy(_load_cached(str(resolved), stat.st_mtime_ns, stat.st_size))
