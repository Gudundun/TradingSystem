"""CLI boundary checks need no database and must not provision one."""

import json

import pytest

from trading_system import learning_cli
from trading_system.kernel.primitives import DeploymentEnvironment
from trading_system.platform.config import Settings


def test_prod_refused_before_secrets_or_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["learning_cli", "read", "--review-key", "arbitrary"])
    monkeypatch.setattr(
        learning_cli, "load_settings", lambda: Settings(environment=DeploymentEnvironment.PROD)
    )

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Must reject PROD before opening database")

    monkeypatch.setattr(learning_cli, "open_engine", forbidden)
    assert learning_cli.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["error_type"] == "ValueError"
    assert result["failure_category"] == "T22_REVIEW_FAILED"


def test_missing_input_refused_before_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["learning_cli", "review"])
    with pytest.raises(SystemExit) as exc:
        learning_cli.main()
    assert exc.value.code == 2
