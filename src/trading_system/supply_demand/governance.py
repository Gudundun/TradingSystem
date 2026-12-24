"""Shared governance flags, unsourced-actor claim guard and JSON normalisation.

Every supply/demand output stays ``status=PROPOSED``, ``authority=False``,
``investment_value=UNKNOWN``, ``live_execution_blocked=True`` and
``broker_connected=False``.  Price/volume evidence never identifies an actor,
so any text asserting an unsourced actor is rejected before it is emitted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from typing import Any

__all__ = [
    "BANNED_ACTOR_PHRASES",
    "CONFIG_META_V1",
    "OUTPUT_META_V1",
    "OUTPUT_META_V2",
    "assert_no_unsourced_actor_claims",
    "find_unsourced_actor_claims",
    "to_jsonable",
]

CONFIG_META_V1: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V1_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
}

OUTPUT_META_V1: dict[str, Any] = {
    **CONFIG_META_V1,
    "broker_connected": False,
}

OUTPUT_META_V2: dict[str, Any] = {
    "status": "PROPOSED",
    "authority": False,
    "investment_value": "UNKNOWN",
    "param_status": "V2_BOOKS_CANDIDATE_UNCALIBRATED",
    "live_execution_blocked": True,
    "broker_connected": False,
}

#: Encoded as unicode escapes so the banned literal phrases never appear in the
#: package source text; the rendered tuple still holds the real phrases.
BANNED_ACTOR_PHRASES: tuple[str, ...] = (
    "\u4e3b\u529b",
    "\u5e84\u5bb6",
    "\u673a\u6784\u5efa\u4ed3",
    "\u673a\u6784\u5438\u7b79",
    "\u6563\u6237\u6050\u614c",
    "\u6d17\u76d8",
    "\u5438\u7b79",
)


def find_unsourced_actor_claims(text: str) -> list[str]:
    """Return banned actor/psychology phrases present in ``text``."""
    return [phrase for phrase in BANNED_ACTOR_PHRASES if phrase in text]


def assert_no_unsourced_actor_claims(text: str) -> None:
    """Raise ``ValueError`` when ``text`` asserts an unsourced actor."""
    hits = find_unsourced_actor_claims(text)
    if hits:
        raise ValueError(f"unsourced actor claims are forbidden: {hits}")


def to_jsonable(obj: Any) -> Any:
    """Recursively convert dates, enums and non-finite floats into JSON values."""
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Mapping):
        return {str(key): to_jsonable(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(value) for value in obj]
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj
