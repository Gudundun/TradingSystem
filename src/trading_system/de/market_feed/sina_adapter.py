"""Sina JSONP K-line adapter (the endpoint akshare's Sina history wraps).

The JSONP payload omits turnover amount, so ``amount`` is never fabricated as
zero; it remains ``None`` with the volume preserved exactly as reported shares.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    FeedDailyBar,
    FeedIntradayBar,
    InstrumentType,
    ProviderId,
    parse_symbol,
)

HttpGet = Callable[[str, dict[str, str], float], bytes]
AkshareFetcher = Callable[[str], Sequence[Mapping[str, object]]]

_HEADERS = {
    "Referer": "https://finance.sina.com.cn",
    "User-Agent": "Mozilla/5.0 (compatible; TradingSystem/0.1)",
}
_BASE_URL = (
    "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_data=/CN_MarketDataService.getKLineData"
)


def _default_clock() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _urllib_get(url: str, headers: dict[str, str], timeout: float) -> bytes:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload: bytes = response.read()
    return payload


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise AdapterFetchError(
            "akshare_sina", "PARSE_ERROR", f"Invalid decimal value {text!r}"
        ) from exc
    if not value.is_finite():
        raise AdapterFetchError("akshare_sina", "PARSE_ERROR", f"Non-finite value {text!r}")
    return value


def _required(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if value is None:
        raise AdapterFetchError("akshare_sina", "PARSE_ERROR", f"K-line row missing {key!r}")
    text = str(value).strip()
    if not text:
        raise AdapterFetchError("akshare_sina", "PARSE_ERROR", f"K-line row has empty {key!r}")
    return text


def _trade_date(text: str) -> date:
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise AdapterFetchError(
            "akshare_sina", "PARSE_ERROR", f"Invalid K-line date {text!r}"
        ) from exc


class SinaDailyAdapter:
    """Sina daily and 5-minute K-line access with injectable transport."""

    provider: ProviderId = "akshare_sina"

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        http_get: HttpGet | None = None,
        akshare_fetcher: AkshareFetcher | None = None,
        timeout: float = 12.0,
    ) -> None:
        self._clock = clock or _default_clock
        self._http_get = http_get or _urllib_get
        self._akshare_fetcher = akshare_fetcher
        self._timeout = timeout

    def _get(self, url: str) -> bytes:
        try:
            return self._http_get(url, dict(_HEADERS), self._timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in {403, 429}:
                raise AdapterFetchError(
                    "akshare_sina", "RATE_LIMIT", f"Sina HTTP {exc.code}"
                ) from exc
            raise AdapterFetchError("akshare_sina", "NETWORK", f"Sina HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise AdapterFetchError("akshare_sina", "TIMEOUT", "Sina request timed out") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise AdapterFetchError(
                    "akshare_sina", "TIMEOUT", "Sina request timed out"
                ) from exc
            raise AdapterFetchError("akshare_sina", "NETWORK", str(exc.reason)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise AdapterFetchError("akshare_sina", "NETWORK", str(exc)) from exc

    @staticmethod
    def _parse_jsonp(raw: bytes) -> list[dict[str, object]]:
        text = raw.decode("utf-8", errors="replace")
        start = text.find("[")
        end = text.rfind("]")
        if start < 0 or end < start:
            raise AdapterFetchError(
                "akshare_sina", "PARSE_ERROR", "Sina response contains no JSON array"
            )
        try:
            payload = json.loads(text[start : end + 1])
        except ValueError as exc:
            raise AdapterFetchError(
                "akshare_sina", "PARSE_ERROR", "Invalid Sina JSONP payload"
            ) from exc
        if not isinstance(payload, list):
            raise AdapterFetchError("akshare_sina", "PARSE_ERROR", "Sina payload is not an array")
        if not payload:
            raise AdapterFetchError("akshare_sina", "EMPTY_DATA", "Sina returned no K-line rows")
        rows: list[dict[str, object]] = []
        for item in payload:
            if not isinstance(item, dict):
                raise AdapterFetchError(
                    "akshare_sina", "PARSE_ERROR", "Sina K-line row is not an object"
                )
            rows.append(item)
        return rows

    @staticmethod
    def _url(info_code: str, scale: int, datalen: int) -> str:
        return f"{_BASE_URL}?symbol={info_code}&scale={scale}&ma=no&datalen={datalen}"

    def _datalen(self, start_date: date, end_date: date, *, scale: int = 240) -> int:
        # Sina's getKLineData counts backward from today rather than end_date.
        today = self._clock().astimezone(SHANGHAI_TZ).date()
        anchor = max(end_date, today)
        days = max((anchor - start_date).days + 1, 1)
        if scale == 5:
            return min(max(days * 48 + 48, 240), 4000)
        return min(max(days + 60, 120), 4000)

    @staticmethod
    def _daily_rows(
        rows: Sequence[Mapping[str, object]], start_date: date, end_date: date
    ) -> list[tuple[date, str, str, str, str, str]]:
        parsed: list[tuple[date, str, str, str, str, str]] = []
        for row in rows:
            trade_date = _trade_date(_required(row, "day"))
            if not start_date <= trade_date <= end_date:
                continue
            parsed.append(
                (
                    trade_date,
                    _required(row, "open"),
                    _required(row, "high"),
                    _required(row, "low"),
                    _required(row, "close"),
                    _required(row, "volume"),
                )
            )
        if not parsed:
            raise AdapterFetchError(
                "akshare_sina", "EMPTY_DATA", "Sina returned no rows inside the requested range"
            )
        return parsed

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        url = self._url(info.prefixed_code, 240, self._datalen(start_date, end_date, scale=240))
        if self._akshare_fetcher is not None:
            rows: Sequence[Mapping[str, object]] = self._akshare_fetcher(info.prefixed_code)
            raw_bytes = json.dumps(
                [dict(row) for row in rows], ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        else:
            raw_bytes = self._get(url)
            rows = self._parse_jsonp(raw_bytes)
        fetched_at = self._clock()
        bars: list[FeedDailyBar] = []
        for trade_date, open_text, high_text, low_text, close_text, volume_text in self._daily_rows(
            rows, start_date, end_date
        ):
            try:
                bar = FeedDailyBar(
                    symbol=info.canonical,
                    exchange=info.exchange,
                    instrument_type=info.instrument_type,
                    trade_date=trade_date,
                    market_at=datetime(
                        trade_date.year,
                        trade_date.month,
                        trade_date.day,
                        15,
                        0,
                        tzinfo=SHANGHAI_TZ,
                    ),
                    status="TRADED",
                    price_basis="UNADJUSTED",
                    open=_decimal(open_text),
                    high=_decimal(high_text),
                    low=_decimal(low_text),
                    close=_decimal(close_text),
                    volume=_decimal(volume_text),
                    amount=None,
                    provider=self.provider,
                    source_locator=url,
                    fetched_at=fetched_at,
                    quality_flag="SINGLE_SOURCE",
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "akshare_sina", "PARSE_ERROR", f"Malformed Sina daily bar on {trade_date}"
                ) from exc
            bars.append(bar)
        return tuple(bars), raw_bytes

    def fetch_5m_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedIntradayBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        url = self._url(info.prefixed_code, 5, self._datalen(start_date, end_date, scale=5))
        raw_bytes = self._get(url)
        rows = self._parse_jsonp(raw_bytes)
        fetched_at = self._clock()
        bars: list[FeedIntradayBar] = []
        for row in rows:
            stamp_text = _required(row, "day")
            try:
                if len(stamp_text) > 10:
                    bar_end_at = datetime.strptime(stamp_text[:19], "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=SHANGHAI_TZ
                    )
                else:
                    bar_end_at = datetime.fromisoformat(stamp_text).replace(
                        hour=15, minute=0, tzinfo=SHANGHAI_TZ
                    )
            except ValueError as exc:
                raise AdapterFetchError(
                    "akshare_sina", "PARSE_ERROR", f"Invalid Sina timestamp {stamp_text!r}"
                ) from exc
            trade_date = bar_end_at.date()
            if not start_date <= trade_date <= end_date:
                continue
            bars.append(
                FeedIntradayBar(
                    symbol=info.canonical,
                    exchange=info.exchange,
                    instrument_type=info.instrument_type,
                    trade_date=trade_date,
                    bar_end_at=bar_end_at,
                    open=_decimal(_required(row, "open")),
                    high=_decimal(_required(row, "high")),
                    low=_decimal(_required(row, "low")),
                    close=_decimal(_required(row, "close")),
                    volume=_decimal(_required(row, "volume")),
                    amount=None,
                    provider=self.provider,
                    source_locator=url,
                    fetched_at=fetched_at,
                )
            )
        if not bars:
            raise AdapterFetchError(
                "akshare_sina", "EMPTY_DATA", "Sina returned no 5m rows in the requested range"
            )
        return tuple(bars), raw_bytes
