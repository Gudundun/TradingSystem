"""Explicit T22 additions for legacy migration preservation checks."""

LEARNING_TABLES = {
    ("learning", name) for name in ("inputs", "results", "publications", "outbox", "horizons")
}
