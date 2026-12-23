"""ETF universe builder, name parser and strict point-in-time TDX bar reader.

All reads are offline and strictly point-in-time: ``.day`` records with a
trade date later than ``as_of_date`` are discarded before any metric is
computed.  Nothing in this module can connect to a broker or place real orders.
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, cast

from trading_system.de.market_feed_contracts import ExchangeCode, classify_instrument

SCHEMA = "ts.shadow_lab_rules@1.0"
STATUS = "PROPOSED"
AUTHORITY = False
INVESTMENT_VALUE = "UNKNOWN"
PARAM_STATUS = "V1_CANDIDATE_UNCALIBRATED"
MODE = "SHADOW_AUTONOMOUS_SIM"
BROKER_CONNECTED = False
REAL_MONEY = False
LIVE_EXECUTION_BLOCKED = True

DEFAULT_RULES_PATH = Path(__file__).resolve().parent / "configs" / "v1_shadow_lab_rules.json"

_DAY_RECORD = struct.Struct("<IIIIIfII")
_DAY_RECORD_SIZE = 32
_TNF_HEADER_SIZE = 50
_TNF_RECORD_SIZE = 360
_TNF_NAME_OFFSET = 31
_TNF_NAME_LENGTH = 24

_CATEGORY_ORDER = ("CROSS_BORDER", "COMMODITY", "THEME", "INDUSTRY", "BROAD_INDEX")
_GOVERNANCE_KEYS = (
    "schema",
    "status",
    "authority",
    "investment_value",
    "param_status",
    "mode",
    "broker_connected",
    "real_money",
    "live_execution_blocked",
)


def _as_mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return cast(Mapping[str, Any], value)
    return {}


def _to_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int | float):
        result = float(value)
        if math.isfinite(result):
            return result
    return default


def _as_list(value: object) -> list[Any]:
    if isinstance(value, list | tuple):
        return list(value)
    return []


def validate_shadow_lab_rules(raw: Mapping[str, Any]) -> None:
    """Enforce the governance red lines and required risk fields of the V1 rules."""
    for key, expected in (
        ("schema", SCHEMA),
        ("status", STATUS),
        ("authority", AUTHORITY),
        ("investment_value", INVESTMENT_VALUE),
        ("param_status", PARAM_STATUS),
        ("live_execution_blocked", LIVE_EXECUTION_BLOCKED),
        ("mode", MODE),
        ("broker_connected", BROKER_CONNECTED),
        ("real_money", REAL_MONEY),
    ):
        if raw.get(key) != expected:
            raise ValueError(f"shadow lab rules must keep {key}={expected!r}")
    risk = _as_mapping(raw.get("risk"))
    for key in (
        "initial_cash",
        "max_single_stock_weight",
        "max_single_etf_weight",
        "max_positions",
        "min_etf_avg20_amount",
        "min_stock_avg20_amount",
        "slippage_bps",
        "commission_rate",
        "min_commission_yuan",
        "stamp_duty_sell_stock",
        "buy_limit_buffer_pct",
    ):
        if key not in risk:
            raise ValueError(f"shadow lab rules missing risk.{key}")
        _to_float(risk[key], float("nan"))
        if not math.isfinite(_to_float(risk[key], float("nan"))):
            raise ValueError(f"risk.{key} must be numeric")
    if float(_to_float(risk.get("initial_cash"))) <= 0:
        raise ValueError("risk.initial_cash must be > 0")


def load_shadow_lab_rules(rules: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return a validated rules mapping (default bundled JSON when ``rules`` is None)."""
    if rules is not None:
        cfg = dict(rules)
    else:
        cfg = cast(dict[str, Any], json.loads(DEFAULT_RULES_PATH.read_text(encoding="utf-8")))
    validate_shadow_lab_rules(cfg)
    return cfg


def governance_from_rules(rules: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the governance red-line block to embed in every output payload."""
    return {key: rules.get(key) for key in _GOVERNANCE_KEYS}


def normalize_date_iso(value: str) -> str:
    """Normalize ``YYYY-MM-DD`` / ``YYYYMMDD`` / ``YYYY/MM/DD`` to ISO ``YYYY-MM-DD``."""
    cleaned = value.strip().replace("-", "").replace("/", "")
    if len(cleaned) != 8 or not cleaned.isdigit():
        raise ValueError(f"invalid date {value!r}; expected YYYY-MM-DD or YYYYMMDD")
    year, month, day = int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:])
    return date(year, month, day).isoformat()


def parse_tdx_tnf_names(hq_cache_dir: Path) -> dict[str, str]:
    """Parse TDX ``shs.tnf`` / ``szs.tnf`` name tables into canonical code -> name.

    Layout verified against the local installation: a 50-byte header followed
    by fixed 360-byte records.  ``rec[0:6]`` is the 6-digit ASCII code and
    ``rec[31:55]`` is the GBK-encoded short name terminated by ``\\x00``.
    Missing files are tolerated and simply contribute nothing.
    """
    names: dict[str, str] = {}
    for filename, suffix in (("shs.tnf", "SH"), ("szs.tnf", "SZ")):
        path = Path(hq_cache_dir) / filename
        if not path.exists():
            continue
        payload = path.read_bytes()
        available = len(payload) - _TNF_HEADER_SIZE
        if available < _TNF_RECORD_SIZE:
            continue
        record_count = available // _TNF_RECORD_SIZE
        for index in range(record_count):
            offset = _TNF_HEADER_SIZE + index * _TNF_RECORD_SIZE
            record = payload[offset : offset + _TNF_RECORD_SIZE]
            try:
                code = record[0:6].decode("ascii").strip()
            except UnicodeDecodeError:
                continue
            if len(code) != 6 or not code.isdigit():
                continue
            raw_name = record[_TNF_NAME_OFFSET : _TNF_NAME_OFFSET + _TNF_NAME_LENGTH]
            raw_name = raw_name.split(b"\x00", 1)[0]
            name = raw_name.decode("gbk", errors="ignore").strip()
            if name:
                names[f"{code}.{suffix}"] = name
    return names


def resolve_tnf_names(tdx_dir: Path, fallback_hq_cache_dir: Path | None = None) -> dict[str, str]:
    """Locate the TDX name tables under a TDX root (or explicit fallback dir)."""
    candidates = [
        Path(tdx_dir) / "T0002" / "hq_cache",
        Path(tdx_dir) / "vipdoc" / "hq_cache",
        Path(tdx_dir) / "hq_cache",
    ]
    if fallback_hq_cache_dir is not None:
        candidates.append(Path(fallback_hq_cache_dir))
    merged: dict[str, str] = {}
    for candidate in candidates:
        if (candidate / "shs.tnf").exists() or (candidate / "szs.tnf").exists():
            for code, name in parse_tdx_tnf_names(candidate).items():
                merged.setdefault(code, name)
    return merged


def classify_etf_category(
    code: str,
    name: str,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify an ETF into one of five V1 categories and derive its settlement rule."""
    cfg = load_shadow_lab_rules(rules)
    categories = _as_mapping(cfg.get("etf_categories"))
    upper_name = name.upper()
    hits_by_category: dict[str, list[str]] = {}
    selected: tuple[int, str] | None = None
    for category in _CATEGORY_ORDER:
        block = _as_mapping(categories.get(category))
        keywords = [str(keyword) for keyword in _as_list(block.get("keywords"))]
        hits = [keyword for keyword in keywords if keyword.upper() in upper_name]
        hits_by_category[category] = hits
        if hits:
            priority = int(_to_float(block.get("priority"), 99.0))
            if selected is None or priority < selected[0]:
                selected = (priority, category)
    if selected is None:
        category = "BROAD_INDEX"
        matched_keywords: list[str] = []
    else:
        category = selected[1]
        matched_keywords = hits_by_category.get(category, [])
    block = _as_mapping(categories.get(category))
    category_cn = str(block.get("category_cn", category))
    settlement_rule = str(
        block.get(
            "settlement_rule",
            "T+0_MARKET_SIM_T+1_CONSERVATIVE"
            if category in {"CROSS_BORDER", "COMMODITY"}
            else "T+1",
        )
    )
    theme_tags: list[str] = list(dict.fromkeys(matched_keywords))
    concept_map = _as_mapping(cfg.get("concept_to_etf_keywords"))
    for concept, keywords_raw in concept_map.items():
        keywords = [str(keyword) for keyword in _as_list(keywords_raw)]
        if any(keyword.upper() in upper_name for keyword in keywords) and concept not in theme_tags:
            theme_tags.append(str(concept))
    return {
        "code": code,
        "category": category,
        "category_cn": category_cn,
        "theme_tags": theme_tags,
        "settlement_rule": settlement_rule,
    }


def read_day_bars_pit(
    day_path: Path,
    *,
    divisor: int,
    as_of_date: str | None = None,
    limit: int | None = 120,
) -> list[dict[str, Any]]:
    """Read TDX 32-byte ``.day`` records with a strict ``trade_date <= as_of_date`` cutoff.

    ETF files store prices scaled by 1000; stocks and indices by 100.  Zero
    price records (suspension placeholders) and malformed dates are skipped.
    """
    if divisor not in (100, 1000):
        raise ValueError("divisor must be 100 or 1000")
    if limit is not None and limit <= 0:
        raise ValueError("limit must be > 0 when supplied")
    path = Path(day_path)
    if not path.exists():
        return []
    payload = path.read_bytes()
    cutoff: int | None = None
    if as_of_date is not None:
        cutoff = int(normalize_date_iso(as_of_date).replace("-", ""))
    precision = 3 if divisor == 1000 else 2
    bars: list[dict[str, Any]] = []
    record_count = len(payload) // _DAY_RECORD_SIZE
    for index in range(record_count):
        day_int, open_i, high_i, low_i, close_i, amount, volume, _reserved = (
            _DAY_RECORD.unpack_from(payload, index * _DAY_RECORD_SIZE)
        )
        if cutoff is not None and day_int > cutoff:
            continue
        if day_int < 19900101:
            continue
        try:
            trade_date = date(day_int // 10000, (day_int // 100) % 100, day_int % 100)
        except ValueError:
            continue
        if open_i <= 0 or high_i <= 0 or low_i <= 0 or close_i <= 0:
            continue
        bars.append(
            {
                "trade_date": trade_date.isoformat(),
                "open": round(open_i / divisor, precision),
                "high": round(high_i / divisor, precision),
                "low": round(low_i / divisor, precision),
                "close": round(close_i / divisor, precision),
                "amount": float(amount),
                "volume": float(volume),
            }
        )
    bars.sort(key=lambda bar: str(bar["trade_date"]))
    if limit is not None:
        bars = bars[-limit:]
    return bars


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def compute_bar_metrics(bars: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute causal moving-average/return/liquidity metrics from ascending bars."""
    if not bars:
        raise ValueError("bars must not be empty")
    ordered = sorted(bars, key=lambda bar: str(bar.get("trade_date", "")))
    closes = [_to_float(bar.get("close")) for bar in ordered]
    highs = [_to_float(bar.get("high"), closes[i]) for i, bar in enumerate(ordered)]
    lows = [_to_float(bar.get("low"), closes[i]) for i, bar in enumerate(ordered)]
    volumes = [_to_float(bar.get("volume")) for bar in ordered]
    amounts = [_to_float(bar.get("amount")) for bar in ordered]
    last = ordered[-1]
    close = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else None
    pct_1d = (close / prev_close - 1.0) * 100.0 if prev_close and prev_close > 0 else 0.0
    ret_5d = (close / closes[-6] - 1.0) * 100.0 if len(closes) >= 6 and closes[-6] > 0 else None
    ret_20d = (close / closes[-21] - 1.0) * 100.0 if len(closes) >= 21 and closes[-21] > 0 else None
    ma5 = _mean(closes[-5:]) if len(closes) >= 5 else None
    ma10 = _mean(closes[-10:]) if len(closes) >= 10 else None
    ma20 = _mean(closes[-20:]) if len(closes) >= 20 else None
    ma60 = _mean(closes[-60:]) if len(closes) >= 60 else None
    above_ma20 = bool(ma20 is not None and close >= ma20)
    dist_ma20_pct = ((close / ma20 - 1.0) * 100.0) if ma20 and ma20 > 0 else None
    amount_window = amounts[-20:] if len(amounts) >= 20 else amounts
    avg20_amount = sum(amount_window) / len(amount_window)
    vol_ratio: float | None = None
    if len(volumes) >= 20:
        vol5 = _mean(volumes[-5:])
        vol20 = _mean(volumes[-20:])
        if vol5 is not None and vol20 is not None and vol20 > 0:
            vol_ratio = vol5 / vol20
    recent_10d_low = min(lows[-10:])
    recent_20d_high = max(highs[-20:])
    raw_score = 0.0
    if above_ma20:
        raw_score += 15.0
    if ma5 is not None and ma20 is not None and ma5 >= ma20:
        raw_score += 10.0
    if ma60 is not None and close >= ma60:
        raw_score += 5.0
    if ret_20d is not None:
        raw_score += max(-20.0, min(20.0, ret_20d)) * 0.6
    if ret_5d is not None:
        raw_score += max(-10.0, min(10.0, ret_5d)) * 0.8
    if vol_ratio is not None:
        raw_score += max(-1.0, min(2.0, vol_ratio - 1.0)) * 5.0
    trend_score = round(max(0.0, min(100.0, 50.0 + raw_score)), 2)
    return {
        "trade_date": str(last.get("trade_date", "")),
        "open": _to_float(last.get("open"), close),
        "high": _to_float(last.get("high"), close),
        "low": _to_float(last.get("low"), close),
        "close": close,
        "volume": volumes[-1],
        "prev_close": prev_close,
        "pct_1d": round(pct_1d, 4),
        "ret_5d": round(ret_5d, 4) if ret_5d is not None else None,
        "ret_20d": round(ret_20d, 4) if ret_20d is not None else None,
        "ma5": round(ma5, 4) if ma5 is not None else None,
        "ma10": round(ma10, 4) if ma10 is not None else None,
        "ma20": round(ma20, 4) if ma20 is not None else None,
        "ma60": round(ma60, 4) if ma60 is not None else None,
        "above_ma20": above_ma20,
        "dist_ma20_pct": round(dist_ma20_pct, 4) if dist_ma20_pct is not None else None,
        "avg20_amount": round(avg20_amount, 2),
        "avg20_amount_yi": round(avg20_amount / 1e8, 4),
        "vol_ratio_5_20": round(vol_ratio, 4) if vol_ratio is not None else None,
        "recent_10d_low": round(recent_10d_low, 4),
        "recent_20d_high": round(recent_20d_high, 4),
        "trend_score": trend_score,
    }


def etf_item_from_metrics(
    code: str,
    name: str,
    metrics: Mapping[str, Any],
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one ETF universe item from precomputed causal bar metrics."""
    classification = classify_etf_category(code, name, rules)
    return {
        "code": code,
        "name": name,
        "instrument_type": "ETF",
        "category": classification["category"],
        "category_cn": classification["category_cn"],
        "theme_tags": classification["theme_tags"],
        "settlement_rule": classification["settlement_rule"],
        "trade_date": metrics["trade_date"],
        "close": metrics["close"],
        "pct_1d": metrics["pct_1d"],
        "ret_5d": metrics["ret_5d"],
        "ret_20d": metrics["ret_20d"],
        "ma5": metrics["ma5"],
        "ma20": metrics["ma20"],
        "ma60": metrics["ma60"],
        "above_ma20": metrics["above_ma20"],
        "dist_ma20_pct": metrics["dist_ma20_pct"],
        "avg20_amount": metrics["avg20_amount"],
        "avg20_amount_yi": metrics["avg20_amount_yi"],
        "vol_ratio_5_20": metrics["vol_ratio_5_20"],
        "recent_10d_low": metrics["recent_10d_low"],
        "trend_score": metrics["trend_score"],
    }


def compute_etf_item(
    code: str,
    name: str,
    bars: Sequence[Mapping[str, Any]],
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build one ETF universe item from PIT bars; returns None when history is short."""
    if len(bars) < 20:
        return None
    return etf_item_from_metrics(code, name, compute_bar_metrics(bars), rules=rules)


def finalize_etf_universe(
    liquid_items: list[dict[str, Any]],
    *,
    as_of_date: str | None,
    min_avg20_amount: float,
    rules: Mapping[str, Any],
    category: str | None,
    query: str | None,
    limit: int | None,
    total_scanned: int,
) -> dict[str, Any]:
    category_counts: dict[str, int] = {name: 0 for name in _CATEGORY_ORDER}
    for item in liquid_items:
        key = str(item.get("category", "BROAD_INDEX"))
        category_counts[key] = category_counts.get(key, 0) + 1
    filtered = liquid_items
    if category is not None:
        wanted = category.strip().upper()
        filtered = [item for item in filtered if str(item.get("category", "")).upper() == wanted]
    if query is not None:
        needle = query.strip().lower()
        if needle:
            filtered = [item for item in filtered if _matches_query(item, needle)]
    filtered.sort(
        key=lambda item: (
            -_to_float(item.get("trend_score")),
            -_to_float(item.get("avg20_amount")),
            str(item.get("code", "")),
        )
    )
    if limit is not None and limit >= 0:
        filtered = filtered[:limit]
    return {
        "schema": "ts.shadow_lab_etf_universe@1.0",
        "governance": governance_from_rules(rules),
        "lookahead_guard": "STRICT_PIT_AS_OF_CUTOFF",
        "as_of_date": as_of_date,
        "min_avg20_amount": min_avg20_amount,
        "total_scanned": total_scanned,
        "liquid_count": len(liquid_items),
        "category_counts": category_counts,
        "items": filtered,
    }


def _matches_query(item: Mapping[str, Any], needle: str) -> bool:
    haystack_parts = [
        str(item.get("code", "")),
        str(item.get("name", "")),
        str(item.get("category", "")),
        str(item.get("category_cn", "")),
    ]
    tags = _as_list(item.get("theme_tags"))
    haystack_parts.extend(str(tag) for tag in tags)
    return needle in " ".join(haystack_parts).lower()


_MONEY_OR_BOND_KEYWORDS = (
    "货币",
    "日利",
    "添益",
    "快线",
    "国债",
    "政金债",
    "地方债",
    "国开债",
    "信用债",
    "城投债",
    "公司债",
    "短融",
    "可转债",
    "转债",
    "做市债",
)


def is_money_or_bond_etf(canonical: str, name: str) -> bool:
    """Return True for money-market or fixed-income ETFs excluded from the equity/commodity pool."""
    if canonical.startswith("511"):
        return True
    return any(keyword in name for keyword in _MONEY_OR_BOND_KEYWORDS)


def _etf_day_files(tdx_dir: Path) -> list[tuple[Path, str, str]]:
    found: list[tuple[Path, str, str]] = []
    sh_dir = Path(tdx_dir) / "vipdoc" / "sh" / "lday"
    sz_dir = Path(tdx_dir) / "vipdoc" / "sz" / "lday"
    if sh_dir.is_dir():
        for path in sorted(sh_dir.glob("sh5[168]*.day")):
            stem = path.stem
            code, exchange = stem[2:8], "SH"
            if len(code) == 6 and code.isdigit():
                found.append((path, code, exchange))
    if sz_dir.is_dir():
        for path in sorted(sz_dir.glob("sz159*.day")):
            stem = path.stem
            code, exchange = stem[2:8], "SZ"
            if len(code) == 6 and code.isdigit():
                found.append((path, code, exchange))
    return found


def build_etf_universe(
    tdx_dir: Path,
    *,
    as_of_date: str | None = None,
    min_avg20_amount: float = 50_000_000.0,
    fallback_hq_cache_dir: Path | None = None,
    rules: Mapping[str, Any] | None = None,
    category: str | None = None,
    query: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Scan the offline TDX ETF day files into a liquid, PIT-safe ETF universe."""
    cfg = load_shadow_lab_rules(rules)
    effective_as_of = normalize_date_iso(as_of_date) if as_of_date is not None else None
    names = resolve_tnf_names(tdx_dir, fallback_hq_cache_dir)
    raw_candidates: list[tuple[str, str, list[dict[str, Any]]]] = []
    day_files = _etf_day_files(tdx_dir)
    max_trade_date: str | None = None
    for path, code, exchange in day_files:
        instrument_type, divisor = classify_instrument(code, cast(ExchangeCode, exchange))
        if instrument_type != "ETF":
            continue
        bars = read_day_bars_pit(path, divisor=divisor, as_of_date=effective_as_of, limit=120)
        if not bars:
            continue
        latest = str(bars[-1]["trade_date"])
        if max_trade_date is None or latest > max_trade_date:
            max_trade_date = latest
        raw_candidates.append(
            (f"{code}.{exchange}", names.get(f"{code}.{exchange}", f"ETF{code}"), bars)
        )
    if effective_as_of is None:
        effective_as_of = max_trade_date
    as_of_dt = date.fromisoformat(effective_as_of) if effective_as_of is not None else None
    liquid_items: list[dict[str, Any]] = []
    total_scanned = len(raw_candidates)
    for canonical, name, bars in raw_candidates:
        if is_money_or_bond_etf(canonical, name):
            continue
        if len(bars) < 20:
            continue
        if as_of_dt is not None:
            latest_dt = date.fromisoformat(str(bars[-1]["trade_date"]))
            if (as_of_dt - latest_dt).days > 15:
                continue
        item = compute_etf_item(canonical, name, bars, rules=cfg)
        if item is None:
            continue
        if _to_float(item.get("avg20_amount")) < min_avg20_amount:
            continue
        liquid_items.append(item)
    return finalize_etf_universe(
        liquid_items,
        as_of_date=effective_as_of,
        min_avg20_amount=min_avg20_amount,
        rules=cfg,
        category=category,
        query=query,
        limit=limit,
        total_scanned=total_scanned,
    )


def build_etf_universe_from_bars(
    bars_by_code: Mapping[str, Sequence[Mapping[str, Any]]],
    names: Mapping[str, str],
    *,
    as_of_date: str,
    min_avg20_amount: float = 50_000_000.0,
    rules: Mapping[str, Any] | None = None,
    category: str | None = None,
    query: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Build the universe from already-loaded PIT bars (used by the replay engine)."""
    cfg = load_shadow_lab_rules(rules)
    as_of_iso = normalize_date_iso(as_of_date)
    as_of_dt = date.fromisoformat(as_of_iso)
    liquid_items: list[dict[str, Any]] = []
    total_scanned = len(bars_by_code)
    for canonical in sorted(bars_by_code):
        bars = bars_by_code[canonical]
        if len(bars) < 20:
            continue
        latest_dt = date.fromisoformat(str(bars[-1]["trade_date"]))
        if latest_dt > as_of_dt or (as_of_dt - latest_dt).days > 15:
            continue
        common_code = canonical.split(".")[0]
        name = names.get(canonical, f"ETF{common_code}")
        item = compute_etf_item(canonical, name, bars, rules=cfg)
        if item is None:
            continue
        if _to_float(item.get("avg20_amount")) < min_avg20_amount:
            continue
        liquid_items.append(item)
    return finalize_etf_universe(
        liquid_items,
        as_of_date=as_of_iso,
        min_avg20_amount=min_avg20_amount,
        rules=cfg,
        category=category,
        query=query,
        limit=limit,
        total_scanned=total_scanned,
    )


def match_etfs_for_theme(
    theme_name: str,
    etf_items: Sequence[Mapping[str, Any]],
    *,
    rules: Mapping[str, Any] | None = None,
    top_n: int = 3,
) -> list[dict[str, Any]]:
    """Match theme-related liquid ETFs using the concept-to-keyword mapping."""
    cfg = load_shadow_lab_rules(rules)
    concept_map = _as_mapping(cfg.get("concept_to_etf_keywords"))
    theme = theme_name.strip()
    keywords: list[str] = []
    for concept_raw, keyword_values in concept_map.items():
        concept = str(concept_raw)
        if concept and (concept in theme or theme in concept):
            keywords.extend(str(value) for value in _as_list(keyword_values))
    if not keywords and theme:
        keywords.append(theme)
    deduped_keywords = list(dict.fromkeys(keyword.upper() for keyword in keywords if keyword))
    scored: list[dict[str, Any]] = []
    for item in etf_items:
        name = str(item.get("name", ""))
        tags = [str(tag) for tag in _as_list(item.get("theme_tags"))]
        haystack = f"{name} {' '.join(tags)}".upper()
        matched = [keyword for keyword in deduped_keywords if keyword in haystack]
        if not matched:
            continue
        trend_score = _to_float(item.get("trend_score"), 50.0)
        match_score = round(
            len(matched) * 10.0
            + max(0.0, min(100.0, trend_score)) * 0.5
            + (5.0 if item.get("above_ma20") else 0.0),
            2,
        )
        entry = dict(item)
        entry["match_score"] = match_score
        entry["matched_keywords"] = matched
        scored.append(entry)
    scored.sort(
        key=lambda entry: (
            -_to_float(entry.get("match_score")),
            -_to_float(entry.get("trend_score")),
            str(entry.get("code", "")),
        )
    )
    if top_n < 0:
        top_n = 0
    return scored[:top_n]
