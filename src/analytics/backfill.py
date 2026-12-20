"""Phase 2 historical backfill and offline weekly Wild Bootstrap calibration CLI.

Does NOT alter Phase 1 ``run_phase1_ingestion(days=30)``.
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np
from pydantic import ValidationError

from src.analytics.bubble_criticality import (
    DEANCHOR_MIN_OBS,
    DEANCHOR_QQQ_REAL10Y_ID,
    _resolve_adf_lag,
    build_qqq_vs_real10y_residual_series,
    run_wild_bootstrap_calibration,
    transform_series_for_criticality,
)
from src.config.series_registry import load_criticality_profiles
from src.config.settings import Settings
from src.ingestion.adapters.market_prices import MarketPricesAdapter
from src.ingestion.base import IngestionError, SchemaDriftError
from src.ingestion.cftc_soda import CftcSodaIngestor
from src.ingestion.fred_alfred import FredAlfredIngestor
from src.ingestion.nyfed_markets import NyFedMarketsIngestor
from src.ingestion.ofr_fed_ebp import OfrFedEbpIngestor
from src.ingestion.treasury_fiscal import TreasuryFiscalIngestor
from src.storage.db import MacroFlowDB

_HANDLED_ERRORS = (IngestionError, ValidationError, ValueError, KeyError, OSError)
_CFTC_TRACKED_CODES = ("043602", "13874A", "097741", "099741")


def _record_step(
    name: str,
    inserted_counts: dict[str, int],
    elapsed_by_source: dict[str, float],
    errors: dict[str, str],
    fn: Any,
    db: MacroFlowDB,
) -> int:
    t0 = time.perf_counter()
    try:
        recs = fn()
        count = db.upsert_raw_series(recs)
        inserted_counts[name] = count
        return count
    except _HANDLED_ERRORS as exc:
        errors[name] = str(exc)
        inserted_counts[name] = 0
        return 0
    finally:
        elapsed_by_source[name] = round(time.perf_counter() - t0, 3)


def run_historical_backfill(
    years: int = 5,
    settings: Settings | None = None,
    *,
    start_date: date | None = None,
    include_cftc: bool = True,
) -> dict[str, Any]:
    """Backfill official macro/market series into bi-temporal DuckDB."""
    cfg = settings or Settings()
    end_dt = date.today()
    start_dt = start_date if start_date is not None else end_dt - timedelta(days=int(years * 366))
    dts_start = start_dt if start_date is not None else end_dt - timedelta(days=365)
    repo_start = start_dt if start_date is not None else end_dt - timedelta(days=120)
    btc_start = start_dt if start_date is not None else end_dt - timedelta(days=max(1200, int(min(years, 4) * 366)))
    cftc_start = (
        date(2015, 1, 1)
        if (start_date is not None and start_date <= date(2019, 1, 1))
        else end_dt - timedelta(days=int(3.5 * 366))
    )
    warnings: dict[str, str] = {}
    errors: dict[str, str] = {}
    inserted_counts: dict[str, int] = {}
    elapsed_by_source: dict[str, float] = {}

    with MacroFlowDB(cfg.db_path) as db:
        db.init_schema()

        # 1. FRED core series (5Y)
        if cfg.fred_api_key:
            with FredAlfredIngestor(cfg) as fred:
                _record_step(
                    "fred",
                    inserted_counts,
                    elapsed_by_source,
                    errors,
                    lambda: fred.fetch_all_core(observation_start=start_dt, observation_end=end_dt),
                    db,
                )
        else:
            errors["fred"] = "FRED_API_KEY not configured; skipped"

        # 2. NY Fed rates & repo/SRF date-range (full multi-op daily sums, >= 20 biz days)
        with NyFedMarketsIngestor(cfg) as nyfed:
            for rate in ("sofr", "effr", "tgcr", "bgcr"):
                _record_step(
                    f"nyfed_{rate}",
                    inserted_counts,
                    elapsed_by_source,
                    errors,
                    lambda r=rate: nyfed.fetch_reference_rate_range(r, start_dt, end_dt),
                    db,
                )

            t0 = time.perf_counter()
            try:
                recs = nyfed.fetch_repo_operations_range(
                    repo_start,
                    end_dt,
                    fill_zero_business_days=(start_date is not None),
                )
                srf_dates = {
                    r.observation_date for r in recs if r.series_id == "NYFED:SRF_TAKEUP"
                }
                if len(srf_dates) < 20 and start_date is None:
                    fallback = nyfed.fetch_repo_operations(last_n=100)
                    recs = fallback if len(fallback) >= len(recs) else recs
                    warnings["nyfed_repo_ops"] = (
                        f"search.json returned only {len(srf_dates)} SRF dates; "
                        "fell back to /last/100.json"
                    )
                inserted_counts["nyfed_repo_ops"] = db.upsert_raw_series(recs)
            except _HANDLED_ERRORS as exc:
                try:
                    fallback = nyfed.fetch_repo_operations(last_n=100)
                    inserted_counts["nyfed_repo_ops"] = db.upsert_raw_series(fallback)
                    warnings["nyfed_repo_ops"] = (
                        f"search.json failed ({exc}); fell back to /last/100.json"
                    )
                except _HANDLED_ERRORS as fb_exc:
                    errors["nyfed_repo_ops"] = f"{exc} | fallback: {fb_exc}"
                    inserted_counts["nyfed_repo_ops"] = 0
            finally:
                elapsed_by_source["nyfed_repo_ops"] = round(time.perf_counter() - t0, 3)

            _record_step(
                "nyfed_soma",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: [r for r in nyfed.fetch_soma_summary() if r.observation_date >= start_dt],
                db,
            )

            _record_step(
                "nyfed_acm",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: [r for r in nyfed.fetch_acm_10y() if r.observation_date >= start_dt],
                db,
            )

            # NYFED:RDE is optional / JS-gated: explicitly degrade without failing pipeline
            t0 = time.perf_counter()
            try:
                recs = [r for r in nyfed.fetch_rde_monthly() if r.observation_date >= start_dt]
                inserted_counts["nyfed_rde"] = db.upsert_raw_series(recs)
            except (SchemaDriftError, *_HANDLED_ERRORS) as exc:
                inserted_counts["nyfed_rde"] = 0
                warnings["nyfed_rde"] = f"DEGRADED_UNAVAILABLE: {exc}"
            finally:
                elapsed_by_source["nyfed_rde"] = round(time.perf_counter() - t0, 3)

        # 3. U.S. Treasury Fiscal Data (DTS TGA: 1Y, Auctions v2: 5Y)
        with TreasuryFiscalIngestor(cfg, max_pages=200) as trs:
            _record_step(
                "treasury_dts",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: trs.fetch_dts_tga(start_date=dts_start, end_date=end_dt),
                db,
            )
            _record_step(
                "treasury_auctions",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: trs.fetch_auctions(start_date=start_dt, end_date=end_dt),
                db,
            )

        # 4. OFR STFM / FSI + Fed EBP
        with OfrFedEbpIngestor(cfg) as ofr:
            _record_step(
                "ofr_stfm",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: [r for r in ofr.fetch_ofr_stfm() if r.observation_date >= start_dt],
                db,
            )
            _record_step(
                "ofr_fsi",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: [r for r in ofr.fetch_ofr_fsi() if r.observation_date >= start_dt],
                db,
            )
            _record_step(
                "fed_ebp",
                inserted_counts,
                elapsed_by_source,
                errors,
                lambda: [r for r in ofr.fetch_fed_ebp() if r.observation_date >= start_dt],
                db,
            )

        # 5. CFTC SODA (3.5Y, filtered strictly to the 4 tracked TFF contracts)
        if include_cftc:
            with CftcSodaIngestor(cfg, max_pages=100) as cftc:
                for key in ("tff_futures", "tff_combined"):
                    _record_step(
                        f"cftc_{key}",
                        inserted_counts,
                        elapsed_by_source,
                        errors,
                        lambda k=key: cftc.fetch_dataset(
                            k,
                            start_date=cftc_start,
                            end_date=end_dt,
                            contract_codes=_CFTC_TRACKED_CODES,
                        ),
                        db,
                    )

        # 6. Broker-free daily market prices (QQQ, GLD, SPY, TLT, BTC)
        with MarketPricesAdapter(cfg) as mkt:
            for sym in ("QQQ", "GLD", "SPY", "TLT"):
                _record_step(
                    f"mkt_{sym.lower()}",
                    inserted_counts,
                    elapsed_by_source,
                    errors,
                    lambda s=sym: mkt.fetch_equity_daily(s, start_dt, end_dt),
                    db,
                )

            t0 = time.perf_counter()
            btc_total = 0
            cursor = btc_start
            while cursor < end_dt:
                chunk_end = min(cursor + timedelta(days=364), end_dt)
                try:
                    chunk = mkt.fetch_btc_daily(cursor, chunk_end)
                    btc_total += db.upsert_raw_series(chunk)
                except _HANDLED_ERRORS as exc:
                    errors[f"mkt_btc_{cursor.isoformat()}"] = str(exc)
                cursor = chunk_end + timedelta(days=1)
            inserted_counts["mkt_btc"] = btc_total
            elapsed_by_source["mkt_btc"] = round(time.perf_counter() - t0, 3)

        srf_days = db.conn.execute(
            "SELECT COUNT(DISTINCT observation_date) FROM raw_series WHERE series_id = 'NYFED:SRF_TAKEUP'"
        ).fetchone()[0]
        rde_rows = db.conn.execute(
            "SELECT COUNT(*) FROM raw_series WHERE series_id = 'NYFED:RDE'"
        ).fetchone()[0]
        key_series_counts = {
            sid: int(
                db.conn.execute(
                    "SELECT COUNT(DISTINCT observation_date) FROM raw_series WHERE series_id = ?",
                    [sid],
                ).fetchone()[0]
            )
            for sid in (
                "MKT:QQQ",
                "MKT:GLD",
                "MKT:SPY",
                "MKT:TLT",
                "MKT:BTC",
                "FRED:DGS10",
                "FRED:DGS2",
                "FRED:T10YIE",
                "FRED:SOFR",
                "FRED:IOER",
                "FRED:IORB",
                "FRED:BAMLH0A0HYM2",
                "FRED:BAA10Y",
                "OFR:FSI_FUNDING",
                "NYFED:SRF_TAKEUP",
                "NYFED:RDE",
            )
        }

        return {
            "window": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
            "db_path": str(cfg.db_path),
            "inserted_counts": inserted_counts,
            "elapsed_by_source_s": elapsed_by_source,
            "rows_by_source": db.count_rows_by_source(),
            "key_series_distinct_dates": key_series_counts,
            "srf_distinct_dates": int(srf_days),
            "rde_rows": int(rde_rows),
            "warnings": warnings,
            "errors": errors,
        }


def run_weekly_bootstrap_calibration(
    db: MacroFlowDB,
    as_of_date: date,
    assets: Sequence[str] = ("QQQ", "GOLD", "US10Y", "BTC"),
    *,
    seed: int = 42,
) -> dict[str, Any]:
    """Offline weekly Wild Bootstrap calibration writing DuckDB ``bsadf_critical_values``."""
    profiles = load_criticality_profiles()
    as_of_ts = datetime(as_of_date.year, as_of_date.month, as_of_date.day, 23, 59, 59, tzinfo=UTC)
    results: dict[str, Any] = {}

    for key in assets:
        profile = profiles[key]
        rows = [r for r in db.query_pit(profile.series_id, as_of_ts) if r.value is not None]
        if len(rows) < 60:
            results[key] = {"status": "SKIPPED_INSUFFICIENT_HISTORY", "rows": len(rows)}
            continue
        values = np.array([float(r.value) for r in rows], dtype=np.float64)
        _, bsadf_y = transform_series_for_criticality(values, profile)
        w_len = min(bsadf_y.shape[0], profile.bsadf.window_size_T)
        lag_k = _resolve_adf_lag(bsadf_y[-w_len:], profile)
        t0 = time.perf_counter()
        cv_rec = run_wild_bootstrap_calibration(
            bsadf_y,
            profile,
            as_of_date=rows[-1].observation_date,
            seed=seed,
        )
        elapsed_s = time.perf_counter() - t0
        db.upsert_bsadf_critical_values([cv_rec])
        results[key] = {
            "status": "OK",
            "series_id": cv_rec.series_id,
            "as_of_date": cv_rec.as_of_date.isoformat(),
            "window_size": cv_rec.window_size,
            "lag_k": lag_k,
            "r0": round(cv_rec.r0, 4),
            "bootstrap_B": cv_rec.bootstrap_replications,
            "cv_90": round(cv_rec.cv_90, 4),
            "cv_95": round(cv_rec.cv_95, 4),
            "cv_99": round(cv_rec.cv_99, 4),
            "elapsed_s": round(elapsed_s, 3),
        }

    # Macro deanchor ratio track calibration (DEANCHOR:QQQ_VS_REAL10Y)
    dates, resid = build_qqq_vs_real10y_residual_series(db, as_of_ts)
    if resid.size >= DEANCHOR_MIN_OBS:
        qqq_profile = profiles["QQQ"]
        w_len = min(resid.shape[0], qqq_profile.bsadf.window_size_T)
        lag_k = _resolve_adf_lag(resid[-w_len:], qqq_profile)
        t0 = time.perf_counter()
        cv_rec = run_wild_bootstrap_calibration(
            resid,
            qqq_profile,
            as_of_date=dates[-1],
            seed=seed,
            series_id_override=DEANCHOR_QQQ_REAL10Y_ID,
        )
        elapsed_s = time.perf_counter() - t0
        db.upsert_bsadf_critical_values([cv_rec])
        results["DEANCHOR:QQQ_VS_REAL10Y"] = {
            "status": "OK",
            "series_id": cv_rec.series_id,
            "as_of_date": cv_rec.as_of_date.isoformat(),
            "window_size": cv_rec.window_size,
            "lag_k": lag_k,
            "r0": round(cv_rec.r0, 4),
            "bootstrap_B": cv_rec.bootstrap_replications,
            "cv_90": round(cv_rec.cv_90, 4),
            "cv_95": round(cv_rec.cv_95, 4),
            "cv_99": round(cv_rec.cv_99, 4),
            "elapsed_s": round(elapsed_s, 3),
        }
    else:
        results["DEANCHOR:QQQ_VS_REAL10Y"] = {
            "status": "SKIPPED_INSUFFICIENT_HISTORY",
            "rows": int(resid.size),
        }

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="MacroFlow Copilot Phase 2 Backfill & Bootstrap CLI")
    parser.add_argument("--years", type=int, default=5, help="Historical backfill years")
    parser.add_argument(
        "--start-date",
        type=date.fromisoformat,
        default=None,
        help="Optional explicit ISO start date (e.g. 2018-04-03 for 8.5Y HMM backfill)",
    )
    parser.add_argument("--skip-cftc", action="store_true", help="Skip CFTC SODA backfill")
    parser.add_argument("--calibrate", action="store_true", help="Run weekly Wild Bootstrap calibration")
    args = parser.parse_args()

    summary: dict[str, Any] = {}
    summary["backfill"] = run_historical_backfill(
        years=args.years,
        start_date=args.start_date,
        include_cftc=not args.skip_cftc,
    )
    if args.calibrate:
        cfg = Settings()
        with MacroFlowDB(cfg.db_path) as db:
            db.init_schema()
            summary["calibration"] = run_weekly_bootstrap_calibration(db, as_of_date=date.today())
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
