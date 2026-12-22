"""Strict point-in-time mainline scanning and historical replay."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, cast

from trading_system.mainline_radar.catalyst_filter import (
    RawNewsItem,
    compute_catalyst_heat,
    enrich_scan_with_catalysts,
    filter_and_map_catalysts,
    parse_raw_news_items,
)
from trading_system.mainline_radar.cohort_roles import evaluate_cohort_and_roles
from trading_system.mainline_radar.config import (
    AUTHORITY,
    INVESTMENT_VALUE,
    LIVE_EXECUTION_BLOCKED,
    PARAM_STATUS,
    SCHEMA,
    STATUS,
    resolve_config,
)
from trading_system.mainline_radar.lifecycle_branches import (
    BranchRegistry,
    build_default_branch_registry,
    evaluate_mainline_lifecycle,
)
from trading_system.mainline_radar.regime_adapter import (
    EffectiveRadarParams,
    MarketRegimeContext,
    resolve_effective_params,
)
from trading_system.mainline_radar.tdx_blocks import (
    MEMBERSHIP_POLICY_BACKCAST,
    DailyBar,
    TdxBlock,
    filter_research_blocks,
    truncate_bars,
)
from trading_system.market_radar.sector_engine import Tri

NEWS_CATALYST: dict[str, object] = {
    "status": "PHASE2_PENDING_BLANK",
    "verified": False,
    "note_cn": "二期接入公开快讯与公告过滤器；非公开消息留人工补录",
}
NEWS_CATALYST_ACTIVE: dict[str, object] = {
    "status": "CATALYST_FILTER_ACTIVE",
    "verified": False,
    "note_cn": "已接入公开快讯与公告去水化过滤器；逐日按 as_of_date 严格截断，公开线索未经核实。",
}

TRACK_ORDER = (
    "SHORT_MEDIUM_THEME",
    "MEDIUM_TREND",
    "LONG_CYCLE_INCUBATION",
)
STAGE_SCORE_BONUS = {
    "酝酿": 0.0,
    "启动": 4.0,
    "扩散与主升": 6.0,
    "高潮": 2.0,
    "分歧": 1.0,
    "修复二波": 3.0,
    "退潮": -4.0,
    "UNKNOWN": 0.0,
}


def _float_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _int_or_none(value: object) -> int | None:
    number = _float_or_none(value)
    return None if number is None else int(round(number))


def _bool_or_none(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _round(value: float) -> float:
    return round(value, 4)


def _governance() -> dict[str, object]:
    return {
        "schema": SCHEMA,
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
    }


def _merge_blocks(blocks: Sequence[TdxBlock]) -> tuple[TdxBlock, ...]:
    """Merge duplicate block rows while preserving first-seen order."""
    merged: dict[str, TdxBlock] = {}
    order: list[str] = []
    for block in blocks:
        key = block.index_code.strip() or block.block_id or f"{block.prefix}_{block.name}"
        if key not in merged:
            merged[key] = block
            order.append(key)
            continue
        previous = merged[key]
        members = tuple(dict.fromkeys((*previous.member_codes, *block.member_codes)))
        merged[key] = TdxBlock(
            block_id=previous.block_id,
            prefix=previous.prefix,
            name=previous.name,
            index_code=previous.index_code or block.index_code,
            member_codes=members,
        )
    return tuple(merged[key] for key in order)


def _prepare_blocks(blocks: Sequence[TdxBlock], config: Mapping[str, Any]) -> tuple[TdxBlock, ...]:
    return filter_research_blocks(_merge_blocks(blocks), config)


def _synthesize_equal_weight_index(
    block: TdxBlock,
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    as_of_date: date,
) -> tuple[DailyBar, ...]:
    member_dates: dict[str, dict[date, DailyBar]] = {}
    all_dates: set[date] = set()
    for code in block.member_codes:
        raw_bars = member_bars_map.get(code)
        if raw_bars is None:
            continue
        truncated = truncate_bars(raw_bars, as_of_date)
        if not truncated:
            continue
        by_date = {bar.trade_date: bar for bar in truncated}
        member_dates[code] = by_date
        all_dates.update(by_date)
    if not all_dates:
        return ()

    ordered_dates = sorted(all_dates)
    previous_close_by_code: dict[str, float] = {}
    level = 100.0
    out: list[DailyBar] = []
    for idx, trade_date in enumerate(ordered_dates):
        returns: list[float] = []
        amount = 0.0
        volume = 0.0
        for code in sorted(member_dates):
            by_date = member_dates[code]
            bar = by_date.get(trade_date)
            if bar is None:
                continue
            amount += bar.amount
            volume += bar.volume
            previous_close = previous_close_by_code.get(code)
            if previous_close is not None and previous_close > 0:
                returns.append(bar.close / previous_close - 1.0)
            previous_close_by_code[code] = bar.close
        if idx > 0 and returns:
            level *= 1.0 + sum(returns) / len(returns)
        out.append(
            DailyBar(
                trade_date=trade_date,
                close=max(level, 0.01),
                amount=amount,
                volume=volume,
            )
        )
    return tuple(out)


def _index_bars_for_block(
    block: TdxBlock,
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    block_index_bars: Mapping[str, Sequence[DailyBar]] | None,
    as_of_date: date,
) -> tuple[tuple[DailyBar, ...], str]:
    if block_index_bars is not None:
        for key in (block.index_code, block.block_id, block.name):
            raw = block_index_bars.get(key)
            if raw is not None:
                truncated = truncate_bars(raw, as_of_date)
                if truncated:
                    return truncated, f"PROVIDED_INDEX_BARS:{key}"
    synthesized = _synthesize_equal_weight_index(block, member_bars_map, as_of_date)
    return synthesized, "EQUAL_WEIGHT_MEMBER_PROXY"


def _track_number(track: Mapping[str, float | int | bool], key: str, default: float) -> float:
    value = track.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return float(value)


def _track_bool(track: Mapping[str, float | int | bool], key: str, default: bool) -> bool:
    value = track.get(key, default)
    return value if isinstance(value, bool) else default


def _evaluate_tracks(
    lifecycle: Mapping[str, Any],
    cohort: Mapping[str, Any],
    effective_params: EffectiveRadarParams,
) -> tuple[list[str], dict[str, dict[str, object]], float, str | None]:
    metrics_raw = lifecycle.get("metrics")
    metrics: Mapping[str, Any] = (
        cast(Mapping[str, Any], metrics_raw) if isinstance(metrics_raw, Mapping) else {}
    )
    rs5 = _float_or_none(metrics.get("rs5"))
    rs10 = _float_or_none(metrics.get("rs10"))
    rs20 = _float_or_none(metrics.get("rs20"))
    rs60 = _float_or_none(metrics.get("rs60"))
    amount_rel = _float_or_none(metrics.get("amount_rel_5_20"))
    outperform_days = _int_or_none(metrics.get("outperform_days_5d"))
    ma20_above_ma60 = _bool_or_none(metrics.get("ma20_above_ma60"))
    persistence_days = _int_or_none(metrics.get("above_ma20_streak"))
    pos_120d = _float_or_none(metrics.get("pos_120d"))
    dispersion = _float_or_none(metrics.get("ma_dispersion"))
    ret20 = _float_or_none(metrics.get("ret20"))
    active_count = _int_or_none(cohort.get("active_breakout_count")) or 0
    incubation_count = _int_or_none(cohort.get("incubation_count")) or 0
    confirmed = cohort.get("cohort_confirmed") is True

    short_track = effective_params.tracks.get("SHORT_MEDIUM_THEME", {})
    medium_track = effective_params.tracks.get("MEDIUM_TREND", {})
    long_track = effective_params.tracks.get("LONG_CYCLE_INCUBATION", {})

    short_min_rs5 = _track_number(short_track, "min_rs5", 0.03)
    short_min_outperform = int(_track_number(short_track, "min_outperform_days_5d", 3))
    short_min_amount = _track_number(short_track, "min_amount_rel_5_20", 1.35)
    short_min_active = int(_track_number(short_track, "min_cohort_active", 3))
    short_conditions = {
        "rs5_ok": rs5 is not None and rs5 >= short_min_rs5,
        "outperform_days_ok": outperform_days is not None
        and outperform_days >= short_min_outperform,
        "amount_rel_ok": amount_rel is not None and amount_rel >= short_min_amount,
        "cohort_active_ok": active_count >= short_min_active,
        "cohort_confirmed": confirmed,
    }
    short_hit = all(short_conditions.values())
    short_score = 0.0
    if short_hit:
        short_score = (
            100.0 * max(rs5 or 0.0, 0.0)
            + 20.0 * max(rs10 or 0.0, 0.0)
            + 5.0 * float(outperform_days or 0)
            + 10.0 * max((amount_rel or 1.0) - 1.0, 0.0)
            + 2.0 * min(active_count, 10)
        )

    medium_min_rs20 = _track_number(medium_track, "min_rs20", 0.05)
    medium_min_rs60 = _track_number(medium_track, "min_rs60", 0.08)
    require_ma = _track_bool(medium_track, "require_ma20_above_ma60", True)
    persistence_min = int(_track_number(medium_track, "min_persistence_days", 10))
    medium_min_active = int(_track_number(medium_track, "min_cohort_active", 3))
    medium_conditions = {
        "rs20_ok": rs20 is not None and rs20 >= medium_min_rs20,
        "rs60_ok": rs60 is not None and rs60 >= medium_min_rs60,
        "ma_alignment_ok": (ma20_above_ma60 is True) if require_ma else True,
        "persistence_ok": persistence_days is not None and persistence_days >= persistence_min,
        "cohort_active_ok": active_count >= medium_min_active,
    }
    medium_hit = all(medium_conditions.values())
    medium_score = 0.0
    if medium_hit:
        medium_score = (
            100.0 * max(rs20 or 0.0, 0.0)
            + 50.0 * max(rs60 or 0.0, 0.0)
            + 0.5 * float(min(persistence_days or 0, 60))
            + 2.0 * min(active_count, 10)
        )

    long_max_pos = _track_number(long_track, "max_pos_120d", 0.40)
    long_max_dispersion = _track_number(long_track, "max_ma_dispersion", 0.045)
    long_min_amount = _track_number(long_track, "min_amount_rel_5_20", 1.18)
    long_max_ret20 = _track_number(long_track, "max_ret20d", 0.16)
    long_min_incubation = int(_track_number(long_track, "min_cohort_incubation", 3))
    long_conditions = {
        "low_position_ok": pos_120d is not None and pos_120d <= long_max_pos,
        "ma_dispersion_ok": dispersion is not None and dispersion <= long_max_dispersion,
        "amount_rel_ok": amount_rel is not None and amount_rel >= long_min_amount,
        "ret20_cap_ok": ret20 is not None and ret20 <= long_max_ret20,
        "cohort_incubation_ok": incubation_count >= long_min_incubation,
    }
    long_hit = all(long_conditions.values())
    long_score = 0.0
    if long_hit:
        long_score = (
            100.0 * max(long_max_pos - (pos_120d or 0.0), 0.0)
            + 500.0 * max(long_max_dispersion - (dispersion or 0.0), 0.0)
            + 10.0 * max((amount_rel or 1.0) - 1.0, 0.0)
            + 3.0 * min(incubation_count, 10)
            - 10.0 * max(ret20 or 0.0, 0.0)
        )

    details: dict[str, dict[str, object]] = {
        "SHORT_MEDIUM_THEME": {
            "hit": short_hit,
            "score": _round(short_score),
            "conditions": short_conditions,
        },
        "MEDIUM_TREND": {
            "hit": medium_hit,
            "score": _round(medium_score),
            "conditions": medium_conditions,
        },
        "LONG_CYCLE_INCUBATION": {
            "hit": long_hit,
            "score": _round(long_score),
            "conditions": long_conditions,
        },
    }
    hits = [name for name in TRACK_ORDER if details[name]["hit"] is True]
    if not hits:
        return [], details, 0.0, None
    best_track = max(
        hits,
        key=lambda name: (
            float(cast(float, details[name]["score"])),
            -TRACK_ORDER.index(name),
        ),
    )
    base_score = float(cast(float, details[best_track]["score"]))
    primary_stage = str(lifecycle.get("primary_stage", "UNKNOWN"))
    stage_bonus = STAGE_SCORE_BONUS.get(primary_stage, 0.0)
    cohort_bonus = 3.0 if confirmed else 0.0
    total_score = max(0.0, base_score + stage_bonus + cohort_bonus)
    return hits, details, _round(total_score), best_track


def _role_snapshot(cohort: Mapping[str, Any]) -> dict[str, object]:
    roles_raw = cohort.get("roles")
    roles: list[dict[str, Any]] = []
    if isinstance(roles_raw, list):
        for item in roles_raw:
            if isinstance(item, Mapping):
                roles.append(cast(dict[str, Any], item))
    leader: list[dict[str, object]] = []
    mid_army: list[dict[str, object]] = []
    follower: list[dict[str, object]] = []
    laggard: list[dict[str, object]] = []
    for role in roles:
        short = {
            "code": role.get("code"),
            "name": role.get("name"),
            "role": role.get("role"),
            "role_cn": role.get("role_cn"),
        }
        role_code = role.get("role")
        if role_code == "LEADER_PIONEER":
            leader.append(short)
        elif role_code == "TREND_MID_ARMY":
            mid_army.append(short)
        elif role_code == "ELASTIC_FOLLOWER":
            follower.append(short)
        elif role_code == "LAGGARD_DRAGON3_WARN":
            laggard.append(short)
    return {
        "leader": leader[0] if leader else None,
        "mid_army": mid_army,
        "follower": follower[0] if follower else None,
        "laggard": laggard,
        "leader_intact": cohort.get("leader_intact") is True,
        "mid_army_above_ma20": cohort.get("mid_army_above_ma20") is True,
        "laggard_dropping_first": cohort.get("laggard_dropping_first") is True,
    }


def _json_safe(value: object) -> object:
    if isinstance(value, Tri):
        return value.value
    if isinstance(value, Mapping):
        return {
            str(key): _json_safe(item) for key, item in cast(Mapping[object, object], value).items()
        }
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    return value


def _evaluate_block(
    block: TdxBlock,
    as_of_date: date,
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    benchmark_bars: Sequence[DailyBar],
    block_index_bars: Mapping[str, Sequence[DailyBar]] | None,
    params: EffectiveRadarParams,
    config: Mapping[str, Any],
    branch_registry: BranchRegistry | None,
    member_names: Mapping[str, str] | None,
    prior_stages: Sequence[Sequence[str] | str] | None,
) -> dict[str, Any]:
    block_members = {
        code: member_bars_map[code] for code in block.member_codes if code in member_bars_map
    }
    cohort = evaluate_cohort_and_roles(
        block_members,
        benchmark_bars,
        as_of_date,
        params,
        member_names=member_names,
        config=config,
    )
    index_bars, index_provenance = _index_bars_for_block(
        block, block_members, block_index_bars, as_of_date
    )
    lifecycle = evaluate_mainline_lifecycle(
        index_bars,
        benchmark_bars,
        cohort,
        params,
        prior_stages=prior_stages,
        branch_registry=branch_registry,
        config=config,
    )
    track_hits, track_scores, score, primary_track = _evaluate_tracks(lifecycle, cohort, params)
    cohort_confirmed = cohort.get("cohort_confirmed") is True
    is_hit = bool(track_hits) and cohort_confirmed
    grade: str | None = None
    grade_reasons: list[str] = []
    if is_hit:
        if params.max_grade == "ROTATION_BRANCH_CANDIDATE":
            grade = "ROTATION_BRANCH_CANDIDATE"
            grade_reasons.append("市场环境治理上限锁定为轮动支线候选")
        else:
            grade = "MAINLINE_CANDIDATE"
            grade_reasons.append("三轨阈值命中且集团军共振通过")
        grade_reasons.extend(f"命中轨道:{track}" for track in track_hits)

    active_branches = lifecycle.get("active_branches", [])
    active_branch_ids = lifecycle.get("active_branch_ids", [])
    return {
        "is_hit": is_hit,
        "as_of_date": as_of_date.isoformat(),
        "block_id": block.block_id,
        "block_name": block.name,
        "name": block.name,
        "prefix": block.prefix,
        "index_code": block.index_code,
        "member_count": len(block.member_codes),
        "valid_member_count": cohort.get("valid_members", 0),
        "grade": grade,
        "grade_reasons_cn": grade_reasons,
        "track_hits": track_hits,
        "tracks_hit": track_hits,
        "primary_track": primary_track,
        "track_scores": track_scores,
        "score": score,
        "lifecycle": lifecycle,
        "active_branches": active_branches,
        "active_branch_ids": active_branch_ids,
        "cohort": cohort,
        "roles": cohort.get("roles", []),
        "role_layers": cohort.get("role_layers", {}),
        "leader_intact": cohort.get("leader_intact", False),
        "mid_army_above_ma20": cohort.get("mid_army_above_ma20", False),
        "laggard_dropping_first": cohort.get("laggard_dropping_first", False),
        "regime_adaptation": params.adaptation_receipt,
        "news_catalyst": {**NEWS_CATALYST},
        "membership_policy": MEMBERSHIP_POLICY_BACKCAST,
        "membership_is_pit": False,
        "membership_note_cn": "使用当前通达信概念成分快照回填，不能冒充历史时点成分。",
        "index_provenance": index_provenance,
        "governance": _governance(),
        "schema": SCHEMA,
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
    }


def _evaluate_all_blocks(
    as_of_date: date,
    blocks: Sequence[TdxBlock],
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    benchmark_bars: Sequence[DailyBar],
    params: EffectiveRadarParams,
    config: Mapping[str, Any],
    *,
    block_index_bars: Mapping[str, Sequence[DailyBar]] | None,
    branch_registry: BranchRegistry | None,
    member_names: Mapping[str, str] | None,
    prior_stages_by_block: Mapping[str, Sequence[Sequence[str] | str]] | None,
) -> list[dict[str, Any]]:
    prepared = _prepare_blocks(blocks, config)
    evaluations: list[dict[str, Any]] = []
    for block in prepared:
        prior = None
        if prior_stages_by_block is not None:
            prior = prior_stages_by_block.get(block.block_id)
            if prior is None:
                prior = prior_stages_by_block.get(block.name)
        evaluations.append(
            _evaluate_block(
                block,
                as_of_date,
                member_bars_map,
                benchmark_bars,
                block_index_bars,
                params,
                config,
                branch_registry,
                member_names,
                prior,
            )
        )
    return evaluations


def _apply_catalyst_pipeline(
    records: Sequence[dict[str, Any]],
    as_of_date: date,
    blocks: Sequence[TdxBlock],
    catalyst_items: Sequence[RawNewsItem | Mapping[str, Any]],
    catalyst_config: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    raw_items = parse_raw_news_items(catalyst_items)
    filtered = filter_and_map_catalysts(
        raw_items, blocks, as_of_date=as_of_date, config=catalyst_config
    )
    heat = compute_catalyst_heat(filtered, blocks, as_of_date=as_of_date, config=catalyst_config)
    return enrich_scan_with_catalysts(records, heat, config=catalyst_config)


def scan_mainlines_on_date(
    as_of_date: date,
    blocks: Sequence[TdxBlock],
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    benchmark_bars: Sequence[DailyBar],
    regime_context: MarketRegimeContext,
    *,
    block_index_bars: Mapping[str, Sequence[DailyBar]] | None = None,
    config: Mapping[str, Any] | None = None,
    branch_registry: BranchRegistry | None = None,
    member_names: Mapping[str, str] | None = None,
    prior_stages_by_block: Mapping[str, Sequence[Sequence[str] | str]] | None = None,
    catalyst_items: Sequence[RawNewsItem | Mapping[str, Any]] | None = None,
    catalyst_config: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Scan candidate blocks strictly as of ``as_of_date`` and return de-duplicated hits."""
    if regime_context.trade_date != as_of_date:
        raise ValueError("regime_context.trade_date must equal as_of_date")
    cfg = resolve_config(config)
    params = resolve_effective_params(cfg, regime_context)
    registry = branch_registry if branch_registry is not None else build_default_branch_registry()
    evaluations = _evaluate_all_blocks(
        as_of_date,
        blocks,
        member_bars_map,
        benchmark_bars,
        params,
        cfg,
        block_index_bars=block_index_bars,
        branch_registry=registry,
        member_names=member_names,
        prior_stages_by_block=prior_stages_by_block,
    )
    hits = [record for record in evaluations if record["is_hit"] is True]
    hits.sort(key=lambda record: (-float(record["score"]), str(record["block_id"])))
    if catalyst_items is not None:
        hits = _apply_catalyst_pipeline(
            hits,
            as_of_date,
            _prepare_blocks(blocks, cfg),
            catalyst_items,
            catalyst_config,
        )
    return hits


def _context_for_date(
    contexts: Mapping[date, MarketRegimeContext]
    | Sequence[MarketRegimeContext]
    | MarketRegimeContext,
    trade_date: date,
) -> MarketRegimeContext:
    if isinstance(contexts, MarketRegimeContext):
        return MarketRegimeContext(
            trade_date=trade_date,
            tradability=contexts.tradability,
            volume_light=contexts.volume_light,
            leadership_light=contexts.leadership_light,
            profit_light=contexts.profit_light,
            sentiment_stage=contexts.sentiment_stage,
            csi300_ret_1d=contexts.csi300_ret_1d,
            is_crash_day=contexts.is_crash_day,
        )
    if isinstance(contexts, Mapping):
        found = contexts.get(trade_date)
        if found is not None:
            return found
    else:
        for candidate in contexts:
            if candidate.trade_date == trade_date:
                return candidate
    return MarketRegimeContext(trade_date=trade_date)


def replay_mainline_history(
    dates: Sequence[date],
    blocks: Sequence[TdxBlock],
    member_bars_map: Mapping[str, Sequence[DailyBar]],
    benchmark_bars: Sequence[DailyBar],
    regime_contexts: Mapping[date, MarketRegimeContext]
    | Sequence[MarketRegimeContext]
    | MarketRegimeContext,
    *,
    block_index_bars: Mapping[str, Sequence[DailyBar]] | None = None,
    config: Mapping[str, Any] | None = None,
    branch_registry: BranchRegistry | None = None,
    member_names: Mapping[str, str] | None = None,
    catalyst_items: Sequence[RawNewsItem | Mapping[str, Any]] | None = None,
    catalyst_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay dates in strict ascending causality and expose stage/role/branch changes."""
    cfg = resolve_config(config)
    ordered_dates = sorted(set(dates))
    registry = branch_registry if branch_registry is not None else build_default_branch_registry()
    prepared_blocks = _prepare_blocks(blocks, cfg)
    catalyst_raw = parse_raw_news_items(catalyst_items) if catalyst_items is not None else None
    catalyst_feed_summary: dict[str, dict[str, Any]] = {}
    history_by_block: dict[str, list[tuple[str, ...]]] = {}
    tracked: set[str] = set()
    first_hits: dict[str, dict[str, object]] = {}
    timeline: list[dict[str, object]] = []
    stage_evolution: dict[str, list[dict[str, object]]] = {}
    branch_events: list[dict[str, object]] = []
    role_evolution: dict[str, list[dict[str, object]]] = {}

    for trade_date in ordered_dates:
        context = _context_for_date(regime_contexts, trade_date)
        params = resolve_effective_params(cfg, context)
        prior_map: dict[str, Sequence[Sequence[str] | str]] = {
            block_id: tuple(history) for block_id, history in history_by_block.items()
        }
        evaluations = _evaluate_all_blocks(
            trade_date,
            prepared_blocks,
            member_bars_map,
            benchmark_bars,
            params,
            cfg,
            block_index_bars=block_index_bars,
            branch_registry=registry,
            member_names=member_names,
            prior_stages_by_block=prior_map,
        )
        if catalyst_raw is not None:
            filtered = filter_and_map_catalysts(
                catalyst_raw,
                prepared_blocks,
                as_of_date=trade_date,
                config=catalyst_config,
            )
            heat = compute_catalyst_heat(
                filtered,
                prepared_blocks,
                as_of_date=trade_date,
                config=catalyst_config,
            )
            evaluations = enrich_scan_with_catalysts(evaluations, heat, config=catalyst_config)
            feed_raw = heat.get("feed_summary")
            if isinstance(feed_raw, Mapping):
                catalyst_feed_summary[trade_date.isoformat()] = dict(
                    cast(Mapping[str, Any], feed_raw)
                )
        day_hits: list[dict[str, object]] = []
        day_blocks: dict[str, object] = {}
        for record in evaluations:
            block_id = str(record["block_id"])
            is_hit = record["is_hit"] is True
            if is_hit and block_id not in tracked:
                tracked.add(block_id)
                first_hits[block_id] = {
                    "trade_date": trade_date.isoformat(),
                    "grade": record["grade"],
                    "track_hits": record["track_hits"],
                    "score": record["score"],
                }
            lifecycle_raw = record.get("lifecycle")
            lifecycle: Mapping[str, Any] = (
                cast(Mapping[str, Any], lifecycle_raw) if isinstance(lifecycle_raw, Mapping) else {}
            )
            candidates_raw = lifecycle.get("stage_candidates")
            candidates = (
                tuple(str(label) for label in candidates_raw)
                if isinstance(candidates_raw, list | tuple)
                else ()
            )
            history_by_block.setdefault(block_id, []).append(candidates)
            if len(history_by_block[block_id]) > 60:
                history_by_block[block_id] = history_by_block[block_id][-60:]

            stage_entry: dict[str, object] = {
                "trade_date": trade_date.isoformat(),
                "stage_candidates": list(candidates),
                "primary_stage": lifecycle.get("primary_stage", "UNKNOWN"),
                "stage_states": _json_safe(lifecycle.get("stage_states", {})),
            }
            stage_evolution.setdefault(block_id, []).append(stage_entry)

            cohort_raw = record.get("cohort")
            cohort: Mapping[str, Any] = (
                cast(Mapping[str, Any], cohort_raw) if isinstance(cohort_raw, Mapping) else {}
            )
            role_snapshot = _role_snapshot(cohort)
            role_evolution.setdefault(block_id, []).append(
                {"trade_date": trade_date.isoformat(), **role_snapshot}
            )

            branch_list_raw = record.get("active_branches")
            branches = (
                [dict(item) for item in branch_list_raw if isinstance(item, Mapping)]
                if isinstance(branch_list_raw, list | tuple)
                else []
            )
            if branches:
                branch_events.append(
                    {
                        "trade_date": trade_date.isoformat(),
                        "block_id": block_id,
                        "block_name": record.get("block_name"),
                        "active_branches": branches,
                    }
                )
            if is_hit:
                hit_entry: dict[str, object] = {
                    "block_id": block_id,
                    "grade": record["grade"],
                    "track_hits": record["track_hits"],
                    "score": record["score"],
                }
                if catalyst_raw is not None:
                    hit_entry["dual_resonance"] = record.get("dual_resonance") is True
                    news_raw = record.get("news_catalyst")
                    hit_entry["news_catalyst_status"] = (
                        news_raw.get("status") if isinstance(news_raw, Mapping) else None
                    )
                day_hits.append(hit_entry)
            lifecycle_public = dict(lifecycle)
            lifecycle_public["stage_states"] = _json_safe(lifecycle.get("stage_states", {}))
            block_state: dict[str, object] = {
                "is_hit": is_hit,
                "block_name": record.get("block_name"),
                "grade": record.get("grade"),
                "score": record.get("score"),
                "track_hits": record.get("track_hits"),
                "lifecycle": lifecycle_public,
                "active_branches": branches,
                "roles": role_snapshot,
                "cohort_confirmed": cohort.get("cohort_confirmed"),
                "regime_adaptation": record.get("regime_adaptation"),
            }
            if catalyst_raw is not None:
                block_state["news_catalyst"] = record.get("news_catalyst")
                block_state["dual_resonance"] = record.get("dual_resonance") is True
                block_state["dual_resonance_label_cn"] = record.get("dual_resonance_label_cn")
            day_blocks[block_id] = block_state

        timeline.append(
            {
                "trade_date": trade_date.isoformat(),
                "regime": params.regime,
                "hits": day_hits,
                "blocks": day_blocks,
            }
        )

    news_catalyst_output: dict[str, object]
    if catalyst_raw is None:
        news_catalyst_output = {**NEWS_CATALYST}
    else:
        news_catalyst_output = {
            **NEWS_CATALYST_ACTIVE,
            "per_date_feed_summary": catalyst_feed_summary,
        }
    return {
        "schema": SCHEMA,
        "status": STATUS,
        "authority": AUTHORITY,
        "investment_value": INVESTMENT_VALUE,
        "param_status": PARAM_STATUS,
        "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
        "dates": [trade_date.isoformat() for trade_date in ordered_dates],
        "first_hit_by_block": first_hits,
        "first_hit_dates": {
            block_id: record["trade_date"] for block_id, record in first_hits.items()
        },
        "timeline": timeline,
        "stage_evolution": stage_evolution,
        "branch_events": branch_events,
        "role_evolution": role_evolution,
        "news_catalyst": news_catalyst_output,
        "membership_policy": MEMBERSHIP_POLICY_BACKCAST,
        "membership_is_pit": False,
        "governance": _governance(),
    }
