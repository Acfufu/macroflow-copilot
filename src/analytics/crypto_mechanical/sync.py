"""Explicit, single-writer synchronization. No implicit production path."""

import argparse
from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import TypeVar

import httpx

from src.config.settings import Settings
from src.ingestion.adapters.market_prices import MarketPricesAdapter
from src.ingestion.base import IngestionError
from src.ingestion.cftc_soda import CftcSodaIngestor
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord, ensure_utc_timestamp

from .cme_futures import fetch_futures
from .crypto_derivatives import fetch_venues, reason
from .crypto_etf_flows import fetch_flows, import_csv
from .deribit_options import fetch_chain
from .schemas import CHAIN, DAY, Flow, Model, Venue, hour

T = TypeVar("T")
MODES = {"hourly", "daily", "weekly"}


class Report(Model):
    observed_at: datetime
    dry_run: bool
    venues: int
    etf_rows: int
    raw_rows: int
    degraded_components: list[str]


def synchronize(
    db: MacroFlowDB,
    client: httpx.Client,
    settings: Settings,
    modes: set[str],
    *,
    now: datetime | None = None,
    start: date | None = None,
    end: date | None = None,
    etf_csv: Path | None = None,
    dry_run: bool = False,
    csv_only: bool = False,
) -> Report:
    """Fetch before BEGIN. An injected UTC clock is reserved for deterministic replays."""

    def clock() -> datetime:
        return ensure_utc_timestamp(now) if now else datetime.now(UTC)

    ts = clock()
    if (
        not modes
        or not modes <= MODES
        or (start and start > (end or ts.date()))
        or (end and end > ts.date())
    ):
        raise ValueError("Invalid modes or range")
    if "hourly" in modes and (start or end):
        raise ValueError("Hourly order books cannot be backfilled")
    if csv_only and not etf_csv:
        raise ValueError("CSV path required")
    if not {"crypto_venue_metrics", "crypto_etf_daily_flows", "raw_series"} <= set(
        db.list_tables()
    ):
        raise ValueError("CRYPTO_NOT_MIGRATED")
    raw: list[RawSeriesRecord] = []
    venues: list[Venue] = []
    flows: list[Flow] = []
    errors: list[str] = []

    def fetch(label: str, operation: Callable[[], list[T]]) -> list[T]:
        try:
            return operation()
        except (
            httpx.HTTPError,
            IngestionError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            OSError,
            OverflowError,
            AttributeError,
        ) as exc:
            errors.append(label + ":" + reason(exc))
            return []

    for mode in sorted(modes):
        offset = len(errors)
        if mode == "hourly":
            started = clock()
            rows, failed = fetch_venues(client, started)
            captured = clock()
            errors.extend(failed)
            venues = [v.model_copy(update={"release_timestamp": captured}) for v in rows]
            for chain in fetch("DERIBIT", lambda: [fetch_chain(client, clock())]):
                raw.append(chain.model_copy(update={"release_timestamp": clock()}))
        if mode == "daily":
            last = min(end or ts.date(), ts.date() - DAY)
            if not csv_only:
                market = MarketPricesAdapter(settings, client=client)
                for sid, adapter in (
                    ("MKT:BTC", market.fetch_btc_daily),
                    ("MKT:ETHBTC", market.fetch_ethbtc_daily),
                    ("MKT:BTC_USD", partial(market.fetch_usd_daily, "MKT:BTC_USD")),
                    ("FX:USDTUSD", partial(market.fetch_usd_daily, "FX:USDTUSD")),
                ):
                    previous = db.query_pit(sid, ts, ts.date() - 70 * DAY, last)
                    first = start or (
                        previous[-1].observation_date if previous else last - 61 * DAY
                    )
                    if first <= last:
                        daily = fetch(
                            sid,
                            lambda adapter=adapter, first=first, last=last: adapter(
                                first, last, now_utc=ts
                            ),
                        )
                        if sid in {"MKT:BTC", "MKT:ETHBTC"} and any(
                            v.metadata.get("provider") == "coinbase" for v in daily
                        ):
                            errors.append(sid + ":COINBASE_FALLBACK")
                        raw.extend(daily)
                for i in range((last - (start or last)).days + 1):
                    day = last - i * DAY
                    if day.weekday() >= 5:
                        continue
                    legs = fetch("CME", lambda day=day: fetch_futures(client, day, ts))
                    if len(legs) < 2:
                        errors.append("CME:INCOMPLETE_PAIR")
                    for leg in legs:
                        raw.append(leg.model_copy(update={"release_timestamp": clock()}))
                flows = fetch("ETF", lambda: fetch_flows(client, ts))
                known = clock()
                flows = [
                    r.model_copy(update={"release_timestamp": max(known, r.release_timestamp)})
                    for r in flows
                ]
            if etf_csv and (
                csv_only
                or not any(
                    r.ticker == "TOTAL"
                    and (start or ts.date() - 60 * DAY) <= r.observation_date <= (end or ts.date())
                    for r in flows
                )
            ):
                errors.append("ETF:CSV_FALLBACK")
                flows = fetch("ETF_CSV", lambda: import_csv(etf_csv, clock()))
            flows = [
                r
                for r in flows
                if (start or ts.date() - 60 * DAY) <= r.observation_date <= (end or ts.date())
            ]
            if not any(f.ticker == "TOTAL" for f in flows):
                errors.append("ETF:EMPTY")
        if mode == "weekly":
            ingestor = CftcSodaIngestor(settings, client=client)
            reports = fetch(
                "CFTC",
                lambda ingestor=ingestor: ingestor.fetch_dataset(
                    "tff_futures",
                    start_date=start or ts.date() - 35 * DAY,
                    end_date=end or ts.date(),
                    contract_codes=("133741",),
                ),
            )
            if not any(r.series_id == "CFTC:TFF_FUT_133741" for r in reports):
                errors.append("CFTC:EMPTY")
            raw.extend(r for r in reports if r.series_id == "CFTC:TFF_FUT_133741")
        stamp = clock()
        metadata = {"degraded_components": sorted(set(errors[offset:]))}
        if mode == "hourly":
            metadata.update(
                observation_ts=hour(started).isoformat(),
                active_markets=sorted(v.key for v in venues),
            )
        raw.append(
            RawSeriesRecord(
                series_id="CRYPTO:SYNC_" + mode.upper(),
                source="MARKET",
                observation_date=stamp.date(),
                release_timestamp=stamp,
                value=None,
                metadata=metadata,
            )
        )
    if not dry_run:
        db.conn.execute("BEGIN")
        try:
            # Preserve already published vintages. Corrections without a source
            # timestamp become visible only at the time we first receive them.
            pending = []
            for row in raw:
                sid = row.series_id
                if sid != CHAIN:
                    prior = db.query_pit(sid, clock(), row.observation_date, row.observation_date)
                    if prior:
                        old = prior[0]
                        if old.value == row.value and old.metadata == row.metadata:
                            continue
                        row = row.model_copy(
                            update={"release_timestamp": max(clock(), row.release_timestamp)}
                        )
                        if row.release_timestamp <= old.release_timestamp:
                            raise ValueError("Ambiguous revision")
                pending.append(row)
            visible = {
                (f.ticker, f.observation_date): f for f in db.query_crypto_etf_flows_pit(clock())
            }

            def changed(f: Flow) -> bool:
                prior = visible.get((f.ticker, f.observation_date))
                return (
                    not prior or prior.net_flow_usd != f.net_flow_usd or prior.aum_usd != f.aum_usd
                )

            db.upsert_crypto_venue_metrics(venues)
            db.upsert_crypto_etf_daily_flows([r for r in flows if changed(r)])
            db.upsert_raw_series(pending)
            db.conn.execute("COMMIT")
        except Exception:
            db.conn.execute("ROLLBACK")
            raise
    return Report(
        observed_at=ts,
        dry_run=dry_run,
        venues=len(venues),
        etf_rows=len(flows),
        raw_rows=len(raw),
        degraded_components=sorted(set(errors)),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--etf-csv", type=Path)
    parser.add_argument("--csv-only", action="store_true")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    for name in sorted(MODES | {"all"}):
        parser.add_argument("--" + name, action="store_true")
    args = parser.parse_args()
    modes = MODES if args.all else {mode for mode in MODES if getattr(args, mode)}
    if args.migrate:
        if modes or args.dry_run or args.csv_only:
            parser.error("Run --migrate alone")
        with MacroFlowDB(args.db, existing_only=True) as db:
            db.migrate_crypto_mechanical()
        return
    if args.csv_only:
        if modes or not args.etf_csv:
            parser.error("Run --csv-only with --etf-csv and no network modes")
        modes = {"daily"}
    if not modes:
        parser.error("Choose a sync mode")
    settings = Settings()
    with (
        MacroFlowDB(args.db, existing_only=True) as db,
        httpx.Client(timeout=settings.http_timeout_s) as client,
    ):
        report = synchronize(
            db,
            client,
            settings,
            modes,
            start=args.start,
            end=args.end,
            etf_csv=args.etf_csv,
            dry_run=args.dry_run,
            csv_only=args.csv_only,
        )
        print(report.model_dump_json())


if __name__ == "__main__":
    main()
