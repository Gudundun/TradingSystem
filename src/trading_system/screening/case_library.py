"""Mainline Module 2 PIT case-library reader (ported from IDEA-012).

Blind-mode isolation contract:
  * ``blind_mode=True`` physically never reads the ``case_post_mortem`` table.
  * Every daily / phase-slice / technical-signal query is truncated with
    ``<= as_of_date`` so future bars and future signals cannot leak.
  * The SQLite connection is opened read-only with ``PRAGMA query_only = ON``.

Governance flags stay ``status=PROPOSED``, ``authority=False`` and
``investment_value=UNKNOWN`` in the persisted case rows.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

PIT_ISOLATION_BLIND = "POST_MORTEM_EXCLUDED_STRICT_LE_AS_OF"
PIT_ISOLATION_FULL = "FULL_REVIEW_INCLUDES_POST_MORTEM"

_TECH_SIGNAL_COLUMNS = (
    "case_id, trade_date, pattern_id, pattern_cn, pattern_group, signal_type, "
    "direction, ref_price, stop_price, vol_ratio, distortion_flag, reason_cn, "
    "detail_json"
)


@contextmanager
def _connect_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    try:
        yield conn
    finally:
        conn.close()


def _normalize_as_of_date(as_of_date: str) -> str:
    try:
        return date.fromisoformat(as_of_date[:10]).isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid as_of_date (expected YYYY-MM-DD): {as_of_date!r}") from exc


class PitCaseReader:
    """Strict point-in-time reader for classic-case blind review.

    ``blind_mode=True`` (the default) physically blocks ``case_post_mortem``
    and never queries it.  Returning full post-mortem requires an explicit
    non-blind reader so callers cannot leak future outcomes by accident.
    """

    def __init__(self, db_path: Path | str, *, blind_mode: bool = True) -> None:
        self.db_path = Path(db_path)
        self.blind_mode = blind_mode

    def get_tech_signals(self, case_id: str, as_of_date: str) -> list[dict[str, Any]]:
        """Read technical pattern signals with ``trade_date <= as_of_date``."""
        cutoff = _normalize_as_of_date(as_of_date)
        with _connect_readonly(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT {_TECH_SIGNAL_COLUMNS}
                FROM case_tech_signals
                WHERE case_id = ? AND trade_date <= ?
                ORDER BY trade_date ASC, pattern_id ASC
                """,
                (case_id, cutoff),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_case_pit_view(
        self,
        case_id: str,
        as_of_date: str,
        *,
        blind_mode: bool | None = None,
    ) -> dict[str, Any]:
        """Return a point-in-time case view truncated at ``as_of_date``."""
        cutoff = _normalize_as_of_date(as_of_date)
        effective_blind = self.blind_mode if blind_mode is None else blind_mode

        with _connect_readonly(self.db_path) as conn:
            case_row = conn.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
            if case_row is None:
                raise KeyError(f"Unknown case_id: {case_id}")

            daily = conn.execute(
                """
                SELECT * FROM case_daily_features
                WHERE case_id = ? AND trade_date <= ?
                ORDER BY trade_date ASC
                """,
                (case_id, cutoff),
            ).fetchall()

            slices = conn.execute(
                """
                SELECT * FROM case_phase_slices
                WHERE case_id = ? AND slice_date <= ?
                ORDER BY phase_order ASC
                """,
                (case_id, cutoff),
            ).fetchall()

            tech_signals = conn.execute(
                f"""
                SELECT {_TECH_SIGNAL_COLUMNS}
                FROM case_tech_signals
                WHERE case_id = ? AND trade_date <= ?
                ORDER BY trade_date ASC, pattern_id ASC
                """,
                (case_id, cutoff),
            ).fetchall()

            post_mortem_row: sqlite3.Row | None = None
            if not effective_blind:
                post_mortem_row = conn.execute(
                    "SELECT * FROM case_post_mortem WHERE case_id = ?",
                    (case_id,),
                ).fetchone()

        view: dict[str, Any] = {
            "as_of_date": cutoff,
            "pit_isolation": (PIT_ISOLATION_BLIND if effective_blind else PIT_ISOLATION_FULL),
            "blind_mode": effective_blind,
            "case": dict(case_row),
            "daily_features": [dict(row) for row in daily],
            "phase_slices": [dict(row) for row in slices],
            "tech_signals": [dict(row) for row in tech_signals],
        }
        if not effective_blind:
            view["post_mortem"] = None if post_mortem_row is None else dict(post_mortem_row)
        return view

    def get_post_mortem(self, case_id: str) -> dict[str, Any] | None:
        """Read post-mortem only from an explicitly non-blind reader."""
        if self.blind_mode:
            raise PermissionError("case_post_mortem is physically isolated while blind_mode=True")
        with _connect_readonly(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM case_post_mortem WHERE case_id = ?",
                (case_id,),
            ).fetchone()
        return None if row is None else dict(row)
