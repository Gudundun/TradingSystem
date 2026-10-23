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


def test_configuration_failure_has_trace_without_exception_body(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    import sys

    from trading_system.cli import main
    from trading_system.workflow import entrypoint

    def invalid_settings() -> None:
        raise ValueError("synthetic-configuration-private-body")

    monkeypatch.setattr(entrypoint, "load_settings", invalid_settings)
    monkeypatch.setattr(sys, "argv", ["system", "workflow-recover"])
    assert main() == 1
    captured = capsys.readouterr()
    if "synthetic-configuration-private-body" in captured.out + captured.err:
        pytest.fail("Configuration diagnostics disclosed exception body", pytrace=False)
    log = json.loads(captured.err)
    assert log["operation"] == "workflow-recover" and log["trace_id"]
    assert log["workflow_run_id"] is None and log["attempt_id"] is None
    assert log["failure_category"] == "ValueError" and log["duration"] >= 0
