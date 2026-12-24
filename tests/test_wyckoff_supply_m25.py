"""Offline acceptance tests for the Wyckoff M2A + four-book M2.5 engines.

Ported from IDEA-008 ``test_idea008_wyckoff.py`` and
``test_idea008_wyckoff_m25.py``.  Covers:
* LF-normalised config hashes, governance flags and zero banned actor phrases
* strict causal prefix invariance (``analyze(bars[:k])`` bit-identical to the
  full series at ``t_k``) including causal VAP, waves, SOT and 50% principle
* one-word limit-lock isolation and raw-series rejection
* SOT + 50% retrace, Spring tiers, bear-market trap, 1-3 bar crisis management
* VPA 2x2 direction split for ``LOW_VOL_HIGH_BODY`` (down bars never "诱多")
* new 60-day high honest labelling (no fabricated target / reward-risk)
* 1% risk ruler vs 20% initial-position cap, 100-share/unit guard
* hard-supply deadband boundaries and ETF 3-day turning redemption
* zero unsourced actor claims and at least two coexisting hypotheses
"""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from trading_system import supply_demand  # noqa: E402
from trading_system.supply_demand import (  # noqa: E402
    BANNED_ACTOR_PHRASES,
    CAUSE_CN,
    EVENT_CN,
    M25_EVENT_CN,
    SPRING_CODES,
    STATE_CN,
    TRADABLE_SPRING_CODES,
    VPA_QUADRANT_CN,
    VSA_STATUS_CN,
    WAVE_DIR_CN,
    WyckoffBar,
    analyze,
    analyze_m25,
    apply_hard_supply_overlay,
    assert_no_unsourced_actor_claims,
    classify_deadband,
    clv,
    compute_risk_block,
    compute_vap,
    etf_deadband,
    holder_deadband,
    lf_normalize,
    lf_sha256_bytes,
    lf_sha256_short,
    load_books_config,
    load_wyckoff_config,
    margin_deadband,
)

PACKAGE_DIR = Path(supply_demand.__file__).resolve().parent


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def bdays(n: int, start: date = date(2024, 1, 1)) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# M2A helpers
# ---------------------------------------------------------------------------
def base_bars(n: int = 80) -> tuple[list[WyckoffBar], list[date]]:
    dates = bdays(n + 2)
    bars: list[WyckoffBar] = []
    for i in range(n):
        close = 10.0 + 0.02 * ((i % 7) - 3)
        open_ = close - 0.02 * ((i % 5) - 2)
        high = close + 0.3 + 0.05 * (i % 3)
        low = close - 0.3
        vol = 800.0 + 100.0 * (i % 5)
        bars.append(
            WyckoffBar(
                trade_date=dates[i],
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=vol,
            )
        )
    return bars, dates


def event_series(**kw: Any) -> list[WyckoffBar]:
    bars, dates = base_bars(80)
    bars.append(WyckoffBar(trade_date=dates[80], **kw))
    return bars


def wave_series() -> list[WyckoffBar]:
    closes: list[float] = []
    vols: list[float] = []
    closes += [10.0] * 30
    vols += [1000.0] * 30
    for x in [10.2, 10.4, 10.6, 10.8, 11.0, 11.2, 11.4, 11.6]:
        closes.append(x)
        vols.append(1000.0)
    for x in [11.4, 11.2, 11.0, 10.8, 10.6, 10.4, 10.2, 10.0, 9.8]:
        closes.append(x)
        vols.append(1000.0)
    for x in [10.0, 10.2, 10.4, 10.6, 10.8, 11.0, 11.2, 11.4, 11.6, 11.8]:
        closes.append(x)
        vols.append(500.0)
    for x in [11.6, 11.4, 11.2, 11.0, 10.8, 10.6, 10.4, 10.2, 10.0, 9.9, 9.8]:
        closes.append(x)
        vols.append(400.0)
    for x in [10.0, 10.2, 10.4, 10.6, 10.8, 11.0]:
        closes.append(x)
        vols.append(400.0)
    dates = bdays(len(closes))
    bars: list[WyckoffBar] = []
    prev = closes[0]
    for i, (c, v) in enumerate(zip(closes, vols, strict=True)):
        high = max(c, prev) + 0.1
        low = min(c, prev) - 0.1
        bars.append(
            WyckoffBar(
                trade_date=dates[i],
                open=prev,
                high=high,
                low=low,
                close=c,
                volume=v,
            )
        )
        prev = c
    return bars


# ---------------------------------------------------------------------------
# M2.5 helpers
# ---------------------------------------------------------------------------
def flat_bars(
    n: int = 70,
    price: float = 10.0,
    rng: float = 0.10,
    vol: float = 1000.0,
    start: date = date(2024, 1, 1),
) -> list[WyckoffBar]:
    ds = bdays(n, start)
    out: list[WyckoffBar] = []
    for i, d in enumerate(ds):
        c = price + (0.01 if i % 3 == 0 else (-0.01 if i % 3 == 1 else 0.0))
        out.append(WyckoffBar(trade_date=d, open=c, high=c + rng, low=c - rng, close=c, volume=vol))
    return out


def build_series(
    closes: list[float],
    vols: list[float],
    rng: float = 0.08,
    pad: int = 45,
    start: date = date(2024, 1, 1),
) -> list[WyckoffBar]:
    ds = bdays(pad + len(closes), start)
    allc = [closes[0]] * pad + list(closes)
    allv = [1000.0] * pad + list(vols)
    bars: list[WyckoffBar] = []
    prev = allc[0]
    for i, (c, v) in enumerate(zip(allc, allv, strict=True)):
        hi = max(c, prev) + rng
        lo = min(c, prev) - rng
        bars.append(WyckoffBar(trade_date=ds[i], open=prev, high=hi, low=lo, close=c, volume=v))
        prev = c
    return bars


@pytest.fixture(scope="module")
def cfg() -> dict[str, Any]:
    return load_books_config()


@pytest.fixture(scope="module")
def wyckoff_cfg() -> Any:
    return load_wyckoff_config()


# ---------------------------------------------------------------------------
# Config, governance, LF hash and banned-phrase guards
# ---------------------------------------------------------------------------
def test_config_metadata_and_lf_normalized_hashes() -> None:
    wyckoff = load_wyckoff_config()
    books = load_books_config()
    assert wyckoff.price_basis == "HFQ"
    assert wyckoff.windows.rvol_basis == "PRIOR_EXCLUDING_CURRENT"
    assert wyckoff.hypotheses.min_hypotheses >= 2
    assert wyckoff.hypotheses.actor_identity_status == "UNIDENTIFIED"
    assert books["price_basis"] == "HFQ"
    assert books["status"] == "PROPOSED"
    assert books["authority"] is False
    assert books["investment_value"] == "UNKNOWN"
    assert books["live_execution_blocked"] is True
    assert books["param_status"] == "V2_BOOKS_CANDIDATE_UNCALIBRATED"
    assert books["deadband"]["holder_change_ratio_pct"] == {"lower": -2.0, "upper": 2.0}
    assert books["deadband"]["margin_balance_change_5d_pct"] == {"lower": -1.5, "upper": 1.5}
    assert books["deadband"]["etf_share_change_5d_pct"] == {"lower": -1.0, "upper": 1.0}
    assert books["deadband"]["etf_short_flow_window_days"] == 3

    configs_dir = PACKAGE_DIR / "configs"
    assert lf_sha256_short(configs_dir / "v1_wyckoff_supply_rules.json") == "4ca731c892ce"
    assert lf_sha256_short(configs_dir / "v1_hard_supply_rules.json") == "0627c557b7a2"
    assert lf_sha256_short(configs_dir / "v2_wyckoff_books_rules.json") == "1767efbf62ed"

    raw = (configs_dir / "v2_wyckoff_books_rules.json").read_bytes()
    lf = lf_normalize(raw)
    crlf = lf.replace(b"\n", b"\r\n")
    assert lf_sha256_bytes(crlf) == lf_sha256_bytes(lf)
    assert b"\r\n" not in lf


def test_no_banned_actor_phrases_in_source_or_outputs(
    cfg: dict[str, Any], wyckoff_cfg: Any
) -> None:
    source_files = [
        p for p in PACKAGE_DIR.rglob("*") if p.is_file() and p.suffix in {".py", ".json"}
    ]
    assert source_files
    for path in source_files:
        text = path.read_text(encoding="utf-8")
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text, f"{phrase} leaked in {path.name}"

    bars = flat_bars(70)
    m25 = analyze_m25(bars, cfg)
    m2a = analyze(bars, wyckoff_cfg)
    for payload in (m25, m2a):
        text = json.dumps(payload, ensure_ascii=False)
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text
    assert cfg["terminology"]["canonical_bottom_climax_label"].startswith("SC")
    assert cfg["terminology"]["canonical_top_climax_label"].startswith("BC")
    assert "恐慌抛售" in M25_EVENT_CN["SC_CANDIDATE"]
    assert "抢购高潮" in M25_EVENT_CN["BC_CANDIDATE"]

    with pytest.raises(ValueError):
        assert_no_unsourced_actor_claims("\u4e3b\u529b\u8d44\u91d1\u4ecb\u5165")


def test_governance_flags_on_outputs(cfg: dict[str, Any], wyckoff_cfg: Any) -> None:
    bars = flat_bars(70)
    for payload in (analyze(bars, wyckoff_cfg), analyze_m25(bars, cfg)):
        assert payload["status"] == "PROPOSED"
        assert payload["authority"] is False
        assert payload["investment_value"] == "UNKNOWN"
        assert payload["live_execution_blocked"] is True
        assert payload["broker_connected"] is False
        for hypothesis in payload["hypotheses"]:
            assert hypothesis["status"] == "PROPOSED"
            assert hypothesis["authority"] is False
            assert hypothesis["investment_value"] == "UNKNOWN"
            assert hypothesis["live_execution_blocked"] is True
            assert hypothesis["broker_connected"] is False


# ---------------------------------------------------------------------------
# M2A engine tests
# ---------------------------------------------------------------------------
def test_synthetic_spring_utad_sos_no_supply_and_vsa_events(wyckoff_cfg: Any) -> None:
    base, _dates = base_bars(80)
    prior_high = max(b.high for b in base[-20:])
    prior_low = min(b.low for b in base[-20:])

    spring = event_series(open=9.9, high=10.1, low=prior_low - 0.15, close=10.0, volume=1000.0)
    res = analyze(spring, wyckoff_cfg)
    assert "SPRING_CANDIDATE" in res["latest"]["event_codes"]
    assert res["latest"]["base"]["clv"]["value"] >= 0.55

    utad = event_series(open=10.2, high=prior_high + 0.15, low=9.9, close=10.0, volume=1000.0)
    res = analyze(utad, wyckoff_cfg)
    assert "UTAD_CANDIDATE" in res["latest"]["event_codes"]
    assert res["latest"]["base"]["clv"]["value"] <= 0.35

    sos = event_series(open=10.2, high=10.9, low=10.0, close=10.8, volume=3000.0)
    res = analyze(sos, wyckoff_cfg)
    assert "SOS_BREAKOUT" in res["latest"]["event_codes"]
    assert res["latest"]["base"]["clv"]["value"] >= 0.70
    assert res["latest"]["base"]["rvol_20"]["value"] >= 1.5

    no_supply = event_series(open=10.0, high=10.3, low=10.0, close=10.25, volume=400.0)
    res = analyze(no_supply, wyckoff_cfg)
    assert "NO_SUPPLY_TEST" in res["latest"]["event_codes"]
    assert res["latest"]["base"]["rvol_20"]["value"] < 0.7
    assert res["latest"]["base"]["range_atr_20"]["value"] < 0.75
    assert res["latest"]["base"]["clv"]["value"] >= 0.5

    vsa_supply = event_series(open=10.1, high=10.4, low=9.9, close=10.05, volume=2500.0)
    res = analyze(vsa_supply, wyckoff_cfg)
    assert res["latest"]["vsa"]["status"] == "COMPUTED"
    assert "EFFORT_NO_RESULT_SUPPLY_WARN" in res["latest"]["event_codes"]
    assert res["latest"]["base"]["clv"]["value"] < 0.4

    absorption = event_series(open=9.4, high=9.75, low=9.4, close=9.7, volume=2500.0)
    res = analyze(absorption, wyckoff_cfg)
    assert "EFFORT_ABSORPTION_DEMAND_WATCH" in res["latest"]["event_codes"]
    assert res["latest"]["base"]["clv"]["value"] > 0.6


def test_weis_wave_demand_and_supply_exhaustion(wyckoff_cfg: Any) -> None:
    bars = wave_series()
    res = analyze(bars, wyckoff_cfg)
    directions = [w["direction"] for w in res["waves_frozen"]]
    assert directions == ["UP", "DOWN", "UP", "DOWN"]
    signal_codes = [s["event_code"] for s in res["signals"] if s["category"] == "WEIS_WAVE"]
    assert "WAVE_DEMAND_EXHAUSTION" in signal_codes
    assert "WAVE_SUPPLY_EXHAUSTION" in signal_codes
    waves = {w["wave_id"]: w for w in res["waves_frozen"]}
    for sig in res["signals"]:
        if sig["category"] != "WEIS_WAVE":
            continue
        wave = waves[sig["wave_id"]]
        assert sig["date"] >= wave["end_date"]
        assert sig["date"] >= wave["confirmed_at"]
        assert wave["signal"] == sig["event_code"]
    for prev, nxt in zip(res["waves_frozen"], res["waves_frozen"][1:], strict=False):
        assert prev["end_index"] < nxt["start_index"]


def test_m2a_prefix_invariance_truncate_and_tamper_future(wyckoff_cfg: Any) -> None:
    bars = wave_series()
    cutoff_index = 62
    t = bars[cutoff_index].trade_date
    base = analyze(bars, wyckoff_cfg, as_of=t)
    tampered: list[WyckoffBar] = []
    for b in bars:
        if b.trade_date > t:
            tampered.append(
                WyckoffBar(
                    trade_date=b.trade_date,
                    open=b.open * 10.0,
                    high=b.high * 10.0,
                    low=b.low * 10.0,
                    close=b.close * 10.0,
                    volume=b.volume * 10.0,
                )
            )
        else:
            tampered.append(b)
    tampered_res = analyze(tampered, wyckoff_cfg, as_of=t)
    assert _dumps(base) == _dumps(tampered_res)

    full = analyze(bars, wyckoff_cfg)
    assert _dumps(full["daily"][: cutoff_index + 1]) == _dumps(base["daily"])
    prefix = analyze(bars[: cutoff_index + 1], wyckoff_cfg)
    assert _dumps(prefix["daily"]) == _dumps(base["daily"])
    full_prefix_waves = [w for w in full["waves_frozen"] if w["confirmed_at"] <= t.isoformat()]
    assert _dumps(full_prefix_waves) == _dumps(base["waves_frozen"])


def test_h_eq_l_limit_lock_is_marked_and_excluded(wyckoff_cfg: Any) -> None:
    bars, dates = base_bars(80)
    limit_bar = WyckoffBar(
        trade_date=dates[80],
        open=10.5,
        high=10.5,
        low=10.5,
        close=10.5,
        volume=1000.0,
        one_word_lock_flag=True,
    )
    assert clv(limit_bar) is None
    res = analyze(bars + [limit_bar], wyckoff_cfg)
    latest = res["latest"]
    assert latest["base"]["clv"]["value"] is None
    assert latest["base"]["clv"]["status"] == "UNDEFINED"
    assert latest["distortion_flag"] == "DISTORTED_BY_LIMIT_LOCK"
    assert latest["distorted_by_limit_lock"] is True
    assert latest["vsa"]["status"] == "DISTORTED_BY_LIMIT_LOCK"
    assert latest["vsa"]["vsa_z"]["vsa_z"] is None
    assert latest["event_codes"] == []
    assert latest["state"] == "UNKNOWN"
    assert "DISTORTED_BY_LIMIT_LOCK" in latest["state_reason"]
    assert res["quality"]["distorted_bars_count"] == 1


def test_etf_hfq_rejects_raw_and_does_not_fake_split_drop(wyckoff_cfg: Any) -> None:
    with pytest.raises(ValueError, match="HFQ"):
        WyckoffBar(
            trade_date=date(2024, 1, 1),
            open=10.0,
            high=10.5,
            low=9.5,
            close=10.0,
            volume=1000.0,
            price_basis="UNADJUSTED",
        )
    bars, _dates = base_bars(90)
    hfq_bars = [
        WyckoffBar(
            trade_date=b.trade_date,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            price_basis="HFQ",
        )
        for b in bars
    ]
    res = analyze(hfq_bars, wyckoff_cfg)
    closes = [b.close for b in hfq_bars]
    max_abs_ret = max(abs(closes[i] / closes[i - 1] - 1.0) for i in range(1, len(closes)))
    assert max_abs_ret < 0.1
    assert "WAVE_SUPPLY_EXHAUSTION" not in res["event_counts"]
    fallback_bars = [
        WyckoffBar(
            trade_date=b.trade_date,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            price_basis="HFQ_FALLBACK_TO_DAY_RATIO_1",
        )
        for b in bars
    ]
    fallback_res = analyze(fallback_bars, wyckoff_cfg)
    assert fallback_res["price_basis"] == "HFQ_FALLBACK_TO_DAY_RATIO_1"


def test_hypotheses_at_least_two_and_actor_unidentified(wyckoff_cfg: Any) -> None:
    sos = event_series(open=10.2, high=10.9, low=10.0, close=10.8, volume=3000.0)
    for bars in (sos, base_bars(10)[0]):
        res = analyze(bars, wyckoff_cfg)
        assert res["actor_identity_status"] == "UNIDENTIFIED"
        assert len(res["hypotheses"]) >= 2
        for h in res["hypotheses"]:
            assert h["coexistence_relation"] == "COEXIST"
            assert h["actor_identity_status"] == "UNIDENTIFIED"
            for key in (
                "hypothesis_id",
                "label",
                "statement",
                "support_candidates",
                "counter_candidates",
                "discriminating_evidence",
                "falsifiers",
            ):
                assert key in h
        text = json.dumps(res, ensure_ascii=False)
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text
        assert res["status"] == "PROPOSED"
        assert res["authority"] is False
        assert res["investment_value"] == "UNKNOWN"
        assert res["param_status"] == "V1_CANDIDATE_UNCALIBRATED"
        assert res["live_execution_blocked"] is True
        assert res["broker_connected"] is False


def test_vsa_insufficient_history_status(wyckoff_cfg: Any) -> None:
    bars, _dates = base_bars(10)
    res = analyze(bars, wyckoff_cfg)
    assert res["latest"]["vsa"]["status"] == "INSUFFICIENT_HISTORY"
    assert res["latest"]["vsa"]["vsa_z"]["vsa_z"] is None
    assert res["latest"]["state"] == "UNKNOWN"
    assert set(STATE_CN) >= {"DEMAND_DOMINANT", "EQUILIBRIUM", "UNKNOWN"}
    assert set(EVENT_CN) >= {"SPRING_CANDIDATE", "UTAD_CANDIDATE", "SOS_BREAKOUT"}
    assert set(CAUSE_CN) >= {"CAUSE_INSUFFICIENT", "CAUSE_STRONG"}
    assert set(VSA_STATUS_CN) >= {"COMPUTED", "INSUFFICIENT_HISTORY"}
    assert WAVE_DIR_CN == {"UP": "上涨波", "DOWN": "下跌波"}


# ---------------------------------------------------------------------------
# M2.5 engine tests
# ---------------------------------------------------------------------------
def test_sot_and_50_percent_rule_causal_synthetic(cfg: dict[str, Any]) -> None:
    closes = [10.2 + 0.2 * i for i in range(11)]
    closes += [12.0, 11.8, 11.6, 11.4, 11.2]
    closes += [11.4, 11.6, 11.8, 11.95, 12.05, 12.15, 12.25]
    closes += [11.9, 11.6, 11.4, 11.2]
    vols = [1000.0] * (11 + 5 + 7) + [2500.0] * 4
    bars = build_series(closes, vols, rng=0.08, pad=45)
    res = analyze_m25(bars, cfg)
    sot_days = [d for d in res["daily"] if "SOT_TOP_WARN" in d["event_codes"]]
    assert len(sot_days) == 1
    day = sot_days[0]
    ev = next(e for e in day["events"] if e["event_code"] == "SOT_TOP_WARN")
    assert ev["factors"]["new_extreme"] is True
    assert 0 < ev["factors"]["advance_ratio"] < 0.5
    assert res["latest"]["sot"]["status"] == "SOT_TOP_WARN"

    idx = res["daily"].index(day)
    before = analyze_m25(bars, cfg, as_of=bars[idx - 1].trade_date)
    assert before["latest"]["sot"]["top_warn_count"] == 0
    at = analyze_m25(bars, cfg, as_of=bars[idx].trade_date)
    assert at["latest"]["sot"]["status"] == "SOT_TOP_WARN"
    assert _dumps(at["daily"]) == _dumps(res["daily"][: idx + 1])

    retr = [s for s in res["signals"] if s["event_code"] == "RETRACE_50_SUPPLY_WARN"]
    assert retr and any(s["factors"]["retrace_ratio"] > 0.5 for s in retr)


def test_spring_three_tiers_and_bear_market_trap(cfg: dict[str, Any]) -> None:
    base = flat_bars(70)
    prior_low = min(b.low for b in base[-20:])
    ds = bdays(71)
    best = WyckoffBar(
        trade_date=ds[70],
        open=10.0,
        high=10.02,
        low=prior_low - 0.05,
        close=10.0,
        volume=300.0,
    )
    moderate = WyckoffBar(
        trade_date=ds[70],
        open=10.0,
        high=10.02,
        low=prior_low - 0.05,
        close=10.0,
        volume=1000.0,
    )
    shakeout = WyckoffBar(
        trade_date=ds[70],
        open=10.0,
        high=10.10,
        low=prior_low - 0.60,
        close=10.07,
        volume=3000.0,
    )
    res_best = analyze_m25(base + [best], cfg)
    res_mod = analyze_m25(base + [moderate], cfg)
    res_shk = analyze_m25(base + [shakeout], cfg)
    assert res_best["latest"]["spring"]["latest_event_code"] == "SPRING_BEST_LOW_VOL"
    assert res_mod["latest"]["spring"]["latest_event_code"] == "SPRING_MODERATE_NEEDS_ST"
    assert res_shk["latest"]["spring"]["latest_event_code"] == "SHAKEOUT_HIGH_VOL_NEEDS_ST"
    for code in TRADABLE_SPRING_CODES:
        assert code in SPRING_CODES

    n = 65
    closes = [20.0 - i * (9.6 / (n - 1)) for i in range(n)]
    dsn = bdays(n + 1)
    bars: list[WyckoffBar] = []
    prev = closes[0]
    for i in range(n):
        c = closes[i]
        bars.append(
            WyckoffBar(
                trade_date=dsn[i],
                open=prev,
                high=max(c, prev) + 0.15,
                low=min(c, prev) - 0.15,
                close=c,
                volume=1000.0,
            )
        )
        prev = c
    plow = min(b.low for b in bars[-20:])
    last_close = bars[-1].close
    low = plow - 0.06
    high = last_close + 0.02
    close = low + 0.80 * (high - low)
    trap = WyckoffBar(
        trade_date=dsn[n],
        open=last_close,
        high=high,
        low=low,
        close=close,
        volume=1000.0,
    )
    res_trap = analyze_m25(bars + [trap], cfg)
    lat = res_trap["latest"]
    assert "BEAR_MARKET_SPRING_TRAP_WARN" in lat["events_today_codes"]
    assert lat["spring"]["latest_event_code"] == "BEAR_MARKET_SPRING_TRAP_WARN"
    assert "BEAR_MARKET_SPRING_TRAP_WARN" not in TRADABLE_SPRING_CODES
    assert lat["position"]["position"] == 4


def test_crisis_management_1_to_3_bars(cfg: dict[str, Any]) -> None:
    base = flat_bars(70)
    prior_low = min(b.low for b in base[-20:])
    ds = bdays(76)
    spring = WyckoffBar(
        trade_date=ds[70],
        open=10.0,
        high=10.02,
        low=prior_low - 0.05,
        close=10.0,
        volume=300.0,
    )
    crisis_bar = WyckoffBar(
        trade_date=ds[71], open=10.0, high=10.0, low=9.60, close=9.70, volume=2500.0
    )
    res = analyze_m25(base + [spring, crisis_bar], cfg)
    lat = res["latest"]
    assert lat["crisis"]["warning_count"] == 1
    ev = lat["crisis"]["latest"]
    assert ev["event_code"] == "CRISIS_MGMT_EARLY_EXIT_WARN"
    assert ev["factors"]["bars_after_signal"] == 1
    assert ev["factors"]["new_high_since_signal"] is False
    assert ev["factors"]["bearish_high_volume_bar"] is True
    assert ev["factors"]["close_below_signal_low"] is True

    quiet = [
        WyckoffBar(
            trade_date=ds[70 + k], open=10.0, high=10.01, low=9.99, close=10.0, volume=1000.0
        )
        for k in range(1, 4)
    ]
    bar_age3 = WyckoffBar(
        trade_date=ds[73], open=10.0, high=10.0, low=9.60, close=9.70, volume=2500.0
    )
    res_age3 = analyze_m25(base + [spring, quiet[0], quiet[1], bar_age3], cfg)
    assert res_age3["latest"]["crisis"]["warning_count"] == 1
    assert res_age3["latest"]["crisis"]["latest"]["factors"]["bars_after_signal"] == 3
    bar_age4 = WyckoffBar(
        trade_date=ds[74], open=10.0, high=10.0, low=9.60, close=9.70, volume=2500.0
    )
    res_age4 = analyze_m25(base + [spring] + quiet + [bar_age4], cfg)
    assert res_age4["latest"]["crisis"]["warning_count"] == 0


def test_deadband_boundaries_and_turning_direction(cfg: dict[str, Any]) -> None:
    band = cfg["deadband"]["holder_change_ratio_pct"]
    assert classify_deadband(2.0, band)["location"] == "WITHIN_BAND"
    assert classify_deadband(2.0001, band)["location"] == "ABOVE_BAND"
    assert classify_deadband(-2.0, band)["location"] == "WITHIN_BAND"
    assert classify_deadband(-2.0001, band)["location"] == "BELOW_BAND"
    assert classify_deadband(None, band)["location"] == "UNKNOWN"

    # 东山精密 +0.01% holder change falls inside the neutral deadband.
    holder = holder_deadband(
        {
            "status": "PIT_VISIBLE",
            "latest": {"holder_num_ratio": 0.010017595007},
        },
        cfg,
    )
    assert holder["deadband"]["location"] == "WITHIN_BAND"
    assert holder["stance"] == "NEUTRAL"
    assert holder["stance_label_cn"] == "中性/无显著变化"
    assert holder["deadband"]["label"] == "中性/无显著变化"

    holder_down = holder_deadband(
        {"status": "PIT_VISIBLE", "latest": {"holder_num_ratio": -7.77}}, cfg
    )
    assert holder_down["stance"] == "CONVERGENCE"
    assert holder_down["score"] == 1

    margin_ptl = margin_deadband(
        {
            "status": "PIT_VISIBLE",
            "balance_changes": {"5": 0.01},
            "net_buys": {"5": 5e6},
        },
        cfg,
    )
    assert margin_ptl["deadband"]["location"] == "WITHIN_BAND"
    assert margin_ptl["stance"] == "MIXED_OR_NEUTRAL"
    assert margin_ptl["stance_label_cn"] == "中性/无显著变化"

    margin_up = margin_deadband(
        {
            "status": "PIT_VISIBLE",
            "balance_changes": {"5": 0.01668207382771425},
            "net_buys": {"5": 5e6},
        },
        cfg,
    )
    assert margin_up["deadband"]["location"] == "ABOVE_BAND"
    assert margin_up["stance"] == "LEVERAGE_INCREASE"
    assert margin_up["score"] == 1

    etf_turn = etf_deadband(
        {
            "status": "DAILY_SERIES",
            "changes_pct": {"5": 0.05, "10": None, "3": -0.045},
            "flow_proxy_cny": {"5": 1e7, "10": None, "3": -2e6},
        },
        cfg,
    )
    assert etf_turn["stance"] == "NET_SUBSCRIPTION"
    assert etf_turn["short_term"]["direction"] == "SHORT_TERM_NET_REDEMPTION"
    assert etf_turn["short_term"]["turning"] is True
    assert "拐点线索" in etf_turn["short_term"]["label"]

    etf_flat = etf_deadband(
        {
            "status": "DAILY_SERIES",
            "changes_pct": {"5": 0.005, "10": None, "3": 0.003},
            "flow_proxy_cny": {"5": 1e6, "10": None, "3": 5e5},
        },
        cfg,
    )
    assert etf_flat["stance"] == "FLAT_OR_NEUTRAL"
    assert etf_flat["score"] == 0
    assert etf_flat["short_term"]["turning"] is False

    etf_single = etf_deadband(
        {"status": "SINGLE_SNAPSHOT_ONLY", "stance": "SINGLE_SNAPSHOT_ONLY"},
        cfg,
    )
    assert etf_single["stance"] == "SINGLE_SNAPSHOT_ONLY"
    assert etf_single["deadband"]["location"] == "UNKNOWN"
    assert etf_single["short_term"]["direction"] == "UNKNOWN"


def test_new_high_60_honest_no_fabricated_target(cfg: dict[str, Any]) -> None:
    rb = compute_risk_block(
        entry_raw=50.0,
        raw_ratio=1.0,
        support_hvn_raw=42.0,
        prior_low_20_raw=45.0,
        resistance_hvn_raw=None,
        prior_high_60_raw=None,
        is_new_high_60=True,
        has_60d_window=True,
        config=cfg,
    )
    assert rb["status"] == "OK"
    assert rb["target_status"] == "NEW_HIGH_NO_UPPER_HVN"
    assert rb["target_raw"] is None
    assert rb["reward_risk_ratio"] is None
    assert rb["meets_reward_risk_3to1"] is None
    assert rb["target_label"] == cfg["risk"]["no_upper_hvn_new_high_label"]
    assert "移动止损" in rb["target_label"]

    rb2 = compute_risk_block(
        entry_raw=50.0,
        raw_ratio=1.0,
        support_hvn_raw=42.0,
        prior_low_20_raw=45.0,
        resistance_hvn_raw=None,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
    )
    assert rb2["target_status"] == "NO_UPPER_RESISTANCE"
    assert rb2["target_raw"] is None
    assert rb2["target_label"] == cfg["risk"]["no_upper_hvn_new_high_label"]


def test_risk_ruler_and_20pct_cap_take_more_conservative(cfg: dict[str, Any]) -> None:
    rb = compute_risk_block(
        entry_raw=20.0,
        raw_ratio=1.0,
        support_hvn_raw=19.0,
        prior_low_20_raw=None,
        resistance_hvn_raw=30.0,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
    )
    s = rb["sizing"]
    assert rb["stop_raw"] < 20.0
    # Totals in shares (already floored to 100-share lots), never "lots of lots".
    assert s["risk_ruler_shares_lot"] == 700
    assert s["initial_cap_shares_lot"] == 1000
    assert s["total_cap_shares_lot"] == 4500
    assert s["recommended_shares_lot"] == min(
        s["risk_ruler_shares_lot"], s["initial_cap_shares_lot"], s["total_cap_shares_lot"]
    )
    assert s["recommended_shares_lot"] % 100 == 0
    assert s["binding_constraint"] == "RISK_RULER_1PCT"
    assert rb["meets_reward_risk_3to1"] is True
    assert "非实盘指令" in s["teaching_only_label"] + s["ruler_note"]
    assert s["share_unit"] == "股"
    assert rb["share_unit"] == "股"
    assert "100" in s["share_unit_note"]
    assert s["position_value_cny"] == pytest.approx(s["recommended_shares_lot"] * 20.0)

    rb2 = compute_risk_block(
        entry_raw=20.0,
        raw_ratio=1.0,
        support_hvn_raw=19.8,
        prior_low_20_raw=None,
        resistance_hvn_raw=30.0,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
    )
    s2 = rb2["sizing"]
    assert s2["risk_ruler_shares_lot"] == 1600
    assert s2["initial_cap_shares_lot"] == 1000
    assert s2["recommended_shares_lot"] == 1000
    assert s2["binding_constraint"] == "INITIAL_POSITION_CAP_20PCT"

    rb3 = compute_risk_block(
        entry_raw=64.32,
        raw_ratio=1.0,
        support_hvn_raw=50.67,
        prior_low_20_raw=None,
        resistance_hvn_raw=100.0,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
    )
    s3 = rb3["sizing"]
    assert s3["risk_ruler_shares_lot"] == 0
    assert s3["recommended_shares_lot"] == 0
    assert s3["binding_constraint"] == "ZERO_LOT"

    # ETF shares are labelled "份", still floored to 100-unit lots.
    rb_etf = compute_risk_block(
        entry_raw=2.5,
        raw_ratio=1.0,
        support_hvn_raw=2.4,
        prior_low_20_raw=None,
        resistance_hvn_raw=3.0,
        prior_high_60_raw=None,
        is_new_high_60=False,
        has_60d_window=True,
        config=cfg,
        asset_kind="ETF",
    )
    s_etf = rb_etf["sizing"]
    assert rb_etf["share_unit"] == "份"
    assert s_etf["share_unit"] == "份"
    assert s_etf["recommended_shares_lot"] == 6700
    assert s_etf["recommended_shares_lot"] % 100 == 0
    assert s_etf["recommended_shares_lot"] == min(
        s_etf["risk_ruler_shares_lot"],
        s_etf["initial_cap_shares_lot"],
        s_etf["total_cap_shares_lot"],
    )


def test_vap_same_day_raw_ratio_conversion_and_missing_raw(cfg: dict[str, Any]) -> None:
    bars = flat_bars(70)
    vap = compute_vap(bars, len(bars) - 1, buckets=12, window=60)
    assert vap["window_days"] == 60
    assert len(vap["nodes"]) == 12
    last60 = bars[-60:]
    assert vap["total_volume"] == pytest.approx(sum(b.volume for b in last60))
    assert sum(n["vol_share"] for n in vap["nodes"]) == pytest.approx(1.0)
    assert vap["start_date"] == last60[0].trade_date.isoformat()
    assert vap["end_date"] == last60[-1].trade_date.isoformat()
    extended = flat_bars(90)
    assert _dumps(compute_vap(bars, 69, 12, 60)) == _dumps(compute_vap(extended, 69, 12, 60))

    raw_map = {b.trade_date.isoformat(): b.close * 0.5 for b in bars}
    res = analyze_m25(bars, cfg, raw_close_by_date=raw_map)
    lat = res["latest"]
    sup = lat["vap"]["support_hvn"]
    assert sup["available"] is True
    assert lat["raw_hfq_ratio"] == pytest.approx(0.5)
    assert sup["raw_status"] == "CONVERTED_SAME_DAY_RAW_OVER_HFQ"
    assert sup["price_hfq"] < lat["close_hfq"]
    assert sup["price_raw"] == pytest.approx(sup["price_hfq"] * 0.5)

    ratio_map = {b.trade_date.isoformat(): 0.5 for b in bars}
    res_ratio = analyze_m25(bars, cfg, raw_hfq_ratio_by_date=ratio_map)
    lat_ratio = res_ratio["latest"]
    assert lat_ratio["raw_hfq_ratio"] == pytest.approx(0.5)
    assert lat_ratio["close_raw"] == pytest.approx(lat["close_raw"])
    assert _dumps(lat_ratio["vap"]["support_hvn"]) == _dumps(sup)
    assert _dumps(lat_ratio["risk"]) == _dumps(lat["risk"])

    res2 = analyze_m25(bars, cfg)
    lat2 = res2["latest"]
    sup2 = lat2["vap"]["support_hvn"]
    assert sup2["available"] is True
    assert sup2["price_raw"] is None
    assert sup2["raw_status"] == "RAW_RATIO_MISSING"
    assert lat2["risk"]["status"] == "RAW_PRICE_MISSING"


def test_low_vol_high_body_label_distinguishes_direction(cfg: dict[str, Any]) -> None:
    base = flat_bars(70)
    ds = bdays(71)

    up_bar = WyckoffBar(
        trade_date=ds[70], open=10.0, high=10.09, low=9.99, close=10.08, volume=300.0
    )
    res_up = analyze_m25(base + [up_bar], cfg)
    lat_up = res_up["latest"]
    vpa_up = lat_up["vpa"]
    assert vpa_up["code"] == "LOW_VOL_HIGH_BODY"
    assert vpa_up["bar_direction"] == "UP"
    assert "无量诱多" in vpa_up["label"]
    assert lat_up["latest_bar"] == vpa_up
    assert res_up["daily"][-1]["vpa"] == vpa_up

    down_bar = WyckoffBar(
        trade_date=ds[70], open=10.0, high=10.01, low=9.91, close=9.92, volume=300.0
    )
    res_down = analyze_m25(base + [down_bar], cfg)
    lat_down = res_down["latest"]
    vpa_down = lat_down["vpa"]
    assert vpa_down["code"] == "LOW_VOL_HIGH_BODY"
    assert vpa_down["bar_direction"] == "DOWN"
    assert "低量急挫" in vpa_down["label"]
    assert "警惕无承接" in vpa_down["label"]
    assert "诱多" not in vpa_down["label"]
    assert lat_down["latest_bar"] == vpa_down
    assert res_down["daily"][-1]["vpa"] == vpa_down

    for res in (res_up, res_down):
        text = json.dumps(res, ensure_ascii=False)
        for phrase in BANNED_ACTOR_PHRASES:
            assert phrase not in text

    t = down_bar.trade_date
    trunc = analyze_m25(base + [down_bar], cfg, as_of=t)
    assert _dumps(trunc["daily"]) == _dumps(res_down["daily"])
    assert trunc["latest"]["vpa"] == res_down["daily"][-1]["vpa"]
    assert VPA_QUADRANT_CN["LOW_VOL_HIGH_BODY"].endswith("不追）")


def test_m25_limit_lock_isolation(cfg: dict[str, Any]) -> None:
    base = flat_bars(70)
    ds = bdays(71)
    limit_bar = WyckoffBar(
        trade_date=ds[70],
        open=10.5,
        high=10.5,
        low=10.5,
        close=10.5,
        volume=1000.0,
        one_word_lock_flag=True,
    )
    res = analyze_m25(base + [limit_bar], cfg)
    lat = res["latest"]
    assert res["daily"][-1]["distorted_by_limit_lock"] is True
    assert lat["latest_bar"]["code"] == "INSUFFICIENT"
    assert lat["latest_bar"]["label"] == "数据不足或一字板失真"
    assert lat["wyckoff_state"] == "UNKNOWN"
    assert res["quality"]["distorted_bars_count"] == 1
    assert "SPRING_BEST_LOW_VOL" not in lat["events_today_codes"]
    assert "STOPPING_VOLUME" not in lat["events_today_codes"]
    assert "SC_CANDIDATE" not in lat["events_today_codes"]


def test_m25_strict_prefix_invariance_prefix_bars_and_tamper(cfg: dict[str, Any]) -> None:
    closes = [10.0] * 12
    closes += [10.0 + 0.12 * i for i in range(1, 13)]
    closes += [11.4 - 0.15 * i for i in range(1, 9)]
    closes += [10.2 + 0.09 * i for i in range(1, 11)]
    closes += [11.0 - 0.12 * i for i in range(1, 9)]
    closes += [10.1 + 0.07 * i for i in range(1, 11)]
    vols = [1000.0] * 12 + [1000.0] * 12 + [1000.0] * 8 + [800.0] * 10 + [2200.0] * 8 + [900.0] * 10
    bars = build_series(closes, vols, rng=0.08, pad=45)
    full = analyze_m25(bars, cfg)
    for k in (60, 75, 90):
        prefix = analyze_m25(bars[:k], cfg)
        assert _dumps(prefix["daily"]) == _dumps(full["daily"][:k])
        assert prefix["latest"]["vpa"] == full["daily"][k - 1]["vpa"]
        assert _dumps(prefix["latest"]["vap"]["support_hvn"]) == _dumps(
            full["daily"][k - 1]["vap_support_hvn"]
        )
        assert _dumps(prefix["latest"]["vap"]["resistance_hvn"]) == _dumps(
            full["daily"][k - 1]["vap_resistance_hvn"]
        )
        full_prefix_waves = [
            w
            for w in full["waves_frozen"]
            if w["confirmed_at"] <= bars[k - 1].trade_date.isoformat()
        ]
        assert _dumps(full_prefix_waves) == _dumps(prefix["waves_frozen"])

    cut = 80
    t = bars[cut].trade_date
    trunc = analyze_m25(bars, cfg, as_of=t)
    tampered: list[WyckoffBar] = []
    for b in bars:
        if b.trade_date > t:
            tampered.append(
                WyckoffBar(
                    trade_date=b.trade_date,
                    open=b.open * 10.0,
                    high=b.high * 10.0,
                    low=b.low * 10.0,
                    close=b.close * 10.0,
                    volume=b.volume * 10.0,
                    price_basis=b.price_basis,
                    one_word_lock_flag=b.one_word_lock_flag,
                    tech_distortion_flag=b.tech_distortion_flag,
                )
            )
        else:
            tampered.append(b)
    tamp = analyze_m25(tampered, cfg, as_of=t)
    assert _dumps(trunc) == _dumps(tamp)
    assert _dumps(trunc["daily"]) == _dumps(full["daily"][: cut + 1])


def test_hard_supply_overlay_conserves_position(cfg: dict[str, Any]) -> None:
    pos2 = {"position": 2, "label": "位置 2（中长期向上最佳候选）", "reason": "基础理由"}
    supply = apply_hard_supply_overlay(
        pos2, {"direction": "SUPPLY", "summary_cn": "硬供需偏供给"}, cfg
    )
    assert supply["position"] == 1
    assert supply["hard_supply_overlay"]["applied"] is True

    neutral = apply_hard_supply_overlay(pos2, {"direction": "NEUTRAL", "summary_cn": "中性"}, cfg)
    assert neutral["position"] == 2
    assert neutral["hard_supply_overlay"]["applied"] is False

    demand = apply_hard_supply_overlay(pos2, {"direction": "DEMAND", "summary_cn": "需求"}, cfg)
    assert demand["position"] == 2

    none_ctx = apply_hard_supply_overlay(pos2, None, cfg)
    assert none_ctx["position"] == 2
    assert none_ctx["hard_supply_overlay"] is None

    bars = flat_bars(70)
    res = analyze_m25(
        bars,
        cfg,
        hard_supply_context={"direction": "NEUTRAL", "summary_cn": "硬供需中性带内"},
    )
    assert res["latest"]["position"]["hard_supply_overlay"] is not None
    assert res["latest"]["position"]["hard_supply_overlay"]["direction"] == "NEUTRAL"


def test_no_unsourced_actor_claims_and_coexisting_hypotheses(cfg: dict[str, Any]) -> None:
    bars = flat_bars(70)
    res = analyze_m25(bars, cfg)
    assert res["actor_identity_status"] == "UNIDENTIFIED"
    assert res["status"] == "PROPOSED"
    assert res["authority"] is False
    assert res["investment_value"] == "UNKNOWN"
    assert res["param_status"] == "V2_BOOKS_CANDIDATE_UNCALIBRATED"
    assert res["live_execution_blocked"] is True
    assert res["broker_connected"] is False
    assert len(res["hypotheses"]) >= 2
    for h in res["hypotheses"]:
        assert h["coexistence_relation"] == "COEXIST"
        assert h["actor_identity_status"] == "UNIDENTIFIED"
        for key in (
            "hypothesis_id",
            "label",
            "statement",
            "support_candidates",
            "counter_candidates",
            "discriminating_evidence",
            "falsifiers",
        ):
            assert key in h and h[key]
    text = json.dumps(res, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in text
    cfg_text = json.dumps(cfg, ensure_ascii=False)
    for phrase in BANNED_ACTOR_PHRASES:
        assert phrase not in cfg_text
