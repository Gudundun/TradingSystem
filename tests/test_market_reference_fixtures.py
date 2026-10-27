"""T05-S01 synthetic market-reference fixtures: load, provenance and boundary cases.

Only the JSON files under ``tests/fixtures/t05_market_reference`` are exercised.
The fixtures are candidate test shapes, not approved contracts, and nothing here
implements or mirrors a production market-data path.
"""

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "t05_market_reference"
FIXTURE_FILES = ("calendar.json", "instrument.json", "daily_market_data.json")
MARKET_OFFSET = timedelta(hours=8)
PRICE = re.compile(r"^\d+\.\d{2}$")
VOLUME = re.compile(r"^\d+$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load(name: str) -> dict[str, Any]:
    with (FIXTURE_DIR / name).open(encoding="utf-8") as handle:
        return cast("dict[str, Any]", json.load(handle))


CALENDAR = load("calendar.json")
INSTRUMENT = load("instrument.json")
DATA = load("daily_market_data.json")

OBSERVATIONS = cast("list[dict[str, Any]]", DATA["observations"])
BY_CASE = {case["case_id"]: case for case in OBSERVATIONS}
OPEN_DATES = {
    session["date"]
    for session in cast("list[dict[str, Any]]", CALENDAR["sessions"])
    if session["is_open"]
}
DECLARED_PRECISION = cast("dict[str, int]", DATA["snapshot"]["decimal_places"])


def parse_instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == MARKET_OFFSET, value
    return parsed


@pytest.mark.parametrize("name", FIXTURE_FILES)
def test_each_fixture_declares_synthetic_provenance(name: str) -> None:
    provenance = load(name)["synthetic_fixture"]
    assert provenance["marker"] == "SYNTHETIC_TEST"
    assert provenance["asserts_real_world_rules"] is False
    assert provenance["schema_status"] == "CANDIDATE_TEST_SHAPE_NOT_APPROVED_CONTRACT"
    assert provenance["author"].startswith("TEST:")
    assert "not" in provenance["rights"].lower() or "no real" in provenance["rights"].lower()
    assert provenance["origin"]


def test_calendar_sessions_are_declared_not_derived_from_weekday() -> None:
    sessions = cast("list[dict[str, Any]]", CALENDAR["sessions"])
    by_date = {session["date"]: session for session in sessions}
    assert len(by_date) == len(sessions)
    assert all(DATE.fullmatch(day) for day in by_date)
    # 2026-03-04 is a Wednesday and 2026-03-08 a Sunday: the fixture decides both.
    assert by_date["2026-03-04"]["is_open"] is False
    assert by_date["2026-03-04"]["reason"] == "SYNTHETIC_CLOSED_WEEKDAY"
    assert by_date["2026-03-08"]["is_open"] is True
    assert by_date["2026-03-08"]["reason"] == "SYNTHETIC_OPEN_WEEKEND"
    assert all(session["reason"].startswith("SYNTHETIC_") for session in sessions)


def test_instrument_and_snapshot_cross_references_hold() -> None:
    instrument_id = INSTRUMENT["instrument"]["instrument_id"]
    assert instrument_id == "002594.SZ"
    assert INSTRUMENT["instrument"]["identity_status"] == "PENDING_TEST_IDENTIFIER_ONLY"
    assert DATA["snapshot"]["instrument_id"] == instrument_id
    assert DATA["snapshot"]["calendar_id"] == CALENDAR["calendar_id"]
    assert DATA["snapshot"]["price_semantics"] == "UNADJUSTED_ACTUAL"
    assert {case["instrument_id"] for case in OBSERVATIONS} == {instrument_id}


def test_declared_units_are_explicit_and_rules_stay_unknown() -> None:
    units = INSTRUMENT["declared_units"]
    assert (units["price"]["unit"], units["price"]["scale"]) == ("CNY", "PER_SHARE")
    assert units["price"]["representation"] == "DECIMAL_STRING"
    assert (units["volume"]["unit"], units["volume"]["representation"]) == (
        "SHARES",
        "INTEGER_STRING",
    )
    assert units["turnover"]["unit"] == "CNY"
    snapshot = DATA["snapshot"]
    assert snapshot["currency"] == "CNY"
    declared = snapshot["declared_units"]
    assert {declared[field] for field in ("open", "high", "low", "close")} == {"CNY_PER_SHARE"}
    assert declared["volume"] == "SHARES" and declared["turnover"] == "CNY"
    rules = INSTRUMENT["trading_rule_profile"]
    assert rules["status"] == "SYNTHETIC_PLACEHOLDER_RULES_UNKNOWN"
    assert rules["price_limit_ratio"] is None
    assert rules["board_lot_size"] is None
    assert rules["tick_size"] is None


def test_normal_bar_is_decimal_strings_matching_declared_precision() -> None:
    bar = BY_CASE["NORMAL_UNADJUSTED_BAR"]
    assert bar["status"] == "OBSERVED" and bar["price_adjustment"] == "UNADJUSTED_ACTUAL"
    for field in ("open", "high", "low", "close"):
        value = bar[field]
        assert PRICE.fullmatch(value), field
        assert value == f"{Decimal(value):.{DECLARED_PRECISION[field]}f}"
    assert Decimal(bar["low"]) <= Decimal(bar["open"]) <= Decimal(bar["high"])
    assert Decimal(bar["low"]) <= Decimal(bar["close"]) <= Decimal(bar["high"])
    assert VOLUME.fullmatch(bar["volume"])
    assert int(bar["volume"]) > 0
    assert PRICE.fullmatch(bar["turnover"])
    assert Decimal(bar["turnover"]) > 0


def test_reported_turnover_is_coherent_with_declared_shares_and_yuan_units() -> None:
    bars = [
        case for case in OBSERVATIONS if case["turnover"] is not None and case["volume"] is not None
    ]
    bars += [
        version
        for version in cast("list[dict[str, Any]]", DATA["correction_chain"]["versions"])
        if version["turnover"] is not None
    ]
    assert bars, "unit coherence must not pass vacuously"
    for bar in bars:
        implied = Decimal(bar["turnover"]) / Decimal(bar["volume"])
        assert Decimal(bar["low"]) <= implied <= Decimal(bar["high"]), bar.get("case_id") or bar


def test_bar_timestamps_are_distinct_and_available_after_market_close() -> None:
    bar = BY_CASE["NORMAL_UNADJUSTED_BAR"]
    published = parse_instant(bar["published_at"])
    available = parse_instant(bar["available_at"])
    seen = parse_instant(bar["system_seen_at"])
    assert published < available <= seen
    assert published.date().isoformat() == bar["market_date"]


def test_every_observation_sits_on_a_declared_open_session() -> None:
    # Including MISSING_QUOTE: an absent provider row on a synthetic open session.
    for case in OBSERVATIONS:
        assert case["market_date"] in OPEN_DATES, case["case_id"]


def test_suspension_and_missing_quote_are_different_states() -> None:
    suspended = BY_CASE["SUSPENDED_NO_TRADE"]
    missing = BY_CASE["MISSING_QUOTE"]
    assert suspended["status"] == "SUSPENDED"
    assert missing["status"] == "MISSING_QUOTE"
    assert suspended["provider_row_present"] is True
    assert missing["provider_row_present"] is False
    assert suspended["suspension_reason"].startswith("SYNTHETIC_")
    assert "suspension_reason" not in missing
    assert suspended["available_at"] is not None and missing["available_at"] is None
    for case in (suspended, missing):
        assert all(case[field] is None for field in ("open", "high", "low", "close", "volume"))


def test_unreported_turnover_stays_null_and_is_not_zero() -> None:
    case = BY_CASE["NULL_TURNOVER_NOT_ZERO"]
    assert case["turnover"] is None
    assert case["close"] is not None and case["volume"] is not None
    zero_case = next(
        item
        for item in cast("list[dict[str, Any]]", DATA["invalid_counterexamples"])
        if item["defect"] == "NULL_FILLED_WITH_ZERO"
    )
    assert (zero_case["instrument_id"], zero_case["market_date"]) == (
        case["instrument_id"],
        case["market_date"],
    )
    assert zero_case["provider_reported_turnover"] is False
    assert Decimal(zero_case["turnover"]) == Decimal("0.00")


def test_unknown_availability_is_not_backfilled_from_other_times() -> None:
    case = BY_CASE["AVAILABLE_AT_UNKNOWN"]
    assert case["available_at"] is None and case["published_at"] is None
    # A recorded seen time and a known market date must not stand in for availability.
    assert parse_instant(case["system_seen_at"]).date().isoformat() == case["market_date"]
    assert case["case_id"] in DATA["as_of_probe"]["unknown_availability_case_ids"]


def test_late_availability_excludes_bar_from_as_of_probe() -> None:
    probe = parse_instant(DATA["as_of_probe"]["as_of"])
    case = BY_CASE["AVAILABLE_AFTER_AS_OF"]
    # The bar's own date is on or before the probe date; only availability arrives later.
    assert case["market_date"] <= DATA["as_of_probe"]["as_of"][:10]
    assert parse_instant(case["available_at"]) > probe
    groups = {key: set(value) for key, value in DATA["as_of_probe"].items() if key.endswith("_ids")}
    for group in groups.values():
        assert group <= set(BY_CASE), group
    assert case["case_id"] in groups["available_only_after_as_of_case_ids"]
    assert case["case_id"] not in groups["known_available_case_ids"]


def test_correction_versions_coexist_and_old_value_is_not_overwritten() -> None:
    chain = DATA["correction_chain"]
    first, second = cast("list[dict[str, Any]]", chain["versions"])
    assert (first["version"], second["version"]) == (1, 2)
    assert second["supersedes"] == 1
    assert first["close"] != second["close"]
    assert parse_instant(first["system_seen_at"]) < parse_instant(second["system_seen_at"])
    assert chain["correction_key"]["instrument_id"] == DATA["snapshot"]["instrument_id"]
    assert chain["correction_key"]["market_date"] == "2026-03-02"
    assert all("instrument_id" not in version for version in (first, second))
    assert first["close"] == BY_CASE["NORMAL_UNADJUSTED_BAR"]["close"]
    assert parse_instant(second["available_at"]) > parse_instant(first["available_at"])


def test_adjusted_series_is_marked_and_kept_apart_from_actual_prices() -> None:
    derived = DATA["adjusted_derived"]
    assert derived["semantics"] == "ADJUSTED_DERIVED_ANALYSIS_ONLY"
    assert derived["price_adjustment"] == "FORWARD_ADJUSTED_DERIVED"
    assert derived["not_for_trading_or_accounting"] is True
    for bar in cast("list[dict[str, Any]]", derived["bars"]):
        actual = next(case for case in OBSERVATIONS if case["market_date"] == bar["market_date"])
        assert actual["price_adjustment"] == "UNADJUSTED_ACTUAL"
        assert Decimal(bar["close"]) == (
            Decimal(actual["close"]) * Decimal(bar["adjustment_factor"])
        ).quantize(Decimal("0.01"))
        assert bar["turnover"] is None


def test_counterexamples_are_flagged_and_actually_contradict_the_snapshot() -> None:
    counterexamples = cast("list[dict[str, Any]]", DATA["invalid_counterexamples"])
    defects = {case["defect"] for case in counterexamples}
    assert defects == {
        "UNIT_MISMATCH",
        "INSTRUMENT_IDENTITY_MISMATCH",
        "NULL_FILLED_WITH_ZERO",
        "BAR_ON_CLOSED_SESSION",
    }
    assert all(case["why_it_exists"] for case in counterexamples)
    unit = next(case for case in counterexamples if case["defect"] == "UNIT_MISMATCH")
    assert unit["turnover_unit"] != DATA["snapshot"]["currency"]
    identity = next(
        case for case in counterexamples if case["defect"] == "INSTRUMENT_IDENTITY_MISMATCH"
    )
    assert identity["instrument_id"] != INSTRUMENT["instrument"]["instrument_id"]
    closed = next(case for case in counterexamples if case["defect"] == "BAR_ON_CLOSED_SESSION")
    assert closed["market_date"] not in OPEN_DATES


def test_expected_availability_groups_agree_with_the_recorded_timestamps() -> None:
    probe = parse_instant(DATA["as_of_probe"]["as_of"])
    groups = (
        DATA["as_of_probe"]["known_available_case_ids"],
        DATA["as_of_probe"]["available_only_after_as_of_case_ids"],
        DATA["as_of_probe"]["unknown_availability_case_ids"],
    )
    assert all(group for group in groups), "empty availability group would pass vacuously"
    for case_id in DATA["as_of_probe"]["known_available_case_ids"]:
        assert parse_instant(BY_CASE[case_id]["available_at"]) <= probe
    for case_id in DATA["as_of_probe"]["available_only_after_as_of_case_ids"]:
        assert parse_instant(BY_CASE[case_id]["available_at"]) > probe
    unknown = DATA["as_of_probe"]["unknown_availability_case_ids"]
    assert all(BY_CASE[case_id]["available_at"] is None for case_id in unknown)
