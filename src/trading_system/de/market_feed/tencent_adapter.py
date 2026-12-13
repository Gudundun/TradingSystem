"""Tencent quote and unadjusted daily K-line adapters.

``qt.gtimg.cn`` payloads are GBK text. Tencent reports volume in lots (手); the
adapters normalize to shares (x100). Index volume follows the same lot
convention and is normalized identically. K-line turnover amount is omitted
rather than fabricated.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from trading_system.de.market_feed_contracts import (
    SHANGHAI_TZ,
    AdapterFetchError,
    FeedDailyBar,
    FeedQuoteSnapshot,
    InstrumentType,
    ProviderId,
    parse_symbol,
)

HttpGet = Callable[[str, dict[str, str], float], bytes]

_HEADERS = {
    "Referer": "https://gu.qq.com/",
    "User-Agent": "Mozilla/5.0 (compatible; TradingSystem/0.1)",
}
_QUOTE_URL = "https://qt.gtimg.cn/q="
_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"
_QUOTE_PATTERN = re.compile(r'v_([a-z]{2})(\d{6})="([^"]*)"')
_LOT = Decimal(100)
_WAN = Decimal("10000")


def _default_clock() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def _urllib_get(url: str, headers: dict[str, str], timeout: float) -> bytes:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload: bytes = response.read()
    return payload


def _decimal(text: str, *, provider: ProviderId = "tencent_quote") -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise AdapterFetchError(provider, "PARSE_ERROR", f"Invalid decimal value {text!r}") from exc
    if not value.is_finite():
        raise AdapterFetchError(provider, "PARSE_ERROR", f"Non-finite value {text!r}")
    return value


def _decimal_or_none(text: str) -> Decimal | None:
    stripped = text.strip()
    return None if not stripped else _decimal(stripped)


def _decimal_at(fields: list[str], index: int) -> Decimal | None:
    return _decimal_or_none(fields[index]) if index < len(fields) else None


class TencentQuoteAdapter:
    """Near-realtime snapshot adapter for ``qt.gtimg.cn``."""

    provider: ProviderId = "tencent_quote"

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        http_get: HttpGet | None = None,
        timeout: float = 12.0,
    ) -> None:
        self._clock = clock or _default_clock
        self._http_get = http_get or _urllib_get
        self._timeout = timeout

    def _get(self, url: str) -> bytes:
        try:
            return self._http_get(url, dict(_HEADERS), self._timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in {403, 429}:
                raise AdapterFetchError(
                    "tencent_quote", "RATE_LIMIT", f"Tencent HTTP {exc.code}"
                ) from exc
            raise AdapterFetchError("tencent_quote", "NETWORK", f"Tencent HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise AdapterFetchError(
                "tencent_quote", "TIMEOUT", "Tencent request timed out"
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise AdapterFetchError(
                    "tencent_quote", "TIMEOUT", "Tencent request timed out"
                ) from exc
            raise AdapterFetchError("tencent_quote", "NETWORK", str(exc.reason)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise AdapterFetchError("tencent_quote", "NETWORK", str(exc)) from exc

    @staticmethod
    def _amount(fields: list[str]) -> Decimal | None:
        if len(fields) > 35:
            combined = fields[35]
            parts = combined.split("/")
            if len(parts) >= 3 and parts[2].strip():
                return _decimal(parts[2])
        if len(fields) > 37:
            amount_wan = _decimal_or_none(fields[37])
            if amount_wan is not None:
                return amount_wan * _WAN
        return None

    @staticmethod
    def _timestamp(text: str) -> datetime:
        try:
            return datetime.strptime(text.strip(), "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI_TZ)
        except ValueError as exc:
            raise AdapterFetchError(
                "tencent_quote", "PARSE_ERROR", f"Invalid Tencent quote time {text!r}"
            ) from exc

    def _snapshot(self, info_code: str, payload: str, fetched_at: datetime) -> FeedQuoteSnapshot:
        fields = payload.split("~")
        if len(fields) < 38:
            raise AdapterFetchError(
                "tencent_quote", "PARSE_ERROR", f"Short Tencent quote for {info_code}"
            )
        info = parse_symbol(info_code)
        name = fields[1].strip()
        if not name:
            raise AdapterFetchError(
                "tencent_quote", "PARSE_ERROR", f"Empty Tencent name for {info_code}"
            )
        last_price = _decimal_or_none(fields[3])
        if last_price is None:
            raise AdapterFetchError(
                "tencent_quote", "EMPTY_DATA", f"Tencent returned no last price for {info_code}"
            )
        volume_lots = _decimal_or_none(fields[6])
        volume = None if volume_lots is None else volume_lots * _LOT
        return FeedQuoteSnapshot(
            symbol=info.canonical,
            name=name,
            last_price=last_price,
            pre_close=_decimal_at(fields, 4),
            open=_decimal_at(fields, 5),
            high=_decimal_at(fields, 33),
            low=_decimal_at(fields, 34),
            volume=volume,
            amount=self._amount(fields),
            bid1_price=_decimal_at(fields, 9),
            ask1_price=_decimal_at(fields, 19),
            quote_at=self._timestamp(fields[30]),
            fetched_at=fetched_at,
            provider=self.provider,
            source_locator=f"{_QUOTE_URL}{info.prefixed_code}",
        )

    def fetch_snapshots(
        self, symbols: Sequence[str]
    ) -> tuple[tuple[FeedQuoteSnapshot, ...], bytes]:
        if not symbols:
            raise AdapterFetchError("tencent_quote", "EMPTY_DATA", "No symbols requested")
        infos = [parse_symbol(symbol) for symbol in symbols]
        url = _QUOTE_URL + ",".join(info.prefixed_code for info in infos)
        text = self._get(url).decode("gbk", errors="replace")
        fetched_at = self._clock()
        by_symbol: dict[str, FeedQuoteSnapshot] = {}
        for match in _QUOTE_PATTERN.finditer(text):
            market, code, payload = match.groups()
            canonical = f"{code}.{market.upper()}"
            by_symbol[canonical] = self._snapshot(market + code, payload, fetched_at)
        snapshots: list[FeedQuoteSnapshot] = []
        for info in infos:
            snapshot = by_symbol.get(info.canonical)
            if snapshot is None:
                raise AdapterFetchError(
                    "tencent_quote", "EMPTY_DATA", f"No Tencent quote for {info.canonical}"
                )
            snapshots.append(snapshot)
        return tuple(snapshots), text.encode("utf-8")


class TencentDailyAdapter:
    """Unadjusted daily K-line fallback adapter."""

    provider: ProviderId = "tencent_kline"

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        http_get: HttpGet | None = None,
        timeout: float = 12.0,
    ) -> None:
        self._clock = clock or _default_clock
        self._http_get = http_get or _urllib_get
        self._timeout = timeout

    def _get(self, url: str) -> bytes:
        try:
            return self._http_get(url, dict(_HEADERS), self._timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in {403, 429}:
                raise AdapterFetchError(
                    "tencent_kline", "RATE_LIMIT", f"Tencent HTTP {exc.code}"
                ) from exc
            raise AdapterFetchError("tencent_kline", "NETWORK", f"Tencent HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise AdapterFetchError(
                "tencent_kline", "TIMEOUT", "Tencent request timed out"
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise AdapterFetchError(
                    "tencent_kline", "TIMEOUT", "Tencent request timed out"
                ) from exc
            raise AdapterFetchError("tencent_kline", "NETWORK", str(exc.reason)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise AdapterFetchError("tencent_kline", "NETWORK", str(exc)) from exc

    @staticmethod
    def _rows(payload: object, prefixed: str) -> list[list[str]]:
        if not isinstance(payload, dict):
            raise AdapterFetchError("tencent_kline", "PARSE_ERROR", "K-line JSON is not an object")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise AdapterFetchError(
                "tencent_kline", "EMPTY_DATA", "Tencent response has no data object"
            )
        entry = data.get(prefixed)
        if not isinstance(entry, dict):
            raise AdapterFetchError(
                "tencent_kline", "EMPTY_DATA", f"Tencent response has no kline for {prefixed}"
            )
        raw_rows = entry.get("day")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise AdapterFetchError(
                "tencent_kline",
                "EMPTY_DATA",
                f"Tencent response has no unadjusted 'day' rows for {prefixed}",
            )
        rows: list[list[str]] = []
        for item in raw_rows:
            if not isinstance(item, list):
                raise AdapterFetchError("tencent_kline", "PARSE_ERROR", "K-line row is not a list")
            rows.append([str(cell) for cell in item])
        return rows

    def fetch_daily_bars(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        *,
        instrument_type: InstrumentType | None = None,
    ) -> tuple[tuple[FeedDailyBar, ...], bytes]:
        info = parse_symbol(symbol, instrument_type=instrument_type)
        days = (end_date - start_date).days
        count = min(max(days + 10, 60), 640)
        url = (
            f"{_KLINE_URL}?param={info.prefixed_code},day,{start_date.isoformat()},"
            f"{end_date.isoformat()},{count}"
        )
        raw_bytes = self._get(url)
        try:
            payload: object = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise AdapterFetchError(
                "tencent_kline", "PARSE_ERROR", "Invalid Tencent K-line JSON"
            ) from exc
        rows = self._rows(payload, info.prefixed_code)
        fetched_at = self._clock()
        bars: list[FeedDailyBar] = []
        for row in rows:
            if len(row) < 6:
                raise AdapterFetchError("tencent_kline", "PARSE_ERROR", "Short Tencent K-line row")
            try:
                trade_date = date.fromisoformat(row[0][:10])
            except ValueError as exc:
                raise AdapterFetchError(
                    "tencent_kline", "PARSE_ERROR", f"Invalid K-line date {row[0]!r}"
                ) from exc
            if not start_date <= trade_date <= end_date:
                continue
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
                    open=_decimal(row[1], provider=self.provider),
                    high=_decimal(row[3], provider=self.provider),
                    low=_decimal(row[4], provider=self.provider),
                    close=_decimal(row[2], provider=self.provider),
                    volume=_decimal(row[5], provider=self.provider) * _LOT,
                    amount=None,
                    provider=self.provider,
                    source_locator=url,
                    fetched_at=fetched_at,
                    quality_flag="SINGLE_SOURCE",
                    quality_note=(
                        "Tencent kline volume normalized from lots (x100); amount omitted"
                    ),
                )
            except ValueError as exc:
                raise AdapterFetchError(
                    "tencent_kline", "PARSE_ERROR", f"Malformed K-line row on {row[0]}"
                ) from exc
            bars.append(bar)
        if not bars:
            raise AdapterFetchError(
                "tencent_kline", "EMPTY_DATA", "No Tencent K-line rows inside the requested range"
            )
        return tuple(bars), raw_bytes
