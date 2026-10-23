import io
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from trading_system.kernel.primitives import DeploymentEnvironment, Ref, StableId, VersionId
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.clock import FixedClock, SystemClock
from trading_system.platform.config import Settings, load_settings
from trading_system.platform.observability import StructuredLogger, TraceContext
from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor


def test_config_identity_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TS_ENVIRONMENT", raising=False)
    monkeypatch.delenv("TS_DB_PORT", raising=False)
    profile = tmp_path / "profile.toml"
    profile.write_text("db_port = 55431\n", encoding="utf-8")
    assert load_settings(profile).db_port == 55431
    monkeypatch.setenv("TS_DB_PORT", "55433")
    assert load_settings(profile).db_port == 55433
    assert load_settings(profile, db_port=55434).db_port == 55434
    dev = Settings(environment=DeploymentEnvironment.DEV, storage_root=tmp_path)
    test = Settings(environment=DeploymentEnvironment.TEST, storage_root=tmp_path)
    assert dev.database != test.database
    assert dev.db_user != test.db_user
    assert dev.storage_path != test.storage_path


@pytest.mark.parametrize(
    "values",
    [
        {"db_port": 0},
        {"db_host": "remote"},
        {"environment": "unknown"},
        {"database": "ai_investment_prod"},
        {"db_user": "postgres"},
        {"storage_root": "relative"},
        {"password": "synthetic-sensitive"},
        {"storage_root": str(Path(__file__).resolve().parents[1] / "data")},
    ],
)
def test_invalid_config_fails_without_value_disclosure(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as caught:
        Settings.model_validate(values)
    assert "synthetic-sensitive" not in str(caught.value)


def test_prod_commands_refused() -> None:
    with pytest.raises(ValueError, match="refuse PROD"):
        Settings(environment=DeploymentEnvironment.PROD).require_bootstrap_environment()


def test_secret_profile_refused(tmp_path: Path) -> None:
    profile = tmp_path / "bad.toml"
    profile.write_text('db_password = "synthetic-sensitive"', encoding="utf-8")
    with pytest.raises(ValidationError) as caught:
        load_settings(profile)
    assert "synthetic-sensitive" not in str(caught.value)


def test_clock_and_exact_ref() -> None:
    instant = datetime(2026, 1, 1, tzinfo=UTC)
    assert FixedClock(instant).now() == instant
    assert SystemClock().now().utcoffset() is not None
    with pytest.raises(ValueError):
        FixedClock(datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        Ref[object](StableId("id"), VersionId("latest"))


def test_cas_file_dedup_concurrency_and_corruption(tmp_path: Path) -> None:
    cas = LocalCAS(tmp_path / "cas")
    source = tmp_path / "untrusted-name.pdf"
    source.write_bytes(b"test artifact")
    key = cas.put_file(source)
    assert cas.put_bytes(b"test artifact") == key
    assert cas.read(key) == source.read_bytes()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(cas.put_bytes, [b"test artifact"] * 8)) == {key}
    (cas.root / key).write_bytes(b"corrupted")
    with pytest.raises(IntegrityError):
        cas.read(key)
    with pytest.raises(IntegrityError):
        cas.put_bytes(b"test artifact")
    assert not list(cas.root.glob("tmp*"))


@pytest.mark.parametrize("key", ["../../escape", "sha256/ab/" + "c" * 64, "/absolute"])
def test_cas_rejects_bad_keys(tmp_path: Path, key: str) -> None:
    with pytest.raises(ValueError):
        LocalCAS(tmp_path).read(key)


def test_trace_and_secret_output(monkeypatch: pytest.MonkeyPatch) -> None:
    synthetic = "synthetic-secret-canary"
    monkeypatch.setenv("TS_DB_PASSWORD", synthetic)
    secret = EnvironmentSecrets().get("TS_DB_PASSWORD")
    assert synthetic not in repr(secret)
    stream = io.StringIO()
    logger = StructuredLogger(
        stream, FixedClock(datetime(2026, 1, 1, tzinfo=UTC)), SecretRedactor((secret,))
    )
    logger.emit(
        "platform",
        "test",
        TraceContext("trace", request_id="req"),
        details={
            "nested": [synthetic, SecretStr(synthetic)],
            "api_token": "another-canary",
            "url": "postgresql://user:encoded-password@localhost/db",
        },
    )
    output = stream.getvalue()
    assert synthetic not in output
    assert "another-canary" not in output
    assert "encoded-password" not in output
    record = json.loads(output)
    assert record["trace_id"] == "trace" and record["request_id"] == "req"
    assert record["workflow_run_id"] is None
    assert record["timestamp"] == "2026-01-01T00:00:00+00:00"


def test_cas_first_publish_race_and_failed_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cas = LocalCAS(tmp_path / "cold-cas")
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = set(pool.map(cas.put_bytes, [b"first concurrent publication"] * 16))
    assert len(keys) == 1
    assert cas.read(keys.pop()) == b"first concurrent publication"

    def fail_link(source: Path, destination: Path) -> None:
        raise OSError("synthetic publication failure")

    monkeypatch.setattr("trading_system.platform.cas.os.link", fail_link)
    with pytest.raises(OSError, match="synthetic publication failure"):
        cas.put_bytes(b"different content")
    assert not list(cas.root.glob("tmp*"))
    assert len(list((cas.root / "sha256").rglob("?" * 64))) == 1


def test_storage_and_cas_reject_real_directory_link(tmp_path: Path) -> None:
    target = tmp_path / "dev"
    target.mkdir()
    link = tmp_path / "test"
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False
        )
        assert result.returncode == 0, "Real Windows junction creation failed"
    else:
        link.symlink_to(target, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="namespace cannot be a link"):
            _ = Settings(environment=DeploymentEnvironment.TEST, storage_root=tmp_path).storage_path
        with pytest.raises(IntegrityError, match="cannot be links"):
            LocalCAS(link)
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
