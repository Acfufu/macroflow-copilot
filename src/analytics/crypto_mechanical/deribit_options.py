"""One compact BTC chain per observed UTC hour."""

from datetime import UTC, datetime

import httpx

from src.storage.models import RawSeriesRecord

from .crypto_derivatives import request
from .schemas import CHAIN, Option, hour


def fetch_chain(client: httpx.Client, now: datetime) -> RawSeriesRecord:
    root = "https://www.deribit.com/api/v2/public/"
    params = {"currency": "BTC", "kind": "option"}
    specs = request(client, root + "get_instruments", params=params).json()["result"]
    summary = request(client, root + "get_book_summary_by_currency", params=params).json()["result"]
    spot = request(client, root + "get_index_price", params={"index_name": "btc_usd"}).json()[
        "result"
    ]["index_price"]
    instruments = {r["instrument_name"]: r for r in specs}
    contracts = {}
    for r in summary:
        name = r["instrument_name"]
        if not name.startswith("BTC-") or name not in instruments or not r.get("open_interest"):
            continue
        spec = instruments[name]
        expiry = datetime.fromtimestamp(int(spec["expiration_timestamp"]) / 1000, UTC)
        if expiry <= now or not r.get("mark_iv"):
            continue
        try:
            mult = float(spec["contract_size"])
            # Deribit BTC options report open interest in underlying BTC.
            leg = Option(
                kind={"call": "C", "put": "P"}[spec["option_type"]],
                strike=spec["strike"],
                expiry=expiry,
                iv=float(r["mark_iv"]) / 100,
                oi=float(r["open_interest"]) / mult,
                multiplier=mult,
            )
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            continue
        contracts[name] = leg.model_dump(mode="json")
    if not contracts or float(spot) <= 0:
        raise ValueError("Missing chain")
    return RawSeriesRecord(
        series_id=CHAIN,
        source="MARKET",
        observation_date=now.date(),
        release_timestamp=now,
        value=spot,
        metadata={
            "observation_ts": hour(now).isoformat(),
            "contracts": [contracts[k] for k in sorted(contracts)],
        },
    )
