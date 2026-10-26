"""Migration is the shared integration precondition, independent of file name order."""

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    items.sort(
        key=lambda item: (
            item.nodeid != "tests/test_postgres.py::test_migration_from_empty_and_reentrant"
        )
    )
