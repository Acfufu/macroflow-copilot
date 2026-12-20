"""Symmetric, synthetic liquidation exposure and unsigned Black-Scholes gamma."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from math import pi, sqrt

import numpy as np
from scipy.optimize import brentq

from .schemas import HOUR, Gamma, Ladder, Option, Venue


def liquidation(rows: Sequence[Venue]) -> Ladder:
    if not rows:
        return Ladder()
    end = max(v.observation_ts for v in rows)
    history: dict[str, dict[datetime, Venue]] = defaultdict(dict)
    for v in rows:
        history[v.key][v.observation_ts] = v
    active = [market for market in history.values() if end in market]
    # A 720-delta window needs a preceding level. Never bridge missing hours.
    times = [end - i * HOUR for i in range(721)]
    hours = sum(all(t in market for market in active) for t in times)
    if hours < 721:
        return Ladder(hours=max(0, hours - 1))
    levels: dict[int, tuple[float, float]] = {}
    for leverage, weight in ((5, 0.35), (10, 0.35), (20, 0.20), (50, 0.10)):
        down = up = 0.0
        for market in active:
            spot = market[end].spot_price
            for i, t in enumerate(times[:-1]):
                entry = market[t].spot_price
                increase = market[t].oi_usd - market[t - HOUR].oi_usd
                if increase <= 0:
                    continue
                size = increase * 0.5 * weight * 2 ** (-i / 168)
                if 0.98 * spot <= entry * (1 - 1 / leverage + 0.005) <= spot:
                    down += size
                if spot <= entry * (1 + 1 / leverage - 0.005) <= 1.02 * spot:
                    up += size
        levels[leverage] = (down, up)
    long = sum(pair[0] for pair in levels.values())
    short = sum(pair[1] for pair in levels.values())
    bids = [m[end].bid_depth_2pct_usd for m in active]
    asks = [m[end].ask_depth_2pct_usd for m in active]
    bid = sum(bids) if all(bids) else None
    ask = sum(asks) if all(asks) else None
    return Ladder(
        hours=720,
        down_usd=long,
        up_usd=short,
        levels_usd=levels,
        bid_depth_2pct_usd=bid,
        ask_depth_2pct_usd=ask,
        cir_down=long / bid if bid else None,
        cir_up=short / ask if ask else None,
    )


def gamma(options: Sequence[Option], spot: float, ts: datetime) -> Gamma:
    legs = [o for o in options if o.expiry > ts]
    if not legs or spot <= 0:
        return Gamma()
    strikes = np.array([o.strike for o in legs])
    widths = np.array([o.iv * sqrt((o.expiry - ts).total_seconds() / 31536000) for o in legs])
    sizes = np.array([o.oi * o.multiplier * (1 if o.kind == "C" else -1) for o in legs])

    # Zero carry scenario; contract IV, OI and time held fixed under spot shocks.
    def values(s: float) -> np.ndarray:
        d1 = np.log(s / strikes) / widths + widths / 2
        return sizes * np.exp(-0.5 * d1 * d1) * s * 0.01 / (widths * sqrt(2 * pi))

    def net(s: float) -> float:
        return float(values(s).sum())

    # Only bracket sign changes inside the observed strike range. Zero plateaus
    # or multiple crossings give no unique, defensible flip.
    grid = np.unique(np.concatenate((strikes, np.geomspace(min(strikes), max(strikes), 513))))
    nonzero = [(x, y) for x in grid if (y := net(x)) != 0]
    intervals = [
        (a, b) for (a, u), (b, v) in zip(nonzero, nonzero[1:], strict=False) if (u > 0) != (v > 0)
    ]
    flip = brentq(net, *intervals[0]) if len(intervals) == 1 else None
    current = values(spot)
    breakdown: dict[str, float] = defaultdict(float)
    for o, val in zip(legs, current, strict=True):
        breakdown[f"{o.expiry.isoformat()}:{o.strike}"] += abs(float(val))
    return Gamma(
        gross_gex_usd_per_1pct=float(abs(current).sum()),
        assumed_net_gex_usd_per_1pct=net(spot),
        deribit_gamma_flip=flip,
        by_expiry_strike=dict(breakdown),
    )
