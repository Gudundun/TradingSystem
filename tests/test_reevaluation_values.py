"""Classify only current, pure stale facts; no new threshold choices."""

from datetime import datetime

import pytest

from tests.test_target_opening_fill_values import vector
from trading_system.execution.fill_application import evaluate_fill


def test_existing_age_rule_can_be_a_pure_stale_trigger_inside_the_authorized_window() -> None:
    value = vector()
    value["policy"]["parameters"]["max_data_age_seconds"] = "2"
    result = evaluate_fill(value, datetime.fromisoformat("2024-01-08T01:30:03+00:00"), True, None)
    assert result["reasons"] == ["STALE_REQUIRES_REEVALUATION"]
    assert result["fill"] is None and result["authorization_consumed"] is False


@pytest.mark.parametrize("current,consumed", [(False, None), (True, "old-fill")])
def test_other_failures_remain_explicit_even_when_the_age_is_stale(
    current: bool,
    consumed: str | None,
) -> None:
    value = vector()
    value["policy"]["parameters"]["max_data_age_seconds"] = "2"
    result = evaluate_fill(
        value, datetime.fromisoformat("2024-01-08T01:30:03+00:00"), current, consumed
    )
    assert "STALE_REQUIRES_REEVALUATION" in result["reasons"]
    assert set(result["reasons"]) != {"STALE_REQUIRES_REEVALUATION"}
