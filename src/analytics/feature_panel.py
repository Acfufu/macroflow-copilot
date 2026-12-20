"""Two-tier long-horizon PIT research feature panel (Tier 1 backbone + Tier 2 overlays).

Hard anti-truncation & anti-lookahead rules:
- Tier 2 license-capped/short-history series (e.g., ``FRED:BAMLH0A0HYM2``) are
  STRICTLY forbidden inside Tier 1 ``dropna(how="any")`` intersections.
- Every frequency alignment (weekly H.4.1/CFTC/H.10, monthly ``FED:EBP``, T+2
  ``OFR:FSI``) operates strictly on ``release_timestamp <= min(as_of_utc, t_eod_utc)``,
  never forward-filling by ``observation_date``.
- Tier 2 overlays attach via ``LEFT JOIN`` onto the frozen Tier 1 date index
  paired with explicit boolean availability masks (``<col>__available``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pandas as pd

from src.config.series_registry import assert_no_tier2_in_backbone
from src.storage.db import MacroFlowDB
from src.storage.models import ensure_utc_timestamp

TRADING_DAYS_PER_YEAR = 252.0
POLICY_FLOOR_CUTOFF = date(2021, 7, 29)

CFTC_PANEL_CONTRACTS: tuple[tuple[str, str], ...] = (
    ("cftc_ust10y", "CFTC:TFF_FUT_043602"),
    ("cftc_sp500", "CFTC:TFF_FUT_13874A"),
    ("cftc_jpy", "CFTC:TFF_FUT_097741"),
    ("cftc_eur", "CFTC:TFF_FUT_099741"),
)

TIER1_BACKBONE_COLUMNS: tuple[str, ...] = (
    "spy_close",
    "tlt_close",
    "spy_realized_vol_20d",
    "tlt_realized_vol_20d",
    "spy_tlt_corr_60d",
    "funding_spread_bps",
    "ofr_fsi_funding",
    "baa10y_spread_bps",
    "fed_ebp_bps",
    "dgs10_pct",
    "dgs2_pct",
    "implied_real_10y_pct",
    "dtwexbgs",
    "dts_tga_usd_m",
    "srf_takeup_usd_m",
    "walcl_usd_m",
    "wdtgal_usd_m",
    "rrpontsyd_usd_m",
    "net_liquidity_usd_m",
    "cftc_ust10y_lev_net",
    "cftc_ust10y_lev_pct",
    "cftc_sp500_lev_net",
    "cftc_sp500_lev_pct",
    "cftc_jpy_lev_net",
    "cftc_jpy_lev_pct",
    "cftc_eur_lev_net",
    "cftc_eur_lev_pct",
)

TIER1_CORE_SERIES_IDS: tuple[str, ...] = (
    "MKT:SPY",
    "MKT:TLT",
    "NYFED:SOFR",
    "FRED:SOFR",
    "FRED:IORB",
    "FRED:IOER",
    "OFR:FSI_FUNDING",
    "FRED:BAA10Y",
    "FED:EBP",
    "FRED:DGS10",
    "FRED:DGS2",
    "FRED:T10YIE",
    "FRED:DTWEXBGS",
    "TREASURY:DTS_TGA",
    "NYFED:SRF_TAKEUP",
    "FRED:WALCL",
    "FRED:WDTGAL",
    "FRED:RRPONTSYD",
    "CFTC:TFF_FUT_043602",
    "CFTC:TFF_FUT_13874A",
    "CFTC:TFF_FUT_097741",
    "CFTC:TFF_FUT_099741",
)

TIER2_OVERLAY_SPEC: tuple[tuple[str, str, float, int], ...] = (
    ("hy_oas_bps", "FRED:BAMLH0A0HYM2", 100.0, 7),
    ("rde_value", "NYFED:RDE", 1.0, 60),
)


def _date_eod_utc(d: date) -> datetime:
    return datetime.combine(d, time(23, 59, 59, 999999), tzinfo=UTC)


def _query_releases_pit(
    db: MacroFlowDB,
    series_id: str,
    as_of_utc: datetime,
) -> list[tuple[date, datetime, float]]:
    """Fetch non-null bi-temporal rows visible by ``as_of_utc`` ordered by ``release_timestamp``."""
    rows = db.conn.execute(
        """
        SELECT observation_date, release_timestamp, value
        FROM raw_series
        WHERE series_id = ?
          AND release_timestamp <= ?
          AND value IS NOT NULL
        ORDER BY release_timestamp ASC, observation_date ASC
        """,
        [series_id, as_of_utc],
    ).fetchall()
    out: list[tuple[date, datetime, float]] = []
    for obs_dt, rel_ts, val in rows:
        rel_utc = rel_ts.replace(tzinfo=UTC) if rel_ts.tzinfo is None else rel_ts.astimezone(UTC)
        fval = float(val)
        if math.isfinite(fval):
            out.append((obs_dt, rel_utc, fval))
    return out


def align_series_pit_asof(
    trading_dates: Sequence[date],
    releases: Sequence[tuple[date, datetime, float]],
    *,
    as_of_utc: datetime,
    max_staleness_days: int | None = None,
    priority_releases: Sequence[tuple[date, datetime, float]] = (),
) -> np.ndarray:
    """Strictly causal O(T + R) ASOF alignment governed by ``release_timestamp``.

    At each panel date ``t``, only rows with ``release_timestamp <= min(as_of_utc, t_eod_utc)``
    are visible. Never peeks forward or forward-fills by ``observation_date``.
    Revisions with a later ``release_timestamp`` supersede earlier releases for the
    same ``observation_date`` only after their own ``release_timestamp``.
    """
    n = len(trading_dates)
    out = np.full(n, np.nan, dtype=np.float64)
    if n == 0 or (not releases and not priority_releases):
        return out

    idx_base = 0
    idx_prio = 0
    n_base = len(releases)
    n_prio = len(priority_releases)
    visible_base: dict[date, float] = {}
    visible_prio: dict[date, float] = {}
    latest_base_dt: date | None = None
    latest_prio_dt: date | None = None

    for i, t in enumerate(trading_dates):
        cutoff = min(as_of_utc, _date_eod_utc(t))
        while idx_base < n_base and releases[idx_base][1] <= cutoff:
            obs_dt, _, val = releases[idx_base]
            visible_base[obs_dt] = val
            if latest_base_dt is None or obs_dt > latest_base_dt:
                latest_base_dt = obs_dt
            idx_base += 1
        while idx_prio < n_prio and priority_releases[idx_prio][1] <= cutoff:
            obs_dt, _, val = priority_releases[idx_prio]
            visible_prio[obs_dt] = val
            if latest_prio_dt is None or obs_dt > latest_prio_dt:
                latest_prio_dt = obs_dt
            idx_prio += 1

        min_obs = (t - timedelta(days=max_staleness_days)) if max_staleness_days is not None else None
        chosen_dt: date | None = None
        chosen_val: float | None = None

        if latest_base_dt is not None and (min_obs is None or latest_base_dt >= min_obs):
            chosen_dt = latest_base_dt
            chosen_val = visible_base[latest_base_dt]
        if latest_prio_dt is not None and (min_obs is None or latest_prio_dt >= min_obs):
            if chosen_dt is None or latest_prio_dt >= chosen_dt:
                chosen_dt = latest_prio_dt
                chosen_val = visible_prio[latest_prio_dt]

        if chosen_val is not None:
            out[i] = chosen_val
    return out


def compute_cftc_pit_rolling_percentiles(
    trading_dates: Sequence[date],
    releases: Sequence[tuple[date, datetime, float]],
    *,
    as_of_utc: datetime,
    window_weeks: int = 156,
    max_staleness_days: int = 14,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute strictly PIT CFTC leveraged-money net position and 156-week percentile.

    On Wednesday ``t``, Tuesday's observation released Friday 15:30 ET is NOT yet
    visible because ``release_timestamp > t_eod_utc``.
    """
    n = len(trading_dates)
    net_out = np.full(n, np.nan, dtype=np.float64)
    pct_out = np.full(n, np.nan, dtype=np.float64)
    if n == 0 or not releases:
        return net_out, pct_out

    idx = 0
    n_rel = len(releases)
    visible_by_obs: dict[date, float] = {}
    sorted_obs: list[date] = []

    for i, t in enumerate(trading_dates):
        cutoff = min(as_of_utc, _date_eod_utc(t))
        changed = False
        while idx < n_rel and releases[idx][1] <= cutoff:
            obs_dt, _, val = releases[idx]
            if obs_dt not in visible_by_obs:
                sorted_obs.append(obs_dt)
                changed = True
            visible_by_obs[obs_dt] = val
            idx += 1
        if changed:
            sorted_obs.sort()
        if not sorted_obs:
            continue
        latest_obs = sorted_obs[-1]
        if t - latest_obs > timedelta(days=max_staleness_days):
            continue
        latest_val = visible_by_obs[latest_obs]
        net_out[i] = latest_val

        win_dates = sorted_obs[-window_weeks:]
        win_vals = [visible_by_obs[d] for d in win_dates]
        count_le = sum(1 for v in win_vals if v <= latest_val)
        pct_out[i] = 100.0 * count_le / len(win_vals)

    return net_out, pct_out


def build_long_horizon_research_panel(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    *,
    start_date: date = date(2018, 4, 3),
    include_tier2: bool = True,
    vol_window: int = 20,
    corr_window: int = 60,
    backbone_series_check: Sequence[str] | None = None,
) -> pd.DataFrame:
    """Build two-tier strictly PIT daily research panel (2018–2026 seamless Tier 1 + Tier 2 LEFT JOIN)."""
    assert_no_tier2_in_backbone(
        TIER1_CORE_SERIES_IDS if backbone_series_check is None else backbone_series_check
    )
    as_of_utc = ensure_utc_timestamp(as_of_timestamp)

    spy_recs = db.query_pit("MKT:SPY", as_of_utc)
    tlt_recs = db.query_pit("MKT:TLT", as_of_utc)
    spy_map = {
        r.observation_date: float(r.value)
        for r in spy_recs
        if r.value is not None and math.isfinite(r.value) and r.value > 0.0
    }
    tlt_map = {
        r.observation_date: float(r.value)
        for r in tlt_recs
        if r.value is not None and math.isfinite(r.value) and r.value > 0.0
    }
    common_dates = sorted(set(spy_map.keys()) & set(tlt_map.keys()))
    if len(common_dates) < corr_window + 2:
        return pd.DataFrame(columns=list(TIER1_BACKBONE_COLUMNS))

    p_spy = np.array([spy_map[d] for d in common_dates], dtype=np.float64)
    p_tlt = np.array([tlt_map[d] for d in common_dates], dtype=np.float64)
    r_spy = np.diff(np.log(p_spy))
    r_tlt = np.diff(np.log(p_tlt))
    ret_dates = common_dates[1:]

    scale_yr = math.sqrt(TRADING_DAYS_PER_YEAR)
    s_spy = pd.Series(r_spy, index=ret_dates, dtype=np.float64)
    s_tlt = pd.Series(r_tlt, index=ret_dates, dtype=np.float64)
    spy_vol = (s_spy.rolling(vol_window, min_periods=vol_window).std(ddof=1) * scale_yr).to_numpy(dtype=np.float64)
    tlt_vol = (s_tlt.rolling(vol_window, min_periods=vol_window).std(ddof=1) * scale_yr).to_numpy(dtype=np.float64)
    corr_60 = s_spy.rolling(corr_window, min_periods=corr_window).corr(s_tlt).clip(-1.0, 1.0).to_numpy(dtype=np.float64)

    # Filter panel anchor dates >= start_date while preserving warmup rolling stats computed earlier
    keep_mask = [d >= start_date for d in ret_dates]
    dates = [d for d, k in zip(ret_dates, keep_mask, strict=True) if k]
    idx_keep = np.array(keep_mask, dtype=bool)
    if not dates:
        return pd.DataFrame(columns=list(TIER1_BACKBONE_COLUMNS))

    # Tier 1 strict PIT ASOF alignment (release_timestamp <= min(as_of_utc, t_eod_utc))
    nyfed_sofr = _query_releases_pit(db, "NYFED:SOFR", as_of_utc)
    fred_sofr = _query_releases_pit(db, "FRED:SOFR", as_of_utc)
    iorb_rel = [r for r in _query_releases_pit(db, "FRED:IORB", as_of_utc) if r[0] >= POLICY_FLOOR_CUTOFF]
    ioer_rel = [r for r in _query_releases_pit(db, "FRED:IOER", as_of_utc) if r[0] < POLICY_FLOOR_CUTOFF]

    sofr_vals = align_series_pit_asof(dates, fred_sofr, as_of_utc=as_of_utc, max_staleness_days=7, priority_releases=nyfed_sofr)
    floor_vals = align_series_pit_asof(dates, ioer_rel, as_of_utc=as_of_utc, max_staleness_days=7, priority_releases=iorb_rel)
    funding_spread_bps = (sofr_vals - floor_vals) * 100.0

    ofr_fsi_funding = align_series_pit_asof(dates, _query_releases_pit(db, "OFR:FSI_FUNDING", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7)
    baa10y_bps = align_series_pit_asof(dates, _query_releases_pit(db, "FRED:BAA10Y", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7) * 100.0
    fed_ebp_bps = align_series_pit_asof(dates, _query_releases_pit(db, "FED:EBP", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=75) * 100.0

    dgs10_pct = align_series_pit_asof(dates, _query_releases_pit(db, "FRED:DGS10", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7)
    dgs2_pct = align_series_pit_asof(dates, _query_releases_pit(db, "FRED:DGS2", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7)
    t10yie_pct = align_series_pit_asof(dates, _query_releases_pit(db, "FRED:T10YIE", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7)
    implied_real_10y_pct = dgs10_pct - t10yie_pct

    # H.10 weekly batch release next Mon 16:15 ET -> allow 14 calendar days max staleness
    dtwexbgs = align_series_pit_asof(dates, _query_releases_pit(db, "FRED:DTWEXBGS", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=14)
    dts_tga = align_series_pit_asof(dates, _query_releases_pit(db, "TREASURY:DTS_TGA", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7)
    srf_takeup = align_series_pit_asof(dates, _query_releases_pit(db, "NYFED:SRF_TAKEUP", as_of_utc), as_of_utc=as_of_utc, max_staleness_days=7)

    # Strictly Wednesday-aligned net liquidity components released Thu 16:30 ET
    walcl_rel = [r for r in _query_releases_pit(db, "FRED:WALCL", as_of_utc) if r[0].weekday() == 2]
    wdtgal_rel = [r for r in _query_releases_pit(db, "FRED:WDTGAL", as_of_utc) if r[0].weekday() == 2]
    rrp_wed_rel = [r for r in _query_releases_pit(db, "FRED:RRPONTSYD", as_of_utc) if r[0].weekday() == 2]
    walcl_vals = align_series_pit_asof(dates, walcl_rel, as_of_utc=as_of_utc, max_staleness_days=14)
    wdtgal_vals = align_series_pit_asof(dates, wdtgal_rel, as_of_utc=as_of_utc, max_staleness_days=14)
    rrp_wed_vals = align_series_pit_asof(dates, rrp_wed_rel, as_of_utc=as_of_utc, max_staleness_days=14)
    net_liq_vals = walcl_vals - wdtgal_vals - rrp_wed_vals

    data: dict[str, np.ndarray] = {
        "spy_close": np.array([spy_map[d] for d in dates], dtype=np.float64),
        "tlt_close": np.array([tlt_map[d] for d in dates], dtype=np.float64),
        "spy_realized_vol_20d": spy_vol[idx_keep],
        "tlt_realized_vol_20d": tlt_vol[idx_keep],
        "spy_tlt_corr_60d": corr_60[idx_keep],
        "funding_spread_bps": funding_spread_bps,
        "ofr_fsi_funding": ofr_fsi_funding,
        "baa10y_spread_bps": baa10y_bps,
        "fed_ebp_bps": fed_ebp_bps,
        "dgs10_pct": dgs10_pct,
        "dgs2_pct": dgs2_pct,
        "implied_real_10y_pct": implied_real_10y_pct,
        "dtwexbgs": dtwexbgs,
        "dts_tga_usd_m": dts_tga,
        "srf_takeup_usd_m": srf_takeup,
        "walcl_usd_m": walcl_vals,
        "wdtgal_usd_m": wdtgal_vals,
        "rrpontsyd_usd_m": rrp_wed_vals,
        "net_liquidity_usd_m": net_liq_vals,
    }

    for prefix, sid in CFTC_PANEL_CONTRACTS:
        net_arr, pct_arr = compute_cftc_pit_rolling_percentiles(
            dates,
            _query_releases_pit(db, sid, as_of_utc),
            as_of_utc=as_of_utc,
            window_weeks=156,
            max_staleness_days=14,
        )
        data[f"{prefix}_lev_net"] = net_arr
        data[f"{prefix}_lev_pct"] = pct_arr

    panel = pd.DataFrame(data, index=pd.Index(dates, name="observation_date"))

    # STRICTLY apply dropna ONLY on Tier 1 backbone columns (never Tier 2!)
    panel = panel.dropna(how="any")

    if include_tier2 and not panel.empty:
        frozen_dates = list(panel.index)
        for col_name, sid, multiplier, max_stale in TIER2_OVERLAY_SPEC:
            t2_vals = (
                align_series_pit_asof(
                    frozen_dates,
                    _query_releases_pit(db, sid, as_of_utc),
                    as_of_utc=as_of_utc,
                    max_staleness_days=max_stale,
                )
                * multiplier
            )
            panel[col_name] = t2_vals
            panel[f"{col_name}__available"] = np.isfinite(t2_vals)

    return panel
