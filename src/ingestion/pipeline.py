"""Phase 1 ingestion pipeline orchestrator CLI."""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from typing import Any

from pydantic import ValidationError

from src.config.settings import Settings
from src.ingestion.adapters.market_prices import MarketPricesAdapter, resolve_us10y_series_id
from src.ingestion.base import IngestionError
from src.ingestion.cftc_soda import CftcSodaIngestor
from src.ingestion.fred_alfred import FredAlfredIngestor
from src.ingestion.nyfed_markets import NyFedMarketsIngestor
from src.ingestion.ofr_fed_ebp import OfrFedEbpIngestor
from src.ingestion.treasury_fiscal import TreasuryFiscalIngestor
from src.storage.db import MacroFlowDB

_HANDLED_ERRORS = (IngestionError, ValidationError, ValueError, KeyError, OSError)


def run_phase1_ingestion(days: int = 30, settings: Settings | None = None) -> dict[str, Any]:
    """Run all Phase 1 ingestors over the trailing window and emit a health report."""
    cfg = settings or Settings()
    end_dt = date.today()
    start_dt = end_dt - timedelta(days=days)
    fred_start = end_dt - timedelta(days=max(days, 35))
    monthly_start = end_dt - timedelta(days=max(days, 365))
    errors: dict[str, str] = {}

    with MacroFlowDB(cfg.db_path) as db:
        db.init_schema()

        # 1. FRED (all 11 core series)
        if cfg.fred_api_key:
            try:
                with FredAlfredIngestor(cfg) as fred:
                    recs = fred.fetch_all_core(
                        observation_start=fred_start, observation_end=end_dt
                    )
                    db.upsert_raw_series(recs)
            except _HANDLED_ERRORS as exc:
                errors["fred"] = str(exc)
        else:
            errors["fred"] = "FRED_API_KEY not configured; skipped"

        # 2. NY Fed Markets Data API + ACM 10Y + monthly RDE
        with NyFedMarketsIngestor(cfg) as nyfed:
            for rate in ("sofr", "effr", "tgcr", "bgcr"):
                try:
                    db.upsert_raw_series(nyfed.fetch_reference_rate(rate, last_n=days))
                except _HANDLED_ERRORS as exc:
                    errors[f"nyfed_{rate}"] = str(exc)

            try:
                db.upsert_raw_series(nyfed.fetch_repo_operations(last_n=days))
            except _HANDLED_ERRORS as exc:
                errors["nyfed_repo_ops"] = str(exc)

            try:
                soma = [
                    r
                    for r in nyfed.fetch_soma_summary()
                    if r.observation_date >= end_dt - timedelta(days=max(days, 45))
                ]
                db.upsert_raw_series(soma)
            except _HANDLED_ERRORS as exc:
                errors["nyfed_soma"] = str(exc)

            try:
                acm = [r for r in nyfed.fetch_acm_10y() if r.observation_date >= start_dt]
                db.upsert_raw_series(acm)
            except _HANDLED_ERRORS as exc:
                errors["nyfed_acm"] = str(exc)

            try:
                rde = [
                    r for r in nyfed.fetch_rde_monthly() if r.observation_date >= monthly_start
                ]
                db.upsert_raw_series(rde)
            except _HANDLED_ERRORS as exc:
                errors["nyfed_rde"] = str(exc)

        # 3. U.S. Treasury Fiscal Data API (DTS TGA + Auctions v2)
        with TreasuryFiscalIngestor(cfg) as trs:
            try:
                db.upsert_raw_series(trs.fetch_dts_tga(start_date=start_dt, end_date=end_dt))
            except _HANDLED_ERRORS as exc:
                errors["treasury_dts"] = str(exc)

            try:
                auction_start = end_dt - timedelta(days=max(days, 45))
                db.upsert_raw_series(
                    trs.fetch_auctions(start_date=auction_start, end_date=end_dt)
                )
            except _HANDLED_ERRORS as exc:
                errors["treasury_auctions"] = str(exc)

        # 4. OFR STFM + OFR FSI (T+2) + Fed EBP
        with OfrFedEbpIngestor(cfg) as ofr:
            try:
                stfm = [r for r in ofr.fetch_ofr_stfm() if r.observation_date >= start_dt]
                db.upsert_raw_series(stfm)
            except _HANDLED_ERRORS as exc:
                errors["ofr_stfm"] = str(exc)

            try:
                fsi = [r for r in ofr.fetch_ofr_fsi() if r.observation_date >= start_dt]
                db.upsert_raw_series(fsi)
            except _HANDLED_ERRORS as exc:
                errors["ofr_fsi"] = str(exc)

            try:
                ebp = [r for r in ofr.fetch_fed_ebp() if r.observation_date >= monthly_start]
                db.upsert_raw_series(ebp)
            except _HANDLED_ERRORS as exc:
                errors["fed_ebp"] = str(exc)

        # 5. CFTC SODA (all 4 datasets)
        with CftcSodaIngestor(cfg) as cftc:
            for key in ("tff_futures", "tff_combined", "disagg_futures", "disagg_combined"):
                try:
                    db.upsert_raw_series(
                        cftc.fetch_dataset(key, start_date=fred_start, end_date=end_dt)
                    )
                except _HANDLED_ERRORS as exc:
                    errors[f"cftc_{key}"] = str(exc)

        # 6. Broker-free daily market prices (QQQ, GLD, SPY, TLT, BTC)
        with MarketPricesAdapter(cfg) as mkt:
            for sym in ("QQQ", "GLD", "SPY", "TLT"):
                try:
                    db.upsert_raw_series(mkt.fetch_equity_daily(sym, start_dt, end_dt))
                except _HANDLED_ERRORS as exc:
                    errors[f"mkt_{sym.lower()}"] = str(exc)

            try:
                db.upsert_raw_series(mkt.fetch_btc_daily(start_dt, end_dt))
            except _HANDLED_ERRORS as exc:
                errors["mkt_btc"] = str(exc)

        wtregen_count = db.conn.execute(
            "SELECT COUNT(*) FROM raw_series WHERE UPPER(series_id) LIKE '%WTREGEN%'"
        ).fetchone()[0]
        wed_rows = db.query_wednesday_net_liquidity_alignment()
        db.export_table_to_parquet("raw_series", cfg.parquet_dir / "raw_series.parquet")

        report: dict[str, Any] = {
            "window": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
            "db_path": str(cfg.db_path),
            "tables": db.list_tables(),
            "rows_by_source": db.count_rows_by_source(),
            "us10y_source": resolve_us10y_series_id(),
            "wtregen_rows_present": int(wtregen_count),
            "wednesday_aligned_net_liquidity_count": len(wed_rows),
            "wednesday_aligned_sample": [
                {
                    **r,
                    "observation_date": r["observation_date"].isoformat(),
                }
                for r in wed_rows[-3:]
            ],
            "errors": errors,
        }
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description="MacroFlow Copilot Phase 1 Ingestion Pipeline")
    parser.add_argument("--days", type=int, default=30, help="Lookback window in calendar days")
    args = parser.parse_args()
    report = run_phase1_ingestion(days=args.days)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
