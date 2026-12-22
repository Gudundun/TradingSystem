"""Offline public-catalyst de-fluffing, concept mapping, spike and dual-resonance engine.

Every output is research-only (PROPOSED, no authority, no investment value). Public
news items are never verified by this module: each record carries an explicit
``verification_status`` and ``verified=False``. Strict point-in-time cutoffs apply to
``published_at`` dates; items published after ``as_of_date`` are dropped.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

from trading_system.mainline_radar.tdx_blocks import TdxBlock

CATALYST_SCHEMA = "ts.mainline_catalyst_rules@1.0"
CATALYST_STATUS = "PROPOSED"
CATALYST_AUTHORITY = False
CATALYST_INVESTMENT_VALUE = "UNKNOWN"
CATALYST_PARAM_STATUS = "V1_CANDIDATE_UNCALIBRATED"
CATALYST_LIVE_EXECUTION_BLOCKED = True

CATALYST_VERIFICATION_OFFICIAL = "OFFICIAL_DISCLOSURE_UNVERIFIED_IMPACT"
CATALYST_VERIFICATION_PUBLIC = "UNVERIFIED_PUBLIC_FEED"
CATALYST_VERIFICATION_MANUAL = "HUMAN_MANUAL_NOTE"

STATUS_PUBLIC_MATCHED = "PUBLIC_CATALYST_MATCHED"
STATUS_MANUAL_AND_PUBLIC = "MANUAL_AND_PUBLIC_MATCHED"
STATUS_NO_MATCH = "NO_PUBLIC_CATALYST_MATCHED"

DUAL_RESONANCE_LABEL_CN = "催化+资金双共振"
NO_CATALYST_NOTE_CN = (
    "近20日公开快讯/公告未匹配到有效前置催化（可能为纯资金博弈或非公开线索，可手工补录）"
)
CATALYST_VERIFICATION_NOTE_CN = (
    "公开快讯/公告为未核验线索；系统不核验新闻真伪，仅做去水化、概念映射与频次统计。"
)

UNCLASSIFIED_TYPE = "GENERAL_PUBLIC"
UNCLASSIFIED_LABEL_CN = "其他公开快讯（未归入五类前置催化）"
UNCLASSIFIED_WEIGHT = 0.5

REQUIRED_CATALYST_TYPES = (
    "POLICY_OFFICIAL",
    "ORDER_CAPEX",
    "PRICE_SUPPLY",
    "TECH_BREAKTHROUGH",
    "OVERSEAS_MAPPING",
    "MANUAL_CLUE",
)

_OFFICIAL_SOURCE_TOKENS = (
    "official",
    "gov",
    "announcement",
    "disclosure",
    "公告",
    "交易所",
    "证监会",
    "巨潮",
    "cninfo",
)

_CONFIG_DIR = Path(__file__).resolve().parent / "configs"
DEFAULT_CATALYST_CONFIG_PATH = _CONFIG_DIR / "v1_catalyst_rules.json"

_GOVERNANCE: dict[str, object] = {
    "schema": CATALYST_SCHEMA,
    "status": CATALYST_STATUS,
    "authority": CATALYST_AUTHORITY,
    "investment_value": CATALYST_INVESTMENT_VALUE,
    "param_status": CATALYST_PARAM_STATUS,
    "live_execution_blocked": CATALYST_LIVE_EXECUTION_BLOCKED,
}

_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}")


# ---------------------------------------------------------------------------
# Config loading and governance validation
# ---------------------------------------------------------------------------


def _as_mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return cast(Mapping[str, Any], value)


def _finite_number(value: object, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if positive and number <= 0:
        raise ValueError(f"{name} must be > 0")
    return number


def _positive_int(value: object, name: str) -> int:
    number = _finite_number(value, name, positive=True)
    if number != int(number):
        raise ValueError(f"{name} must be an integer")
    return int(number)


def _text_items(value: object, name: str) -> tuple[str, ...]:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{name} must not be empty")
        return (text,)
    if isinstance(value, list | tuple):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{name} must contain non-empty strings")
            items.append(item.strip())
        if not items:
            raise ValueError(f"{name} must not be empty")
        return tuple(items)
    raise ValueError(f"{name} must be a string or list of strings")


def validate_catalyst_rules(raw: Mapping[str, Any]) -> None:
    """Enforce governance red lines and required catalyst-rule sections."""
    for key, expected in _GOVERNANCE.items():
        if raw.get(key) != expected:
            raise ValueError(f"catalyst rules must keep {key}={expected!r}")

    _text_items(raw.get("fluff_exclusion_keywords"), "fluff_exclusion_keywords")
    _text_items(raw.get("fluff_override_keywords"), "fluff_override_keywords")

    catalyst_types = _as_mapping(raw.get("catalyst_types"), "catalyst_types")
    for code in REQUIRED_CATALYST_TYPES:
        if code not in catalyst_types:
            raise ValueError(f"catalyst_types missing required type {code}")
    for code, value in catalyst_types.items():
        block = _as_mapping(value, f"catalyst_types.{code}")
        if not isinstance(block.get("label_cn"), str) or not str(block.get("label_cn")).strip():
            raise ValueError(f"catalyst_types.{code}.label_cn must be a non-empty string")
        _finite_number(block.get("weight"), f"catalyst_types.{code}.weight", positive=True)
        _text_items(block.get("keywords"), f"catalyst_types.{code}.keywords")

    synonyms = _as_mapping(raw.get("concept_synonyms"), "concept_synonyms")
    if not synonyms:
        raise ValueError("concept_synonyms must not be empty")
    for concept, value in synonyms.items():
        if not isinstance(concept, str) or not concept.strip():
            raise ValueError("concept_synonyms keys must be non-empty strings")
        _text_items(value, f"concept_synonyms.{concept}")

    thresholds = _as_mapping(raw.get("spike_thresholds"), "spike_thresholds")
    recent_days = _positive_int(
        thresholds.get("recent_window_days"), "spike_thresholds.recent_window_days"
    )
    baseline_days = _positive_int(
        thresholds.get("baseline_window_days"), "spike_thresholds.baseline_window_days"
    )
    if baseline_days < recent_days:
        raise ValueError("spike_thresholds.baseline_window_days must be >= recent_window_days")
    _positive_int(thresholds.get("min_recent_catalysts"), "spike_thresholds.min_recent_catalysts")
    _finite_number(
        thresholds.get("spike_ratio_min"), "spike_thresholds.spike_ratio_min", positive=True
    )
    bonus = _finite_number(
        thresholds.get("dual_resonance_bonus"), "spike_thresholds.dual_resonance_bonus"
    )
    if bonus < 0:
        raise ValueError("spike_thresholds.dual_resonance_bonus must be >= 0")


def load_catalyst_rules(path: Path | str | None = None) -> dict[str, Any]:
    """Load the bundled or supplied catalyst JSON config and fail closed on red lines."""
    config_path = Path(path) if path is not None else DEFAULT_CATALYST_CONFIG_PATH
    raw: object = json.loads(config_path.read_text(encoding="utf-8"))
    mapping = _as_mapping(raw, config_path.name)
    config = {str(key): value for key, value in mapping.items()}
    validate_catalyst_rules(config)
    return config


def resolve_catalyst_rules(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return a validated copy of the supplied config or load the bundled config."""
    if config is None:
        return load_catalyst_rules()
    validate_catalyst_rules(config)
    return {str(key): value for key, value in config.items()}


@dataclass(frozen=True)
class _TypeSpec:
    code: str
    label_cn: str
    weight: float
    keywords: tuple[str, ...]


def _type_specs(config: Mapping[str, Any]) -> tuple[_TypeSpec, ...]:
    types = _as_mapping(config.get("catalyst_types"), "catalyst_types")
    specs: list[_TypeSpec] = []
    for code, value in types.items():
        block = _as_mapping(value, f"catalyst_types.{code}")
        specs.append(
            _TypeSpec(
                code=str(code),
                label_cn=str(block.get("label_cn", "")).strip(),
                weight=float(block.get("weight", 0.0)),
                keywords=tuple(
                    _compact(keyword)
                    for keyword in _text_items(
                        block.get("keywords"), f"catalyst_types.{code}.keywords"
                    )
                ),
            )
        )
    return tuple(specs)


# ---------------------------------------------------------------------------
# Raw news model and parsing
# ---------------------------------------------------------------------------


def parse_published_date(value: str) -> date:
    """Parse ``YYYY-MM-DD`` or an ISO timestamp into its calendar date."""
    text = value.strip()
    if len(text) < 10 or not _DATE_PREFIX.match(text):
        raise ValueError(f"invalid published_at {value!r}; expected YYYY-MM-DD or ISO timestamp")
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError(f"invalid published_at {value!r}") from exc


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text).upper()


def _normalize_code(code: str) -> str:
    return code.strip().upper()


def _bare_code(code: str) -> str:
    return _normalize_code(code).split(".", 1)[0]


def _str_sequence(value: object, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, list | tuple):
        out: list[str] = []
        for entry in cast(Sequence[object], value):
            if not isinstance(entry, str):
                raise ValueError(f"{name} must contain strings")
            if entry.strip():
                out.append(entry.strip())
        return tuple(out)
    raise ValueError(f"{name} must be a string or list of strings")


@dataclass(frozen=True)
class RawNewsItem:
    """One raw public-feed or manual clue item before de-fluffing and mapping."""

    item_id: str
    published_at: str
    title: str
    body: str = ""
    source: str = "public_feed"
    url: str = ""
    related_codes: tuple[str, ...] = ()
    is_manual_note: bool = False
    manual_block_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.item_id.strip():
            raise ValueError("RawNewsItem.item_id must not be empty")
        parse_published_date(self.published_at)
        if not self.title.strip():
            raise ValueError("RawNewsItem.title must not be empty")
        object.__setattr__(self, "item_id", self.item_id.strip())
        object.__setattr__(self, "published_at", self.published_at.strip())
        object.__setattr__(self, "title", self.title.strip())
        object.__setattr__(
            self,
            "related_codes",
            tuple(
                _normalize_code(code) for code in _str_sequence(self.related_codes, "related_codes")
            ),
        )
        object.__setattr__(
            self,
            "manual_block_names",
            _str_sequence(self.manual_block_names, "manual_block_names"),
        )


def _optional_text(value: object, name: str, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def parse_raw_news_items(
    items: Sequence[RawNewsItem | Mapping[str, Any]],
) -> tuple[RawNewsItem, ...]:
    """Normalize a mixed sequence of :class:`RawNewsItem` and dict records."""
    parsed: list[RawNewsItem] = []
    for index, entry in enumerate(items):
        if isinstance(entry, RawNewsItem):
            parsed.append(entry)
            continue
        if not isinstance(entry, Mapping):
            raise ValueError(f"raw news item at index {index} must be RawNewsItem or mapping")
        mapping = entry
        published_at = mapping.get("published_at")
        title = mapping.get("title")
        if not isinstance(published_at, str) or not published_at.strip():
            raise ValueError(f"raw news item at index {index} requires published_at string")
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"raw news item at index {index} requires title string")
        item_id_raw = mapping.get("item_id")
        item_id = str(item_id_raw).strip() if item_id_raw is not None else ""
        if not item_id:
            item_id = f"auto-{published_at.strip()[:10]}-{_compact(title)}"
        is_manual = mapping.get("is_manual_note", False)
        if not isinstance(is_manual, bool):
            raise ValueError(f"raw news item at index {index} is_manual_note must be bool")
        parsed.append(
            RawNewsItem(
                item_id=item_id,
                published_at=published_at,
                title=title,
                body=_optional_text(mapping.get("body"), "body", ""),
                source=_optional_text(mapping.get("source"), "source", "public_feed"),
                url=_optional_text(mapping.get("url"), "url", ""),
                related_codes=tuple(
                    _normalize_code(code)
                    for code in _str_sequence(mapping.get("related_codes"), "related_codes")
                ),
                is_manual_note=is_manual,
                manual_block_names=_str_sequence(
                    mapping.get("manual_block_names"), "manual_block_names"
                ),
            )
        )
    return tuple(parsed)


# ---------------------------------------------------------------------------
# Fluff filtering, classification, verification and concept mapping
# ---------------------------------------------------------------------------


def _keyword_pairs(config: Mapping[str, Any], key: str) -> tuple[tuple[str, str], ...]:
    raw = _text_items(config.get(key), key)
    return tuple((keyword, _compact(keyword)) for keyword in raw)


def _classify_item(
    item: RawNewsItem,
    text_compact: str,
    specs: Sequence[_TypeSpec],
) -> tuple[_TypeSpec | None, list[_TypeSpec]]:
    if item.is_manual_note:
        manual = next((spec for spec in specs if spec.code == "MANUAL_CLUE"), None)
        return manual, ([manual] if manual is not None else [])
    matched = [
        (index, spec)
        for index, spec in enumerate(specs)
        if spec.code != "MANUAL_CLUE" and any(keyword in text_compact for keyword in spec.keywords)
    ]
    matched.sort(key=lambda pair: (-pair[1].weight, pair[0]))
    ordered = [spec for _index, spec in matched]
    return (ordered[0] if ordered else None), ordered


def _verification_status(item: RawNewsItem, primary_type: str) -> str:
    if item.is_manual_note:
        return CATALYST_VERIFICATION_MANUAL
    source = item.source.casefold()
    if primary_type == "POLICY_OFFICIAL" or any(
        token in source for token in _OFFICIAL_SOURCE_TOKENS
    ):
        return CATALYST_VERIFICATION_OFFICIAL
    return CATALYST_VERIFICATION_PUBLIC


def _dedupe_blocks(blocks: Sequence[TdxBlock]) -> tuple[TdxBlock, ...]:
    seen: set[str] = set()
    out: list[TdxBlock] = []
    for block in blocks:
        if block.block_id in seen:
            continue
        seen.add(block.block_id)
        out.append(block)
    return tuple(out)


def _block_alias_map(
    blocks: Sequence[TdxBlock],
    concept_synonyms: Mapping[str, Any],
) -> dict[str, tuple[str, ...]]:
    keys: list[tuple[str, tuple[str, ...]]] = []
    for key, raw_synonyms in concept_synonyms.items():
        synonyms = tuple(
            _compact(synonym) for synonym in _text_items(raw_synonyms, f"concept_synonyms.{key}")
        )
        keys.append((_compact(str(key)), synonyms))

    aliases: dict[str, tuple[str, ...]] = {}
    for block in blocks:
        name = _compact(block.name)
        found: set[str] = {name}
        for key_compact, synonyms in keys:
            related = (
                key_compact == name
                or key_compact in name
                or name in key_compact
                or name in synonyms
                or any(
                    len(synonym) >= 2 and (synonym in name or name in synonym)
                    for synonym in synonyms
                )
            )
            if related:
                found.add(key_compact)
                found.update(synonyms)
        aliases[block.block_id] = tuple(alias for alias in found if len(alias) >= 2)
    return aliases


def _manual_lookup(blocks: Sequence[TdxBlock]) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for block in blocks:
        lookup.setdefault(_compact(block.name), block.block_id)
        lookup.setdefault(_compact(block.block_id), block.block_id)
    return lookup


def _match_blocks(
    item: RawNewsItem,
    blocks: Sequence[TdxBlock],
    aliases: Mapping[str, tuple[str, ...]],
    manual_lookup: Mapping[str, str],
) -> tuple[list[TdxBlock], list[str]]:
    matched_ids: set[str] = set()
    unmatched_manual: list[str] = []
    if item.is_manual_note and item.manual_block_names:
        for name in item.manual_block_names:
            block_id = manual_lookup.get(_compact(name))
            if block_id is None:
                unmatched_manual.append(name)
            else:
                matched_ids.add(block_id)
    text_compact = _compact(f"{item.title} {item.body}")
    item_codes = {_bare_code(code) for code in item.related_codes}
    for block in blocks:
        if block.block_id in matched_ids:
            continue
        if any(alias in text_compact for alias in aliases.get(block.block_id, ())):
            matched_ids.add(block.block_id)
            continue
        if item_codes and any(_bare_code(member) in item_codes for member in block.member_codes):
            matched_ids.add(block.block_id)
    ordered = [block for block in blocks if block.block_id in matched_ids]
    return ordered, unmatched_manual


def _item_output(
    item: RawNewsItem,
    published_date: date,
    *,
    primary_spec: _TypeSpec | None,
    matched_specs: Sequence[_TypeSpec],
    mixed_fluff_override: bool,
    mapped_blocks: Sequence[TdxBlock],
    unmatched_manual: Sequence[str],
) -> dict[str, Any]:
    if primary_spec is None:
        type_code = UNCLASSIFIED_TYPE
        type_label = UNCLASSIFIED_LABEL_CN
        type_weight = UNCLASSIFIED_WEIGHT
    else:
        type_code = primary_spec.code
        type_label = primary_spec.label_cn
        type_weight = primary_spec.weight
    return {
        "item_id": item.item_id,
        "published_at": item.published_at,
        "published_date": published_date.isoformat(),
        "title": item.title,
        "body": item.body,
        "source": item.source,
        "url": item.url,
        "related_codes": list(item.related_codes),
        "is_manual_note": item.is_manual_note,
        "manual_block_names": list(item.manual_block_names),
        "catalyst_type": type_code,
        "catalyst_type_cn": type_label,
        "catalyst_types": [spec.code for spec in matched_specs],
        "catalyst_weight": type_weight,
        "mixed_fluff_override": mixed_fluff_override,
        "verification_status": _verification_status(item, type_code),
        "verified": False,
        "mapped_block_ids": [block.block_id for block in mapped_blocks],
        "mapped_block_names": [block.name for block in mapped_blocks],
        "unmatched_manual_block_names": list(unmatched_manual),
    }


def filter_and_map_catalysts(
    raw_items: Sequence[RawNewsItem | Mapping[str, Any]],
    blocks: Sequence[TdxBlock],
    *,
    as_of_date: date | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply strict PIT, de-duplication, de-fluffing, classification and concept mapping."""
    rules = resolve_catalyst_rules(config)
    items = parse_raw_news_items(raw_items)
    block_list = _dedupe_blocks(blocks)
    specs = _type_specs(rules)
    fluff_pairs = _keyword_pairs(rules, "fluff_exclusion_keywords")
    override_pairs = _keyword_pairs(rules, "fluff_override_keywords")
    synonyms = _as_mapping(rules.get("concept_synonyms"), "concept_synonyms")
    aliases = _block_alias_map(block_list, synonyms)
    manual_lookup = _manual_lookup(block_list)

    total_raw = len(items)
    future_dropped = 0
    duplicates = 0
    fluff_filtered = 0
    manual_notes_count = 0
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    valid_items: list[dict[str, Any]] = []
    fluff_items: list[dict[str, Any]] = []
    mapped_block_ids: set[str] = set()
    unmatched_manual_all: set[str] = set()

    for item in items:
        published_date = parse_published_date(item.published_at)
        if as_of_date is not None and published_date > as_of_date:
            future_dropped += 1
            continue
        dedupe_key = (published_date.isoformat(), _compact(item.title))
        if item.item_id in seen_ids or dedupe_key in seen_keys:
            duplicates += 1
            continue
        seen_ids.add(item.item_id)
        seen_keys.add(dedupe_key)

        title_compact = _compact(item.title)
        text_compact = _compact(f"{item.title} {item.body}")
        matched_fluff: list[str] = []
        mixed_override = False
        if not item.is_manual_note:
            matched_fluff = [
                original for original, compact in fluff_pairs if compact in title_compact
            ]
            if matched_fluff:
                override_hit = any(
                    compact in title_compact for _original, compact in override_pairs
                )
                if override_hit:
                    mixed_override = True
                else:
                    fluff_filtered += 1
                    fluff_items.append(
                        {
                            "item_id": item.item_id,
                            "published_date": published_date.isoformat(),
                            "title": item.title,
                            "source": item.source,
                            "matched_fluff_keywords": matched_fluff,
                        }
                    )
                    continue

        primary_spec, matched_specs = _classify_item(item, text_compact, specs)
        mapped_blocks, unmatched_manual = _match_blocks(item, block_list, aliases, manual_lookup)
        for block in mapped_blocks:
            mapped_block_ids.add(block.block_id)
        unmatched_manual_all.update(unmatched_manual)
        if item.is_manual_note:
            manual_notes_count += 1
        valid_items.append(
            _item_output(
                item,
                published_date,
                primary_spec=primary_spec,
                matched_specs=matched_specs,
                mixed_fluff_override=mixed_override,
                mapped_blocks=mapped_blocks,
                unmatched_manual=unmatched_manual,
            )
        )

    return {
        "schema": CATALYST_SCHEMA,
        "status": CATALYST_STATUS,
        "authority": CATALYST_AUTHORITY,
        "investment_value": CATALYST_INVESTMENT_VALUE,
        "param_status": CATALYST_PARAM_STATUS,
        "live_execution_blocked": CATALYST_LIVE_EXECUTION_BLOCKED,
        "as_of_date": as_of_date.isoformat() if as_of_date is not None else None,
        "total_raw": total_raw,
        "future_dropped_count": future_dropped,
        "duplicate_dropped_count": duplicates,
        "fluff_filtered_count": fluff_filtered,
        "valid_catalyst_count": len(valid_items),
        "manual_notes_count": manual_notes_count,
        "mapped_blocks_count": len(mapped_block_ids),
        "unmatched_manual_block_names": sorted(unmatched_manual_all),
        "items": valid_items,
        "fluff_items": fluff_items,
        "governance": dict(_GOVERNANCE),
    }


# ---------------------------------------------------------------------------
# Heat / spike aggregation
# ---------------------------------------------------------------------------


def _int_from(value: object, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return int(value)


def _float_from(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    number = float(value)
    return number if math.isfinite(number) else default


def _str_list_from(value: object) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    return [str(item) for item in cast(Sequence[object], value)]


def _dict_list_from(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list | tuple):
        return []
    out: list[dict[str, Any]] = []
    for item in cast(Sequence[object], value):
        if isinstance(item, Mapping):
            out.append(dict(cast(Mapping[str, Any], item)))
    return out


def _filtered_items(filtered_result: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    raw = filtered_result.get("items")
    if not isinstance(raw, list | tuple):
        raise ValueError("filtered_result.items must be a sequence")
    out: list[Mapping[str, Any]] = []
    for entry in cast(Sequence[object], raw):
        if not isinstance(entry, Mapping):
            raise ValueError("filtered_result.items entries must be mappings")
        out.append(cast(Mapping[str, Any], entry))
    return tuple(out)


def _top_catalyst(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "item_id": str(item.get("item_id", "")),
        "published_at": str(item.get("published_at", item.get("published_date", ""))),
        "published_date": str(item.get("published_date", "")),
        "title": str(item.get("title", "")),
        "source": str(item.get("source", "")),
        "url": str(item.get("url", "")),
        "catalyst_type": str(item.get("catalyst_type", "")),
        "catalyst_type_cn": str(item.get("catalyst_type_cn", "")),
        "verification_status": str(item.get("verification_status", "")),
        "verified": False,
        "is_manual_note": item.get("is_manual_note") is True,
        "mixed_fluff_override": item.get("mixed_fluff_override") is True,
    }


def compute_catalyst_heat(
    filtered_result: Mapping[str, Any],
    blocks: Sequence[TdxBlock],
    *,
    as_of_date: date,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate per-block recent-3d vs baseline-20d catalyst frequency and spike flags."""
    rules = resolve_catalyst_rules(config)
    specs = _type_specs(rules)
    spec_order = {spec.code: index for index, spec in enumerate(specs)}
    spec_labels = {spec.code: spec.label_cn for spec in specs}
    thresholds = _as_mapping(rules.get("spike_thresholds"), "spike_thresholds")
    recent_days = _positive_int(
        thresholds.get("recent_window_days"), "spike_thresholds.recent_window_days"
    )
    baseline_days = _positive_int(
        thresholds.get("baseline_window_days"), "spike_thresholds.baseline_window_days"
    )
    min_recent = _positive_int(
        thresholds.get("min_recent_catalysts"), "spike_thresholds.min_recent_catalysts"
    )
    spike_ratio_min = _finite_number(
        thresholds.get("spike_ratio_min"), "spike_thresholds.spike_ratio_min", positive=True
    )
    block_list = _dedupe_blocks(blocks)
    known_block_ids = {block.block_id for block in block_list}
    items = _filtered_items(filtered_result)

    accumulators: dict[str, dict[str, Any]] = {}
    heat_future_dropped = 0
    for item in items:
        published_raw = item.get("published_date")
        if not isinstance(published_raw, str):
            raise ValueError("filtered item requires published_date")
        published_date = parse_published_date(published_raw)
        if published_date > as_of_date:
            heat_future_dropped += 1
            continue
        age_days = (as_of_date - published_date).days
        if age_days >= baseline_days:
            continue
        mapped_raw = item.get("mapped_block_ids", [])
        mapped_ids = _str_list_from(mapped_raw)
        type_code = str(item.get("catalyst_type", UNCLASSIFIED_TYPE))
        weight = _float_from(item.get("catalyst_weight"), UNCLASSIFIED_WEIGHT)
        is_manual = item.get("is_manual_note") is True
        in_recent = age_days < recent_days
        for block_id in mapped_ids:
            if block_id not in known_block_ids:
                continue
            entry = accumulators.setdefault(
                block_id,
                {
                    "recent_3d_count": 0,
                    "baseline_20d_count": 0,
                    "manual_note_count": 0,
                    "score": 0.0,
                    "type_weight": {},
                    "items": [],
                },
            )
            entry["score"] = float(entry["score"]) + weight * (1.5 if in_recent else 1.0)
            type_weights = cast(dict[str, float], entry["type_weight"])
            type_weights[type_code] = type_weights.get(type_code, 0.0) + weight
            cast(list[Mapping[str, Any]], entry["items"]).append(item)
            if is_manual:
                entry["manual_note_count"] = int(entry["manual_note_count"]) + 1
            else:
                entry["baseline_20d_count"] = int(entry["baseline_20d_count"]) + 1
                if in_recent:
                    entry["recent_3d_count"] = int(entry["recent_3d_count"]) + 1

    by_block_id: dict[str, dict[str, Any]] = {}
    for block in block_list:
        block_entry = accumulators.get(block.block_id)
        if block_entry is None:
            continue
        recent_count = int(block_entry["recent_3d_count"])
        baseline_count = int(block_entry["baseline_20d_count"])
        manual_count = int(block_entry["manual_note_count"])
        baseline_daily_avg = baseline_count / float(baseline_days)
        if baseline_daily_avg > 0:
            raw_ratio = recent_count / baseline_daily_avg
        elif recent_count > 0:
            raw_ratio = float(recent_count)
        else:
            raw_ratio = 0.0
        catalyst_spike = recent_count >= min_recent and raw_ratio >= spike_ratio_min
        type_weights = cast(dict[str, float], block_entry["type_weight"])
        dominant_codes = sorted(
            type_weights,
            key=lambda code: (-type_weights[code], spec_order.get(code, len(spec_order))),
        )[:3]
        dominant_cn = [spec_labels.get(code, UNCLASSIFIED_LABEL_CN) for code in dominant_codes]
        heat_items = cast(list[Mapping[str, Any]], block_entry["items"])
        sorted_items = sorted(
            heat_items,
            key=lambda item: (
                -parse_published_date(str(item.get("published_date", ""))).toordinal(),
                -_float_from(item.get("catalyst_weight"), 0.0),
                str(item.get("item_id", "")),
            ),
        )
        by_block_id[block.block_id] = {
            "block_id": block.block_id,
            "block_name": block.name,
            "recent_3d_count": recent_count,
            "baseline_20d_count": baseline_count,
            "baseline_daily_avg": round(baseline_daily_avg, 4),
            "spike_ratio": round(raw_ratio, 4),
            "catalyst_spike": catalyst_spike,
            "manual_note_count": manual_count,
            "catalyst_score": round(float(block_entry["score"]), 4),
            "dominant_types": dominant_codes,
            "dominant_types_cn": dominant_cn,
            "top_catalysts": [_top_catalyst(item) for item in sorted_items[:6]],
            "verification_note_cn": CATALYST_VERIFICATION_NOTE_CN,
        }

    feed_summary: dict[str, Any] = {
        "total_raw": _int_from(filtered_result.get("total_raw"), 0),
        "future_dropped_count": _int_from(filtered_result.get("future_dropped_count"), 0),
        "fluff_filtered_count": _int_from(filtered_result.get("fluff_filtered_count"), 0),
        "duplicate_dropped_count": _int_from(filtered_result.get("duplicate_dropped_count"), 0),
        "valid_catalyst_count": _int_from(filtered_result.get("valid_catalyst_count"), len(items)),
        "manual_notes_count": _int_from(filtered_result.get("manual_notes_count"), 0),
        "mapped_blocks_count": len(by_block_id),
        "unmatched_manual_block_names": _str_list_from(
            filtered_result.get("unmatched_manual_block_names")
        ),
        "heat_future_dropped_count": heat_future_dropped,
    }
    return {
        "schema": CATALYST_SCHEMA,
        "status": CATALYST_STATUS,
        "authority": CATALYST_AUTHORITY,
        "investment_value": CATALYST_INVESTMENT_VALUE,
        "param_status": CATALYST_PARAM_STATUS,
        "live_execution_blocked": CATALYST_LIVE_EXECUTION_BLOCKED,
        "as_of_date": as_of_date.isoformat(),
        "feed_summary": feed_summary,
        "by_block_id": by_block_id,
        "governance": dict(_GOVERNANCE),
    }


# ---------------------------------------------------------------------------
# Scanner enrichment and dual resonance
# ---------------------------------------------------------------------------


def _no_catalyst_payload() -> dict[str, Any]:
    return {
        "status": STATUS_NO_MATCH,
        "verified": False,
        "note_cn": NO_CATALYST_NOTE_CN,
        "recent_3d_count": 0,
        "baseline_20d_count": 0,
        "baseline_daily_avg": 0.0,
        "spike_ratio": 0.0,
        "catalyst_spike": False,
        "manual_note_count": 0,
        "catalyst_score": 0.0,
        "dominant_types": [],
        "dominant_types_cn": [],
        "top_catalysts": [],
    }


def _matched_catalyst_payload(entry: Mapping[str, Any]) -> dict[str, Any]:
    manual_count = _int_from(entry.get("manual_note_count"), 0)
    status = STATUS_MANUAL_AND_PUBLIC if manual_count >= 1 else STATUS_PUBLIC_MATCHED
    return {
        "status": status,
        "verified": False,
        "verification_note_cn": CATALYST_VERIFICATION_NOTE_CN,
        "recent_3d_count": _int_from(entry.get("recent_3d_count"), 0),
        "baseline_20d_count": _int_from(entry.get("baseline_20d_count"), 0),
        "baseline_daily_avg": _float_from(entry.get("baseline_daily_avg"), 0.0),
        "spike_ratio": _float_from(entry.get("spike_ratio"), 0.0),
        "catalyst_spike": entry.get("catalyst_spike") is True,
        "manual_note_count": manual_count,
        "catalyst_score": _float_from(entry.get("catalyst_score"), 0.0),
        "dominant_types": _str_list_from(entry.get("dominant_types")),
        "dominant_types_cn": _str_list_from(entry.get("dominant_types_cn")),
        "top_catalysts": _dict_list_from(entry.get("top_catalysts")),
    }


def enrich_scan_with_catalysts(
    scan_results: Sequence[Mapping[str, Any]],
    catalyst_heat: Mapping[str, Any],
    *,
    config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Replace ``news_catalyst`` and mark ``催化+资金双共振`` hits, sorted first."""
    rules = resolve_catalyst_rules(config)
    thresholds = _as_mapping(rules.get("spike_thresholds"), "spike_thresholds")
    bonus = _finite_number(
        thresholds.get("dual_resonance_bonus"), "spike_thresholds.dual_resonance_bonus"
    )
    by_block_raw = catalyst_heat.get("by_block_id", {})
    by_block: Mapping[str, Any] = (
        cast(Mapping[str, Any], by_block_raw) if isinstance(by_block_raw, Mapping) else {}
    )
    enriched: list[dict[str, Any]] = []
    for raw_record in scan_results:
        record = dict(raw_record)
        block_id = str(record.get("block_id", ""))
        heat_raw = by_block.get(block_id)
        heat_entry = cast(Mapping[str, Any], heat_raw) if isinstance(heat_raw, Mapping) else None
        if heat_entry is None:
            record["news_catalyst"] = _no_catalyst_payload()
            spike = False
            manual_count = 0
        else:
            record["news_catalyst"] = _matched_catalyst_payload(heat_entry)
            spike = heat_entry.get("catalyst_spike") is True
            manual_count = _int_from(heat_entry.get("manual_note_count"), 0)
        is_hit = record.get("is_hit") is True
        dual = is_hit and (spike or manual_count >= 1)
        record["dual_resonance"] = dual
        record["dual_resonance_label_cn"] = DUAL_RESONANCE_LABEL_CN if dual else None
        if dual:
            base_score = _float_from(record.get("score"), 0.0)
            record["score"] = round(base_score + bonus, 4)
            record["dual_resonance_bonus_applied"] = bonus
        else:
            record["dual_resonance_bonus_applied"] = 0.0
        enriched.append(record)
    enriched.sort(
        key=lambda record: (
            0 if record.get("dual_resonance") is True else 1,
            -_float_from(record.get("score"), 0.0),
            str(record.get("block_id", "")),
        )
    )
    return enriched
