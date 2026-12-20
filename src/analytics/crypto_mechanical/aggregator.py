"""One deterministic, point-in-time composition shared by both MCP tools."""

from collections import defaultdict
from datetime import date, datetime
from math import log, sqrt
from statistics import stdev

from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord, ensure_utc_timestamp

from .carry_basis_engine import carry, funding, mad_z
from .etf_flow_engine import etf_flow
from .oi_liq_engine import gamma, liquidation
from .schemas import CFTC, DAY, HOUR, VENUES, Etf, Gamma, Option, Rotation, Snapshot, Venue, hour


def rotation(a: float | None, b: float | None) -> str:
    if a is None or b is None:
        return "UNAVAILABLE"
    if a > 0.02 and b > 0.02:
        return "ALT_RISK_ON_ROTATION"
    if a < -0.02 and b < -0.02:
        return "BTC_DOMINANCE_CONCENTRATION"
    if abs(a) <= 0.02 and abs(b) <= 0.02:
        return "NEUTRAL_RANGE"
    return "DIVERGENT_TRANSITION"


def _rotation(rows: list[RawSeriesRecord], day: date) -> Rotation:
    prices = {r.observation_date: r.value for r in rows if r.value and r.value > 0}

    def stats(n: int) -> tuple[float | None, float | None]:
        p = [prices.get(day - i * DAY) for i in range(n + 1)]
        if not all(p):
            return None, None
        return log(p[0] / p[-1]), stdev(log(p[i] / p[i + 1]) for i in range(n)) * sqrt(365)

    a, v = stats(20)
    b, w = stats(60)
    return Rotation(
        ratio=prices.get(day),
        log_change_20d=a,
        log_change_60d=b,
        realized_vol_20d=v,
        realized_vol_60d=w,
        risk_appetite_tag=rotation(a, b),
    )


def snapshot(db: MacroFlowDB, cutoff: datetime) -> Snapshot:
    t = ensure_utc_timestamp(cutoff)
    issues: set[str] = set()
    coverage: dict[str, str] = {}

    def series(sid: str, days: int) -> list[RawSeriesRecord]:
        rows = db.query_pit(sid, t, t.date() - days * DAY, t.date())
        if rows:
            coverage[sid] = rows[-1].release_timestamp.isoformat()
        return rows

    refresh = None
    for mode, days in (("hourly", 1), ("daily", 2), ("weekly", 8)):
        reports = series("CRYPTO:SYNC_" + mode.upper(), days)
        if reports:
            issues.update(reports[-1].metadata.get("degraded_components", []))
            if mode == "hourly":
                refresh = reports[-1].metadata
    venues = db.query_crypto_venue_metrics_pit(t)
    if refresh and "active_markets" in refresh:
        observed = datetime.fromisoformat(refresh["observation_ts"])
        venues = [
            v for v in venues if v.observation_ts != observed or v.key in refresh["active_markets"]
        ]
        if not refresh["active_markets"] and not any(v.observation_ts > observed for v in venues):
            venues = []
    grouped: dict[datetime, list[Venue]] = defaultdict(list)
    for v in venues:
        grouped[v.observation_ts].append(v)
    end = max(grouped, default=hour(t))
    if end < hour(t) - HOUR:
        venues = []
        grouped.clear()
    current = grouped[end]
    if current and end < hour(t):
        issues.add("VENUES:PREVIOUS_HOUR")
    for v in current:
        coverage[v.key] = v.release_timestamp.isoformat()
        if not v.bid_depth_2pct_usd or not v.ask_depth_2pct_usd:
            issues.add(v.venue + ":PARTIAL_DEPTH")
    for name in set(VENUES) - {v.venue for v in current}:
        issues.add(name + ":MISSING")
    ladder = liquidation(venues)
    if ladder.cir_down is None or ladder.cir_up is None:
        issues.add("CIR:INCOMPLETE")
    f = funding(current)
    keys = set(f.weights)
    hours = (
        [
            funding([v for v in grouped[end - i * HOUR] if v.key in keys])
            for i in reversed(range(720))
        ]
        if keys
        else []
    )
    z_oi = z_f = z_b = None
    if hours and all(set(h.weights) == keys for h in hours):
        z_oi = mad_z([h.oi_btc for h in hours])
        z_f = mad_z([h.annual for h in hours])
    contracts, spots = db.query_crypto_valuations_pit(t)
    days = sorted({c.day for c in contracts if c.day > t.date() - 31 * DAY})
    daily = [carry([c for c in contracts if c.day <= d]) for d in days]
    c = carry(contracts)
    if c.day:
        coverage["CME"] = c.day.isoformat()
        if c.day not in spots or spots[c.day].spot_usd is None:
            issues.add("BTC_USD_SPOT:MISSING_FX_CONVERSION")
    if c.spread is None or c.day < t.date() - 4 * DAY:
        issues.add("CME_SOFR:UNAVAILABLE")
    elif days and days[0] <= t.date() - 28 * DAY and all(x.basis_ann is not None for x in daily):
        z_b = mad_z([x.basis_ann for x in daily])
    diff = (
        f.annual - c.basis_ann
        if f.annual is not None and c.basis_ann is not None and c.day >= t.date() - 4 * DAY
        else None
    )
    f = f.model_copy(update={"mad_z_30d": z_f, "perp_cme_spread": diff})
    lfi = None
    if None not in (z_oi, z_f, z_b):
        lfi = 0.45 * z_oi + 0.35 * z_f + 0.20 * z_b
    else:
        issues.add("LFI:INSUFFICIENT_HISTORY_OR_DISPERSION")

    reports = series(CFTC, 45)
    etf = Etf()
    recent = reports[-2:]
    if any(r.observation_date.weekday() != 1 for r in recent) or (
        len(recent) == 2 and recent[1].observation_date - recent[0].observation_date != 7 * DAY
    ):
        issues.add("CFTC:NON_TUESDAY_REPORT")
    elif len(recent) == 2:
        first, last = recent
        d = last.observation_date
        a, b = (r.metadata.get("lev_money_short") for r in recent)
        spot = spots.get(d)
        if spot is None or spot.spot_usd is None:
            issues.add("BTC_USD_SPOT:MISSING_FX_CONVERSION")
        if a is not None and b is not None:
            matched = carry([x for x in contracts if x.day <= d])
            flows = db.query_crypto_etf_flows_pit(t)
            if flows:
                coverage["ETF"] = max(r.release_timestamp for r in flows).isoformat()
            etf = etf_flow(
                d,
                b - a,
                spot.spot_usd if spot else None,
                flows,
                matched.spread if matched.day == d else None,
                matched.slope if matched.day == d else None,
                spot_audit=spot.spot_audit if spot else None,
            )
    if etf.net_flow_usd is None or etf.end_date < t.date() - 10 * DAY:
        issues.add("ETF_CFTC:INCOMPLETE_OR_STALE")
    chains = db.query_crypto_derivatives_pit(t)
    g = Gamma()
    if chains:
        chain = chains[-1]
        obs = datetime.fromisoformat(chain.metadata["observation_ts"])
        coverage["DERIBIT"] = obs.isoformat()
        if obs >= hour(t) - HOUR:
            g = gamma(
                [Option.model_validate(x) for x in chain.metadata["contracts"]], chain.value, obs
            )
    if g.gross_gex_usd_per_1pct is None:
        issues.add("DERIBIT:UNAVAILABLE")
    ratios = series("MKT:ETHBTC", 62)
    eth = _rotation(ratios, t.date() - DAY)
    if eth.risk_appetite_tag == "UNAVAILABLE":
        issues.add("ETHBTC:INCOMPLETE")
    if any(x.metadata.get("provider") == "coinbase" for x in ratios):
        issues.add("ETHBTC:COINBASE_FALLBACK")
    return Snapshot(
        as_of_timestamp=t,
        available=bool(
            current or c.day or etf.end_date or eth.ratio or g.gross_gex_usd_per_1pct is not None
        ),
        degraded_components=sorted(issues),
        data_coverage=coverage,
        carry_basis=c,
        funding=f,
        etf_flow=etf,
        lfi=lfi,
        liquidation=ladder,
        deribit_gamma=g,
        ethbtc_risk_appetite=eth,
    )
