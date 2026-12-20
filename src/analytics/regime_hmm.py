"""MAD robust Z-Score, 3-state Gaussian HMM regime model, and causal walk-forward backtest.

Zero technical analysis indicators are permitted in this module. All scaling,
emission filtering, and regime hysteresis operate strictly causally (point-in-time).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import numpy as np
import pandas as pd
from hmmlearn.hmm import GaussianHMM
from scipy.special import logsumexp

from src.analytics.models import (
    DataFreshnessWarning,
    FaultLineCheckResult,
    RegimeAssessment,
    RegimeConfirmationStep,
    WalkforwardBacktestReport,
    WalkforwardBacktestRow,
)
from src.storage.db import MacroFlowDB
from src.storage.models import (
    PlumbingStatusLiteral,
    RawSeriesRecord,
    RegimeStateLiteral,
    ensure_utc_timestamp,
)

REGIME_FEATURE_COLUMNS: tuple[str, ...] = (
    "funding_spread_bps",
    "ofr_fsi_funding",
    "baa10y_spread_bps",
    "spy_tlt_corr_60d",
    "spy_realized_vol_20d",
    "tlt_realized_vol_20d",
)

REGIME_STATES_ORDERED: tuple[RegimeStateLiteral, ...] = (
    "CALM",
    "FRICTION",
    "DELEVERAGING",
)
_STATE_RANK: dict[RegimeStateLiteral, int] = {
    "CALM": 0,
    "FRICTION": 1,
    "DELEVERAGING": 2,
}
_RANK_TO_STATE: dict[int, RegimeStateLiteral] = {v: k for k, v in _STATE_RANK.items()}
_STATE_PROB_KEYS: tuple[str, str, str] = ("calm", "friction", "deleveraging")

DEFAULT_POLICY_FLOOR_CUTOFF = date(2021, 7, 29)
DEFAULT_CLIP_Z = 6.0
DEFAULT_MIN_COVAR = 0.05
DEFAULT_ESCALATE_DAYS = 2
DEFAULT_DEESCALATE_DAYS = 5
MAD_SCALE_CONST = 0.6745
TRADING_DAYS_PER_YEAR = 252.0

_PLUMBING_TO_FALLBACK: dict[PlumbingStatusLiteral, tuple[RegimeStateLiteral, dict[str, float]]] = {
    "GREEN": ("CALM", {"calm": 0.80, "friction": 0.15, "deleveraging": 0.05}),
    "AMBER": ("FRICTION", {"calm": 0.15, "friction": 0.70, "deleveraging": 0.15}),
    "RED": ("DELEVERAGING", {"calm": 0.05, "friction": 0.20, "deleveraging": 0.75}),
}

HISTORICAL_FAULT_LINES: tuple[tuple[str, date, date], ...] = (
    ("2020-03_COVID_DASH_FOR_CASH", date(2020, 3, 1), date(2020, 4, 15)),
    ("2022-09_QT_GILT_VAR_SHOCK", date(2022, 9, 1), date(2022, 10, 31)),
    ("2024-08_YEN_CARRY_UNWIND", date(2024, 8, 1), date(2024, 8, 31)),
    ("2025-04_TARIFF_BASIS_TRIPLE_SELLOFF", date(2025, 4, 1), date(2025, 4, 30)),
)


@dataclass(frozen=True)
class MadScalerParams:
    """Frozen robust scaler parameters fitted strictly on a causal training slice."""

    columns: tuple[str, ...]
    medians: np.ndarray
    mads: np.ndarray
    clip_z: float | None = DEFAULT_CLIP_Z


@dataclass(frozen=True)
class FittedRegimeHMM:
    """Fitted 3-state diagonal GaussianHMM with canonically ordered risk states."""

    startprob_: np.ndarray  # shape (3,)
    transmat_: np.ndarray  # shape (3, 3)
    means_: np.ndarray  # shape (3, F)
    covars_: np.ndarray  # shape (3, F) diagonal variances
    risk_scores: dict[RegimeStateLiteral, float]
    feature_columns: tuple[str, ...]
    training_obs: int


def compute_mad_zscore(
    values: np.ndarray,
    *,
    reference_values: np.ndarray | None = None,
    clip_z: float | None = None,
) -> tuple[np.ndarray, float, float]:
    """Compute robust MAD Z-Score: ``0.6745 * (x - median) / MAD``.

    When ``reference_values`` is supplied, ``median`` and ``MAD`` are computed
    solely from ``reference_values`` to guarantee zero lookahead leakage.
    Handles degenerate zero-MAD inputs gracefully via ``IQR/1.349 -> std -> 1e-6``.
    """
    arr = np.asarray(values, dtype=np.float64)
    ref = arr if reference_values is None else np.asarray(reference_values, dtype=np.float64)
    ref_valid = ref[np.isfinite(ref)]
    if ref_valid.size == 0:
        raise ValueError("reference_values contains no finite observations")

    median = float(np.median(ref_valid))
    abs_dev = np.abs(ref_valid - median)
    raw_mad = float(np.median(abs_dev))

    if raw_mad >= 1e-9:
        effective_scale = raw_mad
        z = MAD_SCALE_CONST * (arr - median) / effective_scale
    else:
        q75, q25 = np.percentile(ref_valid, [75.0, 25.0])
        iqr_sigma = float((q75 - q25) / 1.349)
        if iqr_sigma >= 1e-9:
            effective_scale = iqr_sigma * MAD_SCALE_CONST
            z = (arr - median) / iqr_sigma
        else:
            std_val = float(np.std(ref_valid))
            if std_val >= 1e-9:
                effective_scale = std_val * MAD_SCALE_CONST
                z = (arr - median) / std_val
            else:
                effective_scale = 1e-6
                z = np.zeros_like(arr, dtype=np.float64)

    z = np.where(np.isfinite(arr), z, np.nan)
    if clip_z is not None:
        if clip_z <= 0.0:
            raise ValueError("clip_z must be strictly positive when provided")
        z = np.where(np.isfinite(z), np.clip(z, -clip_z, clip_z), np.nan)

    return z, median, effective_scale


def fit_mad_scaler(
    x_train: np.ndarray,
    columns: Sequence[str],
    *,
    clip_z: float | None = DEFAULT_CLIP_Z,
) -> tuple[np.ndarray, MadScalerParams]:
    """Fit column-wise MAD scalers strictly on ``x_train`` and return transformed array."""
    arr = np.asarray(x_train, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] != len(columns):
        raise ValueError(f"Expected 2D matrix with {len(columns)} columns, got {arr.shape}")
    z_out = np.empty_like(arr, dtype=np.float64)
    medians = np.empty(arr.shape[1], dtype=np.float64)
    mads = np.empty(arr.shape[1], dtype=np.float64)
    for j in range(arr.shape[1]):
        z_col, med, scale = compute_mad_zscore(
            arr[:, j], reference_values=arr[:, j], clip_z=clip_z
        )
        z_out[:, j] = z_col
        medians[j] = med
        mads[j] = scale
    return z_out, MadScalerParams(
        columns=tuple(columns),
        medians=medians,
        mads=mads,
        clip_z=clip_z,
    )


def transform_with_mad_scaler(
    x_values: np.ndarray,
    scaler: MadScalerParams,
) -> np.ndarray:
    """Apply frozen ``MadScalerParams`` (with Winsorization) to any matrix without refitting."""
    arr = np.asarray(x_values, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] != len(scaler.columns):
        raise ValueError(
            f"Expected 2D matrix with {len(scaler.columns)} columns, got {arr.shape}"
        )
    z_out = np.empty_like(arr, dtype=np.float64)
    for j in range(arr.shape[1]):
        if scaler.mads[j] <= 1e-6:
            z_col = np.zeros(arr.shape[0], dtype=np.float64)
        else:
            z_col = MAD_SCALE_CONST * (arr[:, j] - scaler.medians[j]) / scaler.mads[j]
        if scaler.clip_z is not None:
            z_col = np.clip(z_col, -scaler.clip_z, scaler.clip_z)
        z_out[:, j] = z_col
    return z_out


def splice_policy_floor_rate(
    iorb_records: Sequence[RawSeriesRecord],
    ioer_records: Sequence[RawSeriesRecord],
    *,
    cutoff_date: date = DEFAULT_POLICY_FLOOR_CUTOFF,
) -> dict[date, float]:
    """Splice Fed reserve-balance policy floor: ``IORB`` from 2021-07-29+, ``IOER`` prior.

    Does not mutate ``raw_series``.
    """
    out: dict[date, float] = {}
    for rec in ioer_records:
        if rec.value is not None and math.isfinite(rec.value) and rec.observation_date < cutoff_date:
            out[rec.observation_date] = float(rec.value)
    for rec in iorb_records:
        if rec.value is not None and math.isfinite(rec.value) and rec.observation_date >= cutoff_date:
            out[rec.observation_date] = float(rec.value)
    return out


def splice_sofr_rate(
    nyfed_sofr_records: Sequence[RawSeriesRecord],
    fred_sofr_records: Sequence[RawSeriesRecord],
    fred_effr_records: Sequence[RawSeriesRecord] = (),
) -> dict[date, float]:
    """Splice daily SOFR preferring ``NYFED:SOFR``, then ``FRED:SOFR``, then optional ``FRED:EFFR``."""
    out: dict[date, float] = {}
    for rec in fred_effr_records:
        if rec.value is not None and math.isfinite(rec.value):
            out[rec.observation_date] = float(rec.value)
    for rec in fred_sofr_records:
        if rec.value is not None and math.isfinite(rec.value):
            out[rec.observation_date] = float(rec.value)
    for rec in nyfed_sofr_records:
        if rec.value is not None and math.isfinite(rec.value):
            out[rec.observation_date] = float(rec.value)
    return out


def _date_eod_utc(d: date) -> datetime:
    return datetime.combine(d, time(23, 59, 59, 999999), tzinfo=UTC)


def _query_all_releases_pit(
    db: MacroFlowDB,
    series_id: str,
    as_of_utc: datetime,
) -> list[tuple[date, datetime, float]]:
    """Fetch all non-null bi-temporal rows visible by ``as_of_utc`` ordered by ``release_timestamp``."""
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


def _align_macro_pit_values(
    trading_dates: Sequence[date],
    releases: Sequence[tuple[date, datetime, float]],
    *,
    as_of_utc: datetime,
    max_staleness_days: int,
    priority_releases: Sequence[tuple[date, datetime, float]] = (),
) -> np.ndarray:
    """Strictly causal O(T + R) alignment of macro releases onto ``trading_dates``.

    For each date ``d``, only rows with ``release_timestamp <= min(as_of_utc, d_eod_utc)``
    and ``observation_date <= d`` are visible. If a revision arrives later, the latest
    visible release for that ``observation_date`` wins. Values older than
    ``max_staleness_days`` calendar days are left as ``NaN``.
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

    for i, d in enumerate(trading_dates):
        cutoff = min(as_of_utc, _date_eod_utc(d))
        while idx_base < n_base and releases[idx_base][1] <= cutoff:
            obs_dt, _, val = releases[idx_base]
            if obs_dt <= d:
                visible_base[obs_dt] = val
            idx_base += 1
        while idx_prio < n_prio and priority_releases[idx_prio][1] <= cutoff:
            obs_dt, _, val = priority_releases[idx_prio]
            if obs_dt <= d:
                visible_prio[obs_dt] = val
            idx_prio += 1

        merged_latest_date: date | None = None
        merged_val: float | None = None
        min_obs = d - timedelta(days=max_staleness_days)
        if visible_base:
            bd = max(visible_base.keys())
            if bd >= min_obs:
                merged_latest_date = bd
                merged_val = visible_base[bd]
        if visible_prio:
            pd_dt = max(visible_prio.keys())
            if pd_dt >= min_obs and (merged_latest_date is None or pd_dt >= merged_latest_date):
                merged_latest_date = pd_dt
                merged_val = visible_prio[pd_dt]

        if merged_val is not None:
            out[i] = merged_val
    return out


def _align_policy_floor_pit_values(
    trading_dates: Sequence[date],
    iorb_releases: Sequence[tuple[date, datetime, float]],
    ioer_releases: Sequence[tuple[date, datetime, float]],
    *,
    as_of_utc: datetime,
    cutoff_date: date = DEFAULT_POLICY_FLOOR_CUTOFF,
    max_staleness_days: int = 5,
) -> np.ndarray:
    """Strictly causal alignment splicing ``IOER`` (< cutoff_date) and ``IORB`` (>= cutoff_date)."""
    pre_ioer = [r for r in ioer_releases if r[0] < cutoff_date]
    post_iorb = [r for r in iorb_releases if r[0] >= cutoff_date]
    return _align_macro_pit_values(
        trading_dates,
        pre_ioer,
        as_of_utc=as_of_utc,
        max_staleness_days=max_staleness_days,
        priority_releases=post_iorb,
    )


def build_regime_feature_frame(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    *,
    vol_window: int = 20,
    corr_window: int = 60,
    max_macro_staleness_days: int = 5,
) -> tuple[pd.DataFrame, list[DataFreshnessWarning]]:
    """Build strictly causal bi-temporal 6-feature matrix for the 3-state HMM.

    - ``SPY`` and ``TLT`` prices are strictly intersected on exact dates (zero ffill).
    - Macro series (``SOFR - IOER/IORB``, ``OFR:FSI_FUNDING``, ``FRED:BAA10Y``)
      respect their exact ``release_timestamp`` at every historical date ``d``.
    """
    as_of_utc = ensure_utc_timestamp(as_of_timestamp)
    warnings: list[DataFreshnessWarning] = []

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
        warnings.append(
            DataFreshnessWarning(
                code="HMM_MARKET_INTERSECTION_SHORT",
                series_id="MKT:SPY",
                severity="DEGRADED",
                message=(
                    f"Only {len(common_dates)} strictly intersected SPY/TLT dates available "
                    f"(need >= {corr_window + 2})."
                ),
            )
        )
        return pd.DataFrame(columns=list(REGIME_FEATURE_COLUMNS)), warnings

    p_spy = np.array([spy_map[d] for d in common_dates], dtype=np.float64)
    p_tlt = np.array([tlt_map[d] for d in common_dates], dtype=np.float64)
    r_spy = np.diff(np.log(p_spy))
    r_tlt = np.diff(np.log(p_tlt))
    ret_dates = common_dates[1:]

    scale_yr = math.sqrt(TRADING_DAYS_PER_YEAR)
    s_spy = pd.Series(r_spy, index=ret_dates, dtype=np.float64)
    s_tlt = pd.Series(r_tlt, index=ret_dates, dtype=np.float64)
    spy_vol = s_spy.rolling(vol_window, min_periods=vol_window).std(ddof=1) * scale_yr
    tlt_vol = s_tlt.rolling(vol_window, min_periods=vol_window).std(ddof=1) * scale_yr
    corr_60 = s_spy.rolling(corr_window, min_periods=corr_window).corr(s_tlt).clip(-1.0, 1.0)

    nyfed_sofr = _query_all_releases_pit(db, "NYFED:SOFR", as_of_utc)
    fred_sofr = _query_all_releases_pit(db, "FRED:SOFR", as_of_utc)
    iorb_rel = _query_all_releases_pit(db, "FRED:IORB", as_of_utc)
    ioer_rel = _query_all_releases_pit(db, "FRED:IOER", as_of_utc)
    fsi_fund_rel = _query_all_releases_pit(db, "OFR:FSI_FUNDING", as_of_utc)
    baa10y_rel = _query_all_releases_pit(db, "FRED:BAA10Y", as_of_utc)

    sofr_vals = _align_macro_pit_values(
        ret_dates,
        fred_sofr,
        as_of_utc=as_of_utc,
        max_staleness_days=max_macro_staleness_days,
        priority_releases=nyfed_sofr,
    )
    floor_vals = _align_policy_floor_pit_values(
        ret_dates,
        iorb_rel,
        ioer_rel,
        as_of_utc=as_of_utc,
        max_staleness_days=max_macro_staleness_days,
    )
    funding_spread_bps = (sofr_vals - floor_vals) * 100.0

    # OFR FSI has T+2 business-day lag, so allow slightly wider calendar staleness over holidays
    fsi_staleness = max(max_macro_staleness_days, 7)
    ofr_fsi_vals = _align_macro_pit_values(
        ret_dates,
        fsi_fund_rel,
        as_of_utc=as_of_utc,
        max_staleness_days=fsi_staleness,
    )
    baa10y_spread_vals = _align_macro_pit_values(
        ret_dates,
        baa10y_rel,
        as_of_utc=as_of_utc,
        max_staleness_days=max_macro_staleness_days,
    ) * 100.0

    df = pd.DataFrame(
        {
            "funding_spread_bps": funding_spread_bps,
            "ofr_fsi_funding": ofr_fsi_vals,
            "baa10y_spread_bps": baa10y_spread_vals,
            "spy_tlt_corr_60d": corr_60.to_numpy(dtype=np.float64),
            "spy_realized_vol_20d": spy_vol.to_numpy(dtype=np.float64),
            "tlt_realized_vol_20d": tlt_vol.to_numpy(dtype=np.float64),
        },
        index=pd.Index(ret_dates, name="observation_date"),
    )

    # Drop completely absent optional columns when >= 4 core columns exist
    present_cols = [c for c in REGIME_FEATURE_COLUMNS if df[c].notna().any()]
    dropped_cols = [c for c in REGIME_FEATURE_COLUMNS if c not in present_cols]
    if dropped_cols and len(present_cols) >= 4:
        for col in dropped_cols:
            warnings.append(
                DataFreshnessWarning(
                    code="HMM_FEATURE_MISSING_DROPPED",
                    series_id=col,
                    severity="WARNING",
                    message=f"HMM feature {col!r} has zero PIT observations; proceeding with {len(present_cols)} features.",
                )
            )
        df = df[present_cols]

    # Restrict strictly to rows where every active feature is finite (after corr_window warmup)
    df = df.dropna(how="any")
    return df, warnings


def fit_three_state_hmm(
    z_train: np.ndarray,
    *,
    random_state: int = 42,
    n_iter: int = 200,
    min_covar: float = DEFAULT_MIN_COVAR,
    feature_weights: Sequence[float] | None = None,
    feature_columns: Sequence[str] | None = None,
) -> FittedRegimeHMM:
    """Fit a 3-state diagonal ``GaussianHMM`` with monotonic risk-state ordering.

    States are sorted strictly ascending by composite mean risk score so index
    ``0 -> CALM``, ``1 -> FRICTION``, ``2 -> DELEVERAGING`` with zero label flipping.
    """
    arr = np.asarray(z_train, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] < 30:
        raise ValueError(f"Need >= 30 rows to fit 3-state GaussianHMM, got {arr.shape}")
    if not np.all(np.isfinite(arr)):
        raise ValueError("z_train contains non-finite values")

    n_features = arr.shape[1]
    cols = (
        tuple(feature_columns)
        if feature_columns is not None
        else tuple(f"f{i}" for i in range(n_features))
    )
    if feature_weights is None:
        weights = np.ones(n_features, dtype=np.float64) / float(n_features)
    else:
        weights = np.asarray(feature_weights, dtype=np.float64)
        if weights.shape != (n_features,):
            raise ValueError(f"feature_weights shape {weights.shape} != ({n_features},)")

    hmm = GaussianHMM(
        n_components=3,
        covariance_type="diag",
        min_covar=min_covar,
        n_iter=n_iter,
        tol=1e-4,
        random_state=random_state,
    )
    hmm.fit(arr)

    raw_means = np.asarray(hmm.means_, dtype=np.float64)
    raw_covars = np.asarray(hmm.covars_, dtype=np.float64)
    if raw_covars.ndim == 3:
        # hmmlearn returns (n_components, n_features, n_features) on .covars_ property for diag
        diag_covars = np.array([np.diag(raw_covars[k]) for k in range(3)], dtype=np.float64)
    else:
        diag_covars = raw_covars.copy()
    diag_covars = np.maximum(diag_covars, min_covar)

    raw_scores = raw_means @ weights
    # Deterministic tie-breaker using average diagonal variance
    mean_vars = np.mean(diag_covars, axis=1)
    order = sorted(range(3), key=lambda k: (float(raw_scores[k]), float(mean_vars[k]), k))

    startprob = np.asarray(hmm.startprob_, dtype=np.float64)[order]
    startprob = np.maximum(startprob, 1e-12)
    startprob = startprob / np.sum(startprob)

    transmat = np.asarray(hmm.transmat_, dtype=np.float64)[np.ix_(order, order)]
    transmat = np.maximum(transmat, 1e-12)
    transmat = transmat / np.sum(transmat, axis=1, keepdims=True)

    means = raw_means[order]
    covars = diag_covars[order]
    risk_scores: dict[RegimeStateLiteral, float] = {
        REGIME_STATES_ORDERED[i]: float(raw_scores[order[i]]) for i in range(3)
    }

    return FittedRegimeHMM(
        startprob_=startprob,
        transmat_=transmat,
        means_=means,
        covars_=covars,
        risk_scores=risk_scores,
        feature_columns=cols,
        training_obs=arr.shape[0],
    )


def _log_diag_gaussian_emissions(model: FittedRegimeHMM, z_matrix: np.ndarray) -> np.ndarray:
    """Compute log N(z_t | mu_k, diag(var_k)) for all t, k with shape ``(T, 3)``."""
    t_len, n_feat = z_matrix.shape
    log_b = np.empty((t_len, 3), dtype=np.float64)
    const_term = n_feat * math.log(2.0 * math.pi)
    for k in range(3):
        var_k = np.maximum(model.covars_[k], 1e-9)
        diff = z_matrix - model.means_[k]
        quad = np.sum((diff * diff) / var_k, axis=1)
        log_det = float(np.sum(np.log(var_k)))
        log_b[:, k] = -0.5 * (const_term + log_det + quad)
    return log_b


def forward_filter_posteriors(
    model: FittedRegimeHMM,
    z_matrix: np.ndarray,
) -> np.ndarray:
    """Purely causal log-space forward filter ``alpha_t(s) = P(S_t = s | Z_{1:t})``.

    Implemented strictly in log space using ``scipy.special.logsumexp`` to prevent
    numerical underflow on arbitrarily long histories. Never calls backward smoothing.
    Returns shape ``(T, 3)`` ordered as ``[CALM, FRICTION, DELEVERAGING]``.
    """
    arr = np.asarray(z_matrix, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] == 0:
        raise ValueError(f"Expected non-empty 2D z_matrix, got {arr.shape}")
    if arr.shape[1] != model.means_.shape[1]:
        raise ValueError(
            f"Feature dim mismatch: z_matrix has {arr.shape[1]}, model expects {model.means_.shape[1]}"
        )
    if not np.all(np.isfinite(arr)):
        raise ValueError("z_matrix contains non-finite values")

    log_start = np.log(np.maximum(model.startprob_, 1e-300))
    log_trans = np.log(np.maximum(model.transmat_, 1e-300))
    log_b = _log_diag_gaussian_emissions(model, arr)

    t_len = arr.shape[0]
    log_post = np.empty((t_len, 3), dtype=np.float64)

    log_alpha = log_start + log_b[0]
    log_post[0] = log_alpha - float(logsumexp(log_alpha))

    for t in range(1, t_len):
        # log_pred[k] = logsumexp_j (log_post[t-1, j] + log_trans[j, k])
        log_pred = logsumexp(log_post[t - 1][:, None] + log_trans, axis=0)
        log_alpha = log_pred + log_b[t]
        log_post[t] = log_alpha - float(logsumexp(log_alpha))

    probs = np.exp(log_post)
    probs = probs / np.sum(probs, axis=1, keepdims=True)
    return probs


def _probs_to_dict(row: np.ndarray) -> dict[str, float]:
    return {
        _STATE_PROB_KEYS[0]: float(row[0]),
        _STATE_PROB_KEYS[1]: float(row[1]),
        _STATE_PROB_KEYS[2]: float(row[2]),
    }


def _map_state(row: np.ndarray) -> RegimeStateLiteral:
    return REGIME_STATES_ORDERED[int(np.argmax(row))]


def apply_asymmetric_regime_confirmation(
    raw_states: Sequence[RegimeStateLiteral],
    *,
    escalate_confirm_days: int = DEFAULT_ESCALATE_DAYS,
    deescalate_confirm_days: int = DEFAULT_DEESCALATE_DAYS,
) -> list[RegimeConfirmationStep]:
    """Pure count-based asymmetric hysteresis state machine (zero moving-average smoothing).

    - Escalation to higher risk requires ``escalate_confirm_days`` (default 2) consecutive days.
    - De-escalation to lower risk requires ``deescalate_confirm_days`` (default 5) consecutive days.
    - Any interrupting day resets the pending streak immediately.
    """
    if escalate_confirm_days < 1 or deescalate_confirm_days < 1:
        raise ValueError("Confirmation day thresholds must be >= 1")
    if not raw_states:
        return []

    confirmed: RegimeStateLiteral = raw_states[0]
    pending_dir: int = 0  # +1 escalating, -1 de-escalating, 0 idle
    streak_ranks: list[int] = []

    steps: list[RegimeConfirmationStep] = [
        RegimeConfirmationStep(
            raw_state=raw_states[0],
            confirmed_state=confirmed,
            pending_state=None,
            pending_streak=0,
            transition_confirmed=False,
        )
    ]

    for raw in raw_states[1:]:
        r_raw = _STATE_RANK[raw]
        r_conf = _STATE_RANK[confirmed]
        transitioned = False

        if r_raw > r_conf:
            if pending_dir != 1:
                pending_dir = 1
                streak_ranks = [r_raw]
            else:
                streak_ranks.append(r_raw)
            pending_state = _RANK_TO_STATE[min(streak_ranks)]
            if len(streak_ranks) >= escalate_confirm_days:
                confirmed = pending_state
                pending_dir = 0
                streak_ranks = []
                transitioned = True
                pending_out: RegimeStateLiteral | None = None
                streak_out = 0
            else:
                pending_out = pending_state
                streak_out = len(streak_ranks)
        elif r_raw < r_conf:
            if pending_dir != -1:
                pending_dir = -1
                streak_ranks = [r_raw]
            else:
                streak_ranks.append(r_raw)
            pending_state = _RANK_TO_STATE[max(streak_ranks)]
            if len(streak_ranks) >= deescalate_confirm_days:
                confirmed = pending_state
                pending_dir = 0
                streak_ranks = []
                transitioned = True
                pending_out = None
                streak_out = 0
            else:
                pending_out = pending_state
                streak_out = len(streak_ranks)
        else:
            pending_dir = 0
            streak_ranks = []
            pending_out = None
            streak_out = 0

        steps.append(
            RegimeConfirmationStep(
                raw_state=raw,
                confirmed_state=confirmed,
                pending_state=pending_out,
                pending_streak=streak_out,
                transition_confirmed=transitioned,
            )
        )

    return steps


def evaluate_regime_hmm(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    *,
    plumbing_fallback: PlumbingStatusLiteral | None = None,
    min_train_obs: int = 120,
    clip_z: float = DEFAULT_CLIP_Z,
    min_covar: float = DEFAULT_MIN_COVAR,
    escalate_confirm_days: int = DEFAULT_ESCALATE_DAYS,
    deescalate_confirm_days: int = DEFAULT_DEESCALATE_DAYS,
    random_state: int = 42,
) -> RegimeAssessment:
    """Evaluate current 3-state HMM regime strictly point-in-time.

    Gracefully falls back to ``FALLBACK_PLUMBING_PROXY`` when the database has
    fewer than ``min_train_obs`` aligned feature observations.
    """
    as_of_utc = ensure_utc_timestamp(as_of_timestamp)
    df, warnings = build_regime_feature_frame(db, as_of_utc)

    if len(df) < min_train_obs:
        fb_status: PlumbingStatusLiteral = plumbing_fallback or "GREEN"
        fb_state, fb_probs = _PLUMBING_TO_FALLBACK[fb_status]
        warnings.append(
            DataFreshnessWarning(
                code="HMM_INSUFFICIENT_HISTORY",
                series_id="HMM_REGIME",
                severity="DEGRADED",
                message=(
                    f"Only {len(df)} aligned HMM rows available (min_train_obs={min_train_obs}); "
                    f"using deterministic plumbing fallback ({fb_status}->{fb_state})."
                ),
            )
        )
        return RegimeAssessment(
            regime_state=fb_state,
            raw_regime_state=fb_state,
            regime_probs=fb_probs,
            source="FALLBACK_PLUMBING_PROXY",
            escalate_confirm_days=escalate_confirm_days,
            deescalate_confirm_days=deescalate_confirm_days,
            training_window_obs=len(df),
            training_start_date=df.index[0] if len(df) > 0 else None,
            training_end_date=df.index[-1] if len(df) > 0 else None,
            warnings=warnings,
        )

    cols = list(df.columns)
    x_all = df.to_numpy(dtype=np.float64)
    z_all, _ = fit_mad_scaler(x_all, cols, clip_z=clip_z)
    model = fit_three_state_hmm(
        z_all,
        random_state=random_state,
        min_covar=min_covar,
        feature_columns=cols,
    )
    posteriors = forward_filter_posteriors(model, z_all)
    raw_states = [_map_state(posteriors[t]) for t in range(posteriors.shape[0])]
    steps = apply_asymmetric_regime_confirmation(
        raw_states,
        escalate_confirm_days=escalate_confirm_days,
        deescalate_confirm_days=deescalate_confirm_days,
    )
    last_step = steps[-1]
    last_probs = _probs_to_dict(posteriors[-1])
    last_z = {col: float(z_all[-1, j]) for j, col in enumerate(cols)}
    last_vals = {col: float(x_all[-1, j]) for j, col in enumerate(cols)}

    return RegimeAssessment(
        regime_state=last_step.confirmed_state,
        raw_regime_state=last_step.raw_state,
        regime_probs=last_probs,
        source="HMM_3STATE_GAUSSIAN",
        pending_regime=last_step.pending_state,
        pending_streak_days=last_step.pending_streak,
        escalate_confirm_days=escalate_confirm_days,
        deescalate_confirm_days=deescalate_confirm_days,
        transition_confirmed_today=last_step.transition_confirmed,
        feature_zscores=last_z,
        feature_values=last_vals,
        state_risk_scores=model.risk_scores,
        training_window_obs=len(df),
        training_start_date=df.index[0],
        training_end_date=df.index[-1],
        warnings=warnings,
    )


def _evaluate_fault_lines(rows: Sequence[WalkforwardBacktestRow]) -> list[FaultLineCheckResult]:
    checks: list[FaultLineCheckResult] = []
    for name, w_start, w_end in HISTORICAL_FAULT_LINES:
        window = [r for r in rows if w_start <= r.observation_date <= w_end]
        if not window:
            checks.append(
                FaultLineCheckResult(
                    name=name,
                    start_date=w_start,
                    end_date=w_end,
                    observations=0,
                    reached_non_calm=False,
                    reached_deleveraging=False,
                    peak_state=None,
                    non_calm_days=0,
                    deleveraging_days=0,
                )
            )
            continue
        non_calm_days = sum(1 for r in window if r.confirmed_state != "CALM")
        delev_days = sum(1 for r in window if r.confirmed_state == "DELEVERAGING")
        peak_rank = max(_STATE_RANK[r.confirmed_state] for r in window)
        checks.append(
            FaultLineCheckResult(
                name=name,
                start_date=w_start,
                end_date=w_end,
                observations=len(window),
                reached_non_calm=non_calm_days > 0,
                reached_deleveraging=delev_days > 0,
                peak_state=_RANK_TO_STATE[peak_rank],
                non_calm_days=non_calm_days,
                deleveraging_days=delev_days,
            )
        )
    return checks


def run_walkforward_hmm_backtest(
    db: MacroFlowDB,
    start_date: date,
    end_date: date,
    *,
    refit_interval_days: int = 21,
    min_train_obs: int = 120,
    clip_z: float = DEFAULT_CLIP_Z,
    min_covar: float = DEFAULT_MIN_COVAR,
    escalate_confirm_days: int = DEFAULT_ESCALATE_DAYS,
    deescalate_confirm_days: int = DEFAULT_DEESCALATE_DAYS,
    random_state: int = 42,
) -> WalkforwardBacktestReport:
    """Strictly causal expanding-window walk-forward HMM backtest.

    Every ``refit_interval_days`` (default 21 trading days) at anchor ``T_k``:
    - Fits ``(median_k, mad_k)`` and ``model_k`` strictly on ``X[0:T_k]``.
    - For the OOS block ``[T_k, T_{k+1})``, transforms the ENTIRE causal prefix
      ``X[0:T_{k+1}]`` with frozen ``(median_k, mad_k)`` (``clip_z=6.0``), runs
      log-space forward filtering from index ``0`` to preserve full Markov state
      memory (never resetting to ``startprob_``), and records ONLY ``[T_k, T_{k+1})``.
    """
    if refit_interval_days < 1:
        raise ValueError("refit_interval_days must be >= 1")
    as_of_utc = _date_eod_utc(end_date)
    df, _ = build_regime_feature_frame(db, as_of_utc)
    if len(df) < min_train_obs + 1:
        raise ValueError(
            f"Insufficient aligned HMM history ({len(df)} rows) for walk-forward backtest "
            f"(need >= {min_train_obs + 1})."
        )

    dates = list(df.index)
    cols = list(df.columns)
    x_full = df.to_numpy(dtype=np.float64)

    # First index to evaluate out-of-sample (must satisfy both min_train_obs and start_date)
    eval_indices = [
        idx
        for idx, d in enumerate(dates)
        if idx >= min_train_obs and start_date <= d <= end_date
    ]
    if not eval_indices:
        raise ValueError(
            f"No evaluable out-of-sample dates in [{start_date}, {end_date}] "
            f"with min_train_obs={min_train_obs}."
        )

    first_eval_idx = eval_indices[0]
    last_eval_idx = eval_indices[-1]

    oos_dates: list[date] = []
    oos_probs: list[np.ndarray] = []
    oos_raw_states: list[RegimeStateLiteral] = []
    oos_refit_flags: list[bool] = []

    anchor = first_eval_idx
    while anchor <= last_eval_idx:
        block_end = min(anchor + refit_interval_days, last_eval_idx + 1)
        x_train = x_full[:anchor]
        z_train, scaler = fit_mad_scaler(x_train, cols, clip_z=clip_z)
        model = fit_three_state_hmm(
            z_train,
            random_state=random_state,
            min_covar=min_covar,
            feature_columns=cols,
        )

        # Transform entire causal prefix [0:block_end] with frozen scaler and filter from t=0
        z_prefix = transform_with_mad_scaler(x_full[:block_end], scaler)
        post_prefix = forward_filter_posteriors(model, z_prefix)

        for idx in range(anchor, block_end):
            prob_row = post_prefix[idx]
            oos_dates.append(dates[idx])
            oos_probs.append(prob_row)
            oos_raw_states.append(_map_state(prob_row))
            oos_refit_flags.append(idx == anchor)

        anchor = block_end

    steps = apply_asymmetric_regime_confirmation(
        oos_raw_states,
        escalate_confirm_days=escalate_confirm_days,
        deescalate_confirm_days=deescalate_confirm_days,
    )

    rows = [
        WalkforwardBacktestRow(
            observation_date=d,
            raw_state=st.raw_state,
            confirmed_state=st.confirmed_state,
            regime_probs=_probs_to_dict(p),
            refit_occurred=rf,
        )
        for d, p, st, rf in zip(oos_dates, oos_probs, steps, oos_refit_flags, strict=True)
    ]

    confirmed_switches = sum(1 for st in steps if st.transition_confirmed)
    total_days = len(rows)
    switches_per_year = confirmed_switches * (TRADING_DAYS_PER_YEAR / total_days) if total_days > 0 else 0.0

    # Dwell-time calculation per regime state
    run_lengths: dict[str, list[int]] = {s: [] for s in REGIME_STATES_ORDERED}
    if rows:
        cur_state = rows[0].confirmed_state
        cur_len = 1
        for r in rows[1:]:
            if r.confirmed_state == cur_state:
                cur_len += 1
            else:
                run_lengths[cur_state].append(cur_len)
                cur_state = r.confirmed_state
                cur_len = 1
        run_lengths[cur_state].append(cur_len)
    avg_dwell_days = {
        s: round(float(np.mean(lengths)), 2) if lengths else 0.0
        for s, lengths in run_lengths.items()
    }

    return WalkforwardBacktestReport(
        start_date=rows[0].observation_date,
        end_date=rows[-1].observation_date,
        total_days=total_days,
        confirmed_switches=confirmed_switches,
        switches_per_year=round(switches_per_year, 2),
        avg_dwell_days=avg_dwell_days,
        rows=rows,
        fault_line_checks=_evaluate_fault_lines(rows),
    )
