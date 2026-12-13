"""Official exchange calendar adapter (SZSE primary, Baostock fallback).

Open/closed status is only taken from authoritative exchange rows. Weekdays are
never inferred; if any requested date remains uncovered the fetch fails.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import date, datetime
from typing import Literal, Protocol

from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    FeedCalendarDay,
    FeedTradingCalendar,
    ProviderId,
)

HttpGet = Callable[[str, dict[str, str], float], bytes]
CalendarStatus = Literal["OPEN", "CLOSED"]

_HEADERS = {
    "Referer": "https://www.szse.cn/",
    "User-Agent": "Mozilla/5.0 (compatible; TradingSystem/0.1)",
}
_MONTH_URL = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList?month={month}"


class CalendarFallback(Protocol):
    def fetch_calendar(
        self, start_date: date, end_date: date
    ) -> tuple[FeedTradingCalendar, bytes]: ...


def _default_clock() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _urllib_get(url: str, headers: dict[str, str], timeout: float) -> bytes:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload: bytes = response.read()
    return payload


def _months(start_date: date, end_date: date) -> Iterator[str]:
    year, month = start_date.year, start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        yield f"{year:04d}-{month:02d}"
        month += 1
        if month > 12:
            month = 1
            year += 1


def _day(text: str) -> date:
    cleaned = text.strip()
    try:
        if len(cleaned) == 8 and cleaned.isdigit():
            return date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:8]))
        return date.fromisoformat(cleaned[:10])
    except ValueError as exc:
        raise AdapterFetchError(
            "szse_calendar", "PARSE_ERROR", f"Invalid SZSE calendar date {text!r}"
        ) from exc


class OfficialCalendarAdapter:
    """SZSE month-list calendar with an optional authoritative fallback."""

    provider: ProviderId = "szse_calendar"

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        http_get: HttpGet | None = None,
        baostock: CalendarFallback | None = None,
        timeout: float = 12.0,
    ) -> None:
        self._clock = clock or _default_clock
        self._http_get = http_get or _urllib_get
        self._fallback = baostock
        self._timeout = timeout

    def _get(self, url: str) -> bytes:
        try:
            return self._http_get(url, dict(_HEADERS), self._timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in {403, 429}:
                raise AdapterFetchError(
                    "szse_calendar", "RATE_LIMIT", f"SZSE HTTP {exc.code}"
                ) from exc
            raise AdapterFetchError("szse_calendar", "NETWORK", f"SZSE HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise AdapterFetchError("szse_calendar", "TIMEOUT", "SZSE request timed out") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise AdapterFetchError(
                    "szse_calendar", "TIMEOUT", "SZSE request timed out"
                ) from exc
            raise AdapterFetchError("szse_calendar", "NETWORK", str(exc.reason)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise AdapterFetchError("szse_calendar", "NETWORK", str(exc)) from exc

    def _month_rows(self, month: str) -> tuple[list[tuple[date, CalendarStatus]], bytes]:
        url = _MONTH_URL.format(month=month)
        raw = self._get(url)
        try:
            payload: object = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise AdapterFetchError(
                "szse_calendar", "PARSE_ERROR", f"Invalid SZSE JSON for {month}"
            ) from exc
        if not isinstance(payload, dict):
            raise AdapterFetchError(
                "szse_calendar", "PARSE_ERROR", f"SZSE payload is not an object for {month}"
            )
        data = payload.get("data")
        if isinstance(data, dict):
            data = data.get("data")
        if not isinstance(data, list):
            raise AdapterFetchError(
                "szse_calendar", "EMPTY_DATA", f"SZSE month {month} has no calendar rows"
            )
        rows: list[tuple[date, CalendarStatus]] = []
        for item in data:
            if not isinstance(item, dict):
                raise AdapterFetchError(
                    "szse_calendar", "PARSE_ERROR", f"SZSE calendar row is not an object in {month}"
                )
            raw_day = item.get("jyrq")
            flag = item.get("jybz")
            if raw_day is None or flag is None:
                raise AdapterFetchError(
                    "szse_calendar", "PARSE_ERROR", f"SZSE calendar row lacks jyrq/jybz in {month}"
                )
            flag_str = str(flag).strip()
            if flag_str == "1":
                status: CalendarStatus = "OPEN"
            elif flag_str == "0":
                status = "CLOSED"
            else:
                raise AdapterFetchError(
                    "szse_calendar",
                    "PARSE_ERROR",
                    f"Unexpected SZSE jybz flag {flag!r} in {month}",
                )
            rows.append((_day(str(raw_day)), status))
        return rows, raw

    def fetch_calendar(self, start_date: date, end_date: date) -> tuple[FeedTradingCalendar, bytes]:
        if end_date < start_date:
            raise ValueError("Calendar end precedes start")
        fetched_at = self._clock()
        collected: dict[date, tuple[CalendarStatus, str, ProviderId]] = {}
        raw_chunks: list[bytes] = []
        primary_error: AdapterFetchError | None = None
        for month in _months(start_date, end_date):
            url = _MONTH_URL.format(month=month)
            try:
                rows, raw = self._month_rows(month)
            except AdapterFetchError as exc:
                primary_error = exc
                continue
            raw_chunks.append(raw)
            for day, status in rows:
                if start_date <= day <= end_date:
                    collected[day] = (status, url, "szse_calendar")

        expected = tuple(
            date.fromordinal(start_date.toordinal() + offset)
            for offset in range((end_date - start_date).days + 1)
        )
        missing = [day for day in expected if day not in collected]
        fallback_error: AdapterFetchError | None = None
        if missing and self._fallback is not None:
            try:
                fallback_calendar, fallback_raw = self._fallback.fetch_calendar(
                    start_date, end_date
                )
            except AdapterFetchError as exc:
                fallback_error = exc
            else:
                raw_chunks.append(fallback_raw)
                for item in fallback_calendar.days:
                    if item.day in collected or not start_date <= item.day <= end_date:
                        continue
                    collected[item.day] = (item.status, item.source_locator, item.provider)
                missing = [day for day in expected if day not in collected]
        if missing:
            cause = fallback_error or primary_error
            message = "Calendar coverage incomplete; refusing weekday inference for " + ", ".join(
                day.isoformat() for day in missing[:5]
            )
            raise AdapterFetchError("szse_calendar", "EMPTY_DATA", message) from cause
        days = tuple(
            FeedCalendarDay(
                day=day,
                status=collected[day][0],
                provider=collected[day][2],
                source_locator=collected[day][1],
                fetched_at=fetched_at,
            )
            for day in expected
        )
        calendar = FeedTradingCalendar(venue="CN_A", start=start_date, end=end_date, days=days)
        return calendar, b"".join(raw_chunks)
