"""Causal Chan-theory structure engine with non-repainting confirmed strokes.

The implementation absorbs the core inclusion, fractal, stroke, center, and
buy/sell-point mechanisms associated with ``Vespa314/chan.py`` while keeping a
small, auditable pure-Python state machine. A fractal is confirmed only after
its right-hand merged bar closes. Bi objects become ``is_sure=True`` once a
valid opposite fractal follows; confirmed Bi and BSP objects are append-only.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from trading_system.short_term.config import (
    AUTHORITY,
    INVESTMENT_VALUE,
    LIVE_EXECUTION_BLOCKED,
    PARAM_STATUS,
    STATUS,
    load_runtime_rules,
    parameter_section,
)
from trading_system.short_term.tdx_indicators import (
    ShortTermBar,
    calc_macd,
    parse_bars,
)

DEFAULT_CHAN_PARAMS: dict[str, Any] = {
    "min_bi_bars": 5,
    "strict_bi": True,
    "divergence_area_ratio": 0.85,
    "fractal_window": 3,
    "zhongshu_min_bis": 3,
}

BiDirection = Literal["UP", "DOWN"]
FractalKind = Literal["TOP", "BOTTOM"]
BSPType = Literal["B1", "S1", "B2", "S2", "B3", "S3"]

_BSP_LABELS: dict[BSPType, str] = {
    "B1": "一类买点",
    "S1": "一类卖点",
    "B2": "二类买点",
    "S2": "二类卖点",
    "B3": "三类买点",
    "S3": "三类卖点",
}


@dataclass(frozen=True, slots=True)
class MergedBar:
    """K-line after causal inclusion processing."""

    start_date: str
    end_date: str
    high: float
    low: float
    high_date: str
    low_date: str
    high_index: int
    low_index: int
    last_index: int
    close: float


@dataclass(frozen=True, slots=True)
class Fractal:
    """Three-bar top/bottom fractal confirmed by the right merged bar."""

    kind: FractalKind
    price: float
    fractal_date: str
    confirm_date: str
    merged_index: int
    raw_index: int
    high: float
    low: float


@dataclass(frozen=True, slots=True)
class Bi:
    """A stroke between alternating confirmed fractals."""

    direction: BiDirection
    start_date: str
    end_date: str
    start_price: float
    end_price: float
    high: float
    low: float
    is_sure: bool
    confirm_date: str
    start_index: int
    end_index: int
    start_merged_index: int
    end_merged_index: int


@dataclass(frozen=True, slots=True)
class ZhongShu:
    """Price-overlap center formed by at least three consecutive strokes."""

    start_date: str
    end_date: str
    zd: float
    zg: float
    gg: float
    dd: float
    is_sure: bool
    start_bi_index: int
    end_bi_index: int


@dataclass(frozen=True, slots=True)
class ChanBSP:
    """Type-1/2/3 buy or sell point with explicit confirmation metadata."""

    bsp_type: BSPType
    signal_cn: str
    direction: Literal["BULL", "BEAR"]
    is_sure: bool
    trade_date: str
    confirm_date: str
    price: float
    zhongshu_range: tuple[float, float]
    explanation_cn: str


@dataclass(frozen=True, slots=True)
class _BspCandidate:
    key: str
    bsp: ChanBSP
    is_sure: bool


def _validate_chan_params(params: Mapping[str, Any]) -> None:
    min_bi = params.get("min_bi_bars")
    if isinstance(min_bi, bool) or not isinstance(min_bi, int) or min_bi < 3:
        raise ValueError("min_bi_bars must be an integer >= 3")
    strict = params.get("strict_bi")
    if not isinstance(strict, bool):
        raise ValueError("strict_bi must be boolean")
    ratio = params.get("divergence_area_ratio")
    if isinstance(ratio, bool) or not isinstance(ratio, int | float):
        raise ValueError("divergence_area_ratio must be numeric")
    ratio_float = float(ratio)
    if not math.isfinite(ratio_float) or ratio_float <= 0.0:
        raise ValueError("divergence_area_ratio must be positive and finite")
    fractal_window = params.get("fractal_window")
    if (
        isinstance(fractal_window, bool)
        or not isinstance(fractal_window, int)
        or fractal_window < 3
    ):
        raise ValueError("fractal_window must be an integer >= 3")
    min_bis = params.get("zhongshu_min_bis")
    if isinstance(min_bis, bool) or not isinstance(min_bis, int) or min_bis < 3:
        raise ValueError("zhongshu_min_bis must be an integer >= 3")


class ChanAnalyzer:
    """Incremental Chan state machine; each ``feed_bar`` sees only history."""

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        rules = load_runtime_rules(config)
        chan_section = rules.get("chan_params")
        if not isinstance(chan_section, Mapping):
            raise ValueError("rules missing chan_params mapping")
        self.params = parameter_section(
            {"chan_params": chan_section}, "chan_params", DEFAULT_CHAN_PARAMS
        )
        _validate_chan_params(self.params)
        self.min_bi_bars = int(self.params["min_bi_bars"])
        self.strict_bi = bool(self.params["strict_bi"])
        self.divergence_area_ratio = float(self.params["divergence_area_ratio"])
        self.fractal_window = int(self.params["fractal_window"])
        self.zhongshu_min_bis = int(self.params["zhongshu_min_bis"])
        self._bars: list[ShortTermBar] = []
        self._merged: list[MergedBar] = []
        self._fractals: list[Fractal] = []
        self._endpoints: list[Fractal] = []
        self._bis: list[Bi] = []
        self._sure_bsp_keys: set[str] = set()
        self._sure_bsp_items: list[tuple[str, ChanBSP]] = []
        self._provisional_bsps: list[tuple[str, ChanBSP]] = []

    @property
    def bars(self) -> list[ShortTermBar]:
        return list(self._bars)

    @property
    def merged_bars(self) -> list[MergedBar]:
        return list(self._merged)

    @property
    def fractals(self) -> list[Fractal]:
        return list(self._fractals)

    @property
    def bis(self) -> list[Bi]:
        return list(self._bis)

    @property
    def zhongshus(self) -> list[ZhongShu]:
        return self._compute_zhongshus()

    @property
    def bsps(self) -> list[ChanBSP]:
        sure = [bsp for _, bsp in self._sure_bsp_items]
        provisional = [bsp for key, bsp in self._provisional_bsps if key not in self._sure_bsp_keys]
        return [*sure, *provisional]

    def feed_bar(self, bar: ShortTermBar | Mapping[str, Any]) -> None:
        """Advance the state machine by exactly one causally observed bar."""
        normalized = bar if isinstance(bar, ShortTermBar) else parse_bars([bar])[0]
        self._bars.append(normalized)
        raw_index = len(self._bars) - 1
        self._merge_raw_bar(normalized, raw_index)
        self._detect_latest_fractal(normalized.trade_date)
        self._refresh_bsps()

    def _merge_direction(self, bar: ShortTermBar, last: MergedBar) -> BiDirection:
        if len(self._merged) >= 2:
            previous = self._merged[-2]
            if last.high > previous.high:
                return "UP"
            if last.low < previous.low:
                return "DOWN"
            if last.high == previous.high and last.low > previous.low:
                return "UP"
            if last.low == previous.low and last.high < previous.high:
                return "DOWN"
        return "UP" if bar.close >= last.close else "DOWN"

    def _merge_raw_bar(self, bar: ShortTermBar, raw_index: int) -> None:
        if not self._merged:
            self._merged.append(
                MergedBar(
                    start_date=bar.trade_date,
                    end_date=bar.trade_date,
                    high=bar.high,
                    low=bar.low,
                    high_date=bar.trade_date,
                    low_date=bar.trade_date,
                    high_index=raw_index,
                    low_index=raw_index,
                    last_index=raw_index,
                    close=bar.close,
                )
            )
            return

        last = self._merged[-1]
        contained = (bar.high <= last.high and bar.low >= last.low) or (
            bar.high >= last.high and bar.low <= last.low
        )
        if not contained:
            self._merged.append(
                MergedBar(
                    start_date=bar.trade_date,
                    end_date=bar.trade_date,
                    high=bar.high,
                    low=bar.low,
                    high_date=bar.trade_date,
                    low_date=bar.trade_date,
                    high_index=raw_index,
                    low_index=raw_index,
                    last_index=raw_index,
                    close=bar.close,
                )
            )
            return

        direction = self._merge_direction(bar, last)
        if direction == "UP":
            high = max(last.high, bar.high)
            high_date = bar.trade_date if bar.high > last.high else last.high_date
            high_index = raw_index if bar.high > last.high else last.high_index
            low = max(last.low, bar.low)
            low_date = bar.trade_date if bar.low > last.low else last.low_date
            low_index = raw_index if bar.low > last.low else last.low_index
        else:
            high = min(last.high, bar.high)
            high_date = bar.trade_date if bar.high < last.high else last.high_date
            high_index = raw_index if bar.high < last.high else last.high_index
            low = min(last.low, bar.low)
            low_date = bar.trade_date if bar.low < last.low else last.low_date
            low_index = raw_index if bar.low < last.low else last.low_index
        self._merged[-1] = MergedBar(
            start_date=last.start_date,
            end_date=bar.trade_date,
            high=high,
            low=low,
            high_date=high_date,
            low_date=low_date,
            high_index=high_index,
            low_index=low_index,
            last_index=raw_index,
            close=bar.close,
        )

    def _detect_latest_fractal(self, confirm_date: str) -> None:
        if len(self._merged) < 3:
            return
        left = self._merged[-3]
        middle = self._merged[-2]
        right = self._merged[-1]
        top = (
            middle.high > left.high
            and middle.high > right.high
            and middle.low > left.low
            and middle.low > right.low
        )
        bottom = (
            middle.low < left.low
            and middle.low < right.low
            and middle.high < left.high
            and middle.high < right.high
        )
        if top:
            fractal = Fractal(
                kind="TOP",
                price=middle.high,
                fractal_date=middle.high_date,
                confirm_date=confirm_date,
                merged_index=len(self._merged) - 2,
                raw_index=middle.high_index,
                high=middle.high,
                low=middle.low,
            )
            self._fractals.append(fractal)
            self._on_fractal(fractal, confirm_date)
        elif bottom:
            fractal = Fractal(
                kind="BOTTOM",
                price=middle.low,
                fractal_date=middle.low_date,
                confirm_date=confirm_date,
                merged_index=len(self._merged) - 2,
                raw_index=middle.low_index,
                high=middle.high,
                low=middle.low,
            )
            self._fractals.append(fractal)
            self._on_fractal(fractal, confirm_date)

    @staticmethod
    def _more_extreme(candidate: Fractal, existing: Fractal) -> bool:
        if candidate.kind == "TOP":
            return candidate.price > existing.price
        return candidate.price < existing.price

    def _spacing_ok(self, first: Fractal, second: Fractal) -> bool:
        # Inclusive count: two endpoint merged bars plus interior bars >= min_bi_bars.
        return abs(second.merged_index - first.merged_index) + 1 >= self.min_bi_bars

    def _strict_extreme_ok(self, first: Fractal, second: Fractal) -> bool:
        if first.kind == second.kind:
            return False
        if first.kind == "BOTTOM":
            if second.price <= first.price:
                return False
        elif second.price >= first.price:
            return False
        if self.strict_bi:
            merged_window = self._merged[first.merged_index : second.merged_index + 1]
            if not merged_window:
                return False
            if first.kind == "BOTTOM" and (
                second.high < max(item.high for item in merged_window)
                or first.low > min(item.low for item in merged_window)
            ):
                return False
            if first.kind == "TOP" and (
                second.low > min(item.low for item in merged_window)
                or first.high < max(item.high for item in merged_window)
            ):
                return False
        return True

    @staticmethod
    def _make_bi(
        start: Fractal,
        end: Fractal,
        *,
        is_sure: bool,
        confirm_date: str,
    ) -> Bi:
        direction: BiDirection = "UP" if start.kind == "BOTTOM" else "DOWN"
        return Bi(
            direction=direction,
            start_date=start.fractal_date,
            end_date=end.fractal_date,
            start_price=start.price,
            end_price=end.price,
            high=max(start.price, end.price),
            low=min(start.price, end.price),
            is_sure=is_sure,
            confirm_date=confirm_date,
            start_index=start.raw_index,
            end_index=end.raw_index,
            start_merged_index=start.merged_index,
            end_merged_index=end.merged_index,
        )

    def _on_fractal(self, fractal: Fractal, confirm_date: str) -> None:
        if not self._endpoints:
            self._endpoints.append(fractal)
            return

        last = self._endpoints[-1]
        if fractal.kind == last.kind:
            if not self._more_extreme(fractal, last):
                return
            if len(self._endpoints) >= 2:
                previous = self._endpoints[-2]
                if not self._spacing_ok(previous, fractal) or not self._strict_extreme_ok(
                    previous, fractal
                ):
                    return
                self._endpoints[-1] = fractal
                if self._bis:
                    self._bis[-1] = self._make_bi(
                        previous,
                        fractal,
                        is_sure=False,
                        confirm_date=confirm_date,
                    )
            else:
                self._endpoints[-1] = fractal
            return

        if not self._spacing_ok(last, fractal) or not self._strict_extreme_ok(last, fractal):
            return
        if len(self._endpoints) >= 2 and self._bis:
            previous_bi = self._bis[-1]
            self._bis[-1] = replace(
                previous_bi,
                is_sure=True,
                confirm_date=confirm_date,
            )
        self._endpoints.append(fractal)
        self._bis.append(self._make_bi(last, fractal, is_sure=False, confirm_date=confirm_date))

    def _compute_zhongshus(self) -> list[ZhongShu]:
        if len(self._bis) < self.zhongshu_min_bis:
            return []
        result: list[ZhongShu] = []
        index = 0
        while index + self.zhongshu_min_bis - 1 < len(self._bis):
            initial = self._bis[index : index + self.zhongshu_min_bis]
            zd = max(item.low for item in initial)
            zg = min(item.high for item in initial)
            if zd >= zg:
                index += 1
                continue
            gg = max(item.high for item in initial)
            dd = min(item.low for item in initial)
            end = index + self.zhongshu_min_bis - 1
            cursor = end + 1
            while cursor < len(self._bis):
                candidate = self._bis[cursor]
                # A stroke belongs to the center when its terminal extreme is
                # still inside [zd, zg]. A stroke that crosses the center and
                # terminates outside is the leaving stroke, not an extension.
                if zd <= candidate.end_price <= zg:
                    gg = max(gg, candidate.high)
                    dd = min(dd, candidate.low)
                    end = cursor
                    cursor += 1
                else:
                    break
            is_sure = end < len(self._bis) - 1
            result.append(
                ZhongShu(
                    start_date=self._bis[index].start_date,
                    end_date=self._bis[end].end_date,
                    zd=zd,
                    zg=zg,
                    gg=gg,
                    dd=dd,
                    is_sure=is_sure,
                    start_bi_index=index,
                    end_bi_index=end,
                )
            )
            index = end + 1
        return result

    def _macd_hist(self) -> list[float | None]:
        closes: list[float] = [bar.close for bar in self._bars]
        _, _, hist = calc_macd(closes, 12, 26, 9)
        return hist

    @staticmethod
    def _bi_macd_area(bi: Bi, hist: Sequence[float | None]) -> float:
        total = 0.0
        for index in range(bi.start_index, min(bi.end_index + 1, len(hist))):
            value = hist[index]
            if value is None:
                continue
            if bi.direction == "UP" and value > 0.0:
                total += value
            if bi.direction == "DOWN" and value < 0.0:
                total += -value
        return total

    @staticmethod
    def _bsp(
        bsp_type: BSPType,
        *,
        trade_date: str,
        confirm_date: str,
        price: float,
        zhongshu: ZhongShu,
        explanation_cn: str,
    ) -> ChanBSP:
        direction: Literal["BULL", "BEAR"] = "BULL" if bsp_type.startswith("B") else "BEAR"
        return ChanBSP(
            bsp_type=bsp_type,
            signal_cn=_BSP_LABELS[bsp_type],
            direction=direction,
            is_sure=False,
            trade_date=trade_date,
            confirm_date=confirm_date,
            price=price,
            zhongshu_range=(zhongshu.zd, zhongshu.zg),
            explanation_cn=explanation_cn,
        )

    def _candidate_bsps(self, zhongshus: Sequence[ZhongShu]) -> list[_BspCandidate]:
        if not self._bars:
            return []
        hist = self._macd_hist()
        current_date = self._bars[-1].trade_date
        candidates: list[_BspCandidate] = []
        for zhongshu in zhongshus:
            if not zhongshu.is_sure:
                continue
            entry_index = zhongshu.start_bi_index - 1
            leave_index = zhongshu.end_bi_index + 1
            center_tag = f"{zhongshu.start_bi_index}-{zhongshu.end_bi_index}"
            if entry_index >= 0 and leave_index < len(self._bis):
                entry_bi = self._bis[entry_index]
                leave_bi = self._bis[leave_index]
                entry_area = self._bi_macd_area(entry_bi, hist)
                leave_area = self._bi_macd_area(leave_bi, hist)
                ratio = leave_area / entry_area if entry_area > 1e-9 else None
                if (
                    entry_bi.direction == "DOWN"
                    and leave_bi.direction == "DOWN"
                    and leave_bi.end_price < zhongshu.zd
                    and ratio is not None
                    and ratio < self.divergence_area_ratio
                ):
                    explanation = (
                        f"离开中枢的下跌笔绿柱面积与进入笔之比为 {ratio:.2%}，"
                        f"低于背驰阈值 {self.divergence_area_ratio:.0%}，"
                        f"低点 {leave_bi.end_price:.2f} 构成一买候选。"
                    )
                    bsp = self._bsp(
                        "B1",
                        trade_date=leave_bi.end_date,
                        confirm_date=current_date,
                        price=leave_bi.end_price,
                        zhongshu=zhongshu,
                        explanation_cn=explanation,
                    )
                    candidates.append(
                        _BspCandidate(
                            key=f"B1:{center_tag}",
                            bsp=bsp,
                            is_sure=leave_bi.is_sure,
                        )
                    )
                    pullback_index = leave_index + 2
                    if pullback_index < len(self._bis):
                        pullback_bi = self._bis[pullback_index]
                        if (
                            pullback_bi.direction == "DOWN"
                            and pullback_bi.end_price > leave_bi.end_price
                        ):
                            b2 = self._bsp(
                                "B2",
                                trade_date=pullback_bi.end_date,
                                confirm_date=current_date,
                                price=pullback_bi.end_price,
                                zhongshu=zhongshu,
                                explanation_cn=(
                                    f"一买后的回踩低点 {pullback_bi.end_price:.2f} "
                                    f"高于一买低点 {leave_bi.end_price:.2f}，"
                                    "构成二买候选。"
                                ),
                            )
                            candidates.append(
                                _BspCandidate(
                                    key=f"B2:{center_tag}",
                                    bsp=b2,
                                    is_sure=pullback_bi.is_sure,
                                )
                            )
                if (
                    entry_bi.direction == "UP"
                    and leave_bi.direction == "UP"
                    and leave_bi.end_price > zhongshu.zg
                    and ratio is not None
                    and ratio < self.divergence_area_ratio
                ):
                    explanation = (
                        f"离开中枢的上涨笔红柱面积与进入笔之比为 {ratio:.2%}，"
                        f"低于背驰阈值 {self.divergence_area_ratio:.0%}，"
                        f"高点 {leave_bi.end_price:.2f} 构成一卖候选。"
                    )
                    bsp = self._bsp(
                        "S1",
                        trade_date=leave_bi.end_date,
                        confirm_date=current_date,
                        price=leave_bi.end_price,
                        zhongshu=zhongshu,
                        explanation_cn=explanation,
                    )
                    candidates.append(
                        _BspCandidate(
                            key=f"S1:{center_tag}",
                            bsp=bsp,
                            is_sure=leave_bi.is_sure,
                        )
                    )
                    rebound_index = leave_index + 2
                    if rebound_index < len(self._bis):
                        rebound_bi = self._bis[rebound_index]
                        if (
                            rebound_bi.direction == "UP"
                            and rebound_bi.end_price < leave_bi.end_price
                        ):
                            s2 = self._bsp(
                                "S2",
                                trade_date=rebound_bi.end_date,
                                confirm_date=current_date,
                                price=rebound_bi.end_price,
                                zhongshu=zhongshu,
                                explanation_cn=(
                                    f"一卖后的反抽高点 {rebound_bi.end_price:.2f} "
                                    f"低于一卖高点 {leave_bi.end_price:.2f}，"
                                    "构成二卖候选。"
                                ),
                            )
                            candidates.append(
                                _BspCandidate(
                                    key=f"S2:{center_tag}",
                                    bsp=s2,
                                    is_sure=rebound_bi.is_sure,
                                )
                            )

                breakout_bi = leave_bi
                pullback_after_break = leave_index + 1
                if pullback_after_break < len(self._bis):
                    retest_bi = self._bis[pullback_after_break]
                    if (
                        breakout_bi.direction == "UP"
                        and breakout_bi.high > zhongshu.zg
                        and retest_bi.direction == "DOWN"
                        and retest_bi.low > zhongshu.zg
                    ):
                        b3 = self._bsp(
                            "B3",
                            trade_date=retest_bi.end_date,
                            confirm_date=current_date,
                            price=retest_bi.end_price,
                            zhongshu=zhongshu,
                            explanation_cn=(
                                f"向上突破中枢上沿 {zhongshu.zg:.2f} 后回抽低点 "
                                f"{retest_bi.low:.2f} 未跌回中枢，构成三买候选。"
                            ),
                        )
                        candidates.append(
                            _BspCandidate(
                                key=f"B3:{center_tag}",
                                bsp=b3,
                                is_sure=retest_bi.is_sure,
                            )
                        )
                    if (
                        breakout_bi.direction == "DOWN"
                        and breakout_bi.low < zhongshu.zd
                        and retest_bi.direction == "UP"
                        and retest_bi.high < zhongshu.zd
                    ):
                        s3 = self._bsp(
                            "S3",
                            trade_date=retest_bi.end_date,
                            confirm_date=current_date,
                            price=retest_bi.end_price,
                            zhongshu=zhongshu,
                            explanation_cn=(
                                f"向下跌破中枢下沿 {zhongshu.zd:.2f} 后反抽高点 "
                                f"{retest_bi.high:.2f} 未升回中枢，构成三卖候选。"
                            ),
                        )
                        candidates.append(
                            _BspCandidate(
                                key=f"S3:{center_tag}",
                                bsp=s3,
                                is_sure=retest_bi.is_sure,
                            )
                        )
        return candidates

    def _refresh_bsps(self) -> None:
        current_date = self._bars[-1].trade_date
        candidates = self._candidate_bsps(self._compute_zhongshus())
        self._provisional_bsps = []
        for candidate in candidates:
            if candidate.key in self._sure_bsp_keys:
                continue
            if candidate.is_sure:
                confirmed = replace(
                    candidate.bsp,
                    is_sure=True,
                    confirm_date=current_date,
                )
                self._sure_bsp_keys.add(candidate.key)
                self._sure_bsp_items.append((candidate.key, confirmed))
            else:
                self._provisional_bsps.append(
                    (
                        candidate.key,
                        replace(
                            candidate.bsp,
                            is_sure=False,
                            confirm_date=current_date,
                        ),
                    )
                )

    @staticmethod
    def _merged_to_dict(item: MergedBar) -> dict[str, Any]:
        return {
            "start_date": item.start_date,
            "end_date": item.end_date,
            "high": item.high,
            "low": item.low,
            "high_date": item.high_date,
            "low_date": item.low_date,
        }

    @staticmethod
    def _fractal_to_dict(item: Fractal) -> dict[str, Any]:
        return {
            "kind": item.kind,
            "price": item.price,
            "fractal_date": item.fractal_date,
            "confirm_date": item.confirm_date,
            "high": item.high,
            "low": item.low,
        }

    @staticmethod
    def _bi_to_dict(item: Bi) -> dict[str, Any]:
        return {
            "direction": item.direction,
            "start_date": item.start_date,
            "end_date": item.end_date,
            "start_price": item.start_price,
            "end_price": item.end_price,
            "high": item.high,
            "low": item.low,
            "is_sure": item.is_sure,
            "confirm_date": item.confirm_date,
            "line_style": "solid" if item.is_sure else "dashed",
        }

    @staticmethod
    def _zhongshu_to_dict(item: ZhongShu) -> dict[str, Any]:
        return {
            "start_date": item.start_date,
            "end_date": item.end_date,
            "zd": item.zd,
            "zg": item.zg,
            "gg": item.gg,
            "dd": item.dd,
            "is_sure": item.is_sure,
            "line_style": "solid" if item.is_sure else "dashed",
        }

    @staticmethod
    def _bsp_to_dict(item: ChanBSP) -> dict[str, Any]:
        return {
            "signal_id": item.bsp_type,
            "bsp_type": item.bsp_type,
            "signal_cn": item.signal_cn,
            "direction": item.direction,
            "is_sure": item.is_sure,
            "trade_date": item.trade_date,
            "confirm_date": item.confirm_date,
            "price": item.price,
            "zhongshu_range": [item.zhongshu_range[0], item.zhongshu_range[1]],
            "explanation_cn": item.explanation_cn,
        }

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-ready consistent view without mutating state."""
        return {
            "schema": "ts.short_term_chan@1.0",
            "status": STATUS,
            "authority": AUTHORITY,
            "investment_value": INVESTMENT_VALUE,
            "param_status": PARAM_STATUS,
            "live_execution_blocked": LIVE_EXECUTION_BLOCKED,
            "params": dict(self.params),
            "merged_bars": [self._merged_to_dict(item) for item in self._merged],
            "fractals": [self._fractal_to_dict(item) for item in self._fractals],
            "bis": [self._bi_to_dict(item) for item in self._bis],
            "zhongshus": [self._zhongshu_to_dict(item) for item in self._compute_zhongshus()],
            "bsps": [self._bsp_to_dict(item) for item in self.bsps],
        }

    def analyze(self) -> dict[str, Any]:
        """Alias for :meth:`snapshot`."""
        return self.snapshot()


def analyze_chan_structure(
    bars: Sequence[ShortTermBar | Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze a chronological bar sequence using the causal Chan state machine."""
    analyzer = ChanAnalyzer(config)
    for bar in bars:
        analyzer.feed_bar(bar)
    return analyzer.snapshot()
