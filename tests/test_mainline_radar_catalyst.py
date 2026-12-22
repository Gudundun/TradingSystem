"""Offline tests for Phase 2 public-catalyst filter, mapping, spike and dual resonance."""

from __future__ import annotations

import copy
from datetime import date, timedelta
from typing import Any

import pytest

from tests.test_mainline_radar import (
    long_scan_dataset,
    make_block,
    neutral_regime,
    replay_dataset,
    strong_scan_dataset,
)
from trading_system.mainline_radar import (
    DUAL_RESONANCE_LABEL_CN,
    NEWS_CATALYST,
    NEWS_CATALYST_ACTIVE,
    NO_CATALYST_NOTE_CN,
    RawNewsItem,
    TdxBlock,
    compute_catalyst_heat,
    enrich_scan_with_catalysts,
    filter_and_map_catalysts,
    load_catalyst_rules,
    parse_raw_news_items,
    replay_mainline_history,
    scan_mainlines_on_date,
    validate_catalyst_rules,
)
from trading_system.mainline_radar.catalyst_filter import (
    CATALYST_VERIFICATION_MANUAL,
    CATALYST_VERIFICATION_OFFICIAL,
    CATALYST_VERIFICATION_PUBLIC,
    STATUS_MANUAL_AND_PUBLIC,
    STATUS_NO_MATCH,
    STATUS_PUBLIC_MATCHED,
)


def make_blocks() -> tuple[TdxBlock, ...]:
    return (
        make_block(("000001.SZ", "000002.SZ", "000003.SZ"), name="国产算力", index_code="880001"),
        make_block(("300001.SZ", "300002.SZ", "300003.SZ"), name="人形机器人", index_code="880002"),
        make_block(("600001.SH", "600002.SH", "600003.SH"), name="CPO概念", index_code="880003"),
        make_block(("688001.SH", "688002.SH", "688003.SH"), name="半导体", index_code="880004"),
        make_block(("830001.BJ", "830002.BJ", "830003.BJ"), name="储能", index_code="880005"),
        make_block(("002001.SZ", "002002.SZ", "002003.SZ"), name="固态电池", index_code="880006"),
    )


def make_item(
    item_id: str,
    published_at: str,
    title: str,
    *,
    body: str = "",
    source: str = "public_feed",
    url: str = "",
    related_codes: tuple[str, ...] = (),
    is_manual_note: bool = False,
    manual_block_names: tuple[str, ...] = (),
) -> RawNewsItem:
    return RawNewsItem(
        item_id=item_id,
        published_at=published_at,
        title=title,
        body=body,
        source=source,
        url=url,
        related_codes=related_codes,
        is_manual_note=is_manual_note,
        manual_block_names=manual_block_names,
    )


def items_by_id(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item["item_id"]): item for item in result["items"]}


# ---------------------------------------------------------------------------
# Config and governance
# ---------------------------------------------------------------------------


def test_catalyst_config_governance_red_lines_and_validation() -> None:
    config = load_catalyst_rules()
    assert config["schema"] == "ts.mainline_catalyst_rules@1.0"
    assert config["status"] == "PROPOSED"
    assert config["authority"] is False
    assert config["investment_value"] == "UNKNOWN"
    assert config["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
    assert config["live_execution_blocked"] is True
    assert config["spike_thresholds"] == {
        "recent_window_days": 3,
        "baseline_window_days": 20,
        "min_recent_catalysts": 2,
        "spike_ratio_min": 2.0,
        "dual_resonance_bonus": 15.0,
    }
    types = config["catalyst_types"]
    assert set(types) == {
        "POLICY_OFFICIAL",
        "ORDER_CAPEX",
        "PRICE_SUPPLY",
        "TECH_BREAKTHROUGH",
        "OVERSEAS_MAPPING",
        "MANUAL_CLUE",
    }
    assert types["POLICY_OFFICIAL"]["weight"] == 1.4
    assert types["ORDER_CAPEX"]["weight"] == 1.3
    assert types["PRICE_SUPPLY"]["weight"] == 1.3
    assert types["TECH_BREAKTHROUGH"]["weight"] == 1.2
    assert types["OVERSEAS_MAPPING"]["weight"] == 1.2
    assert types["MANUAL_CLUE"]["weight"] == 1.5

    for key, bad_value in (
        ("schema", "ts.mainline_catalyst_rules@2.0"),
        ("status", "ACCEPTED"),
        ("authority", True),
        ("investment_value", "HIGH"),
        ("param_status", "CALIBRATED"),
        ("live_execution_blocked", False),
    ):
        broken: dict[str, Any] = copy.deepcopy(config)
        broken[key] = bad_value
        with pytest.raises(ValueError):
            validate_catalyst_rules(broken)

    broken_bonus: dict[str, Any] = copy.deepcopy(config)
    broken_bonus["spike_thresholds"]["dual_resonance_bonus"] = -1.0
    with pytest.raises(ValueError):
        validate_catalyst_rules(broken_bonus)

    broken_window: dict[str, Any] = copy.deepcopy(config)
    broken_window["spike_thresholds"]["baseline_window_days"] = 1
    with pytest.raises(ValueError):
        validate_catalyst_rules(broken_window)


def test_catalyst_config_keywords_and_concept_synonyms_coverage() -> None:
    config = load_catalyst_rules()
    fluff = set(config["fluff_exclusion_keywords"])
    assert {
        "异动拉升",
        "触及涨停",
        "涨停复盘",
        "龙虎榜",
        "主力资金净流入",
        "板块领涨",
        "收评",
        "封板",
    } <= fluff
    override = set(config["fluff_override_keywords"])
    assert {
        "国务院",
        "部委",
        "中标",
        "签署",
        "订单",
        "涨价",
        "发布",
        "量产",
        "英伟达",
        "特斯拉",
    } <= override
    synonyms = config["concept_synonyms"]
    for concept in (
        "国产算力",
        "人形机器人",
        "CPO概念",
        "半导体",
        "商业航天",
        "固态电池",
        "跨境支付",
        "创新药",
        "低空经济",
        "储能",
        "电网设备",
        "人工智能",
        "黄金概念",
    ):
        assert concept in synonyms
    assert "算力租赁" in synonyms["国产算力"]
    assert "减速器" in synonyms["人形机器人"]
    assert "光模块" in synonyms["CPO概念"]
    assert "光刻机" in synonyms["半导体"]
    assert "HBM" in synonyms["半导体"]
    assert "稳定币" in synonyms["跨境支付"]
    assert "DeepSeek" in synonyms["人工智能"]


# ---------------------------------------------------------------------------
# De-fluffing, classification and mapping
# ---------------------------------------------------------------------------


def test_fluff_filter_removes_play_by_play_market_recaps() -> None:
    blocks = make_blocks()
    raw = [
        make_item("f1", "2026-10-20", "国产算力板块异动拉升，龙头触及涨停"),
        make_item("f2", "2026-10-20", "A股收评：CPO概念领涨，主力资金净流入"),
        make_item("f3", "2026-10-20", "涨停复盘：人形机器人封板潮，涨幅居前"),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=date(2026, 10, 20))
    assert result["schema"] == "ts.mainline_catalyst_rules@1.0"
    assert result["authority"] is False
    assert result["live_execution_blocked"] is True
    assert result["fluff_filtered_count"] == 3
    assert result["valid_catalyst_count"] == 0
    assert result["items"] == []
    assert len(result["fluff_items"]) == 3
    assert "异动拉升" in result["fluff_items"][0]["matched_fluff_keywords"]
    assert result["mapped_blocks_count"] == 0


def test_fluff_override_keeps_strong_catalyst_with_mixed_flag() -> None:
    blocks = make_blocks()
    raw = [
        make_item("o1", "2026-10-20", "工信部发布新型储能实施方案，储能板块异动拉升"),
        make_item("o2", "2026-10-19", "某公司签署50亿元大额订单，股价直线拉升"),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=date(2026, 10, 20))
    assert result["fluff_filtered_count"] == 0
    assert result["valid_catalyst_count"] == 2
    by_id = items_by_id(result)
    assert by_id["o1"]["mixed_fluff_override"] is True
    assert by_id["o1"]["catalyst_type"] == "POLICY_OFFICIAL"
    assert "GN_储能" in by_id["o1"]["mapped_block_ids"]
    assert by_id["o2"]["mixed_fluff_override"] is True
    assert by_id["o2"]["catalyst_type"] == "ORDER_CAPEX"


def test_manual_note_exempt_from_fluff_and_marked_human() -> None:
    blocks = make_blocks()
    raw = [
        make_item(
            "m1",
            "2026-10-20T09:30:00+08:00",
            "盘中异动：渠道调研显示国产算力订单线索，板块直线拉升",
            is_manual_note=True,
            manual_block_names=("国产算力",),
        )
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=date(2026, 10, 20))
    assert result["fluff_filtered_count"] == 0
    assert result["manual_notes_count"] == 1
    item = result["items"][0]
    assert item["catalyst_type"] == "MANUAL_CLUE"
    assert item["catalyst_type_cn"] == "人工补录产业链线索"
    assert item["catalyst_weight"] == 1.5
    assert item["verification_status"] == CATALYST_VERIFICATION_MANUAL
    assert item["verified"] is False
    assert item["mixed_fluff_override"] is False
    assert item["mapped_block_ids"] == ["GN_国产算力"]


def test_five_public_catalyst_types_classified_with_weights() -> None:
    blocks = make_blocks()
    raw = [
        make_item("c1", "2026-10-20", "国务院印发算力基础设施高质量发展实施方案"),
        make_item("c2", "2026-10-20", "某上市公司中标50亿元储能系统大单"),
        make_item("c3", "2026-10-20", "固态电解质材料供不应求，厂商宣布涨价"),
        make_item("c4", "2026-10-20", "国产HBM芯片技术突破，新一代产品量产下线"),
        make_item("c5", "2026-10-20", "英伟达与台积电联合推进人形机器人芯片方案"),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=date(2026, 10, 20))
    assert result["fluff_filtered_count"] == 0
    assert result["valid_catalyst_count"] == 5
    by_id = items_by_id(result)
    assert by_id["c1"]["catalyst_type"] == "POLICY_OFFICIAL"
    assert by_id["c1"]["catalyst_weight"] == 1.4
    assert by_id["c1"]["catalyst_type_cn"] == "政策文件与监管催化"
    assert "GN_国产算力" in by_id["c1"]["mapped_block_ids"]
    assert by_id["c2"]["catalyst_type"] == "ORDER_CAPEX"
    assert by_id["c2"]["catalyst_weight"] == 1.3
    assert "GN_储能" in by_id["c2"]["mapped_block_ids"]
    assert by_id["c3"]["catalyst_type"] == "PRICE_SUPPLY"
    assert by_id["c3"]["catalyst_weight"] == 1.3
    assert "GN_固态电池" in by_id["c3"]["mapped_block_ids"]
    assert by_id["c4"]["catalyst_type"] == "TECH_BREAKTHROUGH"
    assert by_id["c4"]["catalyst_weight"] == 1.2
    assert "GN_半导体" in by_id["c4"]["mapped_block_ids"]
    assert by_id["c5"]["catalyst_type"] == "OVERSEAS_MAPPING"
    assert by_id["c5"]["catalyst_weight"] == 1.2
    assert "GN_人形机器人" in by_id["c5"]["mapped_block_ids"]
    assert "GN_半导体" in by_id["c5"]["mapped_block_ids"]


def test_concept_mapping_by_concept_name_synonym_and_code() -> None:
    blocks = make_blocks()
    raw = [
        make_item("p1", "2026-10-20", "国产算力板块获政策支持"),
        make_item("p2", "2026-10-20", "人形机器人谐波减速器进入送样阶段"),
        make_item("p3", "2026-10-20", "某公司获得大额订单公告", related_codes=("300002.SZ",)),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=date(2026, 10, 20))
    by_id = items_by_id(result)
    assert "GN_国产算力" in by_id["p1"]["mapped_block_ids"]
    assert "GN_人形机器人" in by_id["p2"]["mapped_block_ids"]
    assert by_id["p3"]["mapped_block_ids"] == ["GN_人形机器人"]
    assert by_id["p3"]["catalyst_type"] == "ORDER_CAPEX"


def test_deduplication_by_item_id_and_normalized_title_date() -> None:
    blocks = make_blocks()
    raw = [
        make_item("d1", "2026-10-20", "国务院印发国产算力实施方案"),
        make_item("d1", "2026-10-20", "工信部发布国产算力政策"),
        make_item("d2", "2026-10-20", "  国务院印发 国产算力实施方案  "),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=date(2026, 10, 20))
    assert result["total_raw"] == 3
    assert result["duplicate_dropped_count"] == 2
    assert result["valid_catalyst_count"] == 1
    assert result["items"][0]["item_id"] == "d1"


# ---------------------------------------------------------------------------
# Point-in-time, verification and heat aggregation
# ---------------------------------------------------------------------------


def test_strict_pit_drops_future_news_from_filter_and_heat() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item("past", "2026-10-20", "国务院印发国产算力实施方案"),
        make_item("future1", "2026-10-21", "工信部发布国产算力政策"),
        make_item("future2", "2026-10-25T08:00:00+08:00", "英伟达发布人形机器人新品"),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    assert result["future_dropped_count"] == 2
    assert result["valid_catalyst_count"] == 1
    assert [item["item_id"] for item in result["items"]] == ["past"]

    unfiltered = filter_and_map_catalysts(raw, blocks)
    heat = compute_catalyst_heat(unfiltered, blocks, as_of_date=as_of)
    assert heat["feed_summary"]["heat_future_dropped_count"] == 2
    entry = heat["by_block_id"]["GN_国产算力"]
    assert entry["recent_3d_count"] == 1
    assert entry["baseline_20d_count"] == 1
    titles = [top["title"] for top in entry["top_catalysts"]]
    assert "国务院印发国产算力实施方案" in titles
    assert all("工信部" not in title for title in titles)
    assert all("英伟达" not in title for title in titles)


def test_verification_statuses_never_claim_news_verified() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item("v1", "2026-10-20", "国务院印发国产算力实施方案"),
        make_item(
            "v2",
            "2026-10-20",
            "国产算力公司签署大额订单",
            source="public_feed",
            url="https://example.test/v2",
        ),
        make_item(
            "v3",
            "2026-10-20",
            "产业链调研纪要：国产算力线索",
            is_manual_note=True,
            manual_block_names=("国产算力",),
        ),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    by_id = items_by_id(result)
    assert by_id["v1"]["verification_status"] == CATALYST_VERIFICATION_OFFICIAL
    assert by_id["v2"]["verification_status"] == CATALYST_VERIFICATION_PUBLIC
    assert by_id["v3"]["verification_status"] == CATALYST_VERIFICATION_MANUAL
    assert all(item["verified"] is False for item in result["items"])

    heat = compute_catalyst_heat(result, blocks, as_of_date=as_of)
    entry = heat["by_block_id"]["GN_国产算力"]
    assert entry["top_catalysts"]
    for top in entry["top_catalysts"]:
        assert top["verified"] is False
        assert {
            "title",
            "published_at",
            "source",
            "url",
            "catalyst_type_cn",
            "verification_status",
        } <= set(top)
    v2_top = next(top for top in entry["top_catalysts"] if top["item_id"] == "v2")
    assert v2_top["url"] == "https://example.test/v2"
    assert v2_top["source"] == "public_feed"


def test_catalyst_spike_recent_3d_vs_baseline_20d() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item("b1", "2026-10-10", "国务院印发国产算力实施方案"),
        make_item("b2", "2026-10-12", "工信部发布国产算力政策"),
        make_item("r1", "2026-10-18", "国产算力中标50亿元大单"),
        make_item("r2", "2026-10-19", "国产算力厂商签署大额订单"),
        make_item("r3", "2026-10-20", "国产算力产品宣布涨价"),
        make_item("old", "2026-09-25", "国产算力早期政策"),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    heat = compute_catalyst_heat(result, blocks, as_of_date=as_of)
    entry = heat["by_block_id"]["GN_国产算力"]
    assert entry["recent_3d_count"] == 3
    assert entry["baseline_20d_count"] == 5
    assert entry["baseline_daily_avg"] == pytest.approx(0.25)
    assert entry["spike_ratio"] == pytest.approx(12.0)
    assert entry["catalyst_spike"] is True
    assert entry["manual_note_count"] == 0
    assert entry["catalyst_score"] == pytest.approx(8.65)
    assert entry["dominant_types"] == [
        "POLICY_OFFICIAL",
        "ORDER_CAPEX",
        "PRICE_SUPPLY",
    ]
    assert entry["dominant_types_cn"] == [
        "政策文件与监管催化",
        "大额订单/中标/扩产与资本开支",
        "涨价/供给收缩与库存拐点",
    ]
    assert heat["feed_summary"]["mapped_blocks_count"] == 1


def test_spike_requires_ratio_and_min_recent_counts() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw: list[RawNewsItem] = []
    for idx in range(25):
        day = as_of - timedelta(days=4 + (idx % 15))
        raw.append(make_item(f"base-{idx}", day.isoformat(), f"国产算力第{idx}份中标合同公告"))
    raw.append(make_item("rec-1", "2026-10-19", "国产算力签署大额订单"))
    raw.append(make_item("rec-2", "2026-10-20", "国产算力中标项目"))
    result = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    heat = compute_catalyst_heat(result, blocks, as_of_date=as_of)
    entry = heat["by_block_id"]["GN_国产算力"]
    assert entry["recent_3d_count"] == 2
    assert entry["baseline_20d_count"] == 27
    assert entry["baseline_daily_avg"] == pytest.approx(1.35)
    assert entry["spike_ratio"] == pytest.approx(round(2 / 1.35, 4))
    assert entry["spike_ratio"] < 2.0
    assert entry["catalyst_spike"] is False


def test_spike_min_recent_catalysts_guard() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item("h-old", "2026-10-10", "人形机器人减速器中标合同"),
        make_item("h-new", "2026-10-20", "人形机器人签署大额订单"),
        make_item("c-new-1", "2026-10-19", "CPO概念光模块中标大单"),
        make_item("c-new-2", "2026-10-20", "CPO概念厂商签署订单"),
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    heat = compute_catalyst_heat(result, blocks, as_of_date=as_of)
    robot = heat["by_block_id"]["GN_人形机器人"]
    assert robot["recent_3d_count"] == 1
    assert robot["baseline_20d_count"] == 2
    assert robot["spike_ratio"] == pytest.approx(10.0)
    assert robot["catalyst_spike"] is False
    cpo = heat["by_block_id"]["GN_CPO概念"]
    assert cpo["recent_3d_count"] == 2
    assert cpo["baseline_20d_count"] == 2
    assert cpo["baseline_daily_avg"] == pytest.approx(0.1)
    assert cpo["spike_ratio"] == pytest.approx(20.0)
    assert cpo["catalyst_spike"] is True


def test_top_catalysts_capped_at_six_sorted_recent_first() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item(
            f"t{idx}",
            (as_of - timedelta(days=idx)).isoformat(),
            f"国产算力中标项目第{idx}号订单",
        )
        for idx in range(8)
    ]
    result = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    heat = compute_catalyst_heat(result, blocks, as_of_date=as_of)
    entry = heat["by_block_id"]["GN_国产算力"]
    top = entry["top_catalysts"]
    assert len(top) == 6
    assert [item["item_id"] for item in top] == ["t0", "t1", "t2", "t3", "t4", "t5"]


# ---------------------------------------------------------------------------
# Enrichment and dual resonance
# ---------------------------------------------------------------------------


def test_manual_note_triggers_dual_resonance_and_bonus() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item(
            "manual-1",
            "2026-10-20",
            "渠道调研：国产算力链订单超预期",
            is_manual_note=True,
            manual_block_names=("国产算力",),
        )
    ]
    filtered = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    heat = compute_catalyst_heat(filtered, blocks, as_of_date=as_of)
    record: dict[str, Any] = {
        "is_hit": True,
        "block_id": "GN_国产算力",
        "score": 50.0,
        "news_catalyst": {"status": "PHASE2_PENDING_BLANK"},
    }
    enriched = enrich_scan_with_catalysts([record], heat)
    out = enriched[0]
    assert out["dual_resonance"] is True
    assert out["dual_resonance_label_cn"] == DUAL_RESONANCE_LABEL_CN
    assert out["score"] == 65.0
    assert out["dual_resonance_bonus_applied"] == 15.0
    news_catalyst = out["news_catalyst"]
    assert news_catalyst["status"] == STATUS_MANUAL_AND_PUBLIC
    assert news_catalyst["manual_note_count"] == 1
    assert news_catalyst["verified"] is False
    assert news_catalyst["top_catalysts"]
    assert record["score"] == 50.0

    custom = load_catalyst_rules()
    custom["spike_thresholds"]["dual_resonance_bonus"] = 20.0
    enriched_custom = enrich_scan_with_catalysts([record], heat, config=custom)
    assert enriched_custom[0]["score"] == 70.0


def test_no_catalyst_block_honestly_marked_no_public_catalyst() -> None:
    heat: dict[str, Any] = {"by_block_id": {}}
    record: dict[str, Any] = {
        "is_hit": True,
        "block_id": "GN_国产算力",
        "score": 42.0,
        "news_catalyst": {"status": "PHASE2_PENDING_BLANK"},
    }
    enriched = enrich_scan_with_catalysts([record], heat)
    out = enriched[0]
    news_catalyst = out["news_catalyst"]
    assert news_catalyst["status"] == STATUS_NO_MATCH
    assert news_catalyst["note_cn"] == NO_CATALYST_NOTE_CN
    assert news_catalyst["verified"] is False
    assert news_catalyst["top_catalysts"] == []
    assert out["dual_resonance"] is False
    assert out["dual_resonance_label_cn"] is None
    assert out["score"] == 42.0
    assert out["dual_resonance_bonus_applied"] == 0.0


def test_enrich_sorts_dual_resonance_first_without_mutating_inputs() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item("s1", "2026-10-19", "国产算力中标50亿元大单"),
        make_item("s2", "2026-10-20", "国产算力签署大额订单"),
    ]
    filtered = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    heat = compute_catalyst_heat(filtered, blocks, as_of_date=as_of)
    records: list[dict[str, Any]] = [
        {
            "is_hit": True,
            "block_id": "GN_人形机器人",
            "score": 100.0,
            "news_catalyst": {"status": "PHASE2_PENDING_BLANK"},
        },
        {
            "is_hit": True,
            "block_id": "GN_国产算力",
            "score": 50.0,
            "news_catalyst": {"status": "PHASE2_PENDING_BLANK"},
        },
    ]
    enriched = enrich_scan_with_catalysts(records, heat)
    assert [record["block_id"] for record in enriched] == ["GN_国产算力", "GN_人形机器人"]
    assert enriched[0]["dual_resonance"] is True
    assert enriched[0]["score"] == 65.0
    assert enriched[0]["news_catalyst"]["status"] == STATUS_PUBLIC_MATCHED
    assert enriched[1]["dual_resonance"] is False
    assert enriched[1]["score"] == 100.0
    assert enriched[1]["news_catalyst"]["status"] == STATUS_NO_MATCH
    assert records[0]["news_catalyst"] == {"status": "PHASE2_PENDING_BLANK"}
    assert records[0]["score"] == 100.0


def test_feed_summary_counts_and_unmatched_manual_blocks() -> None:
    blocks = make_blocks()
    as_of = date(2026, 10, 20)
    raw = [
        make_item("ok", "2026-10-20", "国务院印发国产算力实施方案"),
        make_item("dup", "2026-10-20", "国务院印发国产算力实施方案"),
        make_item("fluff", "2026-10-20", "国产算力板块异动拉升"),
        make_item("future", "2026-10-21", "国产算力中标大单"),
        make_item(
            "manual",
            "2026-10-20",
            "人工补录线索",
            is_manual_note=True,
            manual_block_names=("不存在的板块", "国产算力"),
        ),
    ]
    filtered = filter_and_map_catalysts(raw, blocks, as_of_date=as_of)
    assert filtered["total_raw"] == 5
    assert filtered["future_dropped_count"] == 1
    assert filtered["duplicate_dropped_count"] == 1
    assert filtered["fluff_filtered_count"] == 1
    assert filtered["valid_catalyst_count"] == 2
    assert filtered["manual_notes_count"] == 1
    assert filtered["mapped_blocks_count"] == 1
    assert filtered["unmatched_manual_block_names"] == ["不存在的板块"]

    heat = compute_catalyst_heat(filtered, blocks, as_of_date=as_of)
    summary = heat["feed_summary"]
    assert summary["total_raw"] == 5
    assert summary["future_dropped_count"] == 1
    assert summary["fluff_filtered_count"] == 1
    assert summary["valid_catalyst_count"] == 2
    assert summary["manual_notes_count"] == 1
    assert summary["mapped_blocks_count"] == 1
    assert summary["unmatched_manual_block_names"] == ["不存在的板块"]
    entry = heat["by_block_id"]["GN_国产算力"]
    assert entry["recent_3d_count"] == 1
    assert entry["baseline_20d_count"] == 1
    assert entry["manual_note_count"] == 1
    assert entry["catalyst_spike"] is False
    assert entry["catalyst_score"] == pytest.approx(4.35)
    assert len(entry["top_catalysts"]) == 2


def test_parse_raw_news_items_dicts_iso_and_validation() -> None:
    raw_dicts: list[dict[str, Any]] = [
        {
            "item_id": "x1",
            "published_at": "2026-10-20T09:30:00+08:00",
            "title": "国务院发布算力政策",
            "related_codes": ["000001.sz"],
            "manual_block_names": "国产算力",
            "is_manual_note": True,
        },
        {"published_at": "2026-10-20", "title": "英伟达新品发布"},
    ]
    parsed = parse_raw_news_items(raw_dicts)
    assert len(parsed) == 2
    assert parsed[0].related_codes == ("000001.SZ",)
    assert parsed[0].manual_block_names == ("国产算力",)
    assert parsed[0].is_manual_note is True
    assert parsed[1].item_id.startswith("auto-2026-10-20-")
    assert parsed[1].source == "public_feed"
    with pytest.raises(ValueError):
        RawNewsItem(item_id="bad", published_at="2026/10/20", title="坏日期")
    with pytest.raises(ValueError):
        RawNewsItem(item_id="bad", published_at="2026-10-20", title="  ")
    with pytest.raises(ValueError):
        parse_raw_news_items([{"published_at": "2026-10-20"}])


# ---------------------------------------------------------------------------
# Scanner and replay integration
# ---------------------------------------------------------------------------


def test_scan_without_catalyst_items_keeps_phase1_blank_behavior() -> None:
    block, members, index_bars, benchmark = strong_scan_dataset()
    as_of = index_bars[-1].trade_date
    hits = scan_mainlines_on_date(
        as_of,
        [block],
        members,
        benchmark,
        neutral_regime(as_of),
        block_index_bars={block.index_code: index_bars},
    )
    assert len(hits) == 1
    assert hits[0]["news_catalyst"] == NEWS_CATALYST
    assert hits[0]["news_catalyst"]["status"] == "PHASE2_PENDING_BLANK"
    assert "dual_resonance" not in hits[0]


def test_scan_with_catalyst_items_puts_dual_resonance_hit_first() -> None:
    strong_block, strong_members, strong_index, benchmark = strong_scan_dataset()
    long_block, long_members, long_index, _ = long_scan_dataset()
    as_of = strong_index[-1].trade_date
    blocks = [strong_block, long_block]
    members = {**strong_members, **long_members}
    index_map = {
        strong_block.index_code: strong_index,
        long_block.index_code: long_index,
    }
    baseline = scan_mainlines_on_date(
        as_of,
        blocks,
        members,
        benchmark,
        neutral_regime(as_of),
        block_index_bars=index_map,
    )
    assert len(baseline) == 2
    base_by_id = {str(hit["block_id"]): hit for hit in baseline}
    target_id = min(base_by_id, key=lambda block_id: float(base_by_id[block_id]["score"]))
    target_block = next(block for block in blocks if block.block_id == target_id)
    catalyst_items = [
        make_item(
            f"cat-{idx}",
            (as_of - timedelta(days=idx)).isoformat(),
            f"{target_block.name}板块中标大额订单第{idx}批",
        )
        for idx in range(2)
    ]
    hits = scan_mainlines_on_date(
        as_of,
        blocks,
        members,
        benchmark,
        neutral_regime(as_of),
        block_index_bars=index_map,
        catalyst_items=catalyst_items,
    )
    assert len(hits) == 2
    assert hits[0]["block_id"] == target_id
    assert hits[0]["dual_resonance"] is True
    assert hits[0]["dual_resonance_label_cn"] == DUAL_RESONANCE_LABEL_CN
    assert hits[0]["score"] == round(float(base_by_id[target_id]["score"]) + 15.0, 4)
    assert hits[0]["news_catalyst"]["status"] == STATUS_PUBLIC_MATCHED
    assert hits[0]["news_catalyst"]["catalyst_spike"] is True
    other = next(hit for hit in hits if hit["block_id"] != target_id)
    assert other["dual_resonance"] is False
    assert other["score"] == base_by_id[str(other["block_id"])]["score"]
    assert other["news_catalyst"]["status"] == STATUS_NO_MATCH


def test_replay_mainline_history_with_catalysts_pit_and_dual_resonance() -> None:
    block, members, index_bars, benchmark, replay_dates, contexts = replay_dataset()
    baseline = replay_mainline_history(
        replay_dates,
        [block],
        members,
        benchmark,
        contexts,
        block_index_bars={block.index_code: index_bars},
    )
    base_score = next(
        float(entry["hits"][0]["score"])
        for entry in baseline["timeline"]
        if entry["trade_date"] == "2026-07-05"
    )
    manual_note = make_item(
        "manual-replay",
        "2026-07-05",
        "渠道调研：国产算力回放订单超预期",
        is_manual_note=True,
        manual_block_names=("国产算力回放",),
    )
    future_item = make_item("future-replay", "2026-07-25", "国产算力回放中标大单")
    replay = replay_mainline_history(
        replay_dates,
        [block],
        members,
        benchmark,
        contexts,
        block_index_bars={block.index_code: index_bars},
        catalyst_items=[manual_note, future_item],
    )
    assert replay["news_catalyst"]["status"] == NEWS_CATALYST_ACTIVE["status"]
    assert replay["news_catalyst"]["verified"] is False
    summaries = replay["news_catalyst"]["per_date_feed_summary"]
    assert summaries["2026-07-04"]["future_dropped_count"] == 2
    assert summaries["2026-07-04"]["valid_catalyst_count"] == 0
    assert summaries["2026-07-05"]["future_dropped_count"] == 1
    assert summaries["2026-07-05"]["valid_catalyst_count"] == 1
    assert summaries["2026-07-22"]["future_dropped_count"] == 1

    by_date = {str(entry["trade_date"]): entry for entry in replay["timeline"]}
    before = by_date["2026-07-04"]["blocks"][block.block_id]
    assert before["news_catalyst"]["status"] == STATUS_NO_MATCH
    assert before["dual_resonance"] is False
    after = by_date["2026-07-05"]["blocks"][block.block_id]
    assert after["news_catalyst"]["status"] == STATUS_MANUAL_AND_PUBLIC
    assert after["dual_resonance"] is True
    assert after["dual_resonance_label_cn"] == DUAL_RESONANCE_LABEL_CN
    after_top = after["news_catalyst"]["top_catalysts"]
    assert [top["item_id"] for top in after_top] == ["manual-replay"]
    hit_0705 = by_date["2026-07-05"]["hits"]
    assert hit_0705
    assert hit_0705[0]["dual_resonance"] is True
    assert hit_0705[0]["news_catalyst_status"] == STATUS_MANUAL_AND_PUBLIC
    assert hit_0705[0]["score"] == round(base_score + 15.0, 4)
