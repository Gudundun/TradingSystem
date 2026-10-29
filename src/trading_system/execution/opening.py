"""Pure next-trading-day opening-price candidate for synthetic Shadow Execution.

The module derives a *candidate* observation from an exact published
``de.market-snapshot@1``. It does not create a Fill, does not check
Authorization, current policy, freshness or price tolerance, and never invents
exchange calendars, opening times, fees or taxes. ``market_at`` stays the daily
bar's own market timestamp because the T05 daily contract has no official
opening-instant contract.
"""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from trading_system.de.application import (
    DailyBar,
    Instrument,
    TradingCalendar,
    TradingRuleProfile,
)

MODEL_VERSION = "execution.next-trading-day-open@1"
SLIPPAGE_MODEL = "ZERO_V1"
APPLICABILITY = "SYNTHETIC_TEST_ONLY"

_SNAPSHOT_FIELDS = frozenset(
    {"contract_version", "owner", "fixture", "input", "session", "members"}
)
_INPUT_FIELDS = frozenset(
    {
        "action",
        "instrument_ref",
        "rule_ref",
        "calendar_ref",
        "bar_ref",
        "trade_date",
        "requested_as_of",
        "cutoff_at",
        "pit_mode",
        "purpose",
    }
)
_MEMBER_FIELDS = frozenset({"ref", "record_key", "system_available_at", "record"})
_RECORD_FIELDS = frozenset(
    {"contract_version", "identity", "fixture", "valid_from", "valid_to", "provenance", "data"}
)
_REF_FIELDS = frozenset({"object_id", "version"})
_SESSION_FIELDS = frozenset({"day", "status"})
_READ_FIELDS = frozenset({"snapshot_ref", "snapshot", "published_at"})
_MEMBERS = ("instrument", "rule", "calendar", "bar")
_PURPOSES = {"TRADING_ACCOUNTING"}
_PIT_MODES = {"SYSTEM_AVAILABLE", "MARKET_AVAILABLE"}
_REF_VERSION = re.compile(r"^[1-9][0-9]*$")
_RECORD_IDENTITY = re.compile(r"^SYNTHETIC:[A-Za-z0-9_.:/-]+$")


class OpeningUnavailable(ValueError):
    """The exact snapshot cannot supply the next explicit OPEN session price."""


def next_opening_day(calendar: TradingCalendar, eligible_at: datetime) -> date:
    """Return the first explicitly OPEN session strictly after the local eligible day.

    ``eligible_at`` must carry a UTC offset; its local date comes from
    ``calendar.timezone``. The calendar must explicitly cover that local day.
    Weekdays, weekends and holidays are never inferred.
    """
    try:
        return _next_opening_day(calendar, eligible_at)
    except OpeningUnavailable:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise OpeningUnavailable(str(exc)) from exc


def opening_candidate(snapshot: dict[str, Any], eligible_at: datetime) -> dict[str, Any]:
    """Derive the next-session opening-price candidate from an exact Owner read.

    ``snapshot`` is the ``MarketCapability.read_snapshot`` envelope
    ``{snapshot_ref, snapshot, published_at}``. The result is only a candidate
    price observation for synthetic testing, never a Fill or an authorization.
    """
    try:
        return _opening_candidate(snapshot, eligible_at)
    except OpeningUnavailable:
        raise
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise OpeningUnavailable(str(exc)) from exc


def _next_opening_day(calendar: TradingCalendar, eligible_at: datetime) -> date:
    if not isinstance(calendar, TradingCalendar):
        raise OpeningUnavailable("calendar must be an exact TradingCalendar")
    if not isinstance(eligible_at, datetime) or eligible_at.utcoffset() is None:
        raise OpeningUnavailable("eligible_at must be timezone-aware")
    local_day = eligible_at.astimezone(ZoneInfo(calendar.timezone)).date()
    if not calendar.start <= local_day <= calendar.end:
        raise OpeningUnavailable("calendar does not cover the eligible local day")
    candidate = local_day + timedelta(days=1)
    while candidate <= calendar.end:
        if calendar.session(candidate).status == "OPEN":
            return candidate
        candidate += timedelta(days=1)
    raise OpeningUnavailable("no explicit OPEN session after the eligible local day")


def _opening_candidate(snapshot: dict[str, Any], eligible_at: datetime) -> dict[str, Any]:
    if not isinstance(eligible_at, datetime) or eligible_at.utcoffset() is None:
        raise OpeningUnavailable("eligible_at must be timezone-aware")
    read = _fields(snapshot, _READ_FIELDS, "snapshot read")
    snapshot_ref = _exact_ref(read["snapshot_ref"], "snapshot_ref")
    _instant(read["published_at"], "published_at")
    body = _fields(read["snapshot"], _SNAPSHOT_FIELDS, "snapshot")
    if body["contract_version"] != "de.market-snapshot@1":
        raise OpeningUnavailable("snapshot contract_version must be de.market-snapshot@1")
    if body["owner"] != "de":
        raise OpeningUnavailable("snapshot owner must be de")
    if body["fixture"] is not True:
        raise OpeningUnavailable("snapshot must be a synthetic fixture")
    command = _fields(body["input"], _INPUT_FIELDS, "snapshot.input")
    if command["action"] != "freeze":
        raise OpeningUnavailable("snapshot.input action must be freeze")
    if command["purpose"] not in _PURPOSES:
        raise OpeningUnavailable("snapshot.input purpose must be TRADING_ACCOUNTING")
    if command["pit_mode"] not in _PIT_MODES:
        raise OpeningUnavailable("snapshot.input pit_mode is unknown")
    refs = {
        name: _exact_ref(command[f"{name}_ref"], f"snapshot.input.{name}_ref") for name in _MEMBERS
    }
    input_trade_date = _day(command["trade_date"], "snapshot.input.trade_date")
    if _instant(command["cutoff_at"], "snapshot.input.cutoff_at") > _instant(
        command["requested_as_of"], "snapshot.input.requested_as_of"
    ):
        raise OpeningUnavailable("snapshot.input cutoff cannot exceed as-of")
    members = body["members"]
    if not isinstance(members, (list, tuple)) or len(members) != len(_MEMBERS):
        raise OpeningUnavailable("snapshot.members must be exactly instrument/rule/calendar/bar")
    instrument = Instrument.model_validate(
        _member_data(members[0], "instrument", refs["instrument"])
    )
    rule = TradingRuleProfile.model_validate(_member_data(members[1], "rule", refs["rule"]))
    calendar = TradingCalendar.model_validate(
        _member_data(members[2], "calendar", refs["calendar"])
    )
    bar = DailyBar.model_validate(_member_data(members[3], "bar", refs["bar"]))
    if instrument.model_dump(mode="json")["rule_ref"] != refs["rule"]:
        raise OpeningUnavailable("instrument.rule_ref does not match the rule member")
    if instrument.venue != rule.venue or instrument.venue != calendar.venue:
        raise OpeningUnavailable("instrument/rule/calendar venue mismatch")
    if instrument.timezone != calendar.timezone or calendar.timezone != bar.timezone:
        raise OpeningUnavailable("instrument/calendar/bar timezone mismatch")
    if instrument.currency != bar.currency:
        raise OpeningUnavailable("instrument/bar currency mismatch")
    if instrument.symbol != bar.symbol:
        raise OpeningUnavailable("instrument/bar symbol mismatch")
    session = _fields(body["session"], _SESSION_FIELDS, "snapshot.session")
    session_day = _day(session["day"], "snapshot.session.day")
    if session["status"] != "OPEN":
        raise OpeningUnavailable("snapshot.session must be an explicit OPEN session")
    day = _next_opening_day(calendar, eligible_at)
    if bar.trade_date != day:
        raise OpeningUnavailable("bar trade date is not the next explicit OPEN day")
    if input_trade_date != day:
        raise OpeningUnavailable("snapshot.input trade_date is not the next explicit OPEN day")
    if session_day != day:
        raise OpeningUnavailable("snapshot.session day is not the next explicit OPEN day")
    if calendar.session(day).status != "OPEN":
        raise OpeningUnavailable("calendar session for the candidate day is not OPEN")
    if bar.status != "TRADED":
        raise OpeningUnavailable("next explicit OPEN day has no traded price")
    if bar.price_basis != "UNADJUSTED":
        raise OpeningUnavailable("derived prices are not usable accounting prices")
    if bar.open is None:
        raise OpeningUnavailable("next explicit OPEN day has no opening price")
    if bar.open % rule.price_tick != 0:
        raise OpeningUnavailable("opening price does not conform to the rule price tick")
    return {
        "model_version": MODEL_VERSION,
        "market_snapshot_ref": dict(snapshot_ref),
        "price_observation_ref": dict(refs["bar"]),
        "calendar_ref": dict(refs["calendar"]),
        "rule_ref": dict(refs["rule"]),
        "instrument": instrument.symbol,
        "trade_date": day.isoformat(),
        "price": str(bar.open),
        "currency": bar.currency,
        "price_unit": bar.price_unit,
        "price_basis": bar.price_basis,
        "market_at": bar.market_at.astimezone(UTC).isoformat(),
        "eligible_at": eligible_at.astimezone(UTC).isoformat(),
        "slippage_model": SLIPPAGE_MODEL,
        "applicability": APPLICABILITY,
    }


def _member_data(member: object, name: str, expected: dict[str, str]) -> dict[str, Any]:
    # The exact ref and record envelope are validated structurally: the public
    # D&E facade exports the four typed values, and the architecture guard keeps
    # this module off the private contract module. The Owner read port has
    # already replayed and hash-verified the published member bytes.
    where = f"snapshot.members[{name}]"
    entry = _fields(member, _MEMBER_FIELDS, where)
    if _exact_ref(entry["ref"], f"{where}.ref") != expected:
        raise OpeningUnavailable(f"{where}.ref does not exactly match snapshot.input")
    _text(entry["record_key"], f"{where}.record_key")
    _instant(entry["system_available_at"], f"{where}.system_available_at")
    record = _fields(entry["record"], _RECORD_FIELDS, f"{where}.record")
    if record["contract_version"] != "de.market-record@1":
        raise OpeningUnavailable(f"{where}.record contract_version must be de.market-record@1")
    if record["fixture"] is not True:
        raise OpeningUnavailable(f"{where}.record must be a synthetic fixture")
    identity = _text(record["identity"], f"{where}.record.identity")
    if len(identity) > 200 or not _RECORD_IDENTITY.fullmatch(identity):
        raise OpeningUnavailable(f"{where}.record identity is not a synthetic record identity")
    valid_from = _day(record["valid_from"], f"{where}.record.valid_from")
    if record["valid_to"] is not None:
        valid_to = _day(record["valid_to"], f"{where}.record.valid_to")
        if valid_to < valid_from:
            raise OpeningUnavailable(f"{where}.record validity range is invalid")
    provenance = _mapping(record["provenance"], f"{where}.record.provenance")
    usage = _mapping(provenance.get("usage"), f"{where}.record.provenance.usage")
    if usage.get("basis_kind") != "SYNTHETIC_FIXTURE":
        raise OpeningUnavailable(f"{where}.record usage must remain a synthetic fixture")
    return _mapping(record["data"], f"{where}.record.data")


def _fields(value: object, expected: frozenset[str], where: str) -> dict[str, Any]:
    mapping = _mapping(value, where)
    if set(mapping) != expected:
        raise OpeningUnavailable(f"{where} has unknown or missing fields")
    return mapping


def _mapping(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OpeningUnavailable(f"{where} must be a mapping")
    return cast("dict[str, Any]", value)


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise OpeningUnavailable(f"{where} must be a non-empty string")
    return value


def _instant(value: object, where: str) -> datetime:
    if not isinstance(value, str):
        raise OpeningUnavailable(f"{where} must be an ISO instant")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise OpeningUnavailable(f"{where} must be an ISO instant") from exc
    if parsed.utcoffset() is None:
        raise OpeningUnavailable(f"{where} must carry a UTC offset")
    return parsed


def _day(value: object, where: str) -> date:
    if not isinstance(value, str):
        raise OpeningUnavailable(f"{where} must be an ISO date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise OpeningUnavailable(f"{where} must be an ISO date") from exc
    if parsed.isoformat() != value:
        raise OpeningUnavailable(f"{where} must be a canonical ISO date")
    return parsed


def _exact_ref(value: object, where: str) -> dict[str, str]:
    ref = _fields(value, _REF_FIELDS, where)
    object_id = _text(ref["object_id"], f"{where}.object_id")
    version = _text(ref["version"], f"{where}.version")
    if not _REF_VERSION.fullmatch(version):
        raise OpeningUnavailable(f"{where}.version must be an exact positive revision")
    return {"object_id": object_id, "version": version}
