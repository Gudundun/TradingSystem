"""Pure-Python TDX/MyTT-compatible indicators and causal timing signals.

Every calculation at index ``t`` only reads inputs at indices ``<= t``. The
scanner is prefix-invariant: scanning ``bars[:t + 1]`` produces exactly the
signals dated on or before ``bars[t].trade_date`` from a full-history scan.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, cast

from trading_system.short_term.config import (
    LIVE_EXECUTION_BLOCKED,
    load_runtime_rules,
    parameter_section,
)

DEFAULT_TDX_PARAMS: dict[str, Any] = {
    "macd_fast": 12,
    "macd_slow": 26,
    "macd_signal": 9,
    "rsi_short": 6,
    "rsi_long": 14,
    "kdj_n": 9,
    "kdj_m1": 3,
    "kdj_m2": 3,
    "boll_n": 20,
    "boll_k": 2.0,
    "bias_short": 6,
    "bias_mid": 12,
    "bias_long": 24,
    "atr_n": 14,
    "vol_ma": 20,
    "squeeze_bandwidth_pct": 0.08,
    "limit_lock_eps": 1e-6,
}

DEFAULT_SIGNAL_PARAMS: dict[str, Any] = {
    "swing_window": 3,
    "boll_breakout_lookback": 10,
    "boll_breakout_volume_ratio": 1.5,
    "pullback_touch_tolerance": 0.015,
    "pullback_shrink_ratio": 0.8,
    "pullback_volume_days": 5,
    "limit_lock_memory_days": 3,
    "high_vol_ratio": 1.8,
    "high_position_lookback": 20,
    "stagnation_max_gain": 0.02,
    "long_upper_shadow_min": 0.025,
    "rsi_oversold": 30.0,
    "rsi_rebound_delta": 1.0,
    "bias6_overbought": 8.0,
    "fvg_lookback": 10,
    "fvg_tolerance": 0.01,
}

SignalDirection = Literal["BULL", "BEAR", "NEUTRAL"]


@dataclass(frozen=True, slots=True)
class ShortTermBar:
    """Unified OHLCV bar used by all short-term engines."""

    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float | None = None


def _finite_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{field_name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field_name} must be a finite number")
    return result


def _optional_float(value: object, field_name: str) -> float | None:
    if value is None:
        return None
    return _finite_float(value, field_name)


def parse_bars(raw_bars: Sequence[ShortTermBar | Mapping[str, Any]]) -> list[ShortTermBar]:
    """Normalize bar mappings, accepting ``time`` or ``trade_date``."""
    parsed: list[ShortTermBar] = []
    for item in raw_bars:
        if isinstance(item, ShortTermBar):
            parsed.append(item)
            continue
        if not isinstance(item, Mapping):
            raise ValueError("each bar must be a ShortTermBar or mapping")
        date_value: object = item.get("trade_date")
        if date_value is None:
            date_value = item.get("time")
        if not isinstance(date_value, str) or not date_value.strip():
            raise ValueError("bar requires trade_date or time")
        open_price = _finite_float(item.get("open"), "open")
        high_price = _finite_float(item.get("high"), "high")
        low_price = _finite_float(item.get("low"), "low")
        close_price = _finite_float(item.get("close"), "close")
        volume = _finite_float(item.get("volume"), "volume")
        if open_price <= 0 or high_price <= 0 or low_price <= 0 or close_price <= 0:
            raise ValueError("OHLC prices must be positive")
        if volume < 0:
            raise ValueError("volume must be non-negative")
        if low_price > high_price or not (low_price <= open_price <= high_price):
            raise ValueError("bar violates OHLC price ordering")
        if not (low_price <= close_price <= high_price):
            raise ValueError("close must lie within low and high")
        amount: float | None = None
        if item.get("amount") is not None:
            amount = _finite_float(item.get("amount"), "amount")
            if amount < 0:
                raise ValueError("amount must be non-negative")
        parsed.append(
            ShortTermBar(
                trade_date=date_value,
                open=open_price,
                high=high_price,
                low=low_price,
                close=close_price,
                volume=volume,
                amount=amount,
            )
        )
    return parsed


def _as_floats(values: Sequence[float | None]) -> list[float | None]:
    normalized: list[float | None] = []
    for value in values:
        if value is None or isinstance(value, bool) or not isinstance(value, int | float):
            normalized.append(None)
            continue
        numeric = float(value)
        normalized.append(numeric if math.isfinite(numeric) else None)
    return normalized


def _check_window(n: int, name: str = "window") -> None:
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError(f"{name} must be a positive integer")


def tdx_ref(values: Sequence[float | None], n: int = 1) -> list[float | None]:
    """TDX ``REF(X, N)`` with ``n >= 0``; negative (future) references are rejected."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError("n must be a non-negative integer")
    normalized = _as_floats(values)
    if n == 0:
        return normalized.copy()
    return [None] * n + normalized[: max(0, len(normalized) - n)]


def tdx_ma(values: Sequence[float | None], n: int) -> list[float | None]:
    """TDX simple moving average over the trailing ``n`` aligned observations."""
    _check_window(n, "n")
    normalized = _as_floats(values)
    result: list[float | None] = []
    for index in range(len(normalized)):
        if index + 1 < n:
            result.append(None)
            continue
        window = normalized[index + 1 - n : index + 1]
        if any(value is None for value in window):
            result.append(None)
        else:
            values_ok = cast("list[float]", window)
            result.append(sum(values_ok) / n)
    return result


def tdx_ema(values: Sequence[float | None], n: int) -> list[float | None]:
    """TDX/MyTT EMA: ``Y = (2*X + (N-1)*Y') / (N+1)``."""
    _check_window(n, "n")
    normalized = _as_floats(values)
    alpha = 2.0 / (n + 1.0)
    state: float | None = None
    result: list[float | None] = []
    for value in normalized:
        if value is None:
            result.append(None)
            continue
        state = value if state is None else alpha * value + (1.0 - alpha) * state
        result.append(state)
    return result


def tdx_sma(values: Sequence[float | None], n: int, m: int = 1) -> list[float | None]:
    """TDX recursive weighted average: ``Y = (M*X + (N-M)*Y') / N``."""
    _check_window(n, "n")
    if isinstance(m, bool) or not isinstance(m, int) or m < 1 or m > n:
        raise ValueError("m must satisfy 1 <= m <= n")
    normalized = _as_floats(values)
    state: float | None = None
    result: list[float | None] = []
    for value in normalized:
        if value is None:
            result.append(None)
            continue
        if state is None:
            state = value
        else:
            state = (m * value + (n - m) * state) / n
        result.append(state)
    return result


def tdx_hhv(values: Sequence[float | None], n: int) -> list[float | None]:
    """TDX highest value over the trailing ``n`` observations."""
    _check_window(n, "n")
    normalized = _as_floats(values)
    result: list[float | None] = []
    for index in range(len(normalized)):
        if index + 1 < n:
            result.append(None)
            continue
        window = normalized[index + 1 - n : index + 1]
        if any(value is None for value in window):
            result.append(None)
        else:
            result.append(max(cast("list[float]", window)))
    return result


def tdx_llv(values: Sequence[float | None], n: int) -> list[float | None]:
    """TDX lowest value over the trailing ``n`` observations."""
    _check_window(n, "n")
    normalized = _as_floats(values)
    result: list[float | None] = []
    for index in range(len(normalized)):
        if index + 1 < n:
            result.append(None)
            continue
        window = normalized[index + 1 - n : index + 1]
        if any(value is None for value in window):
            result.append(None)
        else:
            result.append(min(cast("list[float]", window)))
    return result


def tdx_std(values: Sequence[float | None], n: int) -> list[float | None]:
    """TDX/MyTT ``STD`` using population standard deviation (``ddof=0``)."""
    _check_window(n, "n")
    normalized = _as_floats(values)
    result: list[float | None] = []
    for index in range(len(normalized)):
        if index + 1 < n:
            result.append(None)
            continue
        window = normalized[index + 1 - n : index + 1]
        if any(value is None for value in window):
            result.append(None)
            continue
        values_ok = cast("list[float]", window)
        mean = sum(values_ok) / n
        variance = sum((value - mean) ** 2 for value in values_ok) / n
        result.append(math.sqrt(variance))
    return result


def tdx_cross(first: Sequence[float | None], second: Sequence[float | None]) -> list[bool]:
    """TDX ``CROSS(A, B)``: A crosses above B on the current observation."""
    a_values = _as_floats(first)
    b_values = _as_floats(second)
    if len(a_values) != len(b_values):
        raise ValueError("cross inputs must have identical length")
    result = [False] * len(a_values)
    for index in range(1, len(a_values)):
        a_now, b_now = a_values[index], b_values[index]
        a_prev, b_prev = a_values[index - 1], b_values[index - 1]
        if None in (a_now, b_now, a_prev, b_prev):
            continue
        if cast("float", a_now) > cast("float", b_now) and cast("float", a_prev) <= cast(
            "float", b_prev
        ):
            result[index] = True
    return result


def calc_macd(
    closes: Sequence[float | None], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """TDX MACD with ``HIST = 2 * (DIF - DEA)``."""
    _check_window(fast, "fast")
    _check_window(slow, "slow")
    _check_window(signal, "signal")
    if fast >= slow:
        raise ValueError("fast EMA period must be smaller than slow period")
    ema_fast = tdx_ema(closes, fast)
    ema_slow = tdx_ema(closes, slow)
    dif: list[float | None] = []
    for index, fast_value in enumerate(ema_fast):
        slow_value = ema_slow[index]
        if fast_value is None or slow_value is None:
            dif.append(None)
        else:
            dif.append(fast_value - slow_value)
    dea = tdx_ema(dif, signal)
    hist: list[float | None] = []
    for index, dif_value in enumerate(dif):
        dea_value = dea[index]
        if dif_value is None or dea_value is None:
            hist.append(None)
        else:
            hist.append(2.0 * (dif_value - dea_value))
    return dif, dea, hist


def calc_kdj(
    highs: Sequence[float | None],
    lows: Sequence[float | None],
    closes: Sequence[float | None],
    n: int = 9,
    m1: int = 3,
    m2: int = 3,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """TDX KDJ: RSV followed by ``SMA(RSV, M1, 1)`` and ``SMA(K, M2, 1)``."""
    _check_window(n, "n")
    _check_window(m1, "m1")
    _check_window(m2, "m2")
    high_values = _as_floats(highs)
    low_values = _as_floats(lows)
    close_values = _as_floats(closes)
    if not (len(high_values) == len(low_values) == len(close_values)):
        raise ValueError("high, low, and close inputs must have identical length")
    hhv = tdx_hhv(high_values, n)
    llv = tdx_llv(low_values, n)
    rsv: list[float | None] = []
    for index, close_value in enumerate(close_values):
        high_now, low_now = hhv[index], llv[index]
        if close_value is None or high_now is None or low_now is None or high_now <= low_now:
            rsv.append(None)
        else:
            rsv.append((close_value - low_now) / (high_now - low_now) * 100.0)
    k_values = tdx_sma(rsv, m1, 1)
    d_values = tdx_sma(k_values, m2, 1)
    j_values: list[float | None] = []
    for k_value, d_value in zip(k_values, d_values, strict=True):
        if k_value is None or d_value is None:
            j_values.append(None)
        else:
            j_values.append(3.0 * k_value - 2.0 * d_value)
    return k_values, d_values, j_values


def calc_rsi(closes: Sequence[float | None], n: int = 6) -> list[float | None]:
    """TDX RSI: ``SMA(MAX(DIFF, 0), N, 1) / SMA(ABS(DIFF), N, 1) * 100``."""
    _check_window(n, "n")
    close_values = _as_floats(closes)
    gains: list[float | None] = [None]
    changes: list[float | None] = [None]
    for index in range(1, len(close_values)):
        now, previous = close_values[index], close_values[index - 1]
        if now is None or previous is None:
            gains.append(None)
            changes.append(None)
        else:
            delta = now - previous
            gains.append(max(delta, 0.0))
            changes.append(abs(delta))
    avg_gain = tdx_sma(gains, n, 1)
    avg_change = tdx_sma(changes, n, 1)
    result: list[float | None] = []
    for gain_value, change_value in zip(avg_gain, avg_change, strict=True):
        if gain_value is None or change_value is None or change_value <= 0.0:
            result.append(None)
        else:
            result.append(gain_value / change_value * 100.0)
    return result


def calc_boll(
    closes: Sequence[float | None], n: int = 20, k: float = 2.0
) -> tuple[
    list[float | None],
    list[float | None],
    list[float | None],
    list[float | None],
]:
    """TDX BOLL plus decimal band width (``0.08`` means eight percent)."""
    _check_window(n, "n")
    if not math.isfinite(k) or k <= 0:
        raise ValueError("k must be a positive finite number")
    mid = tdx_ma(closes, n)
    std = tdx_std(closes, n)
    upper: list[float | None] = []
    lower: list[float | None] = []
    bandwidth: list[float | None] = []
    for mid_value, std_value in zip(mid, std, strict=True):
        if mid_value is None or std_value is None or mid_value <= 0.0:
            upper.append(None)
            lower.append(None)
            bandwidth.append(None)
        else:
            upper_value = mid_value + k * std_value
            lower_value = mid_value - k * std_value
            upper.append(upper_value)
            lower.append(lower_value)
            bandwidth.append((upper_value - lower_value) / mid_value)
    return upper, mid, lower, bandwidth


def calc_bias(closes: Sequence[float | None], n: int = 6) -> list[float | None]:
    """TDX BIAS percentage: ``(CLOSE - MA) / MA * 100``."""
    ma_values = tdx_ma(closes, n)
    close_values = _as_floats(closes)
    result: list[float | None] = []
    for close_value, ma_value in zip(close_values, ma_values, strict=True):
        if close_value is None or ma_value is None or ma_value <= 0.0:
            result.append(None)
        else:
            result.append((close_value - ma_value) / ma_value * 100.0)
    return result


def calc_atr(
    highs: Sequence[float | None],
    lows: Sequence[float | None],
    closes: Sequence[float | None],
    n: int = 14,
) -> list[float | None]:
    """TDX ATR: ``MA(TRUE_RANGE, N)`` with previous-close gaps included."""
    _check_window(n, "n")
    high_values = _as_floats(highs)
    low_values = _as_floats(lows)
    close_values = _as_floats(closes)
    if not (len(high_values) == len(low_values) == len(close_values)):
        raise ValueError("high, low, and close inputs must have identical length")
    true_ranges: list[float | None] = [None]
    for index in range(1, len(close_values)):
        high_now, low_now = high_values[index], low_values[index]
        previous_close = close_values[index - 1]
        if high_now is None or low_now is None or previous_close is None:
            true_ranges.append(None)
        else:
            true_ranges.append(
                max(
                    high_now - low_now,
                    abs(previous_close - high_now),
                    abs(previous_close - low_now),
                )
            )
    return tdx_ma(true_ranges, n)


def calc_obv(closes: Sequence[float | None], volumes: Sequence[float | None]) -> list[float | None]:
    """On-balance volume starting from zero on the first valid observation."""
    close_values = _as_floats(closes)
    volume_values = _as_floats(volumes)
    if len(close_values) != len(volume_values):
        raise ValueError("close and volume inputs must have identical length")
    result: list[float | None] = []
    state: float | None = None
    for index, (close_value, volume_value) in enumerate(
        zip(close_values, volume_values, strict=True)
    ):
        if close_value is None or volume_value is None or volume_value < 0:
            result.append(None)
            continue
        if state is None:
            state = 0.0
        elif index > 0:
            previous_close = close_values[index - 1]
            if previous_close is not None:
                if close_value > previous_close:
                    state += volume_value
                elif close_value < previous_close:
                    state -= volume_value
        result.append(state)
    return result


def calc_vol_ratio(volumes: Sequence[float | None], n: int = 20) -> list[float | None]:
    """Volume ratio using ``volumes[t - n:t]`` only, never the current bar."""
    _check_window(n, "n")
    volume_values = _as_floats(volumes)
    result: list[float | None] = []
    for index, today_volume in enumerate(volume_values):
        if index < n or today_volume is None:
            result.append(None)
            continue
        previous = volume_values[index - n : index]
        if any(value is None or value < 0 for value in previous):
            result.append(None)
            continue
        previous_ok = cast("list[float]", previous)
        average = sum(previous_ok) / n
        result.append(today_volume / average if average > 0.0 else None)
    return result


def _int_param(params: Mapping[str, Any], key: str, minimum: int = 1) -> int:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    return value


def _float_param(params: Mapping[str, Any], key: str, minimum: float = 0.0) -> float:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{key} must be numeric")
    result = float(value)
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{key} must be finite and >= {minimum}")
    return result


def _aligned_series(payload: Mapping[str, Any]) -> dict[str, list[float | None]]:
    raw = payload.get("series")
    if not isinstance(raw, Mapping):
        raise RuntimeError("indicator payload missing series mapping")
    return {str(key): cast("list[float | None]", value) for key, value in raw.items()}


def compute_indicator_series(
    bars: Sequence[ShortTermBar | Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the latest indicator snapshot plus aligned causal series."""
    parsed = parse_bars(bars)
    rules = load_runtime_rules(config)
    tdx_section = rules.get("tdx_indicator_params")
    if not isinstance(tdx_section, Mapping):
        raise ValueError("tdx_indicator_params must be a mapping")
    params = parameter_section(
        {"tdx_indicator_params": tdx_section},
        "tdx_indicator_params",
        DEFAULT_TDX_PARAMS,
    )

    trade_dates = [bar.trade_date for bar in parsed]
    closes: list[float] = [bar.close for bar in parsed]
    highs: list[float] = [bar.high for bar in parsed]
    lows: list[float] = [bar.low for bar in parsed]
    volumes: list[float] = [bar.volume for bar in parsed]
    if not parsed:
        return {
            "params": params,
            "trade_dates": [],
            "series": {},
            "latest": None,
        }

    macd_fast = _int_param(params, "macd_fast")
    macd_slow = _int_param(params, "macd_slow")
    macd_signal = _int_param(params, "macd_signal")
    rsi_short = _int_param(params, "rsi_short")
    rsi_long = _int_param(params, "rsi_long")
    kdj_n = _int_param(params, "kdj_n")
    kdj_m1 = _int_param(params, "kdj_m1")
    kdj_m2 = _int_param(params, "kdj_m2")
    boll_n = _int_param(params, "boll_n")
    boll_k = _float_param(params, "boll_k", 0.000001)
    bias_short = _int_param(params, "bias_short")
    bias_mid = _int_param(params, "bias_mid")
    bias_long = _int_param(params, "bias_long")
    atr_n = _int_param(params, "atr_n")
    vol_ma = _int_param(params, "vol_ma")

    macd_dif, macd_dea, macd_hist = calc_macd(closes, macd_fast, macd_slow, macd_signal)
    kdj_k, kdj_d, kdj_j = calc_kdj(highs, lows, closes, kdj_n, kdj_m1, kdj_m2)
    rsi_short_values = calc_rsi(closes, rsi_short)
    rsi_long_values = calc_rsi(closes, rsi_long)
    boll_upper, boll_mid, boll_lower, boll_bandwidth = calc_boll(closes, boll_n, boll_k)
    bias_short_values = calc_bias(closes, bias_short)
    bias_mid_values = calc_bias(closes, bias_mid)
    bias_long_values = calc_bias(closes, bias_long)
    atr_values = calc_atr(highs, lows, closes, atr_n)
    obv_values = calc_obv(closes, volumes)
    vol_ratio_values = calc_vol_ratio(volumes, vol_ma)
    vol_ma_values = tdx_ma(volumes, vol_ma)

    series: dict[str, list[float | None]] = {
        "close": [float(value) for value in closes],
        "ma5": tdx_ma(closes, 5),
        "ma10": tdx_ma(closes, 10),
        "ma20": tdx_ma(closes, 20),
        "ma60": tdx_ma(closes, 60),
        "macd_dif": macd_dif,
        "macd_dea": macd_dea,
        "macd_hist": macd_hist,
        "kdj_k": kdj_k,
        "kdj_d": kdj_d,
        "kdj_j": kdj_j,
        "rsi6": rsi_short_values,
        "rsi14": rsi_long_values,
        "boll_upper": boll_upper,
        "boll_mid": boll_mid,
        "boll_lower": boll_lower,
        "boll_bandwidth_pct": boll_bandwidth,
        "bias6": bias_short_values,
        "bias12": bias_mid_values,
        "bias24": bias_long_values,
        "atr": atr_values,
        "obv": obv_values,
        "vol_ratio": vol_ratio_values,
        "vol_ma": vol_ma_values,
    }
    latest_flat = {key: values[-1] if values else None for key, values in series.items()}
    latest: dict[str, Any] = {
        "trade_date": parsed[-1].trade_date,
        "close": parsed[-1].close,
        "open": parsed[-1].open,
        "high": parsed[-1].high,
        "low": parsed[-1].low,
        "volume": parsed[-1].volume,
    }
    latest.update(latest_flat)
    latest["ma"] = {
        "ma5": latest_flat["ma5"],
        "ma10": latest_flat["ma10"],
        "ma20": latest_flat["ma20"],
        "ma60": latest_flat["ma60"],
    }
    latest["macd"] = {
        "dif": latest_flat["macd_dif"],
        "dea": latest_flat["macd_dea"],
        "hist": latest_flat["macd_hist"],
    }
    latest["kdj"] = {
        "k": latest_flat["kdj_k"],
        "d": latest_flat["kdj_d"],
        "j": latest_flat["kdj_j"],
    }
    latest["boll"] = {
        "upper": latest_flat["boll_upper"],
        "mid": latest_flat["boll_mid"],
        "lower": latest_flat["boll_lower"],
        "bandwidth_pct": latest_flat["boll_bandwidth_pct"],
    }
    latest["rsi"] = {"rsi6": latest_flat["rsi6"], "rsi14": latest_flat["rsi14"]}
    latest["bias"] = {
        "bias6": latest_flat["bias6"],
        "bias12": latest_flat["bias12"],
        "bias24": latest_flat["bias24"],
    }
    latest["atr"] = latest_flat["atr"]
    latest["obv"] = latest_flat["obv"]
    latest["vol_ratio"] = latest_flat["vol_ratio"]
    latest["vol_ma"] = latest_flat["vol_ma"]
    return {
        "params": params,
        "trade_dates": trade_dates,
        "series": series,
        "latest": latest,
    }


def is_one_word_limit_lock(bar: ShortTermBar, eps: float = 1e-6) -> bool:
    """Detect a flat one-price bar without guessing the exchange limit direction."""
    return abs(bar.high - bar.low) <= eps and abs(bar.open - bar.close) <= eps


def _make_signal(
    *,
    signal_id: str,
    signal_cn: str,
    direction: SignalDirection,
    category: str,
    trade_date: str,
    ref_price: float,
    evidence_cn: str,
    limit_lock_distorted: bool,
) -> dict[str, Any]:
    return {
        "signal_id": signal_id,
        "event_id": f"{signal_id}:{trade_date}",
        "signal_cn": signal_cn,
        "direction": direction,
        "category": category,
        "trade_date": trade_date,
        "ref_price": round(ref_price, 4),
        "evidence_cn": evidence_cn,
        "limit_lock_distorted": limit_lock_distorted,
    }


def _is_pivot(values: Sequence[float | None], index: int, window: int, *, high: bool) -> bool:
    if index - window < 0 or index + window >= len(values):
        return False
    center = values[index]
    if center is None:
        return False
    neighborhood = values[index - window : index + window + 1]
    if any(value is None for value in neighborhood):
        return False
    others = [cast("float", value) for offset, value in enumerate(neighborhood) if offset != window]
    return center > max(others) if high else center < min(others)


def _previous_pivot(
    values: Sequence[float | None], index: int, window: int, *, high: bool
) -> int | None:
    for candidate in range(index - 1, window - 1, -1):
        if _is_pivot(values, candidate, window, high=high):
            return candidate
    return None


def _hist_area(hist: Sequence[float | None], center: int, window: int, *, bullish: bool) -> float:
    start = max(0, center - window)
    end = min(len(hist), center + window + 1)
    total = 0.0
    for index in range(start, end):
        value = hist[index]
        if value is None:
            continue
        if bullish and value > 0.0:
            total += value
        elif not bullish and value < 0.0:
            total += -value
    return total


def _recent_lock_flags(bars: Sequence[ShortTermBar], memory_days: int, eps: float) -> list[bool]:
    locked = [is_one_word_limit_lock(bar, eps) for bar in bars]
    flags: list[bool] = []
    for index in range(len(bars)):
        start = max(0, index - memory_days + 1)
        flags.append(any(locked[start : index + 1]))
    return flags


def scan_timing_signals(
    bars: Sequence[ShortTermBar | Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Scan causal high-signal timing events across all supplied bars."""
    parsed = parse_bars(bars)
    if not parsed:
        return []
    rules = load_runtime_rules(config)
    tdx_section = rules.get("tdx_indicator_params")
    signal_section = rules.get("signal_params")
    if not isinstance(tdx_section, Mapping) or not isinstance(signal_section, Mapping):
        raise ValueError("rules missing indicator or signal parameter sections")
    tdx_params = parameter_section(
        {"tdx_indicator_params": tdx_section}, "tdx_indicator_params", DEFAULT_TDX_PARAMS
    )
    params = parameter_section(
        {"signal_params": signal_section}, "signal_params", DEFAULT_SIGNAL_PARAMS
    )
    indicator_payload = compute_indicator_series(parsed, rules)
    indicator_series = _aligned_series(indicator_payload)

    closes = [bar.close for bar in parsed]
    highs = [bar.high for bar in parsed]
    lows = [bar.low for bar in parsed]
    volumes = [bar.volume for bar in parsed]
    opens = [bar.open for bar in parsed]
    macd_dif = indicator_series["macd_dif"]
    macd_hist = indicator_series["macd_hist"]
    boll_upper = indicator_series["boll_upper"]
    boll_lower = indicator_series["boll_lower"]
    boll_bandwidth = indicator_series["boll_bandwidth_pct"]
    ma5 = indicator_series["ma5"]
    ma10 = indicator_series["ma10"]
    ma20 = indicator_series["ma20"]
    rsi6 = indicator_series["rsi6"]
    bias6 = indicator_series["bias6"]
    vol_ratio = indicator_series["vol_ratio"]

    swing_window = _int_param(params, "swing_window")
    boll_lookback = _int_param(params, "boll_breakout_lookback", 2)
    breakout_vol_ratio = _float_param(params, "boll_breakout_volume_ratio")
    touch_tolerance = _float_param(params, "pullback_touch_tolerance")
    shrink_ratio = _float_param(params, "pullback_shrink_ratio")
    pullback_days = _int_param(params, "pullback_volume_days", 2)
    lock_memory = _int_param(params, "limit_lock_memory_days")
    high_vol_ratio = _float_param(params, "high_vol_ratio")
    high_position_lookback = _int_param(params, "high_position_lookback", 2)
    max_stagnation_gain = _float_param(params, "stagnation_max_gain")
    min_upper_shadow = _float_param(params, "long_upper_shadow_min")
    rsi_oversold = _float_param(params, "rsi_oversold")
    rsi_rebound_delta = _float_param(params, "rsi_rebound_delta")
    bias_overbought = _float_param(params, "bias6_overbought")
    fvg_lookback = _int_param(params, "fvg_lookback", 2)
    fvg_tolerance = _float_param(params, "fvg_tolerance")
    squeeze_threshold = _float_param(tdx_params, "squeeze_bandwidth_pct")
    limit_lock_eps = _float_param(tdx_params, "limit_lock_eps")

    lock_flags = _recent_lock_flags(parsed, lock_memory, limit_lock_eps)
    signals: list[dict[str, Any]] = []
    touched_gap_indices: set[int] = set()
    for index, bar in enumerate(parsed):
        distorted = lock_flags[index]
        current_lock = is_one_word_limit_lock(bar, limit_lock_eps)
        if current_lock:
            signals.append(
                _make_signal(
                    signal_id="LIMIT_LOCK_DISTORTED",
                    signal_cn="一字板锁死·量价失真警示",
                    direction="NEUTRAL",
                    category="RISK_GUARD",
                    trade_date=bar.trade_date,
                    ref_price=bar.close,
                    evidence_cn="最高价等于最低价且开盘等于收盘，禁止识别缩量回踩买点。",
                    limit_lock_distorted=True,
                )
            )

        confirm_index = index - swing_window
        if confirm_index >= swing_window:
            is_bottom = _is_pivot(lows, confirm_index, swing_window, high=False)
            is_top = _is_pivot(highs, confirm_index, swing_window, high=True)
            prior_bottom = (
                _previous_pivot(lows, confirm_index, swing_window, high=False)
                if is_bottom
                else None
            )
            prior_top = (
                _previous_pivot(highs, confirm_index, swing_window, high=True) if is_top else None
            )
            if is_bottom and prior_bottom is not None:
                current_dif, prior_dif = macd_dif[confirm_index], macd_dif[prior_bottom]
                new_area = _hist_area(macd_hist, confirm_index, swing_window, bullish=False)
                old_area = _hist_area(macd_hist, prior_bottom, swing_window, bullish=False)
                dif_improved = (
                    current_dif is not None and prior_dif is not None and current_dif > prior_dif
                )
                area_contracted = old_area > 1e-9 and new_area < old_area
                if (dif_improved or area_contracted) and lows[confirm_index] < lows[prior_bottom]:
                    signals.append(
                        _make_signal(
                            signal_id="MACD_BULL_DIVERGENCE",
                            signal_cn="MACD 底背离",
                            direction="BULL",
                            category="MACD",
                            trade_date=bar.trade_date,
                            ref_price=bar.close,
                            evidence_cn=(
                                f"价格低点下移，DIF {'抬高' if dif_improved else '未同步走低'}，"
                                f"绿柱面积 {old_area:.4f}→{new_area:.4f}"
                                f"{'收敛' if area_contracted else '未放大'}。"
                            ),
                            limit_lock_distorted=distorted,
                        )
                    )
            if is_top and prior_top is not None:
                current_dif, prior_dif = macd_dif[confirm_index], macd_dif[prior_top]
                new_area = _hist_area(macd_hist, confirm_index, swing_window, bullish=True)
                old_area = _hist_area(macd_hist, prior_top, swing_window, bullish=True)
                dif_weakened = (
                    current_dif is not None and prior_dif is not None and current_dif < prior_dif
                )
                area_contracted = old_area > 1e-9 and new_area < old_area
                if (dif_weakened or area_contracted) and highs[confirm_index] > highs[prior_top]:
                    signals.append(
                        _make_signal(
                            signal_id="MACD_BEAR_DIVERGENCE",
                            signal_cn="MACD 顶背离",
                            direction="BEAR",
                            category="MACD",
                            trade_date=bar.trade_date,
                            ref_price=bar.close,
                            evidence_cn=(
                                f"价格高点抬升，DIF {'下移' if dif_weakened else '未同步抬高'}，"
                                f"红柱面积 {old_area:.4f}→{new_area:.4f}"
                                f"{'收敛' if area_contracted else '未放大'}。"
                            ),
                            limit_lock_distorted=distorted,
                        )
                    )

        if index >= boll_lookback:
            lookback_start = index - boll_lookback
            prior_bw = boll_bandwidth[lookback_start:index]
            squeeze_seen = any(
                value is not None and value <= squeeze_threshold for value in prior_bw
            )
            prior_upper = [value for value in boll_upper[lookback_start:index] if value is not None]
            prior_lower = [value for value in boll_lower[lookback_start:index] if value is not None]
            ratio_now = vol_ratio[index]
            if (
                squeeze_seen
                and prior_upper
                and prior_lower
                and ratio_now is not None
                and ratio_now >= breakout_vol_ratio
            ):
                if closes[index] > max(prior_upper):
                    signals.append(
                        _make_signal(
                            signal_id="BOLL_SQUEEZE_BREAKOUT_UP",
                            signal_cn="布林收口·放量向上突破",
                            direction="BULL",
                            category="BOLL",
                            trade_date=bar.trade_date,
                            ref_price=bar.close,
                            evidence_cn=(
                                f"前期带宽曾低于 {squeeze_threshold:.2%}，当日量比 "
                                f"{ratio_now:.2f} 并突破近期布林上沿。"
                            ),
                            limit_lock_distorted=distorted,
                        )
                    )
                elif closes[index] < min(prior_lower):
                    signals.append(
                        _make_signal(
                            signal_id="BOLL_SQUEEZE_BREAKDOWN",
                            signal_cn="布林收口·放量向下破位",
                            direction="BEAR",
                            category="BOLL",
                            trade_date=bar.trade_date,
                            ref_price=bar.close,
                            evidence_cn=(
                                f"前期带宽曾低于 {squeeze_threshold:.2%}，当日量比 "
                                f"{ratio_now:.2f} 并跌破近期布林下沿。"
                            ),
                            limit_lock_distorted=distorted,
                        )
                    )

        required_ma = (ma5[index], ma10[index], ma20[index])
        previous_ma5, previous_ma10, previous_ma20 = (
            ma5[index - 1] if index > 0 else None,
            ma10[index - 1] if index > 0 else None,
            ma20[index - 1] if index > 0 else None,
        )
        if (
            not distorted
            and index > 0
            and all(
                value is not None
                for value in (
                    *required_ma,
                    previous_ma5,
                    previous_ma10,
                    previous_ma20,
                )
            )
            and index + 1 > pullback_days
        ):
            ma5_now = cast("float", ma5[index])
            ma10_now = cast("float", ma10[index])
            ma20_now = cast("float", ma20[index])
            previous_close = closes[index - 1]
            aligned = (
                ma5_now > ma10_now > ma20_now
                and previous_close > cast("float", previous_ma5)
                and previous_close > cast("float", previous_ma10)
                and previous_close > cast("float", previous_ma20)
            )
            touch_ma10 = lows[index] <= ma10_now * (1.0 + touch_tolerance) and highs[
                index
            ] >= ma10_now * (1.0 - touch_tolerance)
            touch_ma20 = lows[index] <= ma20_now * (1.0 + touch_tolerance) and highs[
                index
            ] >= ma20_now * (1.0 - touch_tolerance)
            support = ma10_now if touch_ma10 else ma20_now if touch_ma20 else None
            previous_volumes = volumes[index - pullback_days : index]
            average_volume = sum(previous_volumes) / pullback_days
            is_shrunk = average_volume > 0.0 and volumes[index] <= (average_volume * shrink_ratio)
            if (
                aligned
                and support is not None
                and lows[index] <= support * (1.0 + touch_tolerance)
                and highs[index] >= support * (1.0 - touch_tolerance)
                and closes[index] >= support
                and closes[index] >= opens[index]
                and is_shrunk
            ):
                shrink_ratio_now = volumes[index] / average_volume
                signals.append(
                    _make_signal(
                        signal_id="SHRINK_PULLBACK_SUPPORT",
                        signal_cn="多头排列·缩量回踩企稳",
                        direction="BULL",
                        category="PULLBACK",
                        trade_date=bar.trade_date,
                        ref_price=bar.close,
                        evidence_cn=(
                            f"MA5>MA10>MA20，回踩 {support:.2f} 后收于支撑上方，"
                            f"成交量为前 {pullback_days} 日均量的 {shrink_ratio_now:.2%}。"
                        ),
                        limit_lock_distorted=distorted,
                    )
                )

        if index + 1 >= max(high_position_lookback, 1):
            window_start = index - high_position_lookback + 1
            rolling_high = max(highs[window_start : index + 1])
            ratio_now = vol_ratio[index]
            gain = closes[index] / closes[index - 1] - 1.0
            upper_shadow = highs[index] - max(opens[index], closes[index])
            body = abs(closes[index] - opens[index])
            upper_shadow_ratio = upper_shadow / max(closes[index], 1e-9)
            high_position = (
                highs[index] >= rolling_high * 0.98
                and ma20[index] is not None
                and closes[index] > cast("float", ma20[index])
            )
            stagnation = gain <= max_stagnation_gain or (
                upper_shadow_ratio >= min_upper_shadow and upper_shadow > body * 1.2
            )
            if (
                ratio_now is not None
                and ratio_now >= high_vol_ratio
                and high_position
                and stagnation
            ):
                signals.append(
                    _make_signal(
                        signal_id="HIGH_VOL_STAGNATION",
                        signal_cn="高位放量滞涨·长上影预警",
                        direction="BEAR",
                        category="VOLUME",
                        trade_date=bar.trade_date,
                        ref_price=bar.close,
                        evidence_cn=(
                            f"接近 {high_position_lookback} 日高位且量比 {ratio_now:.2f}，"
                            f"涨幅 {gain:.2%}、上影线占收盘价 {upper_shadow_ratio:.2%}。"
                        ),
                        limit_lock_distorted=distorted,
                    )
                )

        if index > 0 and rsi6[index] is not None and rsi6[index - 1] is not None:
            rsi_now = cast("float", rsi6[index])
            rsi_previous = cast("float", rsi6[index - 1])
            if rsi_previous <= rsi_oversold and rsi_now - rsi_previous >= rsi_rebound_delta:
                signals.append(
                    _make_signal(
                        signal_id="OVERSOLD_RSI_REBOUND",
                        signal_cn="RSI6 超卖拐头",
                        direction="BULL",
                        category="MOMENTUM",
                        trade_date=bar.trade_date,
                        ref_price=bar.close,
                        evidence_cn=(
                            f"RSI6 由 {rsi_previous:.2f} 回升至 {rsi_now:.2f}，"
                            f"脱离超卖阈值 {rsi_oversold:.0f}。"
                        ),
                        limit_lock_distorted=distorted,
                    )
                )

        if index > 0 and bias6[index] is not None and bias6[index - 1] is not None:
            bias_now = cast("float", bias6[index])
            bias_previous = cast("float", bias6[index - 1])
            if bias_previous < bias_overbought <= bias_now:
                signals.append(
                    _make_signal(
                        signal_id="OVERBOUGHT_BIAS_WARN",
                        signal_cn="BIAS6 高乖离预警",
                        direction="BEAR",
                        category="MOMENTUM",
                        trade_date=bar.trade_date,
                        ref_price=bar.close,
                        evidence_cn=(
                            f"BIAS6 由 {bias_previous:.2f}% 升至 {bias_now:.2f}%，"
                            f"越过高乖离阈值 {bias_overbought:.1f}%。"
                        ),
                        limit_lock_distorted=distorted,
                    )
                )

        latest_gap: tuple[int, float, float] | None = None
        for gap_index in range(max(1, index - fvg_lookback), index):
            if gap_index in touched_gap_indices:
                continue
            gap_low = highs[gap_index - 1]
            gap_high = lows[gap_index]
            if gap_high <= gap_low:
                continue
            held_before = all(lows[between] > gap_low for between in range(gap_index + 1, index))
            if not held_before:
                continue
            touches = (
                lows[index] <= gap_high * (1.0 + fvg_tolerance)
                and highs[index] >= gap_low * (1.0 - fvg_tolerance)
                and closes[index] >= gap_low * (1.0 - fvg_tolerance)
                and closes[index] >= opens[index]
            )
            if touches:
                latest_gap = (gap_index, gap_low, gap_high)
        if latest_gap is not None:
            gap_index, gap_low, gap_high = latest_gap
            touched_gap_indices.add(gap_index)
            signals.append(
                _make_signal(
                    signal_id="FVG_GAP_SUPPORT",
                    signal_cn="向上跳空缺口·回踩守住",
                    direction="BULL",
                    category="GAP",
                    trade_date=bar.trade_date,
                    ref_price=bar.close,
                    evidence_cn=(
                        f"回踩 {parsed[gap_index - 1].trade_date} 至 "
                        f"{parsed[gap_index].trade_date} 的跳空区 "
                        f"[{gap_low:.2f}, {gap_high:.2f}] 后收回缺口下沿上方。"
                    ),
                    limit_lock_distorted=distorted,
                )
            )

    if not LIVE_EXECUTION_BLOCKED:
        raise RuntimeError("live execution must remain blocked")
    return signals
