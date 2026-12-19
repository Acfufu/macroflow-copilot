"""Dual-track BSADF (Phillips & Shi 2020 Wild Bootstrap) and reduced-dimension DS LPPLS.

Key disciplines enforced here:
- Asset-specific parameters come exclusively from ``criticality_profiles.yaml``.
- US10Y LPPLS uses synthetic constant-duration zero-coupon log-price:
  ``ln(100) - 10 * y_decimal`` (NEVER ``ln(y_t)``).
- BTC uses 365 UTC calendar days, ``r0 >= 0.082``, and BIC lag selection (AIC forbidden).
- Wild Bootstrap runs ONLY in the offline weekly calibration entry point; daily
  evaluation reads cached critical values from DuckDB ``bsadf_critical_values``.
- GSADF is strictly offline historical review only and never called in daily evaluation.
- LPPLS singularity horizon uses ``min(tc_horizon_frac * L, tc_horizon_max_days)``,
  oscillation count clamps denominator at ``max(tc - t2, tc_denom_floor_days)``,
  and persistence gating uses pure rolling counts without smoothing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

import numba as nb
import numpy as np
from scipy.optimize import minimize

from src.analytics.models import (
    CriticalitySignalDetail,
    CriticalitySummaryReport,
    DataFreshnessWarning,
    LpplsScaleBreakdown,
    ResonanceStateLiteral,
)
from src.config.series_registry import CriticalityProfile, load_criticality_profiles
from src.storage.db import MacroFlowDB
from src.storage.models import (
    BsadfCriticalValueRecord,
    BsadfRegimeLiteral,
    CriticalitySignalRecord,
)

DEANCHOR_QQQ_REAL10Y_ID = "DEANCHOR:QQQ_VS_REAL10Y"
DEANCHOR_MIN_OBS = 120
US10Y_POLARITY_NOTE = (
    "Synthetic zero-coupon bond price view: B>0 (negative bubble) = runaway yield surge / "
    "bond selloff; B<0 (positive bubble) = flight-to-safety yield plunge."
)


# ---------------------------------------------------------------------------
# Numba-accelerated prefix-sum ADF / BSADF / Composite Wild Bootstrap kernels
# ---------------------------------------------------------------------------


@nb.njit(cache=True)
def _solve_spd_gaussian(mat: np.ndarray, rhs: np.ndarray, p: int) -> tuple[np.ndarray, bool]:
    """Solve p x p linear system via Gaussian elimination with partial pivoting."""
    aug = np.empty((p, p + 1), dtype=np.float64)
    for i in range(p):
        for j in range(p):
            aug[i, j] = mat[i, j]
        aug[i, p] = rhs[i]

    for col in range(p):
        pivot_row = col
        max_abs = abs(aug[col, col])
        for row in range(col + 1, p):
            val = abs(aug[row, col])
            if val > max_abs:
                max_abs = val
                pivot_row = row
        if max_abs < 1e-14:
            return np.zeros(p, dtype=np.float64), False
        if pivot_row != col:
            for j in range(col, p + 1):
                tmp = aug[col, j]
                aug[col, j] = aug[pivot_row, j]
                aug[pivot_row, j] = tmp
        pivot = aug[col, col]
        for row in range(col + 1, p):
            factor = aug[row, col] / pivot
            for j in range(col, p + 1):
                aug[row, j] -= factor * aug[col, j]

    sol = np.zeros(p, dtype=np.float64)
    for i in range(p - 1, -1, -1):
        s = aug[i, p]
        for j in range(i + 1, p):
            s -= aug[i, j] * sol[j]
        sol[i] = s / aug[i, i]
    return sol, True


@nb.njit(cache=True)
def _build_adf_prefix_sums(
    y: np.ndarray,
    lag_k: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build prefix sums for ADF regression: dy_t = a + g*y_{t-1} + sum phi_j*dy_{t-j} + e_t.

    Row index ``r`` (0-based) corresponds to original index ``t = r + lag_k + 1``.
    """
    n_total = y.shape[0]
    n_rows = n_total - lag_k - 1
    p = lag_k + 2

    y_c = np.empty(n_total, dtype=np.float64)
    y0 = y[0]
    for i in range(n_total):
        y_c[i] = y[i] - y0

    dy = np.empty(n_total - 1, dtype=np.float64)
    for i in range(n_total - 1):
        dy[i] = y_c[i + 1] - y_c[i]

    p_zz = np.zeros((n_rows + 1, p, p), dtype=np.float64)
    p_zy = np.zeros((n_rows + 1, p), dtype=np.float64)
    p_yy = np.zeros(n_rows + 1, dtype=np.float64)
    z = np.empty(p, dtype=np.float64)

    for r in range(n_rows):
        t = r + lag_k + 1
        dep = dy[t - 1]
        z[0] = 1.0
        z[1] = y_c[t - 1]
        for j in range(lag_k):
            z[2 + j] = dy[t - 2 - j]

        for a in range(p):
            p_zy[r + 1, a] = p_zy[r, a] + z[a] * dep
            for b in range(p):
                p_zz[r + 1, a, b] = p_zz[r, a, b] + z[a] * z[b]
        p_yy[r + 1] = p_yy[r] + dep * dep

    return p_zz, p_zy, p_yy


@nb.njit(cache=True)
def _adf_tstat_from_prefix(
    p_zz: np.ndarray,
    p_zy: np.ndarray,
    p_yy: np.ndarray,
    row_start: int,
    row_end: int,
    p: int,
) -> float:
    """Compute ADF t-statistic on gamma (coeff of y_{t-1}) for rows [row_start, row_end)."""
    n_obs = row_end - row_start
    if n_obs <= p + 2:
        return -1e9

    zz = np.empty((p, p), dtype=np.float64)
    zy = np.empty(p, dtype=np.float64)
    for a in range(p):
        zy[a] = p_zy[row_end, a] - p_zy[row_start, a]
        for b in range(p):
            zz[a, b] = p_zz[row_end, a, b] - p_zz[row_start, a, b]
    yy = p_yy[row_end] - p_yy[row_start]

    beta, ok = _solve_spd_gaussian(zz, zy, p)
    if not ok:
        return -1e9

    dot_b_zy = 0.0
    for a in range(p):
        dot_b_zy += beta[a] * zy[a]
    rss = yy - dot_b_zy
    if rss <= 1e-18:
        return -1e9

    e1 = np.zeros(p, dtype=np.float64)
    e1[1] = 1.0
    col1, ok_inv = _solve_spd_gaussian(zz, e1, p)
    if not ok_inv or col1[1] <= 1e-18:
        return -1e9

    s2 = rss / float(n_obs - p)
    se_gamma = math.sqrt(s2 * col1[1])
    if se_gamma <= 1e-15:
        return -1e9
    return beta[1] / se_gamma


@nb.njit(cache=True)
def _bsadf_at_end_from_prefix(
    p_zz: np.ndarray,
    p_zy: np.ndarray,
    p_yy: np.ndarray,
    end_idx: int,
    min_win_rows: int,
    lag_k: int,
) -> float:
    """Compute BSADF statistic at right endpoint ``end_idx`` (0-based in y)."""
    row_end = end_idx - lag_k
    p = lag_k + 2
    if row_end < min_win_rows:
        return -1e9
    max_stat = -1e9
    max_start = row_end - min_win_rows
    for r1 in range(0, max_start + 1):
        stat = _adf_tstat_from_prefix(p_zz, p_zy, p_yy, r1, row_end, p)
        if stat > max_stat:
            max_stat = stat
    return max_stat


@nb.njit(cache=True)
def _gsadf_from_prefix(
    p_zz: np.ndarray,
    p_zy: np.ndarray,
    p_yy: np.ndarray,
    min_win_rows: int,
    lag_k: int,
    n_total: int,
) -> float:
    """Offline GSADF supremum over all valid (r1, r2) subwindows."""
    max_stat = -1e9
    start_end = min_win_rows + lag_k
    for end_idx in range(start_end, n_total):
        bstat = _bsadf_at_end_from_prefix(p_zz, p_zy, p_yy, end_idx, min_win_rows, lag_k)
        if bstat > max_stat:
            max_stat = bstat
    return max_stat


@nb.njit(cache=True, parallel=True)
def _composite_wild_bootstrap_numba(
    phi: np.ndarray,
    resid: np.ndarray,
    rademacher_mat: np.ndarray,
    min_win_rows: int,
    sw_len: int,
    lag_k: int,
) -> np.ndarray:
    """Phillips & Shi (2020) composite Wild Bootstrap with FIXED lag ``lag_k``."""
    n_boot = rademacher_mat.shape[0]
    t_b = rademacher_mat.shape[1]
    n_resid = resid.shape[0]
    p = lag_k + 2
    sup_stats = np.empty(n_boot, dtype=np.float64)

    for b in nb.prange(n_boot):
        y_star = np.zeros(t_b, dtype=np.float64)
        dy_star = np.zeros(t_b, dtype=np.float64)
        for t in range(1, t_b):
            eps = resid[(t - 1) % n_resid] * rademacher_mat[b, t]
            ar_part = 0.0
            for j in range(lag_k):
                if t - 1 - j >= 1:
                    ar_part += phi[j] * dy_star[t - 1 - j]
            dy_t = ar_part + eps
            dy_star[t] = dy_t
            y_star[t] = y_star[t - 1] + dy_t

        p_zz, p_zy, p_yy = _build_adf_prefix_sums(y_star, lag_k)
        max_b = -1e9
        for end_idx in range(sw_len - 1, t_b):
            val = _bsadf_at_end_from_prefix(p_zz, p_zy, p_yy, end_idx, min_win_rows, lag_k)
            if val > max_b:
                max_b = val
        # Ensure we use p in case lag_k == 0 optimizer hints
        if p < 2:
            max_b = -1e9
        sup_stats[b] = max_b

    return sup_stats


# ---------------------------------------------------------------------------
# Input transformation & lag selection helpers
# ---------------------------------------------------------------------------


def transform_series_for_criticality(
    values: np.ndarray,
    profile: CriticalityProfile,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(lppls_series, bsadf_series)`` according to asset preprocessing rules.

    - ``QQQ`` / ``GOLD`` / ``BTC``: ``log_price`` for both LPPLS and BSADF.
    - ``US10Y``: ``ln(par) - duration * (y_pct / 100)`` for LPPLS (NEVER ``ln(y_t)``),
      raw yield level ``y_pct`` for BSADF.
    """
    arr = np.asarray(values, dtype=np.float64)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ValueError(f"Series {profile.series_id} contains empty or non-finite values")

    prep = profile.preprocessing
    if prep.lppls_transform == "synthetic_zero_coupon_log_price":
        duration = prep.lppls_duration_years if prep.lppls_duration_years is not None else 10.0
        par = prep.lppls_par_value if prep.lppls_par_value is not None else 100.0
        y_decimal = arr / 100.0
        lppls_y = np.log(par) - duration * y_decimal
    else:
        if np.any(arr <= 0.0):
            raise ValueError(f"log_price transform requires strictly positive values for {profile.series_id}")
        lppls_y = np.log(arr)

    if prep.bsadf_transform == "yield_level":
        bsadf_y = arr.copy()
    else:
        if np.any(arr <= 0.0):
            raise ValueError(f"log_price BSADF transform requires positive values for {profile.series_id}")
        bsadf_y = np.log(arr)

    return lppls_y, bsadf_y


def compute_r0(window_size: int, r0_floor: float | None = None) -> float:
    """Compute PSY minimum window fraction ``r0 = 0.01 + 1.8 / sqrt(T)`` with optional floor."""
    if window_size < 20:
        raise ValueError(f"window_size must be >= 20, got {window_size}")
    r0 = 0.01 + 1.8 / math.sqrt(float(window_size))
    if r0_floor is not None:
        r0 = max(r0, float(r0_floor))
    return min(r0, 0.85)


def select_adf_lag_bic(y: np.ndarray, max_lag: int) -> int:
    """Select ADF lag order k in [0, max_lag] minimizing BIC on a common sample."""
    arr = np.asarray(y, dtype=np.float64)
    n_total = arr.shape[0]
    if n_total <= max_lag + 10:
        return 0
    y_c = arr - arr[0]
    dy = np.diff(y_c)
    t_start = max_lag + 1
    n_obs = n_total - t_start
    dep = dy[t_start - 1 :]

    best_k = 0
    best_bic = float("inf")
    for k in range(max_lag + 1):
        cols = [np.ones(n_obs, dtype=np.float64), y_c[t_start - 1 : n_total - 1]]
        for j in range(1, k + 1):
            cols.append(dy[t_start - 1 - j : n_total - 1 - j])
        x = np.column_stack(cols)
        beta, _, _, _ = np.linalg.lstsq(x, dep, rcond=None)
        resid = dep - x @ beta
        rss = max(float(np.dot(resid, resid)), 1e-18)
        n_params = k + 2
        bic = n_obs * math.log(rss / n_obs) + n_params * math.log(n_obs)
        if bic < best_bic:
            best_bic = bic
            best_k = k
    return best_k


def _resolve_adf_lag(y: np.ndarray, profile: CriticalityProfile, fixed_lag_override: int | None = None) -> int:
    method = profile.bsadf.adf_lag_method.strip().upper()
    if method == "AIC" or not profile.bsadf.forbid_aic:
        raise ValueError("AIC lag selection is strictly forbidden by AGENTS.md; use fixed or BIC.")
    if fixed_lag_override is not None:
        return int(fixed_lag_override)
    if method == "FIXED":
        return int(profile.bsadf.adf_lag_fixed or 0)
    if method == "BIC":
        return select_adf_lag_bic(y, profile.bsadf.adf_lag_max)
    raise ValueError(f"Unsupported adf_lag_method: {profile.bsadf.adf_lag_method!r}")


def _fit_h0_ar_diffs(y: np.ndarray, lag_k: int) -> tuple[np.ndarray, np.ndarray]:
    """Fit restricted unit-root H0 model: Δy_t = sum_{j=1}^k phi_j Δy_{t-j} + e_t."""
    dy = np.diff(np.asarray(y, dtype=np.float64))
    if lag_k <= 0 or dy.shape[0] <= lag_k + 5:
        return np.zeros(max(lag_k, 1), dtype=np.float64), dy - np.mean(dy)
    dep = dy[lag_k:]
    cols = [dy[lag_k - j : dy.shape[0] - j] for j in range(1, lag_k + 1)]
    x = np.column_stack(cols)
    phi, _, _, _ = np.linalg.lstsq(x, dep, rcond=None)
    resid = dep - x @ phi
    return phi.astype(np.float64), resid.astype(np.float64)


# ---------------------------------------------------------------------------
# Public BSADF, Offline GSADF, and Weekly Wild Bootstrap API
# ---------------------------------------------------------------------------


def compute_bsadf_stat(
    y: np.ndarray,
    profile: CriticalityProfile,
    fixed_lag_override: int | None = None,
) -> tuple[float, float, int]:
    """Compute real-time right-endpoint BSADF statistic on trailing window ``T``."""
    arr = np.asarray(y, dtype=np.float64)
    w_len = min(arr.shape[0], profile.bsadf.window_size_T)
    y_win = arr[-w_len:]
    r0 = compute_r0(w_len, profile.bsadf.r0_floor)
    lag_k = _resolve_adf_lag(y_win, profile, fixed_lag_override=fixed_lag_override)
    min_win_rows = max(int(math.floor(r0 * w_len)), lag_k + 12)
    if w_len - lag_k - 1 < min_win_rows:
        raise ValueError(
            f"Series too short ({w_len}) for BSADF with r0={r0:.3f}, lag_k={lag_k}"
        )
    p_zz, p_zy, p_yy = _build_adf_prefix_sums(y_win, lag_k)
    stat = float(_bsadf_at_end_from_prefix(p_zz, p_zy, p_yy, w_len - 1, min_win_rows, lag_k))
    return stat, r0, lag_k


def compute_gsadf_offline(
    y: np.ndarray,
    profile: CriticalityProfile,
) -> float:
    """Offline historical-review-only GSADF supremum statistic.

    Strictly forbidden for live daily signal triggers.
    """
    arr = np.asarray(y, dtype=np.float64)
    w_len = min(arr.shape[0], profile.bsadf.window_size_T)
    y_win = arr[-w_len:]
    r0 = compute_r0(w_len, profile.bsadf.r0_floor)
    lag_k = _resolve_adf_lag(y_win, profile)
    min_win_rows = max(int(math.floor(r0 * w_len)), lag_k + 12)
    p_zz, p_zy, p_yy = _build_adf_prefix_sums(y_win, lag_k)
    return float(_gsadf_from_prefix(p_zz, p_zy, p_yy, min_win_rows, lag_k, w_len))


def run_wild_bootstrap_calibration(
    y: np.ndarray,
    profile: CriticalityProfile,
    as_of_date: date,
    *,
    seed: int = 42,
    series_id_override: str | None = None,
    bootstrap_B_override: int | None = None,
    bootstrap_Sb_override: int | None = None,
) -> BsadfCriticalValueRecord:
    """Run offline Phillips & Shi (2020) composite Wild Bootstrap calibration.

    For BIC assets (BTC), lag order ``k_hat`` is selected ONCE on the observed
    sample and held fixed across all ``B`` bootstrap replications so runtime
    remains bounded.
    """
    arr = np.asarray(y, dtype=np.float64)
    w_len = min(arr.shape[0], profile.bsadf.window_size_T)
    y_win = arr[-w_len:]
    r0 = compute_r0(w_len, profile.bsadf.r0_floor)
    lag_k = _resolve_adf_lag(y_win, profile)
    min_win_rows = max(int(math.floor(r0 * w_len)), lag_k + 12)

    n_boot = int(bootstrap_B_override if bootstrap_B_override is not None else profile.bsadf.bootstrap_B)
    sb_target = int(bootstrap_Sb_override if bootstrap_Sb_override is not None else profile.bsadf.bootstrap_Sb)
    if w_len < min_win_rows + lag_k + 5:
        raise ValueError(f"Insufficient sample length ({w_len}) for Wild Bootstrap calibration")
    # Phillips & Shi (2020) Algorithm 1 composite window: sw_len = min_win_rows + lag_k + 1
    sw_len = min_win_rows + lag_k + 1
    t_b = min(w_len, sw_len + sb_target)
    if t_b <= sw_len:
        sw_len = max(min_win_rows + lag_k + 1, t_b - 1)

    phi, resid = _fit_h0_ar_diffs(y_win, lag_k)
    if resid.size == 0 or float(np.std(resid)) == 0.0:
        raise ValueError("Zero-variance residuals cannot run Wild Bootstrap calibration")

    rng = np.random.default_rng(seed)
    rademacher = rng.choice(np.array([-1.0, 1.0], dtype=np.float64), size=(n_boot, t_b))
    sup_stats = _composite_wild_bootstrap_numba(
        phi=phi,
        resid=resid,
        rademacher_mat=rademacher,
        min_win_rows=min_win_rows,
        sw_len=sw_len,
        lag_k=lag_k,
    )
    finite_stats = sup_stats[np.isfinite(sup_stats) & (sup_stats > -1e8)]
    if finite_stats.size < max(10, n_boot // 2):
        raise ValueError(f"Too few finite Wild Bootstrap draws ({finite_stats.size}/{n_boot})")

    q90, q95, q99 = np.quantile(finite_stats, [0.90, 0.95, 0.99])
    return BsadfCriticalValueRecord(
        series_id=series_id_override or profile.series_id,
        as_of_date=as_of_date,
        window_size=w_len,
        r0=r0,
        bootstrap_replications=n_boot,
        cv_90=float(q90),
        cv_95=float(q95),
        cv_99=float(q99),
    )


# ---------------------------------------------------------------------------
# Filimonov & Sornette (2013) Reduced-Dimension LPPLS
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LpplsWindowFit:
    """Result of fitting reduced-dimension LPPLS on a single [t1, t2] window."""

    window_len: int
    tc_offset: float
    m: float
    omega: float
    a: float
    b: float
    c1: float
    c2: float
    damping_d: float
    oscillation_o: float
    rel_amplitude: float
    rmse_rel: float
    is_valid: bool
    reject_reason: str | None = None


@dataclass(frozen=True)
class LpplsScanResult:
    """Aggregated multi-window DS LPPLS confidence scan at endpoint t2."""

    pos_ci: float | None
    neg_ci: float | None
    tc_median_days: float | None
    tc_iqr_days: tuple[float, float] | None
    valid_windows_count: int
    total_windows_count: int
    pos_valid_count: int
    pos_total_count: int
    neg_valid_count: int
    neg_total_count: int
    pos_scale_breakdown: LpplsScaleBreakdown
    neg_scale_breakdown: LpplsScaleBreakdown
    warnings: list[DataFreshnessWarning]


def _lppls_metrics_from_params(
    y: np.ndarray,
    t: np.ndarray,
    tc: float,
    m: float,
    omega: float,
    a: float,
    b: float,
    c1: float,
    c2: float,
    tc_denom_floor_days: int,
) -> tuple[float, float, float, float]:
    """Compute (damping_D, oscillation_O, rel_amplitude, rmse_rel)."""
    t1 = float(t[0])
    t2 = float(t[-1])
    tau = np.maximum(tc - t, 1e-9)
    tau_m = np.power(tau, m)
    log_tau = np.log(tau)
    y_hat = a + b * tau_m + c1 * tau_m * np.cos(omega * log_tau) + c2 * tau_m * np.sin(omega * log_tau)

    c_amp = math.hypot(c1, c2)
    abs_b = abs(b)
    damping_d = (m * abs_b) / (omega * c_amp) if (omega > 0.0 and c_amp > 1e-12) else float("inf")
    denom = max(tc - t2, float(tc_denom_floor_days))
    numer = max(tc - t1, denom + 1e-9)
    oscillation_o = (omega / (2.0 * math.pi)) * math.log(numer / denom)
    rel_amplitude = (c_amp / abs_b) if abs_b > 1e-12 else 0.0

    diff = np.clip(y_hat - y, -10.0, 10.0)
    rel_err = np.expm1(diff)
    rmse_rel = float(math.sqrt(float(np.mean(rel_err * rel_err))))
    return damping_d, oscillation_o, rel_amplitude, rmse_rel


def _validate_lppls_physics(
    *,
    tc_offset: float,
    tc_horizon: float,
    m: float,
    omega: float,
    b: float,
    damping_d: float,
    oscillation_o: float,
    rel_amplitude: float,
    rmse_rel: float,
    profile: CriticalityProfile,
    expected_sign: Literal[-1, 1] | None = None,
) -> str | None:
    cfg = profile.lppls
    if not (cfg.m_range[0] <= m <= cfg.m_range[1]):
        return "M_OUT_OF_RANGE"
    if not (cfg.omega_range[0] <= omega <= cfg.omega_range[1]):
        return "OMEGA_OUT_OF_RANGE"
    if not (0.0 < tc_offset <= tc_horizon + 1e-9):
        return "TC_OUT_OF_HORIZON"
    if expected_sign is not None:
        if expected_sign < 0 and b >= 0.0:
            return "WRONG_SIGN_FOR_POS_BUBBLE"
        if expected_sign > 0 and b <= 0.0:
            return "WRONG_SIGN_FOR_NEG_BUBBLE"
    elif b == 0.0:
        return "ZERO_B"
    if rel_amplitude < cfg.min_rel_amplitude:
        return "REL_AMPLITUDE_TOO_SMALL"
    if damping_d < cfg.min_damping_D:
        return "DAMPING_TOO_LOW"
    if oscillation_o < cfg.min_oscillation_O:
        return "OSCILLATION_TOO_LOW"
    if not math.isfinite(rmse_rel) or rmse_rel > cfg.max_rel_err:
        return "RMSE_REL_EXCEEDED"
    return None


def _solve_lppls_linear(
    y: np.ndarray,
    t: np.ndarray,
    tc: float,
    m: float,
    omega: float,
) -> tuple[float, float, float, float, float] | None:
    """Closed-form OLS for (A, B, C1, C2) given (tc, m, omega)."""
    tau = tc - t
    if np.any(tau <= 0.0):
        return None
    tau_m = np.power(tau, m)
    w_log = omega * np.log(tau)
    x = np.column_stack(
        [
            np.ones_like(tau_m),
            tau_m,
            tau_m * np.cos(w_log),
            tau_m * np.sin(w_log),
        ]
    )
    gram = x.T @ x
    if not np.all(np.isfinite(gram)):
        return None
    cond = np.linalg.cond(gram)
    if not math.isfinite(cond) or cond > 1e12:
        return None
    rhs = x.T @ y
    try:
        beta = np.linalg.solve(gram, rhs)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(beta)):
        return None
    resid = y - x @ beta
    sse = float(np.dot(resid, resid))
    return float(beta[0]), float(beta[1]), float(beta[2]), float(beta[3]), sse


def compute_tc_horizon(window_len: int, profile: CriticalityProfile) -> float:
    """Strict singularity cap: ``min(tc_horizon_frac * L, tc_horizon_max_days)``."""
    return min(
        profile.lppls.tc_horizon_frac * float(window_len),
        float(profile.lppls.tc_horizon_max_days),
    )


def fit_lppls_window(
    t: np.ndarray,
    y: np.ndarray,
    profile: CriticalityProfile,
    expected_sign: Literal[-1, 1] | None = None,
) -> LpplsWindowFit:
    """Fit Filimonov & Sornette (2013) reduced-dimension LPPLS on a single window."""
    t_arr = np.asarray(t, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    t2 = float(t_arr[-1])
    window_len = int(round(t2 - float(t_arr[0])))
    tc_horizon = compute_tc_horizon(window_len, profile)
    if tc_horizon < 1.0:
        return LpplsWindowFit(
            window_len=window_len,
            tc_offset=0.0,
            m=0.0,
            omega=0.0,
            a=0.0,
            b=0.0,
            c1=0.0,
            c2=0.0,
            damping_d=0.0,
            oscillation_o=0.0,
            rel_amplitude=0.0,
            rmse_rel=float("inf"),
            is_valid=False,
            reject_reason="TC_HORIZON_TOO_SHORT",
        )

    m_lo, m_hi = profile.lppls.m_range
    w_lo, w_hi = profile.lppls.omega_range
    tc_min = 1.0
    tc_max = max(tc_min + 1e-6, tc_horizon)

    tc_grid = np.linspace(tc_min, tc_max, 7)
    m_grid = np.linspace(m_lo + 0.02, m_hi - 0.02, 5)
    w_grid = np.linspace(w_lo + 0.1, w_hi - 0.1, 6)

    # Pre-check grid using expected sign preference
    candidates: list[tuple[float, float, float, float]] = []
    fallback_candidates: list[tuple[float, float, float, float]] = []
    for tc_off in tc_grid:
        tc_val = t2 + float(tc_off)
        tau = tc_val - t_arr
        log_tau = np.log(tau)
        for m_val in m_grid:
            tau_m = np.power(tau, float(m_val))
            for w_val in w_grid:
                w_log = float(w_val) * log_tau
                x = np.column_stack(
                    [
                        np.ones_like(tau_m),
                        tau_m,
                        tau_m * np.cos(w_log),
                        tau_m * np.sin(w_log),
                    ]
                )
                gram = x.T @ x
                if not np.all(np.isfinite(gram)):
                    continue
                try:
                    beta = np.linalg.solve(gram, x.T @ y_arr)
                except np.linalg.LinAlgError:
                    continue
                if not np.all(np.isfinite(beta)):
                    continue
                sse = float(np.sum((y_arr - x @ beta) ** 2))
                b_coeff = float(beta[1])
                fallback_candidates.append((sse, float(tc_off), float(m_val), float(w_val)))
                if expected_sign is None or (expected_sign < 0 and b_coeff < 0.0) or (expected_sign > 0 and b_coeff > 0.0):
                    candidates.append((sse, float(tc_off), float(m_val), float(w_val)))

    seed_pool = sorted(candidates, key=lambda c: c[0])[:2]
    if not seed_pool:
        seed_pool = sorted(fallback_candidates, key=lambda c: c[0])[:2]

    bounds = [(tc_min, tc_max), (m_lo, m_hi), (w_lo, w_hi)]

    def _obj(params: np.ndarray) -> float:
        tc_off_p, m_p, w_p = float(params[0]), float(params[1]), float(params[2])
        solved = _solve_lppls_linear(y_arr, t_arr, t2 + tc_off_p, m_p, w_p)
        if solved is None:
            return 1e12
        _, b_p, _, _, sse_p = solved
        if expected_sign is not None:
            if (expected_sign < 0 and b_p >= 0.0) or (expected_sign > 0 and b_p <= 0.0):
                return 1e9 + sse_p
        return sse_p

    best_valid: LpplsWindowFit | None = None
    best_any: LpplsWindowFit | None = None
    best_any_rmse = float("inf")

    for _, tc0, m0, w0 in seed_pool:
        res = minimize(
            _obj,
            x0=np.array([tc0, m0, w0], dtype=np.float64),
            method="L-BFGS-B",
            bounds=bounds,
            options={"maxiter": 60, "ftol": 1e-10},
        )
        tc_opt = float(np.clip(res.x[0], tc_min, tc_max))
        m_opt = float(np.clip(res.x[1], m_lo, m_hi))
        w_opt = float(np.clip(res.x[2], w_lo, w_hi))
        solved = _solve_lppls_linear(y_arr, t_arr, t2 + tc_opt, m_opt, w_opt)
        if solved is None:
            continue
        a_opt, b_opt, c1_opt, c2_opt, _ = solved
        d_val, o_val, amp_val, rmse_val = _lppls_metrics_from_params(
            y_arr,
            t_arr,
            t2 + tc_opt,
            m_opt,
            w_opt,
            a_opt,
            b_opt,
            c1_opt,
            c2_opt,
            profile.lppls.tc_denom_floor_days,
        )
        reject = _validate_lppls_physics(
            tc_offset=tc_opt,
            tc_horizon=tc_horizon,
            m=m_opt,
            omega=w_opt,
            b=b_opt,
            damping_d=d_val,
            oscillation_o=o_val,
            rel_amplitude=amp_val,
            rmse_rel=rmse_val,
            profile=profile,
            expected_sign=expected_sign,
        )
        fit = LpplsWindowFit(
            window_len=window_len,
            tc_offset=tc_opt,
            m=m_opt,
            omega=w_opt,
            a=a_opt,
            b=b_opt,
            c1=c1_opt,
            c2=c2_opt,
            damping_d=d_val,
            oscillation_o=o_val,
            rel_amplitude=amp_val,
            rmse_rel=rmse_val,
            is_valid=(reject is None),
            reject_reason=reject,
        )
        if fit.is_valid and (best_valid is None or fit.rmse_rel < best_valid.rmse_rel):
            best_valid = fit
        if fit.rmse_rel < best_any_rmse:
            best_any = fit
            best_any_rmse = fit.rmse_rel

    if best_valid is not None:
        return best_valid
    if best_any is not None:
        return best_any
    return LpplsWindowFit(
        window_len=window_len,
        tc_offset=0.0,
        m=0.0,
        omega=0.0,
        a=0.0,
        b=0.0,
        c1=0.0,
        c2=0.0,
        damping_d=0.0,
        oscillation_o=0.0,
        rel_amplitude=0.0,
        rmse_rel=float("inf"),
        is_valid=False,
        reject_reason="SOLVER_NO_CONVERGENCE",
    )


def _compute_scale_breakdown(
    fits: list[LpplsWindowFit],
    ci_warn: float,
) -> LpplsScaleBreakdown:
    """Split scanned windows into Short/Medium/Long tertiles for resonance gating."""
    if not fits:
        return LpplsScaleBreakdown()
    ordered = sorted(fits, key=lambda f: f.window_len)
    n = len(ordered)
    if n < 3:
        ci_all = sum(1 for f in ordered if f.is_valid) / n
        return LpplsScaleBreakdown(
            short_ci=ci_all,
            medium_ci=None,
            long_ci=None,
            resonance_state="LOCAL_CROWDING" if ci_all >= ci_warn else "NONE",
        )
    idx1 = max(1, n // 3)
    idx2 = max(idx1 + 1, (2 * n) // 3)
    short_g = ordered[:idx1]
    med_g = ordered[idx1:idx2]
    long_g = ordered[idx2:]

    short_ci = sum(1 for f in short_g if f.is_valid) / len(short_g)
    med_ci = sum(1 for f in med_g if f.is_valid) / len(med_g)
    long_ci = sum(1 for f in long_g if f.is_valid) / len(long_g)

    s_hit = short_ci >= ci_warn
    m_hit = med_ci >= ci_warn
    l_hit = long_ci >= ci_warn

    if (s_hit and m_hit) or (m_hit and l_hit):
        state: ResonanceStateLiteral = "CRITICAL_PHASE"
    elif s_hit and not m_hit and not l_hit:
        state = "LOCAL_CROWDING"
    else:
        state = "NONE"

    return LpplsScaleBreakdown(
        short_ci=short_ci,
        medium_ci=med_ci,
        long_ci=long_ci,
        resonance_state=state,
    )


def classify_multiscale_resonance(
    short_ci: float,
    medium_ci: float,
    long_ci: float,
    ci_warn: float,
) -> ResonanceStateLiteral:
    """Explicit helper evaluating AGENTS.md §4.1 multi-scale resonance rule."""
    s_hit = short_ci >= ci_warn
    m_hit = medium_ci >= ci_warn
    l_hit = long_ci >= ci_warn
    if (s_hit and m_hit) or (m_hit and l_hit):
        return "CRITICAL_PHASE"
    if s_hit and not m_hit and not l_hit:
        return "LOCAL_CROWDING"
    return "NONE"


def _scan_one_polarity(
    y: np.ndarray,
    profile: CriticalityProfile,
    window_bounds: tuple[int, int],
    expected_sign: Literal[-1, 1],
    label: str,
    warnings: list[DataFreshnessWarning],
) -> tuple[list[LpplsWindowFit], float | None]:
    max_avail = y.shape[0] - 1
    l_min, l_max_cfg = window_bounds
    step = profile.lppls.step_dt1
    if max_avail < l_min:
        warnings.append(
            DataFreshnessWarning(
                code=f"INSUFFICIENT_HISTORY_FOR_LPPLS_{label}",
                series_id=profile.series_id,
                severity="DEGRADED",
                message=(
                    f"Available history ({max_avail}) < LPPLS {label} min window ({l_min}); "
                    "scan skipped gracefully."
                ),
            )
        )
        return [], None

    l_max = l_max_cfg
    if max_avail < l_max_cfg:
        l_max = max_avail
        warnings.append(
            DataFreshnessWarning(
                code=f"LPPLS_WINDOW_TRUNCATED_{label}",
                series_id=profile.series_id,
                severity="INFO",
                message=(
                    f"LPPLS {label} max window truncated from {l_max_cfg} to available {l_max}."
                ),
            )
        )

    fits: list[LpplsWindowFit] = []
    n_tot = y.shape[0]
    for win_len in range(l_min, l_max + 1, step):
        y_win = y[n_tot - win_len - 1 :]
        t_win = np.arange(win_len + 1, dtype=np.float64)
        fits.append(fit_lppls_window(t_win, y_win, profile, expected_sign=expected_sign))

    if not fits:
        return [], None
    ci = sum(1 for f in fits if f.is_valid) / len(fits)
    return fits, float(ci)


def scan_lppls_confidence(
    y: np.ndarray,
    profile: CriticalityProfile,
) -> LpplsScanResult:
    """Scan positive (B<0) and negative (B>0) multi-window DS LPPLS confidence indicators."""
    arr = np.asarray(y, dtype=np.float64)
    warnings: list[DataFreshnessWarning] = []

    pos_fits, pos_ci = _scan_one_polarity(
        arr, profile, profile.lppls.pos_bubble_window, -1, "POS", warnings
    )
    neg_fits, neg_ci = _scan_one_polarity(
        arr, profile, profile.lppls.neg_bubble_window, 1, "NEG", warnings
    )

    pos_valid = [f for f in pos_fits if f.is_valid]
    neg_valid = [f for f in neg_fits if f.is_valid]
    pos_breakdown = _compute_scale_breakdown(pos_fits, profile.lppls.ci_warn)
    neg_breakdown = _compute_scale_breakdown(neg_fits, profile.lppls.ci_warn)

    # tc distribution summarized strictly across qualifying windows (never single-window target)
    tc_source = pos_valid if pos_valid else neg_valid
    if tc_source:
        tc_vals = np.array([f.tc_offset for f in tc_source], dtype=np.float64)
        tc_median = float(np.median(tc_vals))
        q25, q75 = np.quantile(tc_vals, [0.25, 0.75])
        tc_iqr: tuple[float, float] | None = (float(q25), float(q75))
    else:
        tc_median = None
        tc_iqr = None

    valid_total = len(pos_valid) + len(neg_valid)
    scan_total = len(pos_fits) + len(neg_fits)
    return LpplsScanResult(
        pos_ci=pos_ci,
        neg_ci=neg_ci,
        tc_median_days=tc_median,
        tc_iqr_days=tc_iqr,
        valid_windows_count=valid_total,
        total_windows_count=scan_total,
        pos_valid_count=len(pos_valid),
        pos_total_count=len(pos_fits),
        neg_valid_count=len(neg_valid),
        neg_total_count=len(neg_fits),
        pos_scale_breakdown=pos_breakdown,
        neg_scale_breakdown=neg_breakdown,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Pure Counting Persistence Gating & Daily DuckDB Orchestration
# ---------------------------------------------------------------------------


def evaluate_lppls_persistence_count(
    history_cis: list[float | None],
    ci_warn: float,
    lookback: int = 5,
    min_hits: int = 3,
) -> tuple[int, bool]:
    """Pure rolling count confirmation gate (zero smoothing)."""
    recent = history_cis[-lookback:]
    hits = sum(1 for v in recent if v is not None and v >= ci_warn)
    return hits, hits >= min_hits


def _classify_bsadf_regime(
    bsadf_stat: float | None,
    cv_95: float | None,
    cv_99: float | None,
) -> BsadfRegimeLiteral:
    if bsadf_stat is None:
        return "NORMAL"
    if cv_99 is not None and bsadf_stat >= cv_99:
        return "EXPLOSIVE_99"
    if cv_95 is not None and bsadf_stat >= cv_95:
        return "EXPLOSIVE_95"
    return "NORMAL"


def _count_bsadf_persistence(
    regimes: list[BsadfRegimeLiteral],
    trigger_quantile: Literal[95, 99],
) -> int:
    """Count consecutive trailing observations meeting the required quantile trigger."""
    qualifying = {"EXPLOSIVE_99"} if trigger_quantile == 99 else {"EXPLOSIVE_95", "EXPLOSIVE_99"}
    count = 0
    for reg in reversed(regimes):
        if reg in qualifying:
            count += 1
        else:
            break
    return count


def evaluate_asset_criticality_daily(
    db: MacroFlowDB,
    asset_key: str,
    as_of_timestamp: datetime,
    *,
    persist: bool = True,
) -> CriticalitySignalDetail:
    """Daily PIT criticality evaluation for one asset (reads cached CV, never bootstraps)."""
    profiles = load_criticality_profiles()
    if asset_key not in profiles:
        raise ValueError(f"Unknown criticality asset key {asset_key!r}; expected {sorted(profiles)}")
    profile = profiles[asset_key]
    warnings: list[DataFreshnessWarning] = []
    degraded_reason: str | None = None

    rows = [r for r in db.query_pit(profile.series_id, as_of_timestamp) if r.value is not None]
    as_of_date = rows[-1].observation_date if rows else as_of_timestamp.date()
    yield_note = US10Y_POLARITY_NOTE if asset_key == "US10Y" else None

    if len(rows) < 25:
        warnings.append(
            DataFreshnessWarning(
                code="INSUFFICIENT_HISTORY_FOR_CRITICALITY",
                series_id=profile.series_id,
                severity="DEGRADED",
                message=f"Only {len(rows)} PIT observations available for {profile.series_id}.",
            )
        )
        return CriticalitySignalDetail(
            series_id=profile.series_id,
            asset_key=asset_key,
            track_type="ASSET_PRICE",
            as_of_date=as_of_date,
            transform_lppls=profile.preprocessing.lppls_transform,
            transform_bsadf=profile.preprocessing.bsadf_transform,
            yield_polarity_note=yield_note,
            degraded_reason="INSUFFICIENT_HISTORY",
            warnings=warnings,
        )

    values = np.array([float(r.value) for r in rows], dtype=np.float64)
    lppls_y, bsadf_y = transform_series_for_criticality(values, profile)

    # Read cached weekly Wild Bootstrap critical values (never run bootstrap inline!)
    cv_rec = db.query_latest_bsadf_cv(profile.series_id, as_of_date)
    bsadf_stat: float | None = None
    bsadf_r0: float | None = None
    bsadf_lag_k: int | None = None
    if cv_rec is None:
        degraded_reason = "MISSING_BSADF_CV_CACHE"
        warnings.append(
            DataFreshnessWarning(
                code="MISSING_BSADF_CV_CACHE",
                series_id=profile.series_id,
                severity="DEGRADED",
                message=(
                    f"No cached Wild Bootstrap critical values <= {as_of_date} for "
                    f"{profile.series_id}; run offline weekly calibration."
                ),
            )
        )
    try:
        bsadf_stat, bsadf_r0, bsadf_lag_k = compute_bsadf_stat(bsadf_y, profile)
    except ValueError as exc:
        degraded_reason = degraded_reason or "BSADF_COMPUTE_DEGRADED"
        warnings.append(
            DataFreshnessWarning(
                code="BSADF_COMPUTE_DEGRADED",
                series_id=profile.series_id,
                severity="DEGRADED",
                message=str(exc),
            )
        )

    bsadf_regime = (
        _classify_bsadf_regime(bsadf_stat, cv_rec.cv_95, cv_rec.cv_99)
        if cv_rec is not None
        else "NORMAL"
    )

    lppls_res = scan_lppls_confidence(lppls_y, profile)
    warnings.extend(lppls_res.warnings)

    # Pure counting persistence gate against prior stored history <= as_of_date
    lookback = max(profile.bsadf.min_persistence_days, 5)
    prior_history = [
        h
        for h in db.query_criticality_history(profile.series_id, as_of_date, lookback_rows=lookback + 1)
        if h.as_of_date < as_of_date
    ]
    pos_hist = [h.lppls_pos_ci for h in prior_history] + [lppls_res.pos_ci]
    neg_hist = [h.lppls_neg_ci for h in prior_history] + [lppls_res.neg_ci]
    reg_hist = [h.bsadf_regime for h in prior_history] + [bsadf_regime]

    pos_cnt, pos_persisted = evaluate_lppls_persistence_count(pos_hist, profile.lppls.ci_warn, 5, 3)
    neg_cnt, neg_persisted = evaluate_lppls_persistence_count(neg_hist, profile.lppls.ci_warn, 5, 3)
    lppls_alert_confirmed = pos_persisted and lppls_res.pos_scale_breakdown.resonance_state == "CRITICAL_PHASE"
    lppls_neg_alert_confirmed = (
        neg_persisted and lppls_res.neg_scale_breakdown.resonance_state == "CRITICAL_PHASE"
    )

    bsadf_persist_days = _count_bsadf_persistence(reg_hist, profile.bsadf.trigger_quantile)
    bsadf_alert_confirmed = bsadf_persist_days >= profile.bsadf.min_persistence_days

    if persist:
        db.upsert_criticality_signals(
            [
                CriticalitySignalRecord(
                    series_id=profile.series_id,
                    track_type="ASSET_PRICE",
                    as_of_date=as_of_date,
                    bsadf_stat=bsadf_stat,
                    bsadf_cv95=cv_rec.cv_95 if cv_rec is not None else None,
                    bsadf_cv99=cv_rec.cv_99 if cv_rec is not None else None,
                    bsadf_regime=bsadf_regime,
                    lppls_pos_ci=lppls_res.pos_ci,
                    lppls_neg_ci=lppls_res.neg_ci,
                    lppls_tc_median_days=lppls_res.tc_median_days,
                    lppls_tc_iqr_days=lppls_res.tc_iqr_days,
                    valid_windows_count=lppls_res.valid_windows_count,
                    total_windows_count=lppls_res.total_windows_count,
                )
            ]
        )

    return CriticalitySignalDetail(
        series_id=profile.series_id,
        asset_key=asset_key,
        track_type="ASSET_PRICE",
        as_of_date=as_of_date,
        transform_lppls=profile.preprocessing.lppls_transform,
        transform_bsadf=profile.preprocessing.bsadf_transform,
        yield_polarity_note=yield_note,
        bsadf_stat=bsadf_stat,
        bsadf_cv90=cv_rec.cv_90 if cv_rec is not None else None,
        bsadf_cv95=cv_rec.cv_95 if cv_rec is not None else None,
        bsadf_cv99=cv_rec.cv_99 if cv_rec is not None else None,
        bsadf_regime=bsadf_regime,
        bsadf_r0=bsadf_r0,
        bsadf_lag_k=bsadf_lag_k,
        lppls_pos_ci=lppls_res.pos_ci,
        lppls_neg_ci=lppls_res.neg_ci,
        lppls_tc_median_days=lppls_res.tc_median_days,
        lppls_tc_iqr_days=lppls_res.tc_iqr_days,
        valid_windows_count=lppls_res.valid_windows_count,
        total_windows_count=lppls_res.total_windows_count,
        pos_scale_breakdown=lppls_res.pos_scale_breakdown,
        neg_scale_breakdown=lppls_res.neg_scale_breakdown,
        ci_persistence_count_5d=pos_cnt,
        neg_ci_persistence_count_5d=neg_cnt,
        lppls_alert_confirmed=lppls_alert_confirmed,
        lppls_neg_alert_confirmed=lppls_neg_alert_confirmed,
        bsadf_persistence_days=bsadf_persist_days,
        bsadf_alert_confirmed=bsadf_alert_confirmed,
        degraded_reason=degraded_reason,
        warnings=warnings,
    )


def build_qqq_vs_real10y_residual_series(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
) -> tuple[list[date], np.ndarray]:
    """Compute strictly PIT OLS residual of ln(QQQ) regressed on implied real 10Y yield."""
    qqq_map = {
        r.observation_date: float(r.value)
        for r in db.query_pit("MKT:QQQ", as_of_timestamp)
        if r.value is not None and r.value > 0.0
    }
    dgs10_map = {
        r.observation_date: float(r.value)
        for r in db.query_pit("FRED:DGS10", as_of_timestamp)
        if r.value is not None
    }
    t10yie_map = {
        r.observation_date: float(r.value)
        for r in db.query_pit("FRED:T10YIE", as_of_timestamp)
        if r.value is not None
    }
    common = sorted(set(qqq_map.keys()) & set(dgs10_map.keys()) & set(t10yie_map.keys()))
    if len(common) < 20:
        return common, np.array([], dtype=np.float64)

    ln_qqq = np.log(np.array([qqq_map[d] for d in common], dtype=np.float64))
    real10 = np.array([dgs10_map[d] - t10yie_map[d] for d in common], dtype=np.float64)
    x = np.column_stack([np.ones_like(real10), real10])
    beta, _, _, _ = np.linalg.lstsq(x, ln_qqq, rcond=None)
    resid = ln_qqq - x @ beta
    return common, resid


def evaluate_macro_deanchor_track(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    *,
    persist: bool = True,
) -> list[CriticalitySignalDetail]:
    """Evaluate macro deanchor ratio track using independent ``DEANCHOR:`` series IDs."""
    warnings: list[DataFreshnessWarning] = []
    dates, resid = build_qqq_vs_real10y_residual_series(db, as_of_timestamp)
    as_of_date = dates[-1] if dates else as_of_timestamp.date()

    if resid.size < DEANCHOR_MIN_OBS:
        warnings.append(
            DataFreshnessWarning(
                code="DEANCHOR_INSUFFICIENT_HISTORY",
                series_id=DEANCHOR_QQQ_REAL10Y_ID,
                severity="INFO",
                message=(
                    f"Only {resid.size} aligned observations for {DEANCHOR_QQQ_REAL10Y_ID} "
                    f"(minimum: {DEANCHOR_MIN_OBS})."
                ),
            )
        )
        return [
            CriticalitySignalDetail(
                series_id=DEANCHOR_QQQ_REAL10Y_ID,
                asset_key="QQQ_VS_REAL10Y",
                track_type="MACRO_DEANCHOR_RATIO",
                as_of_date=as_of_date,
                transform_lppls=None,
                transform_bsadf="ols_residual_ln_qqq_on_real10y",
                degraded_reason="INSUFFICIENT_HISTORY",
                warnings=warnings,
            )
        ]

    profile = load_criticality_profiles()["QQQ"]
    cv_rec = db.query_latest_bsadf_cv(DEANCHOR_QQQ_REAL10Y_ID, as_of_date)
    bsadf_stat: float | None = None
    bsadf_r0: float | None = None
    bsadf_lag_k: int | None = None
    degraded_reason: str | None = None

    if cv_rec is None:
        degraded_reason = "MISSING_BSADF_CV_CACHE"
        warnings.append(
            DataFreshnessWarning(
                code="MISSING_BSADF_CV_CACHE",
                series_id=DEANCHOR_QQQ_REAL10Y_ID,
                severity="DEGRADED",
                message=f"No cached Wild Bootstrap critical values for {DEANCHOR_QQQ_REAL10Y_ID}.",
            )
        )
    try:
        bsadf_stat, bsadf_r0, bsadf_lag_k = compute_bsadf_stat(resid, profile)
    except ValueError as exc:
        degraded_reason = degraded_reason or "BSADF_COMPUTE_DEGRADED"
        warnings.append(
            DataFreshnessWarning(
                code="BSADF_COMPUTE_DEGRADED",
                series_id=DEANCHOR_QQQ_REAL10Y_ID,
                severity="DEGRADED",
                message=str(exc),
            )
        )

    bsadf_regime = (
        _classify_bsadf_regime(bsadf_stat, cv_rec.cv_95, cv_rec.cv_99)
        if cv_rec is not None
        else "NORMAL"
    )
    if persist:
        db.upsert_criticality_signals(
            [
                CriticalitySignalRecord(
                    series_id=DEANCHOR_QQQ_REAL10Y_ID,
                    track_type="MACRO_DEANCHOR_RATIO",
                    as_of_date=as_of_date,
                    bsadf_stat=bsadf_stat,
                    bsadf_cv95=cv_rec.cv_95 if cv_rec is not None else None,
                    bsadf_cv99=cv_rec.cv_99 if cv_rec is not None else None,
                    bsadf_regime=bsadf_regime,
                    lppls_pos_ci=None,
                    lppls_neg_ci=None,
                    lppls_tc_median_days=None,
                    lppls_tc_iqr_days=None,
                    valid_windows_count=0,
                    total_windows_count=0,
                )
            ]
        )

    return [
        CriticalitySignalDetail(
            series_id=DEANCHOR_QQQ_REAL10Y_ID,
            asset_key="QQQ_VS_REAL10Y",
            track_type="MACRO_DEANCHOR_RATIO",
            as_of_date=as_of_date,
            transform_lppls=None,
            transform_bsadf="ols_residual_ln_qqq_on_real10y",
            bsadf_stat=bsadf_stat,
            bsadf_cv90=cv_rec.cv_90 if cv_rec is not None else None,
            bsadf_cv95=cv_rec.cv_95 if cv_rec is not None else None,
            bsadf_cv99=cv_rec.cv_99 if cv_rec is not None else None,
            bsadf_regime=bsadf_regime,
            bsadf_r0=bsadf_r0,
            bsadf_lag_k=bsadf_lag_k,
            degraded_reason=degraded_reason,
            warnings=warnings,
        )
    ]


def evaluate_criticality_suite(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    assets: tuple[str, ...] = ("QQQ", "GOLD", "US10Y", "BTC"),
    *,
    persist: bool = True,
) -> CriticalitySummaryReport:
    """Evaluate all configured ASSET_PRICE tracks plus MACRO_DEANCHOR_RATIO track."""
    asset_details: dict[str, CriticalitySignalDetail] = {}
    all_warnings: list[DataFreshnessWarning] = []
    for key in assets:
        detail = evaluate_asset_criticality_daily(db, key, as_of_timestamp, persist=persist)
        asset_details[key] = detail
        all_warnings.extend(detail.warnings)

    deanchor_details = evaluate_macro_deanchor_track(db, as_of_timestamp, persist=persist)
    deanchor_map = {d.asset_key: d for d in deanchor_details}
    for d in deanchor_details:
        all_warnings.extend(d.warnings)

    return CriticalitySummaryReport(
        as_of_timestamp=as_of_timestamp,
        assets=asset_details,
        macro_deanchor=deanchor_map,
        warnings=all_warnings,
    )
