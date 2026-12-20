"""Dated BTC settlements. Reject continuous tickers and unverifiable expiries."""

import re
from datetime import date, datetime

import httpx

from src.storage.models import RawSeriesRecord, parse_optional_float

from .crypto_derivatives import request

ROOT = "https://www.cmegroup.com/CmeWS/mvc/"


def _expiry(value: str) -> date:
    for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%d %b %Y", "%d %b %y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise ValueError("Unknown expiry")


def fetch_futures(client: httpx.Client, day: date, now: datetime) -> list[RawSeriesRecord]:
    calendar = request(client, ROOT + "ProductCalendar/Future/8478").json()
    calendar = calendar if isinstance(calendar, list) else calendar["calendar"]
    expiries = {}
    for row in calendar:
        end = row.get("lastTrade") or row.get("lastTradeDate") or row.get("expirationDate")
        if end:
            expiry = _expiry(end)
            if expiry > day:
                expiries[expiry.strftime("%Y%m")] = expiry
    result = request(
        client,
        ROOT + "Settlements/Futures/Settlements/8478/FUT",
        params={"tradeDate": day.strftime("%m/%d/%Y"), "strategy": "DEFAULT", "pageSize": 100},
    ).json()
    if result.get("tradeDate") and _expiry(result["tradeDate"]) != day:
        raise ValueError("Mismatched settlement date")
    legs = {}
    for row in result["settlements"]:
        month = row.get("month", "").strip().upper()
        if not re.fullmatch("[A-Z]{3} [0-9]{2,4}", month):
            continue
        key = datetime.strptime(month, "%b %y" if len(month) == 6 else "%b %Y").strftime("%Y%m")
        if key not in expiries or row.get("settle") in (None, "", "-"):
            continue
        price = parse_optional_float(row["settle"])
        if price and price > 0:
            legs[key] = RawSeriesRecord(
                series_id=f"CME:BTC_FUT_{key}",
                source="MARKET",
                observation_date=day,
                release_timestamp=now,
                value=price,
                metadata={"expiry_date": expiries[key].isoformat(), "multiplier": 5},
            )
    if not legs:
        raise ValueError("No verified dated contracts")
    # Do not silently substitute a deferred contract for a missing second leg.
    pair = sorted(expiries)[:2]
    return [legs[k] for k in pair if k in legs]
