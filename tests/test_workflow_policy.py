import pytest

from trading_system.workflow.contracts import ExecutionPolicy
from trading_system.workflow.infrastructure import PostgresRuntime


@pytest.mark.parametrize(
    "values",
    [
        (0, 10, 2, 1),
        (1, 0, 2, 1),
        (1, 10, 0, 1),
        (1, 10, 2, -1),
        (1, float("nan"), 2, 1),
        (1, 10, float("inf"), 1),
    ],
)
def test_invalid_execution_budgets(values: tuple[int, float, float, float]) -> None:
    with pytest.raises(ValueError):
        ExecutionPolicy(*values)


def test_fixture_refuses_production() -> None:
    from sqlalchemy import create_engine

    engine = create_engine("postgresql+psycopg://localhost:1/test")
    with pytest.raises(ValueError, match="PROD"):
        PostgresRuntime(engine, "PROD")
