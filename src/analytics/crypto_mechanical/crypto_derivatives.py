"""Public BTC perpetual inputs. No private endpoints, credentials or trade routes."""

import time
from datetime import datetime
from typing import Any

import httpx

from .schemas import HOUR, VENUES, Venue, hour


def request(client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
    method = "POST" if "json" in kwargs else "GET"
    for attempt in range(2):
        try:
            return client.request(method, url, **kwargs).raise_for_status()
        except (httpx.TimeoutException, httpx.HTTPStatusError) as exc:
            if attempt or (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code not in (429, 502, 503, 504)
            ):
                raise
            time.sleep(0.1)
    raise RuntimeError("unreachable")


def reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP_{exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "TIMEOUT"
    return "SOURCE_UNAVAILABLE"


def _depth(levels: list, side: int, mid: float, scale: float) -> float | None:
    edge = mid * (1 + side * 0.02)
    size = 0.0
    for level in levels:
        price, qty = (
            (float(level[k]) for k in ("px", "sz"))
            if isinstance(level, dict)
            else map(float, level[:2])
        )
        if price <= 0 or qty < 0:
            raise ValueError("Invalid book")
        if side * (price - edge) <= 0:
            size += price * qty * scale
        if side * (price - edge) >= 0:
            return size
    return None


def _one(client: httpx.Client, name: str, now: datetime, errors: list[str]) -> Venue:
    def get(url: str, **params: Any) -> Any:
        return request(client, url, params=params).json()

    multiplier = fx = 1.0
    if name == "hyperliquid":

        def info(action: str, **params: Any) -> Any:
            return request(
                client, "https://api.hyperliquid.xyz/info", json={"type": action, **params}
            ).json()

        symbol = "BTC"
        quote = "USD"
        meta, contexts = info("metaAndAssetCtxs")
        index = next(i for i, r in enumerate(meta["universe"]) if r["name"] == "BTC")
        ctx = contexts[index]
        spot = float(ctx["oraclePx"])
        coins = float(ctx["openInterest"])
        hist = info(
            "fundingHistory", coin=symbol, startTime=int((now - 2 * HOUR).timestamp() * 1000)
        )
        last = max(
            (r for r in hist if int(r["time"]) <= now.timestamp() * 1000),
            key=lambda r: int(r["time"]),
        )
        stamp = int(last["time"])
        rate = float(last["fundingRate"])
        hours = 1
    else:
        quote = "USDT"
        fx = float(get("https://api.exchange.coinbase.com/products/USDT-USD/ticker")["price"])
        symbol = "BTCUSDT"
        if name == "binance":
            root = "https://fapi.binance.com/fapi/v1/"
            spot = float(get(root + "premiumIndex", symbol=symbol)["indexPrice"])
            coins = float(get(root + "openInterest", symbol=symbol)["openInterest"])
            data = get(root + "fundingRate", symbol=symbol, limit=3)
        elif name == "okx":
            root = "https://www.okx.com/api/v5/"
            symbol = "BTC-USDT-SWAP"
            spec = get(root + "public/instruments", instType="SWAP", instId=symbol)["data"][0]
            if spec["ctValCcy"] != "BTC" or spec["ctType"] != "linear":
                raise ValueError("Unexpected contract")
            multiplier = float(spec["ctVal"]) * float(spec.get("ctMult") or 1)
            spot = float(get(root + "market/index-tickers", instId="BTC-USDT")["data"][0]["idxPx"])
            coins = (
                float(
                    get(root + "public/open-interest", instType="SWAP", instId=symbol)["data"][0][
                        "oi"
                    ]
                )
                * multiplier
            )
            data = get(root + "public/funding-rate-history", instId=symbol, limit=3)["data"]
        else:
            root = "https://api.bybit.com/v5/market/"
            ticker = get(root + "tickers", category="linear", symbol=symbol)["result"]["list"][0]
            spot = float(ticker["indexPrice"])
            coins = float(ticker["openInterest"])
            data = get(root + "funding/history", category="linear", symbol=symbol, limit=3)[
                "result"
            ]["list"]
        history = {
            int(r.get("fundingTime") or r.get("fundingRateTimestamp")): float(
                r.get("realizedRate") or r["fundingRate"]
            )
            for r in data
        }
        prev, stamp = sorted(k for k in history if k <= now.timestamp() * 1000)[-2:]
        hours = round((stamp - prev) / 3600000)
        if abs(stamp - prev - hours * 3600000) > 5000 or hours < 1:
            raise ValueError("Invalid funding spacing")
        rate = history[stamp]
    if now.timestamp() * 1000 - stamp > hours * 3600000:
        raise ValueError("Stale settlement")
    bid = ask = None
    try:
        if name == "hyperliquid":
            bids, asks = info("l2Book", coin=symbol, nSigFigs=3)["levels"]
        else:
            if name == "okx":
                book = get(root + "market/books", instId=symbol, sz=400)["data"][0]
            elif name == "bybit":
                book = get(root + "orderbook", category="linear", symbol=symbol, limit=1000)[
                    "result"
                ]
            else:
                book = get(root + "depth", symbol=symbol, limit=1000)
            bids, asks = (book["b"], book["a"]) if name == "bybit" else (book["bids"], book["asks"])

        def best(levels: list) -> float:
            return float(levels[0]["px"] if isinstance(levels[0], dict) else levels[0][0])

        mid = (best(bids) + best(asks)) / 2
        if best(bids) >= best(asks):
            raise ValueError("Crossed market")
        bid = _depth(bids, -1, mid, multiplier * fx)
        ask = _depth(asks, 1, mid, multiplier * fx)
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
        errors.append(name + ":BOOK_" + reason(exc))
    if not bid or not ask:
        errors.append(name + ":PARTIAL_DEPTH")
    return Venue(
        venue=name,
        symbol=symbol,
        quote_ccy=quote,
        observation_ts=hour(now),
        release_timestamp=now,
        spot_price=spot * fx,
        oi_usd=coins * spot * fx,
        oi_btc=coins,
        funding_rate_interval=rate,
        funding_interval_hours=hours,
        bid_depth_2pct_usd=bid,
        ask_depth_2pct_usd=ask,
    )


def fetch_venues(client: httpx.Client, now: datetime) -> tuple[list[Venue], list[str]]:
    rows = []
    errors = []
    for name in VENUES:
        try:
            rows.append(_one(client, name, now, errors))
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            AttributeError,
            StopIteration,
            OverflowError,
        ) as exc:
            errors.append(name + ":" + reason(exc))
    return rows, errors
