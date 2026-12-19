"""Broad USD, CME/ClarusFT synthetic cross-currency basis, and triple-selloff diagnostics."""

from __future__ import annotations

from datetime import datetime

from src.analytics.models import (
    CrossCurrencyBasisResult,
    DataFreshnessWarning,
    FxOffshoreReport,
    TripleSelloffDiagnostic,
    TripleSelloffTagLiteral,
)
from src.ingestion.adapters.futures_provider import FuturesQuoteProvider, MockFuturesProvider
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord

BASIS_STABLE_ABS_BPS = 15.0


def compute_cross_currency_basis(
    sofr_price: float,
    estr_price: float,
    fx_near: float,
    fx_far: float,
    days: int = 91,
    *,
    quote_source: str = "DIRECT",
    is_mock: bool = False,
) -> CrossCurrencyBasisResult:
    """Compute synthetic EUR/USD cross-currency basis using the CME/ClarusFT formula.

    .. math::
        r_{\\text{USD}} = (100 - P_{\\text{SOFR}}) / 100
        r_{\\text{EUR}} = (100 - P_{\\text{ESTR}}) / 100
        r^{\\text{implied}}_{\\text{EUR}} =
            \\left[\\frac{F_1}{F_2}\\left(1 + r_{\\text{USD}}\\cdot\\frac{d}{360}\\right) - 1\\right]
            \\cdot \\frac{360}{d}
        \\text{Basis (bps)} = (r^{\\text{implied}}_{\\text{EUR}} - r_{\\text{EUR}}) \\times 10{,}000
    """
    if days <= 0:
        raise ValueError(f"days must be positive, got {days}")
    if fx_near <= 0.0 or fx_far <= 0.0:
        raise ValueError("FX futures prices must be strictly positive")

    r_usd = (100.0 - sofr_price) / 100.0
    r_eur = (100.0 - estr_price) / 100.0
    implied_eur_rate = ((fx_near / fx_far) * (1.0 + r_usd * (days / 360.0)) - 1.0) * (360.0 / days)
    basis_bps = (implied_eur_rate - r_eur) * 10_000.0

    return CrossCurrencyBasisResult(
        sofr_price=sofr_price,
        estr_price=estr_price,
        fx_near=fx_near,
        fx_far=fx_far,
        days=days,
        r_usd=r_usd,
        r_eur=r_eur,
        implied_eur_rate=implied_eur_rate,
        basis_bps=basis_bps,
        quote_source=quote_source,
        is_mock=is_mock,
    )


def compute_basis_from_provider(provider: FuturesQuoteProvider) -> CrossCurrencyBasisResult:
    """Compute synthetic EUR/USD cross-currency basis from a FuturesQuoteProvider."""
    sofr = provider.get_sofr_3m_quote()
    estr = provider.get_estr_3m_quote()
    fx_near, fx_far = provider.get_eurusd_futures_pair()
    days = int(sofr.metadata.get("days", 91))
    is_mock = sofr.source.upper() == "MOCK"
    return compute_cross_currency_basis(
        sofr_price=sofr.price,
        estr_price=estr.price,
        fx_near=fx_near.price,
        fx_far=fx_far.price,
        days=days,
        quote_source=sofr.source,
        is_mock=is_mock,
    )


def _non_null(records: list[RawSeriesRecord]) -> list[RawSeriesRecord]:
    return [r for r in records if r.value is not None]


def _pct_change(records: list[RawSeriesRecord], lookback: int) -> float | None:
    valid = _non_null(records)
    if len(valid) <= lookback:
        return None
    latest = valid[-1].value
    prior = valid[-1 - lookback].value
    if latest is None or prior is None or prior == 0.0:
        return None
    return (latest / prior - 1.0) * 100.0


def _diff_bps(records: list[RawSeriesRecord], lookback: int) -> float | None:
    valid = _non_null(records)
    if len(valid) <= lookback:
        return None
    latest = valid[-1].value
    prior = valid[-1 - lookback].value
    if latest is None or prior is None:
        return None
    return (latest - prior) * 100.0


def evaluate_fx_offshore(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    futures_provider: FuturesQuoteProvider | None = None,
    asian_session_usd_change_pct: float | None = None,
) -> FxOffshoreReport:
    """Evaluate broad USD index, synthetic basis, and triple-selloff hedging diagnostics."""
    warnings: list[DataFreshnessWarning] = []

    provider = futures_provider or MockFuturesProvider(as_of_timestamp=as_of_timestamp)
    basis = compute_basis_from_provider(provider)
    if basis.is_mock:
        warnings.append(
            DataFreshnessWarning(
                code="FUTURES_MOCK_PROVIDER_ACTIVE",
                series_id="FUTURES:MOCK",
                severity="INFO",
                message="Using MockFuturesProvider (ClarusFT golden fixture) for cross-currency basis.",
            )
        )

    dtwex_rows = _non_null(db.query_pit("FRED:DTWEXBGS", as_of_timestamp))
    dgs10_rows = _non_null(db.query_pit("FRED:DGS10", as_of_timestamp))
    eq_rows = _non_null(db.query_pit("MKT:SPY", as_of_timestamp))
    if not eq_rows:
        eq_rows = _non_null(db.query_pit("MKT:QQQ", as_of_timestamp))

    dtwex_latest = dtwex_rows[-1].value if dtwex_rows else None
    dtwex_5d_pct = _pct_change(dtwex_rows, 5)
    dtwex_20d_pct = _pct_change(dtwex_rows, 20)
    dgs10_5d_bps = _diff_bps(dgs10_rows, 5)
    eq_5d_pct = _pct_change(eq_rows, 5)

    basis_stable = abs(basis.basis_bps) <= BASIS_STABLE_ABS_BPS
    if dgs10_5d_bps is None or eq_5d_pct is None or dtwex_5d_pct is None:
        triple_active = False
        triple_tag: TripleSelloffTagLiteral = "UNAVAILABLE"
    else:
        triple_active = (dgs10_5d_bps > 0.0) and (eq_5d_pct < 0.0) and (dtwex_5d_pct < 0.0)
        if triple_active:
            triple_tag = "EX_POST_HEDGING" if basis_stable else "OFFSHORE_DOLLAR_STRESS"
            if asian_session_usd_change_pct is None:
                warnings.append(
                    DataFreshnessWarning(
                        code="ASIA_SESSION_INTRADAY_UNAVAILABLE",
                        series_id=None,
                        severity="INFO",
                        message=(
                            "Triple-selloff active without intraday Asian-session USD feed; "
                            "diagnosed from daily rates/equities/broad USD and basis stability."
                        ),
                    )
                )
        else:
            triple_tag = "NONE"

    return FxOffshoreReport(
        as_of_timestamp=as_of_timestamp,
        basis=basis,
        dtwexbgs_latest=dtwex_latest,
        dtwexbgs_delta_5d_pct=dtwex_5d_pct,
        dtwexbgs_delta_20d_pct=dtwex_20d_pct,
        triple_selloff=TripleSelloffDiagnostic(
            active=triple_active,
            tag=triple_tag,
            delta_dgs10_5d_bps=dgs10_5d_bps,
            equity_5d_ret_pct=eq_5d_pct,
            usd_5d_ret_pct=dtwex_5d_pct,
            basis_bps=basis.basis_bps,
            basis_stable=basis_stable,
            asian_session_usd_change_pct=asian_session_usd_change_pct,
        ),
        warnings=warnings,
    )
