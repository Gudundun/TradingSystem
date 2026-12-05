"""Prove exact receipt recovery against a read-only observer snapshot."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from unittest.mock import Mock

import pytest

from tests.test_t18p_contracts import HASH, NONCE, OTHER, active, resource
from tests.test_t18p_observer import Harness
from trading_system.platform.maintenance_observer import (
    observe_maintenance_issuance,
    observe_maintenance_ready,
    observe_maintenance_reconciliation,
    observe_maintenance_release,
)
from trading_system.platform.maintenance_release import ReleaseAuthorization

NOW = datetime(2026, 12, 1, 4, tzinfo=UTC)


@pytest.fixture(autouse=True)
def physical_probe(monkeypatch: pytest.MonkeyPatch) -> Mock:
    probe = Mock()
    monkeypatch.setattr(
        "trading_system.platform.maintenance_observer.verify_maintenance_cluster", probe
    )
    return probe


def _authorization() -> ReleaseAuthorization:
    return ReleaseAuthorization(
        contract="t18.personal-release-authorization@2",
        authorization_id=OTHER,
        resource=resource(),
        ready_epoch=3,
        operation_id=NONCE,
        release_hash=HASH,
        verification_hash=HASH,
        principal="S-1-5-21-123-456-789-1001",
        expires_at=NOW + timedelta(minutes=1),
    )


def _history(harness: Harness, authorization: ReleaseAuthorization) -> None:
    for seq, row in enumerate(harness.rows):
        row["event_id"] = f"ffffffff-ffff-ffff-ffff-{seq:012x}"
    consumption = harness.rows[4]
    consumption.update(
        actor=authorization.principal,
        log_sha256=sha256(authorization.original_bytes()).hexdigest(),
        recorded_at=NOW,
    )
    issue = {
        **consumption,
        "event_id": OTHER,
        "authorization_id": None,
        "event_kind": "RELEASE_AUTHORIZED",
        "to_state": "READY_TO_RELEASE",
        "actual_epoch": 3,
        "recorded_at": NOW - timedelta(seconds=1),
        "event_hash": "f" * 64,
    }
    consumption["prev_event_hash"] = issue["event_hash"]
    harness.rows.insert(4, issue)
    for seq, row in enumerate(harness.rows, start=1):
        row["event_seq"] = seq


def test_release_readback_recovers_exact_original_receipt(
    monkeypatch: pytest.MonkeyPatch, physical_probe: Mock
) -> None:
    harness = Harness(monkeypatch)
    authorization = _authorization()
    _history(harness, authorization)
    first = observe_maintenance_release(harness.connection, authorization)
    physical_probe.assert_called_once_with(harness.connection, authorization.resource.cluster)
    assert first is not None
    assert first.authorization == authorization
    assert first.authorization_event_hash == harness.rows[4]["event_hash"]
    assert first.event_hash == harness.rows[5]["event_hash"]
    assert first.open_epoch == 4
    assert first.recorded_at == NOW
    assert observe_maintenance_release(harness.connection, authorization) == first
    assert not any(sql.startswith(("INSERT", "UPDATE", "ALTER")) for sql in harness.statements)


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (4, "event_id", NONCE),
        (4, "actor", "different-principal"),
        (4, "log_sha256", "0" * 64),
        (4, "recorded_at", NOW + timedelta(seconds=1)),
        (5, "evidence_sha256", "0" * 64),
        (5, "recorded_at", NOW + timedelta(minutes=1)),
    ],
)
def test_wrong_issuance_or_consumption_never_returns_receipt(
    monkeypatch: pytest.MonkeyPatch, index: int, field: str, value: object
) -> None:
    harness = Harness(monkeypatch)
    authorization = _authorization()
    _history(harness, authorization)
    harness.rows[index][field] = value
    with pytest.raises(ValueError, match="authorization"):
        observe_maintenance_release(harness.connection, authorization)


def test_receipt_absent_before_consumption(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(monkeypatch)
    authorization = _authorization()
    _history(harness, authorization)
    harness.snapshot = harness.snapshot.model_copy(update={"state": "READY_TO_RELEASE", "epoch": 3})
    del harness.rows[5:]
    assert observe_maintenance_release(harness.connection, authorization) is None


def test_readback_rejects_a_different_original(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(monkeypatch)
    authorization = _authorization()
    _history(harness, authorization)
    altered = authorization.model_copy(update={"expires_at": NOW + timedelta(minutes=2)})
    with pytest.raises(ValueError, match="original authorization"):
        observe_maintenance_release(harness.connection, altered)


def test_release_readback_rejects_an_unbound_live_cluster(
    monkeypatch: pytest.MonkeyPatch, physical_probe: Mock
) -> None:
    harness = Harness(monkeypatch)
    authorization = _authorization()
    _history(harness, authorization)
    physical_probe.side_effect = ValueError("live cluster identity differs")
    with pytest.raises(ValueError, match="live cluster"):
        observe_maintenance_release(harness.connection, authorization)
    assert not any("platform.maintenance_events" in sql for sql in harness.statements)


def test_release_authorization_requires_the_exact_ipv4_endpoint() -> None:
    original = _authorization().model_dump()
    original["resource"]["cluster"]["host"] = "::1"
    with pytest.raises(ValueError, match="IPv4 TEST endpoint"):
        ReleaseAuthorization.model_validate(original)


def test_issuance_readback_resolves_exact_authority_before_consumption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch)
    authorization = _authorization()
    _history(harness, authorization)
    harness.snapshot = harness.snapshot.model_copy(update={"state": "READY_TO_RELEASE", "epoch": 3})
    del harness.rows[5:]
    assert observe_maintenance_issuance(harness.connection, authorization) == "f" * 64
    assert observe_maintenance_release(harness.connection, authorization) is None
    with pytest.raises(ValueError, match="original authorization"):
        observe_maintenance_issuance(
            harness.connection, authorization.model_copy(update={"principal": "different"})
        )
    del harness.rows[4:]
    assert observe_maintenance_issuance(harness.connection, authorization) is None


def test_ready_readback_resolves_exact_operation_and_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch)
    transition = harness.rows[3]
    expected = harness.snapshot.model_copy(
        update={"state": "VERIFYING", "epoch": 2, "last_verified_hash": None}
    )
    assert observe_maintenance_ready(harness.connection, expected, transition["event_hash"]) == HASH
    with pytest.raises(ValueError, match="attempted release"):
        observe_maintenance_ready(harness.connection, expected, "0" * 64)
    del harness.rows[3:]
    harness.snapshot = expected
    assert observe_maintenance_ready(harness.connection, expected, "0" * 64) is None


def test_reconciliation_readback_matches_the_exact_terminal_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = Harness(monkeypatch)
    expected = harness.snapshot.model_copy(
        update={"state": "CLOSED", "epoch": 7, "runtime_session": active()}
    )
    events = [
        {
            "result": "APPLIED",
            "nonce_key": NONCE,
            "event_kind": "SESSION_RECONCILED",
            "event_hash": "e" * 64,
            "operation_key": expected.operation_id,
            "from_state": "CLOSED",
            "to_state": "CLOSED",
            "expected_epoch": expected.epoch,
            "actual_epoch": expected.epoch,
            "release_hash": expected.to_release_hash,
            "evidence_sha256": HASH,
        }
    ]
    monkeypatch.setattr(
        "trading_system.platform.maintenance_observer._read_history",
        lambda *_: (harness.snapshot, events),
    )
    assert observe_maintenance_reconciliation(harness.connection, expected, "e" * 64) == HASH
    with pytest.raises(ValueError, match="attempted operation"):
        observe_maintenance_reconciliation(harness.connection, expected, "f" * 64)
    events.clear()
    assert observe_maintenance_reconciliation(harness.connection, expected, "e" * 64) is None
