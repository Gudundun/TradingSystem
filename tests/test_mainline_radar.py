"""Offline tests for the active mainline-radar core package."""

from __future__ import annotations

import copy
import struct
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from trading_system.mainline_radar import (
    BRANCH_IDS,
    CATALYST_HOOK_STATUS,
    MEMBERSHIP_POLICY_BACKCAST,
    NEWS_CATALYST,
    BranchContext,
    BranchRule,
    BranchSignal,
    DailyBar,
    MarketRegimeContext,
    TdxBlock,
    build_default_branch_registry,
    classify_market_regime,
    evaluate_cohort_and_roles,
    evaluate_mainline_lifecycle,
    filter_research_blocks,
    load_mainline_radar_config,
    parse_infoharbor_blocks,
    read_tdx_day_bars,
    replay_mainline_history,
    resolve_effective_params,
    scan_mainlines_on_date,
    validate_mainline_radar_config,
)
from trading_system.market_radar.sector_engine import STAGE_LABELS, Tri


def make_dates(n: int, start: date = date(2026, 1, 1)) -> tuple[date, ...]:
    return tuple(start + timedelta(days=index) for index in range(n))


def series_from_closes(
    closes: Sequence[float],
    *,
    start: date = date(2026, 1, 1),
    amounts: Sequence[float] | None = None,
    volumes: Sequence[float] | None = None,
    opens: Sequence[float] | None = None,
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
) -> list[DailyBar]:
    dates = make_dates(len(closes), start)
    bars: list[DailyBar] = []
    previous = closes[0]
    for idx, close in enumerate(closes):
        open_price = opens[idx] if opens is not None else (previous if idx > 0 else close)
        high_price = highs[idx] if highs is not None else max(open_price, close) * 1.005
        low_price = lows[idx] if lows is not None else min(open_price, close) * 0.995
        amount = amounts[idx] if amounts is not None else 100_000_000.0
        volume = volumes[idx] if volumes is not None else 1_000_000.0
        bars.append(
            DailyBar(
                trade_date=dates[idx],
                close=close,
                amount=amount,
                volume=volume,
                open=open_price,
                high=high_price,
                low=low_price,
            )
        )
        previous = close
    return bars


def flat_bars(
    n: int = 130,
    *,
    price: float = 100.0,
    amount: float = 100_000_000.0,
    volume: float = 1_000_000.0,
    high: float | None = None,
    low: float | None = None,
    start: date = date(2026, 1, 1),
) -> list[DailyBar]:
    return series_from_closes(
        [price] * n,
        start=start,
        amounts=[amount] * n,
        volumes=[volume] * n,
        opens=[price] * n,
        highs=[high if high is not None else price] * n,
        lows=[low if low is not None else price] * n,
    )


def neutral_regime(trade_date: date) -> MarketRegimeContext:
    return MarketRegimeContext(
        trade_date=trade_date,
        tradability="NEUTRAL",
        volume_light="YELLOW",
        leadership_light="YELLOW",
        profit_light="YELLOW",
        sentiment_stage="REPAIR",
        csi300_ret_1d=0.0,
        is_crash_day=False,
    )


def favorable_regime(trade_date: date) -> MarketRegimeContext:
    return MarketRegimeContext(
        trade_date=trade_date,
        tradability="ACTIVE",
        volume_light="GREEN",
        leadership_light="GREEN",
        profit_light="GREEN",
        sentiment_stage="FERMENT",
        csi300_ret_1d=0.01,
        is_crash_day=False,
    )


def defensive_regime(trade_date: date) -> MarketRegimeContext:
    return MarketRegimeContext(
        trade_date=trade_date,
        tradability="DEFENSIVE",
        volume_light="RED",
        leadership_light="RED",
        profit_light="RED",
        sentiment_stage="EBB",
        csi300_ret_1d=-0.025,
        is_crash_day=True,
    )


def unknown_regime(trade_date: date) -> MarketRegimeContext:
    return MarketRegimeContext(trade_date=trade_date)


def effective(regime_context: MarketRegimeContext) -> Any:
    return resolve_effective_params(load_mainline_radar_config(), regime_context)


def branch_ids(
    index_metrics: Mapping[str, float | int | bool | None],
    *,
    cohort_metrics: Mapping[str, float | int | bool | None] | None = None,
    stage_history: tuple[tuple[str, ...], ...] = (),
    regime: str = "NEUTRAL",
    trade_date: date = date(2026, 1, 1),
) -> list[str]:
    context_map = {
        "FAVORABLE": favorable_regime(trade_date),
        "NEUTRAL": neutral_regime(trade_date),
        "DEFENSIVE": defensive_regime(trade_date),
        "UNKNOWN": unknown_regime(trade_date),
    }
    params = effective(context_map[regime])
    ctx = BranchContext(
        index_metrics=index_metrics,
        cohort_metrics=cohort_metrics or {},
        stage_history=stage_history,
        effective_params=params,
    )
    return [signal.branch_id for signal in build_default_branch_registry().evaluate_all(ctx)]


def make_block(
    members: Sequence[str],
    *,
    name: str = "国产算力",
    index_code: str = "880001",
    prefix: str = "GN",
) -> TdxBlock:
    return TdxBlock(
        block_id=f"{prefix}_{name}",
        prefix=prefix,
        name=name,
        index_code=index_code,
        member_codes=tuple(members),
    )


def pack_day_bars(bars: Sequence[DailyBar]) -> bytes:
    out = bytearray()
    for bar in bars:
        day_int = bar.trade_date.year * 10000 + bar.trade_date.month * 100 + bar.trade_date.day
        open_price = bar.open if bar.open is not None else bar.close
        high_price = bar.high if bar.high is not None else bar.close
        low_price = bar.low if bar.low is not None else bar.close
        out.extend(
            struct.pack(
                "<IIIIIfII",
                day_int,
                int(round(open_price * 100)),
                int(round(high_price * 100)),
                int(round(low_price * 100)),
                int(round(bar.close * 100)),
                bar.amount,
                int(round(bar.volume)),
                0,
            )
        )
    return bytes(out)


def strong_scan_dataset() -> tuple[
    TdxBlock,
    dict[str, list[DailyBar]],
    list[DailyBar],
    list[DailyBar],
]:
    n = 130
    start = date(2026, 1, 1)
    dates = make_dates(n, start)
    closes = [100.0 if idx <= 99 else 100.0 * (1.012 ** (idx - 99)) for idx in range(n)]
    amounts = [1_000_000_000.0 if idx < 125 else 2_500_000_000.0 for idx in range(n)]
    volumes = [
        1_000_000.0 if idx < 100 else (2_000_000.0 if idx < 125 else 12_000_000.0)
        for idx in range(n)
    ]
    index_bars = series_from_closes(
        closes,
        start=start,
        amounts=amounts,
        volumes=volumes,
    )
    codes = tuple(f"00000{i}.SZ" for i in range(1, 6))
    members = {
        code: series_from_closes(
            closes,
            start=start,
            amounts=[value * 0.8 for value in amounts],
            volumes=volumes,
        )
        for code in codes
    }
    benchmark = flat_bars(n, price=100.0, start=start)
    assert index_bars[-1].trade_date == dates[-1]
    return make_block(codes), members, index_bars, benchmark


def long_scan_dataset() -> tuple[
    TdxBlock,
    dict[str, list[DailyBar]],
    list[DailyBar],
    list[DailyBar],
]:
    n = 130
    start = date(2026, 1, 1)
    dates = make_dates(n, start)
    amounts = [100_000_000.0 if idx < 125 else 150_000_000.0 for idx in range(n)]
    index_bars = series_from_closes(
        [100.0] * n,
        start=start,
        amounts=amounts,
        volumes=[1_000_000.0] * n,
        opens=[100.0] * n,
        highs=[130.0] * n,
        lows=[100.0] * n,
    )
    codes = tuple(f"30000{i}.SZ" for i in range(1, 6))
    members = {
        code: series_from_closes(
            [100.0] * n,
            start=start,
            amounts=amounts,
            volumes=[1_000_000.0] * n,
            opens=[100.0] * n,
            highs=[130.0] * n,
            lows=[100.0] * n,
        )
        for code in codes
    }
    benchmark = flat_bars(n, price=100.0, start=start)
    assert dates[-1] == index_bars[-1].trade_date
    return (
        make_block(codes, name="低位周期", index_code="880002"),
        members,
        index_bars,
        benchmark,
    )


# ---------------------------------------------------------------------------
# Configuration and regime adaptation
# ---------------------------------------------------------------------------


def test_governance_red_lines_and_validation() -> None:
    config = load_mainline_radar_config()
    assert config["schema"] == "ts.mainline_radar_rules@1.0"
    assert config["status"] == "PROPOSED"
    assert config["authority"] is False
    assert config["investment_value"] == "UNKNOWN"
    assert config["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert config["live_execution_blocked"] is True

    for key, bad_value in (
        ("status", "ACCEPTED"),
        ("authority", True),
        ("investment_value", "HIGH"),
        ("param_status", "CALIBRATED"),
        ("live_execution_blocked", False),
    ):
        broken: dict[str, Any] = copy.deepcopy(config)
        broken[key] = bad_value
        with pytest.raises(ValueError):
            validate_mainline_radar_config(broken)


def test_config_has_required_externalized_sections() -> None:
    config = load_mainline_radar_config()
    regimes = config["regime_adaptive_params"]
    tracks = config["tracks"]
    stages = config["stage_watch_conditions"]
    roles = config["role_classification"]
    filters = config["block_filters"]

    assert set(regimes) >= {"FAVORABLE", "NEUTRAL", "DEFENSIVE", "UNKNOWN"}
    assert set(tracks) == {
        "SHORT_MEDIUM_THEME",
        "MEDIUM_TREND",
        "LONG_CYCLE_INCUBATION",
    }
    assert set(stages) == set(STAGE_LABELS)
    for label in STAGE_LABELS:
        assert stages[label]["watch_conditions_cn"]
        assert stages[label]["counter_evidence_cn"]
    assert roles["proxy_note"] == "VOLUME_PRICE_PROXY_NO_L2"
    assert roles["laggard_warning_cn"] == "主升涨得慢、主跌跌得快，谨慎回避"
    assert "mid_army_min_avg_amount" in roles
    assert "laggard_lag_days" in roles
    assert "one_word_lock_threshold" in roles
    assert filters["min_members"] == 5
    assert filters["max_members"] == 450
    for noise in ("昨成交20", "融资融券", "MSCI", "富时罗素"):
        assert noise in filters["excluded_name_tokens"]


def test_regime_scales_and_unknown_fallback_receipts() -> None:
    trade_date = date(2026, 10, 20)
    favorable = effective(favorable_regime(trade_date))
    neutral = effective(neutral_regime(trade_date))
    defensive = effective(defensive_regime(trade_date))
    unknown = effective(unknown_regime(trade_date))

    assert favorable.duration_scale == 1.4
    assert favorable.drawdown_tolerance_scale == 1.2
    assert favorable.volume_expansion_scale == 0.9
    assert favorable.max_grade == "MAINLINE_CANDIDATE"
    assert neutral.duration_scale == 1.0
    assert defensive.duration_scale == 0.65
    assert defensive.drawdown_tolerance_scale == 0.8
    assert defensive.volume_expansion_scale == 1.15
    assert defensive.min_persistence_days_scale == 0.8
    assert defensive.max_grade == "ROTATION_BRANCH_CANDIDATE"
    assert unknown.fallback_from_unknown is True
    assert unknown.duration_scale == neutral.duration_scale
    assert unknown.drawdown_tolerance_scale == neutral.drawdown_tolerance_scale
    assert unknown.adaptation_receipt["regime"] == "UNKNOWN"
    assert unknown.adaptation_receipt["fallback_from_unknown"] is True


def test_resolve_effective_params_scales_duration_and_drawdown() -> None:
    trade_date = date(2026, 10, 20)
    favorable = effective(favorable_regime(trade_date))
    neutral = effective(neutral_regime(trade_date))
    defensive = effective(defensive_regime(trade_date))

    assert favorable.branch_params["high_sideways_min_days"] == 7
    assert favorable.branch_params["high_sideways_max_days"] == 17
    assert neutral.branch_params["high_sideways_min_days"] == 5
    assert neutral.branch_params["high_sideways_max_days"] == 12
    assert defensive.branch_params["high_sideways_min_days"] == 3
    assert defensive.branch_params["high_sideways_max_days"] == 8
    assert (
        favorable.lifecycle_params["ebb_min_drawdown"]
        > neutral.lifecycle_params["ebb_min_drawdown"]
    )
    assert (
        defensive.lifecycle_params["ebb_min_drawdown"]
        < neutral.lifecycle_params["ebb_min_drawdown"]
    )
    assert (
        favorable.lifecycle_params["ebb_confirm_days"]
        > neutral.lifecycle_params["ebb_confirm_days"]
    )
    assert (
        defensive.lifecycle_params["ebb_confirm_days"]
        < neutral.lifecycle_params["ebb_confirm_days"]
    )
    assert favorable.tracks["MEDIUM_TREND"]["min_persistence_days"] == 14
    assert neutral.tracks["MEDIUM_TREND"]["min_persistence_days"] == 10
    assert defensive.tracks["MEDIUM_TREND"]["min_persistence_days"] == 6
    receipt = favorable.adaptation_receipt
    assert receipt["regime"] == "FAVORABLE"
    assert receipt["duration_scale"] == 1.4
    assert receipt["drawdown_tolerance_scale"] == 1.2
    assert receipt["max_grade"] == "MAINLINE_CANDIDATE"
    changes = receipt["base_to_effective"]
    assert isinstance(changes, list) and changes
    assert any(item["parameter"].endswith("high_sideways_min_days") for item in changes)
    assert all({"base", "effective"} <= set(item) for item in changes)


def test_defensive_environment_caps_grade_and_weak_market_scale() -> None:
    params = effective(defensive_regime(date(2026, 11, 2)))
    assert params.max_grade == "ROTATION_BRANCH_CANDIDATE"
    assert params.duration_scale < 1.0
    assert params.drawdown_tolerance_scale < 1.0
    assert params.volume_expansion_scale > 1.0
    assert params.min_persistence_days_scale < 1.0


def test_classify_market_regime_four_states() -> None:
    trade_date = date(2026, 10, 20)
    assert classify_market_regime(favorable_regime(trade_date)) == "FAVORABLE"
    assert classify_market_regime(neutral_regime(trade_date)) == "NEUTRAL"
    assert classify_market_regime(defensive_regime(trade_date)) == "DEFENSIVE"
    assert classify_market_regime(unknown_regime(trade_date)) == "UNKNOWN"
    ebb = MarketRegimeContext(
        trade_date=trade_date,
        tradability="NEUTRAL",
        sentiment_stage="EBB",
        is_crash_day=False,
    )
    assert classify_market_regime(ebb) == "DEFENSIVE"


# ---------------------------------------------------------------------------
# TDX parsing and strict truncation
# ---------------------------------------------------------------------------


def test_parse_infoharbor_blocks_gb18030_and_market_suffixes() -> None:
    text = (
        "#GN_人工智能,4,880001,ignored\n"
        "0#000001,1#600000,2#830000,0#000001\n"
        "#FG_自定义,2,880003\n"
        "1#600519,0#000002\n"
    )
    blocks = parse_infoharbor_blocks(text.encode("gb18030"))
    assert len(blocks) == 2
    assert blocks[0].block_id == "GN_人工智能"
    assert blocks[0].prefix == "GN"
    assert blocks[0].name == "人工智能"
    assert blocks[0].index_code == "880001"
    assert blocks[0].member_codes == ("000001.SZ", "600000.SH", "830000.BJ")
    assert blocks[1].member_codes == ("600519.SH", "000002.SZ")


def test_filter_research_blocks_keeps_gn_optional_prefix_and_filters_noise() -> None:
    members = tuple(f"00000{i}.SZ" for i in range(1, 6))
    blocks = (
        make_block(members, name="人工智能", index_code="880010"),
        make_block(members, name="昨成交20", index_code="880011"),
        make_block(members, name="MSCI中国", index_code="880012"),
        make_block(members, name="融资融券", index_code="880013"),
        make_block(members, name="自定义行业", index_code="880014", prefix="FG"),
        make_block(members[:4], name="小型题材", index_code="880015"),
    )
    kept_default = filter_research_blocks(blocks, load_mainline_radar_config())
    assert [block.name for block in kept_default] == ["人工智能"]
    kept_with_fg = filter_research_blocks(
        blocks,
        load_mainline_radar_config(),
        extra_prefixes=("fg",),
    )
    assert [block.name for block in kept_with_fg] == ["人工智能", "自定义行业"]


def test_read_tdx_day_bars_binary_layout_and_price_divisor(tmp_path: Path) -> None:
    bars = [
        DailyBar(
            trade_date=date(2026, 1, 5),
            close=10.2,
            amount=123_456_789.0,
            volume=12_345.0,
            open=10.01,
            high=10.5,
            low=9.9,
        ),
        DailyBar(
            trade_date=date(2026, 1, 6),
            close=10.8,
            amount=98_765_432.0,
            volume=9_876.0,
            open=10.3,
            high=10.9,
            low=10.2,
        ),
    ]
    path = tmp_path / "sh600000.day"
    path.write_bytes(pack_day_bars(bars))
    loaded = read_tdx_day_bars(path)
    assert len(loaded) == 2
    assert loaded[0].trade_date == date(2026, 1, 5)
    assert loaded[0].open == 10.01
    assert loaded[0].high == 10.5
    assert loaded[0].low == 9.9
    assert loaded[0].close == 10.2
    assert loaded[0].volume == 12_345
    assert loaded[0].amount == pytest.approx(123_456_789.0, rel=1e-6)


def test_read_tdx_day_bars_strict_cutoff_and_max_bars(tmp_path: Path) -> None:
    bars = flat_bars(3, price=10.0, amount=1000.0, volume=100.0)
    path = tmp_path / "cutoff.day"
    path.write_bytes(pack_day_bars(bars))
    cutoff = read_tdx_day_bars(path, as_of_date=bars[1].trade_date)
    assert [bar.trade_date for bar in cutoff] == [
        bars[0].trade_date,
        bars[1].trade_date,
    ]
    limited = read_tdx_day_bars(
        path,
        as_of_date=bars[2].trade_date,
        max_bars=2,
    )
    assert [bar.trade_date for bar in limited] == [
        bars[1].trade_date,
        bars[2].trade_date,
    ]


def test_read_tdx_day_bars_rejects_partial_record(tmp_path: Path) -> None:
    path = tmp_path / "broken.day"
    path.write_bytes(b"\x00" * 20)
    with pytest.raises(ValueError, match="multiple of 32"):
        read_tdx_day_bars(path)


def test_membership_policy_constant_marks_backcast_not_pit() -> None:
    assert MEMBERSHIP_POLICY_BACKCAST == "TDX_CURRENT_MEMBERSHIP_SNAPSHOT_BACKCAST"


# ---------------------------------------------------------------------------
# Lifecycle and extensible non-standard branches
# ---------------------------------------------------------------------------


def test_lifecycle_reuses_canonical_stage_labels_and_tri_unknown() -> None:
    bars = flat_bars(5, price=100.0, high=101.0, low=99.0)
    benchmark = flat_bars(5, price=100.0, high=101.0, low=99.0)
    result = evaluate_mainline_lifecycle(
        bars,
        benchmark,
        {},
        effective(neutral_regime(bars[-1].trade_date)),
    )
    stage_states = result["stage_states"]
    assert isinstance(stage_states, dict)
    assert tuple(stage_states) == STAGE_LABELS
    assert all(value is Tri.UNKNOWN for value in stage_states.values())
    assert result["primary_stage"] == "UNKNOWN"
    assert result["catalyst_hook_status"] == "PHASE2_PENDING_BLANK"


def test_lifecycle_primary_stage_exposes_chinese_watch_and_counter_conditions() -> None:
    n = 130
    start = date(2026, 1, 1)
    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    for idx in range(n):
        if idx < 50:
            close = 115.0 + (idx % 5)
        elif idx < 124:
            close = 110.0 - (idx - 50) * 0.13
        else:
            close = 100.0 + (idx - 124) * 1.2
        if idx == 129:
            close = 106.0
        closes.append(close)
        highs.append(close * 1.015)
        lows.append(close * 0.985)
    amounts = [1_000_000_000.0] * n
    for idx in range(125, 130):
        amounts[idx] = 2_000_000_000.0
    bars = series_from_closes(closes, start=start, amounts=amounts, volumes=[1_000_000.0] * n)
    benchmark = series_from_closes(
        [100.0 * (1.0002**idx) for idx in range(n)],
        start=start,
    )
    cohort = {
        "active_breakout_count": 4,
        "above_ma20_share": 0.2,
        "diffusion_5d": -0.1,
        "cohort_confirmed": False,
        "incubation_count": 0,
        "limit_up_like_count": 1,
    }
    result = evaluate_mainline_lifecycle(
        bars,
        benchmark,
        cohort,
        effective(neutral_regime(bars[-1].trade_date)),
    )
    assert result["primary_stage"] == "启动"
    candidates = cast(list[str], result["stage_candidates"])
    assert "启动" in candidates
    config = load_mainline_radar_config()
    expected = config["stage_watch_conditions"]["启动"]
    assert result["watch_conditions_cn"] == expected["watch_conditions_cn"]
    assert result["counter_evidence_cn"] == expected["counter_evidence_cn"]
    assert result["watch_conditions_cn"]
    assert result["counter_evidence_cn"]


def test_lifecycle_allows_overlapping_stages_and_can_jump() -> None:
    n = 130
    start = date(2026, 1, 1)
    closes: list[float] = []
    for idx in range(n):
        if idx < 60:
            close = 80.0 * (1.009**idx)
        elif idx < 90:
            close = 135.0 * (1.008 ** (idx - 60))
        elif idx < 119:
            close = 170.0 - (idx - 90) * 0.5
        else:
            path = (
                160.0,
                155.0,
                150.0,
                145.0,
                142.0,
                140.0,
                136.0,
                140.0,
                144.0,
                148.0,
                152.0,
            )
            close = path[idx - 119]
        closes.append(close)
    volumes = [1_000_000.0] * n
    volumes[129] = 2_500_000.0
    bars = series_from_closes(closes, start=start, volumes=volumes)
    benchmark = flat_bars(n, price=100.0, start=start)
    cohort = {
        "active_breakout_count": 4,
        "above_ma20_share": 0.8,
        "diffusion_5d": 0.1,
        "cohort_confirmed": True,
        "incubation_count": 0,
        "limit_up_like_count": 1,
    }
    result = evaluate_mainline_lifecycle(
        bars,
        benchmark,
        cohort,
        effective(neutral_regime(bars[-1].trade_date)),
        prior_stages=(("高潮",),),
    )
    stage_states = cast(dict[str, Tri], result["stage_states"])
    assert stage_states["分歧"] is Tri.TRUE
    assert stage_states["修复二波"] is Tri.TRUE
    candidates = cast(list[str], result["stage_candidates"])
    assert "分歧" in candidates
    assert "修复二波" in candidates


def test_direct_gap_skip_incubation_branch() -> None:
    ids = branch_ids(
        {
            "gap_open": 0.05,
            "ret1d": 0.06,
            "volume_ratio_1_5": 2.0,
            "close": 110.0,
            "ma20": 100.0,
        }
    )
    assert "DIRECT_GAP_SKIP_INCUBATION" in ids


def test_false_start_abort_branch() -> None:
    ids = branch_ids(
        {
            "close": 90.0,
            "ma20": 100.0,
            "launch_origin_price": 95.0,
            "drawdown_from_20d_high": 0.10,
            "ret1d": -0.05,
        },
        cohort_metrics={
            "active_breakout_count": 1,
            "diffusion_5d": -0.1,
        },
        stage_history=(("启动",),),
    )
    assert "FALSE_START_ABORT" in ids


def test_high_sideways_relay_respects_duration_scale() -> None:
    history = (("高潮",), (), (), (), ())
    metrics = {
        "close": 100.0,
        "ma20": 98.0,
        "drawdown_from_20d_high": 0.05,
        "amount_rel_5_20": 1.1,
    }
    favorable_ids = branch_ids(metrics, stage_history=history, regime="FAVORABLE")
    defensive_ids = branch_ids(metrics, stage_history=history, regime="DEFENSIVE")
    assert "HIGH_SIDEWAYS_RELAY" not in favorable_ids
    assert "HIGH_SIDEWAYS_RELAY" in defensive_ids


def test_one_day_fan_spike_branch() -> None:
    ids = branch_ids(
        {
            "days_since_spike": 1,
            "spike_volume_ratio": 0.5,
            "post_spike_return": -0.05,
        },
        cohort_metrics={"diffusion_5d": -0.1},
    )
    assert "ONE_DAY_FAN_SPIKE" in ids


def test_wave2_revival_candidate_branch() -> None:
    ids = branch_ids(
        {
            "close": 102.0,
            "ma20": 100.0,
            "volume_ratio_1_5": 1.5,
            "rs5": 0.04,
            "above_ma20_streak": 1,
            "reclaim_ma20": True,
        },
        stage_history=(("退潮",), (), (), ()),
    )
    assert "WAVE2_REVIVAL_CANDIDATE" in ids


class _AlwaysWatchRule:
    branch_id = "CUSTOM_PLUGIN"

    def evaluate(self, ctx: BranchContext) -> BranchSignal:
        value = ctx.index_metrics.get("close")
        return BranchSignal(
            branch_id=self.branch_id,
            branch_cn="自定义插件分支",
            severity="INFO",
            watch_action_cn="继续观察自定义条件",
            evidence_cn=f"close={value}",
        )


def test_custom_branch_rule_register_preserves_all_branch_signals() -> None:
    registry = build_default_branch_registry()
    custom: BranchRule = _AlwaysWatchRule()
    registry.register(custom)
    params = effective(neutral_regime(date(2026, 1, 1)))
    ctx = BranchContext(
        index_metrics={
            "gap_open": 0.05,
            "ret1d": 0.06,
            "volume_ratio_1_5": 2.0,
            "close": 110.0,
            "ma20": 100.0,
        },
        cohort_metrics={},
        stage_history=(),
        effective_params=params,
    )
    signals = registry.evaluate_all(ctx)
    ids = [signal.branch_id for signal in signals]
    assert ids.index("DIRECT_GAP_SKIP_INCUBATION") < ids.index("CUSTOM_PLUGIN")
    assert set(BRANCH_IDS) >= {
        "DIRECT_GAP_SKIP_INCUBATION",
        "FALSE_START_ABORT",
        "HIGH_SIDEWAYS_RELAY",
        "ONE_DAY_FAN_SPIKE",
        "WAVE2_REVIVAL_CANDIDATE",
    }
    assert CATALYST_HOOK_STATUS == "PHASE2_PENDING_BLANK"


# ---------------------------------------------------------------------------
# Cohort resonance and volume-price role proxies
# ---------------------------------------------------------------------------


def role_dataset() -> tuple[
    TdxBlock,
    dict[str, list[DailyBar]],
    list[DailyBar],
    tuple[date, ...],
    dict[str, str],
]:
    n = 130
    start = date(2026, 1, 1)
    dates = make_dates(n, start)

    leader_closes = [100.0] * n
    for idx in range(112, 129):
        leader_closes[idx] = 100.0 * (1.02 ** (idx - 111))
    leader_closes[129] = leader_closes[128] * 1.10
    leader_highs = [close * 1.005 for close in leader_closes]
    leader_lows = [close * 0.995 for close in leader_closes]
    leader_opens = [close for close in leader_closes]
    leader_highs[129] = leader_closes[129]
    leader_lows[129] = leader_closes[129]
    leader_opens[129] = leader_closes[129]
    leader_volumes = [1_000_000.0 if idx < 112 else 3_500_000.0 for idx in range(n)]

    mid_closes = [100.0] * n
    for idx in range(100, 130):
        mid_closes[idx] = 100.0 * (1.006 ** (idx - 99))
    mid_closes[128] = mid_closes[127] * 1.075
    mid_closes[129] = mid_closes[128] * 1.006

    follower_closes = [100.0] * n
    follower_closes[125] = 101.0
    follower_closes[126] = 109.1
    follower_closes[127] = 111.3
    follower_closes[128] = 113.5
    follower_closes[129] = 115.8

    laggard_closes = [100.0] * n
    for idx in range(111, 129):
        laggard_closes[idx] = max(82.0, 100.0 * (0.992 ** (idx - 110)))
    laggard_closes[129] = laggard_closes[128] * 0.94

    codes = ("000101.SZ", "600101.SH", "300101.SZ", "000102.SZ", "600102.SH")
    member_series: dict[str, list[DailyBar]] = {
        codes[0]: series_from_closes(
            leader_closes,
            start=start,
            amounts=[200_000_000.0] * n,
            volumes=leader_volumes,
            opens=leader_opens,
            highs=leader_highs,
            lows=leader_lows,
        ),
        codes[1]: series_from_closes(
            mid_closes,
            start=start,
            amounts=[800_000_000.0] * n,
            volumes=[2_000_000.0] * n,
        ),
        codes[2]: series_from_closes(
            follower_closes,
            start=start,
            amounts=[200_000_000.0] * n,
            volumes=[2_000_000.0] * n,
        ),
        codes[3]: series_from_closes(
            laggard_closes,
            start=start,
            amounts=[100_000_000.0] * n,
            volumes=[1_000_000.0] * n,
        ),
        codes[4]: flat_bars(n, price=100.0, high=101.0, low=99.0, start=start),
    }
    benchmark = flat_bars(n, price=100.0, high=101.0, low=99.0, start=start)
    names = {
        codes[0]: "龙一先锋",
        codes[1]: "趋势中军",
        codes[2]: "弹性跟风",
        codes[3]: "后排弱股",
        codes[4]: "跟随填充",
    }
    return make_block(codes), member_series, benchmark, dates, names


def test_cohort_metrics_and_strict_cutoff() -> None:
    block, members, benchmark, dates, names = role_dataset()
    params = effective(neutral_regime(dates[-1]))
    full = evaluate_cohort_and_roles(
        members,
        benchmark,
        dates[-1],
        params,
        member_names=names,
    )
    assert full["valid_members"] == 5
    assert cast(int, full["active_breakout_count"]) >= 3
    assert cast(int, full["limit_up_like_count"]) >= 1
    assert cast(int, full["one_word_lock_count"]) >= 1
    assert full["above_ma20_share"] == pytest.approx(0.8)
    assert "diffusion_5d" in full
    assert full["cohort_confirmed"] is True

    cutoff_date = dates[128]
    full_at_cutoff = evaluate_cohort_and_roles(
        members,
        benchmark,
        cutoff_date,
        effective(neutral_regime(cutoff_date)),
        member_names=names,
    )
    truncated_map = {
        code: [bar for bar in bars if bar.trade_date <= cutoff_date]
        for code, bars in members.items()
    }
    truncated = evaluate_cohort_and_roles(
        truncated_map,
        [bar for bar in benchmark if bar.trade_date <= cutoff_date],
        cutoff_date,
        effective(neutral_regime(cutoff_date)),
        member_names=names,
    )
    assert full_at_cutoff == truncated
    assert block.member_codes == tuple(members)


def test_single_stock_monster_rejected_by_cohort_confirmation() -> None:
    block, strong_members, index_bars, benchmark = strong_scan_dataset()
    dates = make_dates(130)
    as_of = dates[-1]
    monster = strong_members[block.member_codes[0]]
    flat = flat_bars(130, price=100.0, high=101.0, low=99.0)
    member_map: dict[str, list[DailyBar]] = {block.member_codes[0]: monster}
    for code in block.member_codes[1:]:
        member_map[code] = flat
    cohort = evaluate_cohort_and_roles(
        member_map,
        benchmark,
        as_of,
        effective(neutral_regime(as_of)),
    )
    assert cohort["active_breakout_count"] == 1
    assert cohort["cohort_confirmed"] is False
    hits = scan_mainlines_on_date(
        as_of,
        [block],
        member_map,
        benchmark,
        neutral_regime(as_of),
        block_index_bars={block.index_code: index_bars},
    )
    assert hits == []


def test_role_classification_layers_and_proxy_note() -> None:
    block, members, benchmark, dates, names = role_dataset()
    cohort = evaluate_cohort_and_roles(
        members,
        benchmark,
        dates[-1],
        effective(neutral_regime(dates[-1])),
        member_names=names,
    )
    roles = cohort["roles"]
    assert isinstance(roles, list)
    assert len(roles) == 5
    assert all(role["role_status"] == "PROPOSED" for role in roles)
    assert all(role["proxy_note"] == "VOLUME_PRICE_PROXY_NO_L2" for role in roles)
    role_layers = cohort["role_layers"]
    assert isinstance(role_layers, dict)
    assert len(role_layers["LEADER_PIONEER"]) == 1
    assert len(role_layers["TREND_MID_ARMY"]) >= 1
    assert len(role_layers["ELASTIC_FOLLOWER"]) == 1
    assert len(role_layers["LAGGARD_DRAGON3_WARN"]) >= 1
    assert cohort["leader_intact"] is True
    assert cohort["mid_army_above_ma20"] is True
    assert cohort["laggard_dropping_first"] is True
    assert block.member_codes[0] in role_layers["LEADER_PIONEER"]


def test_one_word_lock_warning_and_laggard_drop_first() -> None:
    _block, members, benchmark, dates, names = role_dataset()
    cohort = evaluate_cohort_and_roles(
        members,
        benchmark,
        dates[-1],
        effective(neutral_regime(dates[-1])),
        member_names=names,
    )
    roles = cohort["roles"]
    assert isinstance(roles, list)
    leader = next(role for role in roles if role["role"] == "LEADER_PIONEER")
    assert "ONE_WORD_LOCK_WARNING" in leader["warning_labels"]
    laggards = [role for role in roles if role["role"] == "LAGGARD_DRAGON3_WARN"]
    assert laggards
    assert any(role["warning_cn"] == "主升涨得慢、主跌跌得快，谨慎回避" for role in laggards)
    assert cohort["laggard_dropping_first"] is True


def test_incubation_cohort_confirms_long_cycle_track() -> None:
    block, members, index_bars, benchmark = long_scan_dataset()
    as_of = index_bars[-1].trade_date
    params = effective(neutral_regime(as_of))
    cohort = evaluate_cohort_and_roles(
        members,
        benchmark,
        as_of,
        params,
    )
    assert cohort["incubation_count"] == 5
    assert cohort["cohort_confirmed"] is True
    hits = scan_mainlines_on_date(
        as_of,
        [block],
        members,
        benchmark,
        neutral_regime(as_of),
        block_index_bars={block.index_code: index_bars},
    )
    assert len(hits) == 1
    assert hits[0]["track_hits"] == ["LONG_CYCLE_INCUBATION"]
    assert hits[0]["grade"] == "MAINLINE_CANDIDATE"


# ---------------------------------------------------------------------------
# Scanner, prefix invariance, and replay
# ---------------------------------------------------------------------------


def test_scan_three_tracks_merge_dedup_and_complete_record() -> None:
    strong_block, strong_members, strong_index, benchmark = strong_scan_dataset()
    long_block, long_members, long_index, _ = long_scan_dataset()
    as_of = strong_index[-1].trade_date
    all_members = {**strong_members, **long_members}
    hits = scan_mainlines_on_date(
        as_of,
        [strong_block, strong_block, long_block],
        all_members,
        benchmark,
        neutral_regime(as_of),
        block_index_bars={
            strong_block.index_code: strong_index,
            long_block.index_code: long_index,
        },
    )
    assert len(hits) == 2
    by_name = {hit["name"]: hit for hit in hits}
    strong = by_name["国产算力"]
    long_hit = by_name["低位周期"]
    assert strong["track_hits"] == ["SHORT_MEDIUM_THEME", "MEDIUM_TREND"]
    assert long_hit["track_hits"] == ["LONG_CYCLE_INCUBATION"]
    assert set(strong["track_scores"]) == {
        "SHORT_MEDIUM_THEME",
        "MEDIUM_TREND",
        "LONG_CYCLE_INCUBATION",
    }
    for hit in hits:
        assert hit["grade"] in {"MAINLINE_CANDIDATE", "ROTATION_BRANCH_CANDIDATE"}
        assert hit["lifecycle"]["stage_states"]
        assert "active_branches" in hit
        assert hit["cohort"]["roles"]
        assert hit["role_layers"]
        assert hit["regime_adaptation"]["regime"] == "NEUTRAL"
        assert hit["membership_policy"] == MEMBERSHIP_POLICY_BACKCAST
        assert hit["membership_is_pit"] is False
        assert hit["governance"]["authority"] is False
        assert hit["governance"]["investment_value"] == "UNKNOWN"
        assert hit["governance"]["live_execution_blocked"] is True
        assert hit["news_catalyst"] == {
            "status": "PHASE2_PENDING_BLANK",
            "verified": False,
            "note_cn": "二期接入公开快讯与公告过滤器；非公开消息留人工补录",
        }
        assert hit["lifecycle"]["catalyst_hook_status"] == "PHASE2_PENDING_BLANK"


def test_scan_weak_regime_caps_grade_and_phase2_news_blank() -> None:
    block, members, index_bars, benchmark = strong_scan_dataset()
    as_of = index_bars[-1].trade_date
    hits = scan_mainlines_on_date(
        as_of,
        [block],
        members,
        benchmark,
        defensive_regime(as_of),
        block_index_bars={block.index_code: index_bars},
    )
    assert len(hits) == 1
    hit = hits[0]
    assert hit["grade"] == "ROTATION_BRANCH_CANDIDATE"
    assert hit["regime_adaptation"]["max_grade"] == "ROTATION_BRANCH_CANDIDATE"
    assert any("轮动支线" in reason for reason in hit["grade_reasons_cn"])
    assert hit["news_catalyst"]["status"] == "PHASE2_PENDING_BLANK"
    assert hit["news_catalyst"]["verified"] is False
    assert NEWS_CATALYST["note_cn"] == "二期接入公开快讯与公告过滤器；非公开消息留人工补录"


def test_scan_prefix_invariance_full_vs_truncated() -> None:
    block, members, index_bars, benchmark = strong_scan_dataset()
    cutoff = index_bars[125].trade_date
    truncated_members = {
        code: [bar for bar in bars if bar.trade_date <= cutoff] for code, bars in members.items()
    }
    truncated_index = [bar for bar in index_bars if bar.trade_date <= cutoff]
    truncated_benchmark = [bar for bar in benchmark if bar.trade_date <= cutoff]
    full_result = scan_mainlines_on_date(
        cutoff,
        [block],
        members,
        benchmark,
        neutral_regime(cutoff),
        block_index_bars={block.index_code: index_bars},
    )
    truncated_result = scan_mainlines_on_date(
        cutoff,
        [block],
        truncated_members,
        truncated_benchmark,
        neutral_regime(cutoff),
        block_index_bars={block.index_code: truncated_index},
    )
    assert full_result == truncated_result
    assert len(full_result) == 1


def test_scan_sorts_scores_and_uses_membership_backcast() -> None:
    strong_block, strong_members, strong_index, benchmark = strong_scan_dataset()
    long_block, long_members, long_index, _ = long_scan_dataset()
    as_of = strong_index[-1].trade_date
    hits = scan_mainlines_on_date(
        as_of,
        [long_block, strong_block],
        {**strong_members, **long_members},
        benchmark,
        neutral_regime(as_of),
        block_index_bars={
            strong_block.index_code: strong_index,
            long_block.index_code: long_index,
        },
    )
    assert len(hits) == 2
    assert hits[0]["score"] >= hits[1]["score"]
    assert hits[0]["membership_policy"] == MEMBERSHIP_POLICY_BACKCAST
    assert all(hit["membership_is_pit"] is False for hit in hits)


def replay_dataset() -> tuple[
    TdxBlock,
    dict[str, list[DailyBar]],
    list[DailyBar],
    list[DailyBar],
    tuple[date, ...],
    dict[date, MarketRegimeContext],
]:
    n = 200
    start = date(2026, 3, 1)
    dates = make_dates(n, start)
    closes = [100.0] * n
    opens = [100.0] * n
    highs = [101.0] * n
    lows = [99.0] * n
    amounts = [100_000_000.0] * n
    volumes = [1_000_000.0] * n

    highs[25] = 130.0
    lows[25] = 100.0
    highs[35] = 101.0
    lows[35] = 80.0
    for idx in (121, 122):
        amounts[idx] = 200_000_000.0
        volumes[idx] = 2_000_000.0
    closes[123] = 106.0
    opens[123] = 101.0
    highs[123] = 107.0
    lows[123] = 100.0
    amounts[123] = 200_000_000.0
    volumes[123] = 5_000_000.0
    for idx in range(124, 133):
        closes[idx] = closes[idx - 1] * 1.018
        opens[idx] = closes[idx - 1]
        highs[idx] = closes[idx] * 1.005
        lows[idx] = closes[idx] * 0.995
        amounts[idx] = 600_000_000.0
        volumes[idx] = 5_000_000.0
    closes[133] = closes[132] * 0.955
    opens[133] = closes[132]
    highs[133] = closes[132] * 1.005
    lows[133] = closes[133] * 0.995
    amounts[133] = 200_000_000.0
    volumes[133] = 2_000_000.0
    for idx in range(134, 144):
        closes[idx] = closes[idx - 1] * 0.978
        opens[idx] = closes[idx - 1]
        highs[idx] = closes[idx - 1] * 1.005
        lows[idx] = closes[idx] * 0.995
        amounts[idx] = 150_000_000.0
        volumes[idx] = 1_500_000.0
    for idx in range(144, n):
        closes[idx] = closes[143]
        opens[idx] = closes[idx]
        highs[idx] = closes[idx] * 1.005
        lows[idx] = closes[idx] * 0.995

    index_bars = []
    for idx in range(n):
        index_bars.append(
            DailyBar(
                trade_date=dates[idx],
                close=closes[idx],
                amount=amounts[idx],
                volume=volumes[idx],
                open=opens[idx],
                high=highs[idx],
                low=lows[idx],
            )
        )
    codes = tuple(f"68800{i}.SH" for i in range(1, 6))
    members: dict[str, list[DailyBar]] = {}
    for code in codes:
        member_bars: list[DailyBar] = []
        for idx, base_bar in enumerate(index_bars):
            close_value = base_bar.close
            open_value = base_bar.open if base_bar.open is not None else base_bar.close
            high_value = base_bar.high if base_bar.high is not None else base_bar.close
            low_value = base_bar.low if base_bar.low is not None else base_bar.close
            if idx == 132 and code in {codes[0], codes[1]}:
                previous = member_bars[-1].close
                close_value = previous * 1.10
                open_value = previous * 1.02
                high_value = close_value
                low_value = previous * 1.01
            member_bars.append(
                DailyBar(
                    trade_date=base_bar.trade_date,
                    close=close_value,
                    amount=base_bar.amount,
                    volume=base_bar.volume,
                    open=open_value,
                    high=high_value,
                    low=low_value,
                )
            )
        members[code] = member_bars
    benchmark = series_from_closes(
        [100.0 * (1.001**idx) for idx in range(n)],
        start=start,
    )
    replay_dates = dates[117:144]
    contexts = {trade_date: neutral_regime(trade_date) for trade_date in replay_dates}
    return (
        make_block(codes, name="国产算力回放", index_code="880099"),
        members,
        index_bars,
        benchmark,
        replay_dates,
        contexts,
    )


def test_replay_mainline_history_end_to_end_evolution() -> None:
    block, members, index_bars, benchmark, replay_dates, contexts = replay_dataset()
    replay = replay_mainline_history(
        replay_dates,
        [block],
        members,
        benchmark,
        contexts,
        block_index_bars={block.index_code: index_bars},
    )
    block_id = block.block_id
    assert block_id in replay["first_hit_dates"]
    assert len(replay["timeline"]) == len(replay_dates)
    assert replay["news_catalyst"]["status"] == "PHASE2_PENDING_BLANK"
    assert replay["membership_policy"] == MEMBERSHIP_POLICY_BACKCAST

    evolution = replay["stage_evolution"][block_id]
    first_occurrence: dict[str, int] = {}
    for label in ("酝酿", "启动", "扩散与主升", "高潮", "分歧", "退潮"):
        positions = [
            idx for idx, entry in enumerate(evolution) if label in entry["stage_candidates"]
        ]
        assert positions, f"missing stage {label}"
        first_occurrence[label] = positions[0]
    assert first_occurrence["酝酿"] < first_occurrence["启动"]
    assert first_occurrence["启动"] < first_occurrence["扩散与主升"]
    assert first_occurrence["扩散与主升"] <= first_occurrence["高潮"]
    assert first_occurrence["高潮"] <= first_occurrence["分歧"]
    assert first_occurrence["分歧"] < first_occurrence["退潮"]

    hit_dates = [
        entry["trade_date"]
        for entry in replay["timeline"]
        if any(hit["block_id"] == block_id for hit in entry["hits"])
    ]
    assert hit_dates
    assert replay["first_hit_dates"][block_id] == hit_dates[0]
    assert all(
        "active_branches" in block_state
        for entry in replay["timeline"]
        for block_state in entry["blocks"].values()
    )


def test_replay_exposes_branch_events_and_role_changes() -> None:
    block, members, index_bars, benchmark, replay_dates, contexts = replay_dataset()
    replay = replay_mainline_history(
        replay_dates,
        [block],
        members,
        benchmark,
        contexts,
        block_index_bars={block.index_code: index_bars},
    )
    block_id = block.block_id
    assert isinstance(replay["branch_events"], list)
    role_history = replay["role_evolution"][block_id]
    assert role_history
    assert any(entry["leader"] is not None for entry in role_history)
    assert any(entry["mid_army"] for entry in role_history)
    assert any(entry["laggard"] for entry in role_history)
    for entry in role_history:
        assert {
            "leader",
            "mid_army",
            "follower",
            "laggard",
            "leader_intact",
            "mid_army_above_ma20",
            "laggard_dropping_first",
        } <= set(entry)
    first_day_blocks = replay["timeline"][0]["blocks"]
    assert block_id in first_day_blocks
