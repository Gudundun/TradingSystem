"""Locate bundled supply/demand rule configs and hash them LF-normalised.

Windows checkouts may turn LF into CRLF, so every hash normalises ``\\r\\n`` to
``\\n`` first (same convention as the mainline config-hash tests).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Final

__all__ = [
    "CONFIG_DIR",
    "DEFAULT_HARD_SUPPLY_RULES_PATH",
    "DEFAULT_RELATIVE_STRENGTH_RULES_PATH",
    "DEFAULT_WYCKOFF_BOOKS_RULES_PATH",
    "DEFAULT_WYCKOFF_SUPPLY_RULES_PATH",
    "lf_normalize",
    "lf_sha256_bytes",
    "lf_sha256_file",
    "lf_sha256_short",
]

CONFIG_DIR: Final[Path] = Path(__file__).resolve().parent / "configs"
DEFAULT_WYCKOFF_SUPPLY_RULES_PATH: Final[Path] = CONFIG_DIR / "v1_wyckoff_supply_rules.json"
DEFAULT_HARD_SUPPLY_RULES_PATH: Final[Path] = CONFIG_DIR / "v1_hard_supply_rules.json"
DEFAULT_WYCKOFF_BOOKS_RULES_PATH: Final[Path] = CONFIG_DIR / "v2_wyckoff_books_rules.json"
DEFAULT_RELATIVE_STRENGTH_RULES_PATH: Final[Path] = CONFIG_DIR / "v1_relative_strength_rules.json"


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
