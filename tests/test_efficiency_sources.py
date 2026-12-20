from datetime import UTC, datetime, timedelta

import pytest

from src.analytics.efficiency_suite.market_data import equity_rows, grid


def test_grid_dst_half_day():
    for day, hour, count in [("2026-03-06", 14, 2), ("2026-03-09", 13, 2), ("2026-11-27", 14, 1)]:
        start = datetime.fromisoformat(day).replace(tzinfo=UTC)
        slots = grid("SPY", "4H", start, start + timedelta(days=1))
        assert len(slots) == count and next(iter(slots)).hour == hour
        if count == 1:
            assert list(slots.values())[0].hour == 18


@pytest.mark.parametrize("missing", [0, 1, 2, 3, None])
def test_partial_morning(missing):
    start = datetime(2026, 12, 18, 14, 30, tzinfo=UTC)
    times = [int(start.timestamp()) + 3600 * i for i in range(4) if i != missing]
    quotes = {k: [100] * len(times) for k in ("open", "close", "high", "low", "volume")}
    data = {
        "meta": {
            "symbol": "SPY",
            "exchangeName": "PCX",
            "currency": "USD",
            "dataGranularity": "1h",
        },
        "timestamp": times,
        "indicators": {"quote": [quotes]},
    }

    def fetch():
        return equity_rows("SPY", "4H", start, start + timedelta(hours=7), data)

    rows = fetch()
    assert len(rows) == int(missing is None)
    if rows:
        assert rows[0].close_ts == start + timedelta(hours=4)
    quotes["low"][0] = 120
    with pytest.raises(ValueError):
        fetch()
    quotes["low"].pop()
    with pytest.raises(ValueError):
        fetch()


@pytest.mark.parametrize(("tf", "days"), [("1H", 30), ("4H", 80)])
def test_independent_fallback_pagination(tf, days):
    import httpx

    from src.config.settings import Settings
    from src.ingestion.adapters.market_prices import MarketPricesAdapter

    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=days)
    pages = []

    def page(req):
        if "binance" in req.url.host:
            return httpx.Response(503)
        a, b = [datetime.fromisoformat(req.url.params[k]) for k in ("start", "end")]
        assert (b - a).total_seconds() <= 299 * 3600
        pages.append(a)
        rows = [
            [t, 99, 101, 100, 100, 3]
            for t in range(int(a.timestamp()) - 3600, int(b.timestamp()), 3600)
        ]
        return httpx.Response(200, json=rows[::-1] + [rows[-1]])

    with httpx.Client(transport=httpx.MockTransport(page)) as client:
        adapter = MarketPricesAdapter(Settings(http_max_retries=0), client=client)
        rows = adapter.fetch_crypto_ohlcv("BTC", tf, start, end, now_utc=end)
    assert len(pages) > 1 and rows[0].observation_ts == start and rows[-1].close_ts == end
    assert all(b.source == "COINBASE" and b.fallback_reason == "TRANSPORT" for b in rows)
    assert len(rows) == days * (24 if tf == "1H" else 6)


def test_regular_day_replay_duplicate_and_range():
    start = datetime(2026, 12, 18, 14, 30, tzinfo=UTC)
    times = [int(start.timestamp()) + 3600 * i for i in range(7)]
    quotes = {k: [100] * 7 for k in ("open", "close", "high", "low", "volume")}
    data = {
        "meta": {
            "symbol": "QQQ",
            "exchangeName": "NGM",
            "currency": "USD",
            "dataGranularity": "1h",
        },
        "timestamp": times,
        "indicators": {"quote": [quotes]},
    }
    today = equity_rows("QQQ", "4H", start, start + timedelta(hours=7), data)
    assert len(today) == 2 and today == equity_rows(
        "QQQ", "4H", start, start + timedelta(days=1), data
    )
    assert today[-1].close_ts == start + timedelta(hours=6, minutes=30)
    assert (
        equity_rows("QQQ", "4H", start + timedelta(minutes=1), start + timedelta(hours=6), data)
        == []
    )
    times[1] = times[0]
    with pytest.raises(ValueError, match="DUPLICATE"):
        equity_rows("QQQ", "4H", start, start + timedelta(hours=7), data)
