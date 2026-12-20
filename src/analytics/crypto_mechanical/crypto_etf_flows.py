"""Farside USD millions and explicit local USD CSV. Never infer an early release."""

import csv
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path

import httpx

from src.storage.models import parse_optional_float

from .crypto_derivatives import request
from .schemas import Flow


class _Table(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.rows.append([])
        if tag in {"th", "td"}:
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self.cell is not None and self.rows:
            self.rows[-1].append("".join(self.cell).strip())
            self.cell = None


def fetch_flows(client: httpx.Client, now: datetime) -> list[Flow]:
    parser = _Table()
    parser.feed(request(client, "https://farside.co.uk/bitcoin-etf-flow-all-data/").text)
    tickers = []
    rows = []
    for cells in parser.rows:
        labels = [s.upper() for s in cells]
        if "IBIT" in labels and "TOTAL" in labels:
            tickers = labels
            continue
        if not tickers or len(cells) != len(tickers):
            continue
        try:
            day = datetime.strptime(cells[0], "%d %b %Y").date()
        except ValueError:
            continue
        start = len(rows)
        for ticker, text in zip(tickers[1:], cells[1:], strict=True):
            if text in ("", "-", "–") or not ticker.isalpha():
                continue
            n = parse_optional_float(text.replace("(", "-").replace(")", ""))
            if n is not None:
                rows.append(
                    Flow(
                        ticker=ticker,
                        observation_date=day,
                        net_flow_usd=n * 1e6,
                        release_timestamp=now,
                        provider="FARSIDE",
                    )
                )
        # Only a complete, unambiguous fund header can establish a total.
        detail = rows[start:]
        expected = [k for k in tickers[1:] if k != "TOTAL"]
        if (
            expected
            and len(set(expected)) == len(expected)
            and [r.ticker for r in detail] == expected
        ):
            rows.append(
                Flow(
                    ticker="TOTAL",
                    observation_date=day,
                    net_flow_usd=sum(r.net_flow_usd for r in detail),
                    release_timestamp=now,
                    provider="FARSIDE",
                )
            )
    if not any(r.ticker == "TOTAL" for r in rows):
        raise ValueError("No ETF totals")
    return rows


def import_csv(path: Path, now: datetime) -> list[Flow]:
    records = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            record = Flow(
                ticker=row["ticker"].strip().upper(),
                observation_date=date.fromisoformat(row["observation_date"]),
                net_flow_usd=parse_optional_float(row["net_flow_usd"]),
                aum_usd=parse_optional_float(row.get("aum_usd")),
                release_timestamp=row.get("release_timestamp") or now,
            )
            key = (record.ticker, record.observation_date, record.release_timestamp)
            if key in records and record != records[key]:
                raise ValueError("Conflicting duplicate")
            records[key] = record
    if not records:
        raise ValueError("Empty ETF CSV")
    return list(records.values())
