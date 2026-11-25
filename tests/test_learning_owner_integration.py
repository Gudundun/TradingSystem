"""Opt-in existing authorized TEST facts only; never provision or migrate a cluster."""

import os
from pathlib import Path

import pytest
from sqlalchemy import text

from trading_system.learning.contracts import ReviewCommand
from trading_system.learning_cli import build_review
from trading_system.platform.cas import LocalCAS
from trading_system.platform.clock import SystemClock
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor

pytestmark = pytest.mark.integration


def test_existing_owner_review_and_booked_fill_binding() -> None:
    # The operator supplies a command referencing a previously declared horizon
    # and existing formal Owner facts. An absent handoff is NOTRUN, never a cue
    # to create a database, fabricate facts, or reuse a private research root.
    path = os.environ.get("TS_T22_EXISTING_REVIEW_COMMAND")
    if path is None:
        pytest.skip("NOTRUN: no positively identified existing authorized T22 TEST case")
    settings = load_settings()
    assert settings.environment.value == "TEST"
    command = ReviewCommand.model_validate_json(Path(path).read_bytes())
    secrets = EnvironmentSecrets()
    engine = open_engine(settings, secrets)
    try:
        with engine.connect() as connection:
            verify_database(connection, settings)
        service = build_review(
            engine,
            LocalCAS(settings.storage_path / "objects"),
            SystemClock(),
            SecretRedactor((secrets.get("TS_DB_PASSWORD"),)),
        )
        with engine.begin() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            key = service.review(connection, command)
        result = service.read_review(key)
        assert result["publication_status"] == "LOCAL_CAS_ARTIFACT_ONLY"
        assert result["production_activation"] is False
        assert result["execution_authority"] is False
        assert len(result["baselines"]) == 3
        assert len(result["evaluations"]) == 4
    finally:
        engine.dispose()
