"""Deterministic orthogonal path efficiency and order-flow friction engine (RFC-001).

All calculations are strictly causal (no lookahead) and describe order-flow
relative range and turnover without emitting subjective signals.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from src.analytics.efficiency_suite.schemas import (
    EfficiencyRegimeLiteral,
    EfficiencyWindowConfig,
    MarketEfficiencyMetricRecord,
    OhlcvBar,
    get_default_window_config,
)

REGIME_DESCRIPTIONS: dict[EfficiencyRegimeLiteral, str] = {
    "VACUUM_TREND": "High path efficiency, high relative range/turnover rank.",
    "HEAVY_PUSH_EXHAUST": "High path efficiency, low relative range/turnover rank.",
    "WALL_ABSORPTION": "Low path efficiency, low relative range/turnover rank.",
    "THIN_CHOP_FILTER": "Low path efficiency, high relative range/turnover rank.",
    "TRANSITION": "Intermediate path efficiency or elasticity outside the four extreme quadrants.",
}


def classify_efficiency_regime(e_path_norm: float, e_liq: float) -> EfficiencyRegimeLiteral:
    """Map normalized path efficiency and liquidity elasticity to one of five regimes."""
    if not math.isfinite(e_path_norm) or not math.isfinite(e_liq):
        raise ValueError(
            f"Non-finite regime inputs rejected: e_path_norm={e_path_norm}, e_liq={e_liq}"
        )
    if e_path_norm > 1.6 and e_liq > 0.65:
        return "VACUUM_TREND"
    if e_path_norm > 1.5 and e_liq < 0.30:
        return "HEAVY_PUSH_EXHAUST"
    if e_path_norm < 0.8 and e_liq < 0.20:
        return "WALL_ABSORPTION"
    if e_path_norm < 0.8 and e_liq > 0.70:
        return "THIN_CHOP_FILTER"
    return "TRANSITION"


def _causal_midrank_percentile(window_values: Sequence[float], current_value: float) -> float:
    """Midrank including the current observation."""
    if len(window_values) < 2 or not all(map(math.isfinite, window_values)):
        raise ValueError("Invalid rank window")
    less = sum(v < current_value for v in window_values)
    equal = sum(v == current_value for v in window_values)
    if equal == 0:
        raise ValueError("Current value absent")
    return (less + 0.5 * (equal - 1)) / (len(window_values) - 1)


def compute_efficiency_series(
    bars: Sequence[OhlcvBar],
    *,
    window_config: EfficiencyWindowConfig | None = None,
) -> list[MarketEfficiencyMetricRecord]:
    """Compute strictly causal efficiency and friction metrics over closed OHLCV bars.

    Formulas (window length ``N``, causal baseline window length ``M``):
    - Dollar turnover: ``D_i = C_i * V_i``
    - Log return: ``r_i = ln(C_i / C_{i-1})``
    - Log true range: ``LTR_i = ln(max(H_i, C_{i-1}) / min(L_i, C_{i-1}))``
    - Raw path efficiency: ``e_path = |ln(C_t / C_{t-N})| / sum(LTR_i)`` in ``[0, 1]``
    - Random-walk normalized path efficiency: ``e_path_norm = 2 * sqrt(N) * e_path``
    - Orthogonal volume-price elasticity: rolling mid-rank percentile of
      ``Lambda_bar(t, N) = sum(LTR_i) / sum(D_i)`` across causal baseline window ``M``
    - Temporal urgency asymmetry: ``a_time = (v_up - v_dn) / (v_up + v_dn)`` in ``[-1, 1]``
    - Volume-price friction asymmetry: ``a_vol = (lam_up - lam_dn) / (lam_up + lam_dn)``
      smoothed by causal baseline median single-bar dollar turnover ``D_med_M``
    """
    if not bars:
        return []

    first_sym = bars[0].symbol
    first_tf = bars[0].timeframe
    for b in bars[1:]:
        if b.symbol != first_sym:
            raise ValueError(f"Mixed symbols in bar sequence: {first_sym!r} vs {b.symbol!r}")
        if b.timeframe != first_tf:
            raise ValueError(f"Mixed timeframes in bar sequence: {first_tf!r} vs {b.timeframe!r}")

    sorted_bars = list(bars)
    if len({(b.source, b.venue) for b in bars}) > 1:
        raise ValueError("Mixed sources")
    if any(b.observation_ts < a.observation_ts for a, b in zip(bars, bars[1:], strict=False)):
        raise ValueError("OUT_OF_ORDER")
    for i in range(1, len(sorted_bars)):
        if sorted_bars[i].observation_ts == sorted_bars[i - 1].observation_ts:
            raise ValueError(
                f"Duplicate observation_ts {sorted_bars[i].observation_ts.isoformat()} "
                f"for {first_sym} {first_tf}"
            )

    cfg = window_config or get_default_window_config(first_sym, first_tf)
    n = cfg.path_window
    m = cfg.baseline_window
    total_bars = len(sorted_bars)
    if total_bars < n + m:
        return []

    from datetime import timedelta

    from .market_data import grid

    slots = grid(
        first_sym, first_tf, bars[0].observation_ts, bars[-1].observation_ts + timedelta(days=2)
    )
    expected = list(slots)
    positions = {ts: i for i, ts in enumerate(expected)}
    closes = [b.close for b in sorted_bars]
    highs = [b.high for b in sorted_bars]
    lows = [b.low for b in sorted_bars]
    dollar_vols = [b.close * b.volume for b in sorted_bars]

    log_returns = [0.0] * total_bars
    ltr_arr = [0.0] * total_bars
    for i in range(1, total_bars):
        prev_c = closes[i - 1]
        log_returns[i] = math.log(closes[i] / prev_c)
        ltr_hi = highs[i] if highs[i] > prev_c else prev_c
        ltr_lo = lows[i] if lows[i] < prev_c else prev_c
        ltr_arr[i] = math.log(ltr_hi / ltr_lo)

    # First pass: compute raw elasticity Lambda_bar(t, N) for t in [n, total_bars - 1].
    sum_ltr_arr = [0.0] * total_bars
    sum_d_arr = [0.0] * total_bars
    lam_bar = [0.0] * total_bars
    for t in range(n, total_bars):
        s_ltr = 0.0
        s_d = 0.0
        for i in range(t - n + 1, t + 1):
            s_ltr += ltr_arr[i]
            s_d += dollar_vols[i]
        sum_ltr_arr[t] = s_ltr
        sum_d_arr[t] = s_d
        if s_d <= 0:
            lam_bar[t] = 0.0 if s_ltr <= 0 else math.inf
        else:
            lam_bar[t] = s_ltr / s_d

    # Second pass: emit causal metrics starting once M baseline Lambda_bar values exist.
    results: list[MarketEfficiencyMetricRecord] = []
    dollar_vols_np = np.asarray(dollar_vols, dtype=np.float64)
    start_t = n + m - 1
    for t in range(start_t, total_bars):
        deps = sorted_bars[t - start_t : t + 1]
        pos = positions.get(deps[0].observation_ts)
        if pos is None or expected[pos : pos + len(deps)] != [b.observation_ts for b in deps]:
            continue
        if any(
            b.volume <= 0
            or b.zero_volume_part
            or not math.isfinite(b.close * b.volume)
            or (b.close_ts and slots[b.observation_ts] != b.close_ts)
            for b in deps
        ):
            continue
        s_ltr = sum_ltr_arr[t]
        if s_ltr <= 0 or not all(map(math.isfinite, lam_bar[t - m + 1 : t + 1])):
            continue
        net_move = abs(math.log(closes[t] / closes[t - n]))
        e_path = min(1.0, net_move / s_ltr)
        e_path_norm = 2.0 * math.sqrt(n) * e_path

        baseline_lam = lam_bar[t - m + 1 : t + 1]
        e_liq = _causal_midrank_percentile(baseline_lam, lam_bar[t])

        sum_r_up = 0.0
        sum_abs_r_dn = 0.0
        sum_d_up = 0.0
        sum_d_dn = 0.0
        cnt_up = 0
        cnt_dn = 0
        for i in range(t - n + 1, t + 1):
            r_i = log_returns[i]
            d_i = dollar_vols[i]
            if r_i > 0.0:
                sum_r_up += r_i
                sum_d_up += d_i
                cnt_up += 1
            elif r_i < 0.0:
                sum_abs_r_dn += -r_i
                sum_d_dn += d_i
                cnt_dn += 1

        v_up = sum_r_up / (cnt_up + 1)
        v_dn = sum_abs_r_dn / (cnt_dn + 1)
        v_total = v_up + v_dn
        if v_total <= 0:
            a_time = 0.0
        else:
            a_time = max(-1.0, min(1.0, (v_up - v_dn) / v_total))

        d_med_m = float(np.median(dollar_vols_np[t - m + 1 : t + 1]))
        denom_up = sum_d_up + d_med_m
        denom_dn = sum_d_dn + d_med_m
        d_scale = max(d_med_m, sum_d_up, sum_d_dn)
        if d_scale <= 0:
            a_vol = 0.0
        else:
            norm_denom_up = denom_up / d_scale
            norm_denom_dn = denom_dn / d_scale
            lam_up = 0.0 if norm_denom_up <= 0 else sum_r_up / norm_denom_up
            lam_dn = 0.0 if norm_denom_dn <= 0 else sum_abs_r_dn / norm_denom_dn
            lam_total = lam_up + lam_dn
            if lam_total <= 0:
                a_vol = 0.0
            else:
                a_vol = max(-1.0, min(1.0, (lam_up - lam_dn) / lam_total))

        regime = classify_efficiency_regime(e_path_norm, e_liq)
        bar_t = sorted_bars[t]
        results.append(
            MarketEfficiencyMetricRecord(
                symbol=first_sym,
                timeframe=first_tf,
                observation_ts=bar_t.observation_ts,
                release_timestamp=max(
                    slots[bar_t.observation_ts], *(b.release_timestamp for b in deps)
                ),
                close_ts=slots[bar_t.observation_ts],
                e_path=e_path,
                e_path_norm=e_path_norm,
                e_liq=e_liq,
                a_time=a_time,
                a_vol=a_vol,
                regime=regime,
            )
        )

    return results
