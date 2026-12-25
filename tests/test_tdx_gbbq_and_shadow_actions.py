"""Offline tests for TDX gbbq corporate actions, 0x000F XDXR decode, HFQ/QFQ and shadow settlement.

Every fixture is synthesized in-memory or under ``tmp_path``; nothing reads
``D:\\new_tdx``, ``D:\\TradingSystem_Data`` or the network.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from trading_system.de.market_feed.tdx_auto_sync import (
    CMD_XDXR_INFO,
    HELLO_1,
    HELLO_2,
    Tdx7709Client,
    TdxClient,
    TdxProtocolError,
    TdxSyncError,
    build_xdxr_request,
    decode_xdxr_response,
    mirror_gbbq_from_source,
)
from trading_system.de.market_feed.tdx_gbbq import (
    GBBQ_SOURCE,
    XDXR_SOURCE,
    CorporateActionEvent,
    build_gbbq_bytes,
    compute_adjusted_bars,
    decrypt_gbbq_bytes,
    dump_corporate_actions_json,
    encrypt_gbbq_record,
    extract_cash_dividends,
    hfq_gap_guard,
    merge_corporate_actions,
    parse_corporate_actions_json,
    parse_gbbq_bytes,
    parse_gbbq_file,
)
from trading_system.research_audit.expectation_v2 import (
    DEFAULT_V2_CONFIG_PATH,
    evaluate_dividend_ddm_view,
    load_v2_config,
)
from trading_system.shadow_lab import (
    STRAT_MAINLINE_ETF,
    apply_corporate_actions_for_date,
    create_initial_strategy_state,
    create_order,
    evaluate_position_exits,
    run_shadow_lab_day,
    settle_pending_orders_for_date,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _xdxr_body(
    market: int,
    code: str,
    records: Sequence[tuple[int, int, float, float, float, float]],
) -> bytes:
    """Build a 0x000F response body: 11-byte header + count * 29-byte records."""
    body = bytearray(bytes((0x00, 0x00, market)) + code.encode("ascii"))
    body += struct.pack("<H", len(records))
    for date_int, category, f1, f2, f3, f4 in records:
        body += struct.pack(
            "<B6sBIBffff",
            market,
            code.encode("ascii"),
            0,
            date_int,
            category,
            f1,
            f2,
            f3,
            f4,
        )
    return bytes(body)


def _bar(
    day: str,
    close: float,
    *,
    open_price: float | None = None,
    high: float | None = None,
    low: float | None = None,
    volume: float = 1000.0,
    amount: float = 100_000.0,
) -> dict[str, Any]:
    open_value = open_price if open_price is not None else close
    return {
        "trade_date": day,
        "open": open_value,
        "high": high if high is not None else round(close * 1.01, 4),
        "low": low if low is not None else round(close * 0.99, 4),
        "close": close,
        "volume": volume,
        "amount": amount,
    }


def _neutral_context() -> dict[str, Any]:
    return {
        "sentiment": "MAIN_UP",
        "tradability": "NORMAL",
        "red_lights": 0,
        "macro_cap": 1.0,
    }


def _make_state_with_position(
    code: str = "600519.SH",
    *,
    entry_date: str = "2026-06-01",
    entry_price: float = 100.0,
    quantity: int = 1000,
    stop_price: float = 93.0,
    peak_price: float = 100.0,
    last_price: float = 100.0,
    instrument_type: str = "STOCK",
    cash: float = 900_000.0,
) -> dict[str, Any]:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    state["cash"] = cash
    state["positions"][code] = {
        "code": code,
        "name": "测试标的",
        "instrument_type": instrument_type,
        "category": "",
        "mainline": "",
        "entry_date": entry_date,
        "entry_price": entry_price,
        "entry_fee": 5.0,
        "quantity": quantity,
        "stop_price": stop_price,
        "peak_price": peak_price,
        "last_price": last_price,
        "market_value": round(last_price * quantity, 2),
        "unrealized_pnl": 0.0,
        "unrealized_pnl_pct": 0.0,
        "order_id": "ORD-TEST",
    }
    return state


# ---------------------------------------------------------------------------
# gbbq decrypt / parse / merge
# ---------------------------------------------------------------------------


def test_gbbq_roundtrip_multi_category_parse_and_merge(tmp_path: Path) -> None:
    events = [
        CorporateActionEvent(
            symbol="600519.SH",
            ex_date="2024-06-19",
            category=1,
            cash_dividend_per_10=308.76,
            source="fixture",
        ),
        CorporateActionEvent(
            symbol="600036.SH",
            ex_date="2010-03-15",
            category=1,
            allotment_price=8.85,
            allotment_per_10=1.3,
            source="fixture",
        ),
        CorporateActionEvent(
            symbol="002594.SZ",
            ex_date="2025-07-29",
            category=1,
            cash_dividend_per_10=39.74,
            bonus_per_10=20.0,
            source="fixture",
        ),
        CorporateActionEvent(
            symbol="159001.SZ",
            ex_date="2014-10-13",
            category=11,
            split_ratio=0.01,
            source="fixture",
        ),
        CorporateActionEvent(
            symbol="000001.SZ",
            ex_date="2024-05-10",
            category=5,
            source="fixture",
        ),
    ]
    raw = build_gbbq_bytes(events)
    plain = decrypt_gbbq_bytes(raw)
    assert len(plain) == 29 * len(events)
    parsed = parse_gbbq_bytes(raw)
    assert parse_gbbq_file(_write(tmp_path / "gbbq", raw)) == parsed

    # Arbitrary 29-byte plaintext round-trips through encrypt -> decrypt.
    arbitrary = bytes(range(29))
    assert decrypt_gbbq_bytes(struct.pack("<I", 1) + encrypt_gbbq_record(arbitrary)) == arbitrary
    # encrypt_gbbq_record also accepts an event directly.
    assert encrypt_gbbq_record(events[0]) == encrypt_gbbq_record(
        struct.pack(
            "<B7sIBffff",
            1,
            b"600519\x00",
            20240619,
            1,
            308.76,
            0.0,
            0.0,
            0.0,
        )
    )

    moutai = parsed["600519.SH"][0]
    assert moutai.category == 1
    assert moutai.cash_dividend_per_10 == pytest.approx(308.76)
    assert moutai.source == GBBQ_SOURCE
    cmb = parsed["600036.SH"][0]
    assert cmb.allotment_price == pytest.approx(8.85)
    assert cmb.allotment_per_10 == pytest.approx(1.3)
    byd = parsed["002594.SZ"][0]
    assert byd.bonus_per_10 == pytest.approx(20.0)
    assert byd.cash_dividend_per_10 == pytest.approx(39.74)
    split = parsed["159001.SZ"][0]
    assert split.category == 11
    assert split.split_ratio == pytest.approx(0.01)
    assert split.bonus_per_10 == 0.0
    equity_change = parsed["000001.SZ"][0]
    assert equity_change.category == 5
    assert equity_change.cash_dividend_per_10 == 0.0
    assert equity_change.split_ratio == 0.0

    with pytest.raises(ValueError):
        decrypt_gbbq_bytes(raw + b"\x00")
    with pytest.raises(ValueError):
        decrypt_gbbq_bytes(b"\x01\x02")

    # JSON delta envelope round-trip + deterministic merge (delta wins).
    envelope = dump_corporate_actions_json(events)
    decoded = parse_corporate_actions_json(envelope)
    assert decoded == events
    assert parse_corporate_actions_json(json.dumps([events[0].to_dict()])) == [events[0]]
    replacement = CorporateActionEvent(
        symbol="600519.SH",
        ex_date="2024-06-19",
        category=1,
        cash_dividend_per_10=400.0,
        source="tdx_7709_0x000F",
    )
    new_event = CorporateActionEvent(
        symbol="600519.SH",
        ex_date="2025-06-26",
        category=1,
        cash_dividend_per_10=276.73,
        source="tdx_7709_0x000F",
    )
    merged = merge_corporate_actions(events, [new_event, replacement])
    assert len(merged) == len(events) + 1
    assert [(e.symbol, e.ex_date, e.category) for e in merged] == sorted(
        (e.symbol, e.ex_date, e.category) for e in merged
    )
    key = ("600519.SH", "2024-06-19", 1)
    chosen = next(e for e in merged if (e.symbol, e.ex_date, e.category) == key)
    assert chosen.cash_dividend_per_10 == pytest.approx(400.0)
    assert chosen.source == "tdx_7709_0x000F"


def _write(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


# ---------------------------------------------------------------------------
# 0x000F XDXR protocol
# ---------------------------------------------------------------------------


def test_xdxr_request_layout_and_response_decode() -> None:
    assert CMD_XDXR_INFO == 0x000F
    request = build_xdxr_request(1, "600519")
    assert len(request) == 21
    assert request == bytes.fromhex("0c1f187600010b000b000f000100") + b"\x01" + b"600519"
    with pytest.raises(ValueError):
        build_xdxr_request(2, "600519")

    body = _xdxr_body(
        1,
        "600519",
        [
            (20240619, 1, 308.76, 0.0, 0.0, 0.0),
            (20250729, 1, 39.74, 0.0, 20.0, 0.0),
            (20141013, 11, 0.0, 0.0, 0.01, 0.0),
            (20240510, 5, 0.0, 0.0, 0.0, 0.0),
        ],
    )
    events = decode_xdxr_response(body, "600519.SH")
    assert len(events) == 4
    assert all(event.source == XDXR_SOURCE for event in events)
    assert events[0].ex_date == "2024-06-19"
    assert events[0].cash_dividend_per_10 == pytest.approx(308.76)
    assert events[1].bonus_per_10 == pytest.approx(20.0)
    assert events[2].category == 11
    assert events[2].split_ratio == pytest.approx(0.01)
    assert events[3].category == 5
    assert events[3].cash_dividend_per_10 == 0.0

    with pytest.raises(TdxProtocolError):
        decode_xdxr_response(body, "600036.SH")
    with pytest.raises(TdxProtocolError):
        decode_xdxr_response(body[:-1], "600519.SH")
    with pytest.raises(TdxProtocolError):
        decode_xdxr_response(body + b"\x00", "600519.SH")
    with pytest.raises(TdxProtocolError):
        decode_xdxr_response(b"\x00" * 5, "600519.SH")
    tampered = bytearray(body)
    tampered[11] = 0  # first record market byte no longer matches header identity
    with pytest.raises(TdxProtocolError):
        decode_xdxr_response(bytes(tampered), "600519.SH")


def _recv_exact(conn: socket.socket, size: int) -> bytes | None:
    chunks = bytearray()
    while len(chunks) < size:
        try:
            chunk = conn.recv(size - len(chunks))
        except OSError:
            return None
        if not chunk:
            return None
        chunks.extend(chunk)
    return bytes(chunks)


def test_fetch_xdxr_info_over_loopback_two_packet_handshake() -> None:
    assert TdxClient is Tdx7709Client
    body = _xdxr_body(1, "600519", [(20240619, 1, 308.76, 0.0, 0.0, 0.0)])
    received: list[bytes] = []

    def frame(payload: bytes) -> bytes:
        header = struct.pack("<IIIHH", 0, 0, 0, len(payload), len(payload))
        return header + payload

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = int(listener.getsockname()[1])

    def serve() -> None:
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(3.0)
            try:
                for _ in range(2):
                    hello = _recv_exact(conn, len(HELLO_1))
                    if hello is None:
                        return
                    received.append(hello)
                    conn.sendall(frame(b"\x01\x00"))
                request = _recv_exact(conn, 21)
                if request is None:
                    return
                received.append(request)
                conn.sendall(frame(body))
            except OSError:
                return

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        client = Tdx7709Client("127.0.0.1", port, timeout=3.0)
        with client:
            events = client.fetch_xdxr_info(1, "600519")
    finally:
        thread.join(timeout=3.0)
        listener.close()
    assert events == [
        CorporateActionEvent(
            symbol="600519.SH",
            ex_date="2024-06-19",
            category=1,
            cash_dividend_per_10=308.76,
            source=XDXR_SOURCE,
        )
    ]
    assert received[:2] == [HELLO_1, HELLO_2]
    assert received[2] == build_xdxr_request(1, "600519")


def test_mirror_gbbq_readonly_copy_and_incremental_update(tmp_path: Path) -> None:
    source = tmp_path / "source_tdx"
    source_gbbq = source / "T0002" / "hq_cache" / "gbbq"
    _write(source_gbbq, b"gbbq-v1")
    mirror = tmp_path / "mirror_tdx"

    first = mirror_gbbq_from_source(source, mirror)
    assert first["ok"] is True
    assert first["copied"] is True
    assert first["reason"] == "COPIED_MISSING"
    assert first["source_size"] == len(b"gbbq-v1")
    mirrored = mirror / "T0002" / "hq_cache" / "gbbq"
    assert mirrored.read_bytes() == b"gbbq-v1"
    assert source_gbbq.read_bytes() == b"gbbq-v1"

    second = mirror_gbbq_from_source(source, mirror)
    assert second["copied"] is False
    assert second["reason"] == "UP_TO_DATE"

    _write(source_gbbq, b"gbbq-v2-updated")
    future = source_gbbq.stat().st_mtime + 60.0
    os.utime(source_gbbq, (future, future))
    third = mirror_gbbq_from_source(source, mirror)
    assert third["copied"] is True
    assert third["reason"] == "COPIED_SOURCE_UPDATED"
    assert mirrored.read_bytes() == b"gbbq-v2-updated"
    assert source_gbbq.read_bytes() == b"gbbq-v2-updated"

    source_gbbq.unlink()
    with pytest.raises(TdxSyncError):
        mirror_gbbq_from_source(source, mirror)


# ---------------------------------------------------------------------------
# HFQ / QFQ math and PIT guard
# ---------------------------------------------------------------------------


def test_hfq_qfq_cash_dividend_exact_numbers() -> None:
    bars = [
        _bar("2024-06-17", 10.0),
        _bar("2024-06-18", 10.5),
        _bar("2024-06-19", 9.5, open_price=9.4, high=9.6, low=9.3),
        _bar("2024-06-20", 9.6),
    ]
    event = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-06-19", category=1, cash_dividend_per_10=5.0
    )
    hfq = compute_adjusted_bars(bars, [event], mode="HFQ")
    assert [item["date"] for item in hfq] == [
        "2024-06-17",
        "2024-06-18",
        "2024-06-19",
        "2024-06-20",
    ]
    assert hfq[0]["adj_factor"] == pytest.approx(1.0)
    assert hfq[1]["adj_factor"] == pytest.approx(1.0)
    assert hfq[2]["adj_factor"] == pytest.approx(1.05)
    assert hfq[3]["adj_factor"] == pytest.approx(1.05)
    assert hfq[0]["close"] == pytest.approx(10.0)
    assert hfq[2]["open"] == pytest.approx(9.4 * 1.05)
    assert hfq[2]["high"] == pytest.approx(9.6 * 1.05)
    assert hfq[2]["low"] == pytest.approx(9.3 * 1.05)
    assert hfq[2]["close"] == pytest.approx(9.5 * 1.05)
    assert hfq[3]["close"] == pytest.approx(9.6 * 1.05)
    assert hfq[2]["raw_close"] == pytest.approx(9.5)
    assert hfq[2]["raw_open"] == pytest.approx(9.4)
    assert hfq[2]["raw_high"] == pytest.approx(9.6)
    assert hfq[2]["raw_low"] == pytest.approx(9.3)
    assert hfq[2]["raw_hfq_ratio"] == pytest.approx(1.0 / 1.05)
    assert hfq[2]["price_basis"] == "HFQ_TDX_GBBQ"
    assert hfq[2]["volume"] == pytest.approx(1000.0)
    assert hfq[2]["amount"] == pytest.approx(100_000.0)

    qfq = compute_adjusted_bars(bars, [event], mode="QFQ")
    assert qfq[2]["price_basis"] == "QFQ_TDX_GBBQ"
    assert qfq[0]["close"] == pytest.approx(10.0 / 1.05)
    assert qfq[2]["close"] == pytest.approx(9.5)
    assert qfq[3]["close"] == pytest.approx(9.6)
    assert qfq[2]["adj_factor"] == pytest.approx(1.05)
    assert qfq[2]["raw_hfq_ratio"] == pytest.approx(1.0 / 1.05)

    with pytest.raises(ValueError):
        compute_adjusted_bars(bars, [event], mode="UNKNOWN")


def test_hfq_qfq_bonus_split_and_rights_issue() -> None:
    bonus_bars = [
        _bar("2025-07-28", 20.0),
        _bar("2025-07-29", 10.1, open_price=10.05, high=10.2, low=10.0),
        _bar("2025-07-30", 10.2),
    ]
    bonus_event = CorporateActionEvent(
        symbol="002594.SZ", ex_date="2025-07-29", category=1, bonus_per_10=10.0
    )
    bonus_hfq = compute_adjusted_bars(bonus_bars, [bonus_event], mode="HFQ")
    assert bonus_hfq[0]["adj_factor"] == pytest.approx(1.0)
    assert bonus_hfq[1]["adj_factor"] == pytest.approx(2.0)
    assert bonus_hfq[1]["open"] == pytest.approx(20.1)
    assert bonus_hfq[1]["close"] == pytest.approx(20.2)
    bonus_qfq = compute_adjusted_bars(bonus_bars, [bonus_event], mode="QFQ")
    assert bonus_qfq[0]["close"] == pytest.approx(10.0)
    assert bonus_qfq[1]["close"] == pytest.approx(10.1)

    split_event = CorporateActionEvent(
        symbol="159001.SZ", ex_date="2025-07-29", category=11, split_ratio=2.0
    )
    split_hfq = compute_adjusted_bars(bonus_bars, [split_event], mode="HFQ")
    assert split_hfq[1]["adj_factor"] == pytest.approx(2.0)
    assert split_hfq[1]["close"] == pytest.approx(20.2)
    split_qfq = compute_adjusted_bars(bonus_bars, [split_event], mode="QFQ")
    assert split_qfq[0]["close"] == pytest.approx(10.0)

    rights_bars = [_bar("2010-03-12", 30.0), _bar("2010-03-15", 27.8)]
    rights_event = CorporateActionEvent(
        symbol="600036.SH",
        ex_date="2010-03-15",
        category=1,
        allotment_price=8.85,
        allotment_per_10=1.3,
    )
    reference = (30.0 + 8.85 * 0.13) / (1.0 + 0.13)
    factor = 30.0 / reference
    rights_hfq = compute_adjusted_bars(rights_bars, [rights_event], mode="HFQ")
    assert rights_hfq[1]["adj_factor"] == pytest.approx(factor)
    assert rights_hfq[1]["close"] == pytest.approx(27.8 * factor)
    rights_qfq = compute_adjusted_bars(rights_bars, [rights_event], mode="QFQ")
    assert rights_qfq[0]["close"] == pytest.approx(30.0 / factor)
    assert rights_qfq[1]["close"] == pytest.approx(27.8)

    combined_bars = [_bar("2025-07-28", 100.0), _bar("2025-07-29", 50.0)]
    combined_event = CorporateActionEvent(
        symbol="002594.SZ",
        ex_date="2025-07-29",
        category=1,
        cash_dividend_per_10=10.0,
        bonus_per_10=10.0,
    )
    combined = compute_adjusted_bars(combined_bars, [combined_event], mode="HFQ")
    expected_factor = 100.0 / ((100.0 - 1.0) / 2.0)
    assert combined[1]["adj_factor"] == pytest.approx(expected_factor)
    assert combined[1]["close"] == pytest.approx(50.0 * expected_factor)


def test_strict_pit_never_peeks_at_future_events_and_hfq_never_drifts() -> None:
    bars = [
        _bar("2024-06-17", 10.0),
        _bar("2024-06-18", 10.5),
        _bar("2024-06-19", 9.5),
        _bar("2024-12-17", 12.0),
        _bar("2024-12-18", 11.0),
        _bar("2024-12-19", 11.1),
    ]
    first = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-06-19", category=1, cash_dividend_per_10=5.0
    )
    future = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-12-18", category=1, cash_dividend_per_10=10.0
    )
    full = compute_adjusted_bars(bars, [first, future], mode="HFQ")
    cut = compute_adjusted_bars(bars, [first, future], as_of_date="2024-06-19", mode="HFQ")
    assert [item["date"] for item in cut] == ["2024-06-17", "2024-06-18", "2024-06-19"]
    assert cut[-1]["adj_factor"] == pytest.approx(1.05)
    for full_bar, cut_bar in zip(full[:3], cut, strict=True):
        assert full_bar["adj_factor"] == pytest.approx(cut_bar["adj_factor"])
        assert full_bar["close"] == pytest.approx(cut_bar["close"])
    no_future = compute_adjusted_bars(bars, [first], mode="HFQ")
    for no_future_bar, cut_bar in zip(no_future[:3], cut, strict=True):
        assert no_future_bar["adj_factor"] == pytest.approx(cut_bar["adj_factor"])
        assert no_future_bar["close"] == pytest.approx(cut_bar["close"])
    # Future event is applied only on its own ex-date in the full HFQ series.
    assert full[4]["adj_factor"] == pytest.approx(1.05 * (12.0 / 11.0))
    assert full[5]["adj_factor"] == pytest.approx(1.05 * (12.0 / 11.0))

    cut_qfq = compute_adjusted_bars(bars, [first, future], as_of_date="2024-06-19", mode="QFQ")
    assert cut_qfq[-1]["close"] == pytest.approx(9.5)
    full_qfq = compute_adjusted_bars(bars, [first, future], mode="QFQ")
    assert full_qfq[-1]["close"] == pytest.approx(11.1)
    assert full_qfq[2]["close"] == pytest.approx(9.5 / (12.0 / 11.0))


def test_adjustment_fallback_warnings_and_non_adjusting_categories() -> None:
    bars = [_bar("2024-06-18", 5.0), _bar("2024-06-19", 1.0)]
    impossible = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-06-19", category=1, cash_dividend_per_10=60.0
    )
    result = compute_adjusted_bars(bars, [impossible], mode="HFQ")
    assert result[0]["adjustment_warning"] is None
    assert result[1]["adj_factor"] == pytest.approx(1.0)
    assert result[1]["close"] == pytest.approx(1.0)
    assert result[1]["adjustment_warning"] is not None
    assert "回退" in result[1]["adjustment_warning"]

    no_prev = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-06-18", category=1, cash_dividend_per_10=5.0
    )
    first_bar_result = compute_adjusted_bars(bars, [no_prev], mode="HFQ")
    assert first_bar_result[0]["adj_factor"] == pytest.approx(1.0)
    assert first_bar_result[0]["adjustment_warning"] is not None

    bad_split = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-06-19", category=11, split_ratio=0.0
    )
    split_result = compute_adjusted_bars(bars, [bad_split], mode="HFQ")
    assert split_result[1]["adj_factor"] == pytest.approx(1.0)
    assert split_result[1]["adjustment_warning"] is not None

    share_change = CorporateActionEvent(
        symbol="600000.SH", ex_date="2024-06-19", category=5, split_ratio=2.0
    )
    ignored = compute_adjusted_bars(bars, [share_change], mode="HFQ")
    assert all(item["adj_factor"] == pytest.approx(1.0) for item in ignored)
    assert all(item["adjustment_warning"] is None for item in ignored)


def test_hfq_gap_guard_detects_raw_fake_gap_and_passes_after_hfq() -> None:
    bars = [_bar("2025-07-28", 20.0), _bar("2025-07-29", 10.0), _bar("2025-07-30", 10.2)]
    event = CorporateActionEvent(
        symbol="002594.SZ", ex_date="2025-07-29", category=1, bonus_per_10=10.0
    )
    raw_guard = hfq_gap_guard(bars)
    assert raw_guard["ok"] is False
    assert raw_guard["violation_count"] == 1
    assert raw_guard["min_daily_return_pct"] == pytest.approx(-50.0)
    assert raw_guard["violations"][0]["date"] == "2025-07-29"

    hfq = compute_adjusted_bars(bars, [event], mode="HFQ")
    adjusted_guard = hfq_gap_guard(hfq)
    assert adjusted_guard["ok"] is True
    assert adjusted_guard["violation_count"] == 0
    assert adjusted_guard["min_daily_return_pct"] == pytest.approx(0.0)
    assert adjusted_guard["threshold_pct"] == pytest.approx(-22.0)


def test_extract_cash_dividends_feeds_expectation_v2_ddm() -> None:
    events = [
        CorporateActionEvent(
            symbol="600519.SH",
            ex_date="2026-07-10",
            category=1,
            cash_dividend_per_10=20.0,
            source=GBBQ_SOURCE,
        ),
        CorporateActionEvent(
            symbol="600519.SH",
            ex_date="2026-12-26",
            category=1,
            cash_dividend_per_10=10.0,
            source=GBBQ_SOURCE,
        ),
        CorporateActionEvent(
            symbol="600519.SH",
            ex_date="2026-08-01",
            category=1,
            bonus_per_10=10.0,
            source=GBBQ_SOURCE,
        ),
        CorporateActionEvent(
            symbol="600519.SH",
            ex_date="2026-03-01",
            category=11,
            split_ratio=2.0,
            source=GBBQ_SOURCE,
        ),
    ]
    rows = extract_cash_dividends(events, as_of_date="2026-12-25")
    assert len(rows) == 1
    row = rows[0]
    assert {"ex_dividend_date", "cash_dividend_per_share", "bonus_per_share", "source"} <= set(row)
    assert row["ex_dividend_date"] == "2026-07-10"
    assert row["cash_dividend_per_share"] == pytest.approx(2.0)
    assert row["bonus_per_share"] == pytest.approx(0.0)
    assert row["source"] == GBBQ_SOURCE
    assert row["pretax_bonus_per_10_rmb"] == pytest.approx(20.0)

    config = load_v2_config(DEFAULT_V2_CONFIG_PATH)
    result = evaluate_dividend_ddm_view(
        rows, 40.0, as_of_date="2026-12-25", k_reference=0.08, config=config
    )
    assert result["status"] == "COMPUTED_AUXILIARY"
    assert result["trailing_12m_dps"] == pytest.approx(2.0)
    assert result["dividend_yield"] == pytest.approx(0.05)
    assert result["implied_dividend_growth"] == pytest.approx((0.08 - 0.05) / 1.05, abs=1e-5)

    # Feeding the full (un-cut) extraction is still PIT-safe because the DDM
    # evaluator drops ex-dividend dates on/after as_of_date itself.
    full_rows = extract_cash_dividends(events)
    assert len(full_rows) == 2
    full_result = evaluate_dividend_ddm_view(
        full_rows, 40.0, as_of_date="2026-12-25", k_reference=0.08, config=config
    )
    assert full_result["status"] == "COMPUTED_AUXILIARY"
    assert full_result["trailing_12m_dps"] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Shadow lab corporate-action settlement
# ---------------------------------------------------------------------------


def test_shadow_cash_dividend_credits_cash_and_prevents_false_stop() -> None:
    state = _make_state_with_position(
        entry_price=100.0,
        quantity=1000,
        stop_price=96.0,
        peak_price=101.0,
        last_price=100.0,
        cash=900_000.0,
    )
    event = CorporateActionEvent(
        symbol="600519.SH", ex_date="2026-06-15", category=1, cash_dividend_per_10=50.0
    )
    actions = apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]})
    assert len(actions) == 1
    entry = actions[0]
    assert entry["cash_per_share"] == pytest.approx(5.0)
    assert entry["cash_credit"] == pytest.approx(5000.0)
    assert entry["note"].startswith("除权除息结算 600519.SH")
    position = state["positions"]["600519.SH"]
    assert state["cash"] == pytest.approx(905_000.0)
    assert position["dividends_received"] == pytest.approx(5000.0)
    assert position["entry_price"] == pytest.approx(95.0)
    assert position["stop_price"] == pytest.approx(91.0)
    assert position["peak_price"] == pytest.approx(96.0)
    assert position["last_price"] == pytest.approx(95.0)
    assert position["quantity"] == 1000
    assert position["market_value"] == pytest.approx(95_000.0)
    assert state["cash"] + position["market_value"] == pytest.approx(1_000_000.0)

    ex_bar = {"open": 95.0, "high": 95.5, "low": 94.5, "close": 95.0}
    adjusted_checks = evaluate_position_exits(
        trade_date="2026-06-15",
        positions=state["positions"],
        bars_today={"600519.SH": ex_bar},
        market_context=_neutral_context(),
        mainlines=[],
    )
    assert adjusted_checks[0]["action"] == "HOLD"
    unadjusted = {
        "600519.SH": {
            **position,
            "entry_price": 100.0,
            "stop_price": 96.0,
            "peak_price": 101.0,
            "last_price": 100.0,
        }
    }
    raw_checks = evaluate_position_exits(
        trade_date="2026-06-15",
        positions=unadjusted,
        bars_today={"600519.SH": ex_bar},
        market_context=_neutral_context(),
        mainlines=[],
    )
    assert raw_checks[0]["action"] == "SELL"


def test_shadow_bonus_ten_for_ten_doubles_quantity_and_halves_costs() -> None:
    state = _make_state_with_position(
        entry_price=20.0,
        quantity=1000,
        stop_price=18.6,
        peak_price=20.0,
        last_price=20.0,
        cash=980_000.0,
    )
    event = CorporateActionEvent(
        symbol="600519.SH", ex_date="2026-06-15", category=1, bonus_per_10=10.0
    )
    actions = apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]})
    assert len(actions) == 1
    assert actions[0]["share_multiplier"] == pytest.approx(2.0)
    assert actions[0]["cash_credit"] == 0.0
    position = state["positions"]["600519.SH"]
    assert position["quantity"] == 2000
    assert position["entry_price"] == pytest.approx(10.0)
    assert position["stop_price"] == pytest.approx(9.3)
    assert position["peak_price"] == pytest.approx(10.0)
    assert position["last_price"] == pytest.approx(10.0)
    assert position["market_value"] == pytest.approx(20_000.0)
    assert state["cash"] == pytest.approx(980_000.0)
    assert state["cash"] + position["market_value"] == pytest.approx(1_000_000.0)


def test_shadow_category_11_split_accepts_dict_actions_and_ignores_other_categories() -> None:
    state = _make_state_with_position(
        entry_price=10.0,
        quantity=1000,
        stop_price=9.3,
        peak_price=10.0,
        last_price=10.0,
        cash=990_000.0,
    )
    actions = apply_corporate_actions_for_date(
        state,
        "2026-06-15",
        {
            "600519.SH": [
                {"ex_date": "2026-06-15", "category": 11, "split_ratio": 2.0},
                {"ex_date": "2026-06-15", "category": 5, "bonus_per_10": 10.0},
            ]
        },
    )
    assert len(actions) == 1
    assert actions[0]["category"] == 11
    assert actions[0]["share_multiplier"] == pytest.approx(2.0)
    position = state["positions"]["600519.SH"]
    assert position["quantity"] == 2000
    assert position["entry_price"] == pytest.approx(5.0)
    assert position["stop_price"] == pytest.approx(4.65)


def test_shadow_odd_lot_from_bonus_sold_in_one_go_without_residue() -> None:
    state = _make_state_with_position(
        entry_price=10.0,
        quantity=100,
        stop_price=9.3,
        peak_price=10.0,
        last_price=10.0,
        cash=999_000.0,
    )
    event = CorporateActionEvent(
        symbol="600519.SH", ex_date="2026-06-15", category=1, bonus_per_10=3.0
    )
    actions = apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]})
    assert actions[0]["quantity_before"] == 100
    assert actions[0]["quantity_after"] == 130
    position = state["positions"]["600519.SH"]
    assert position["quantity"] == 130
    assert position["stop_price"] == pytest.approx(round(9.3 / 1.3, 2))
    assert position["entry_price"] == pytest.approx(round(10.0 / 1.3, 2))

    with pytest.raises(ValueError):
        create_order(
            state,
            side="BUY",
            code="600519.SH",
            name="测试标的",
            instrument_type="STOCK",
            quantity=130,
            created_date="2026-06-15",
        )

    state, plan_day = run_shadow_lab_day(
        state,
        trade_date="2026-06-16",
        market_context=_neutral_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={
            "600519.SH": {
                "open": 7.0,
                "high": 7.1,
                "low": 6.9,
                "close": 7.0,
                "prev_close": 7.15,
                "ma20": 7.5,
            }
        },
    )
    assert plan_day["action_summary"] == "SELL_PLANNED"
    assert plan_day["sell_orders_created"][0]["quantity"] == 130

    state, settle_day = run_shadow_lab_day(
        state,
        trade_date="2026-06-17",
        market_context=_neutral_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={
            "600519.SH": {
                "open": 7.0,
                "high": 7.1,
                "low": 6.9,
                "close": 7.0,
                "prev_close": 7.0,
            }
        },
    )
    assert settle_day["filled_order_count"] == 1
    assert "600519.SH" not in state["positions"]
    sell_trades = [trade for trade in state["trades"] if trade["side"] == "SELL"]
    assert len(sell_trades) == 1
    assert sell_trades[0]["quantity"] == 130


def test_shadow_sell_full_liquidation_clears_odd_lot_via_broker() -> None:
    state = _make_state_with_position(
        entry_price=10.0,
        quantity=130,
        stop_price=9.0,
        peak_price=10.0,
        last_price=10.0,
        cash=998_700.0,
    )
    create_order(
        state,
        side="SELL",
        code="600519.SH",
        name="测试标的",
        instrument_type="STOCK",
        quantity=130,
        created_date="2026-06-16",
        reason="清仓",
    )
    bar = {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "prev_close": 10.0}
    receipts = settle_pending_orders_for_date(state, "2026-06-17", {"600519.SH": bar})
    assert len(receipts) == 1
    assert receipts[0]["status"] == "FILLED"
    assert receipts[0]["quantity"] == 130
    assert state["positions"] == {}
    sell_trade = state["trades"][-1]
    assert sell_trade["side"] == "SELL"
    assert sell_trade["quantity"] == 130


def test_shadow_buy_filled_on_ex_date_gets_no_dividend() -> None:
    state = create_initial_strategy_state(STRAT_MAINLINE_ETF)
    create_order(
        state,
        side="BUY",
        code="510300.SH",
        name="沪深300ETF华泰",
        instrument_type="ETF",
        quantity=1000,
        created_date="2026-06-12",
        limit_price=4.12,
        stop_price=3.72,
    )
    event = CorporateActionEvent(
        symbol="510300.SH", ex_date="2026-06-15", category=1, cash_dividend_per_10=0.5
    )
    state, day = run_shadow_lab_day(
        state,
        trade_date="2026-06-15",
        market_context=_neutral_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={
            "510300.SH": {
                "open": 4.0,
                "high": 4.05,
                "low": 3.98,
                "close": 4.02,
                "prev_close": 4.0,
                "ma20": 3.8,
            }
        },
        corporate_actions_today={"510300.SH": [event]},
    )
    assert day["filled_order_count"] == 1
    # The pre-ex-date buy order is re-priced for the ex-dividend, but the
    # position filled on the ex-date itself receives no cash entitlement.
    assert len(day["corporate_actions"]) == 1
    action_entry = day["corporate_actions"][0]
    assert action_entry["cash_credit"] == 0.0
    assert len(action_entry["orders_adjusted"]) == 1
    position = state["positions"]["510300.SH"]
    assert position["entry_date"] == "2026-06-15"
    assert position["quantity"] == 1000
    assert "dividends_received" not in position
    assert state["cash"] == pytest.approx(1_000_000.0 - 4004.0 - 0.4, abs=0.01)


def test_shadow_apply_skips_same_day_positions() -> None:
    state = _make_state_with_position(
        entry_date="2026-06-15",
        entry_price=10.0,
        quantity=1000,
        stop_price=9.3,
        peak_price=10.0,
        last_price=10.0,
        cash=990_000.0,
    )
    event = CorporateActionEvent(
        symbol="600519.SH",
        ex_date="2026-06-15",
        category=1,
        cash_dividend_per_10=10.0,
        bonus_per_10=10.0,
    )
    assert apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]}) == []
    position = state["positions"]["600519.SH"]
    assert position["quantity"] == 1000
    assert position["entry_price"] == pytest.approx(10.0)
    assert state["cash"] == pytest.approx(990_000.0)


def test_shadow_pending_orders_adjusted_for_ex_rights() -> None:
    state = _make_state_with_position(
        entry_price=10.0,
        quantity=1000,
        stop_price=9.3,
        peak_price=10.0,
        last_price=10.0,
        cash=990_000.0,
    )
    buy_order = create_order(
        state,
        side="BUY",
        code="600519.SH",
        name="测试标的",
        instrument_type="STOCK",
        quantity=500,
        created_date="2026-06-12",
        limit_price=10.5,
        stop_price=9.5,
    )
    sell_order = create_order(
        state,
        side="SELL",
        code="600519.SH",
        name="测试标的",
        instrument_type="STOCK",
        quantity=1000,
        created_date="2026-06-12",
        limit_price=10.8,
        stop_price=9.3,
    )
    same_day_buy = create_order(
        state,
        side="BUY",
        code="600519.SH",
        name="测试标的",
        instrument_type="STOCK",
        quantity=200,
        created_date="2026-06-15",
        limit_price=10.5,
    )
    filled_buy = create_order(
        state,
        side="BUY",
        code="600519.SH",
        name="测试标的",
        instrument_type="STOCK",
        quantity=100,
        created_date="2026-06-11",
        limit_price=10.5,
    )
    filled_buy["status"] = "FILLED"
    event = CorporateActionEvent(
        symbol="600519.SH",
        ex_date="2026-06-15",
        category=1,
        cash_dividend_per_10=10.0,
        bonus_per_10=10.0,
    )
    actions = apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]})
    assert len(actions) == 1
    assert len(actions[0]["orders_adjusted"]) == 2
    assert buy_order["limit_price"] == pytest.approx(4.75)
    assert buy_order["stop_price"] == pytest.approx(4.25)
    assert buy_order["quantity"] == 500
    assert sell_order["limit_price"] == pytest.approx(4.9)
    assert sell_order["stop_price"] == pytest.approx(4.15)
    assert sell_order["quantity"] == 2000
    assert same_day_buy["limit_price"] == pytest.approx(10.5)
    assert filled_buy["limit_price"] == pytest.approx(10.5)
    position = state["positions"]["600519.SH"]
    assert position["quantity"] == 2000
    assert position["entry_price"] == pytest.approx(4.5)
    assert position["stop_price"] == pytest.approx(4.15)
    assert position["peak_price"] == pytest.approx(4.5)
    assert position["dividends_received"] == pytest.approx(1000.0)
    assert state["cash"] == pytest.approx(991_000.0)


def test_shadow_corporate_actions_idempotent_even_with_force_rerun() -> None:
    state = _make_state_with_position(
        entry_price=20.0,
        quantity=1000,
        stop_price=18.6,
        peak_price=20.0,
        last_price=20.0,
        cash=980_000.0,
    )
    event = CorporateActionEvent(
        symbol="600519.SH",
        ex_date="2026-06-15",
        category=1,
        cash_dividend_per_10=10.0,
        bonus_per_10=10.0,
    )
    first = apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]})
    assert len(first) == 1
    position = state["positions"]["600519.SH"]
    assert position["quantity"] == 2000
    assert position["entry_price"] == pytest.approx(9.5)
    assert position["dividends_received"] == pytest.approx(1000.0)
    assert state["cash"] == pytest.approx(981_000.0)

    second = apply_corporate_actions_for_date(state, "2026-06-15", {"600519.SH": [event]})
    assert second == []
    assert state["cash"] == pytest.approx(981_000.0)
    assert state["positions"]["600519.SH"]["quantity"] == 2000
    assert state["corporate_actions_applied"] == ["600519.SH|2026-06-15|1"]

    day_kwargs: dict[str, Any] = {
        "trade_date": "2026-06-15",
        "market_context": _neutral_context(),
        "mainlines": [],
        "news_items": [],
        "etf_universe_items": [],
        "stock_candidates": [],
        "bars_today": {
            "600519.SH": {
                "open": 9.5,
                "high": 9.6,
                "low": 9.4,
                "close": 9.5,
                "prev_close": 9.5,
                "ma20": 9.0,
            }
        },
        "corporate_actions_today": {"600519.SH": [event]},
    }
    state, day = run_shadow_lab_day(state, **day_kwargs)
    assert day["corporate_actions"] == []
    assert state["cash"] == pytest.approx(981_000.0)
    assert state["positions"]["600519.SH"]["quantity"] == 2000

    state, skipped = run_shadow_lab_day(state, **day_kwargs)
    assert skipped["skipped"] is True
    assert skipped["corporate_actions"] == []

    state, forced = run_shadow_lab_day(state, force=True, **day_kwargs)
    assert forced["corporate_actions"] == []
    assert state["cash"] == pytest.approx(981_000.0)
    assert state["positions"]["600519.SH"]["quantity"] == 2000
    json.dumps(state)


def test_engine_records_corporate_actions_in_decision_log_and_summary() -> None:
    state = _make_state_with_position(
        entry_price=10.0,
        quantity=1000,
        stop_price=9.3,
        peak_price=10.0,
        last_price=10.0,
        cash=990_000.0,
    )
    event = CorporateActionEvent(
        symbol="600519.SH", ex_date="2026-06-16", category=1, cash_dividend_per_10=10.0
    )
    state, day = run_shadow_lab_day(
        state,
        trade_date="2026-06-16",
        market_context=_neutral_context(),
        mainlines=[],
        news_items=[],
        etf_universe_items=[],
        stock_candidates=[],
        bars_today={
            "600519.SH": {
                "open": 9.0,
                "high": 9.1,
                "low": 8.9,
                "close": 9.0,
                "prev_close": 10.0,
                "ma20": 8.5,
            }
        },
        corporate_actions_today={"600519.SH": [event]},
    )
    assert len(day["corporate_actions"]) == 1
    logged = state["decision_log"][-1]["corporate_actions"]
    assert len(logged) == 1
    assert logged[0]["event_key"] == "600519.SH|2026-06-16|1"
    position = state["positions"]["600519.SH"]
    assert position["entry_price"] == pytest.approx(9.0)
    assert position["stop_price"] == pytest.approx(8.3)
    assert state["cash"] == pytest.approx(991_000.0)
    assert day["equity"] == pytest.approx(1_000_000.0)
    json.dumps(state)
