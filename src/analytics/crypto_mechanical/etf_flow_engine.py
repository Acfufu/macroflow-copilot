"""Matched CFTC windows, never a trailing five-row ETF sum."""

from collections.abc import Sequence
from datetime import date

import exchange_calendars as xcals

from src.storage.crypto_models import SpotAudit

from .schemas import DAY, Etf, Flow


def etf_flow(
    end: date,
    change: float,
    spot_usd: float | None,
    rows: Sequence[Flow],
    spread: float | None,
    slope: float | None,
    *,
    spot_audit: SpotAudit | None = None,
) -> Etf:
    if end.weekday() != 1 or (spot_usd is not None and spot_usd <= 0):
        raise ValueError("Invalid CFTC window")
    start = end - 7 * DAY
    sessions = {s.date() for s in xcals.get_calendar("XNYS").sessions_in_range(start + DAY, end)}
    # The public feed and the CSV adapter supply TOTAL. Unverified subsets are unusable.
    totals = {
        r.observation_date: r.net_flow_usd
        for r in rows
        if r.ticker == "TOTAL" and r.observation_date in sessions
    }
    delta = change * 5 * spot_usd if spot_usd is not None else None
    fields = dict(
        spot_usd=spot_usd,
        spot_audit=spot_audit,
        start_exclusive=start,
        end_date=end,
        sessions=len(sessions),
        observed=len(totals),
        delta_short_usd=delta,
    )
    if not sessions or sessions != totals.keys():
        return Etf(**fields)
    net = sum(totals.values())
    if delta is None:
        return Etf(**fields, net_flow_usd=net)
    rho = None
    label = "ZERO_FLOW"
    if net > 0:
        rho = min(1.0, max(0.0, delta) / net)
        label = "UNCLASSIFIED_INFLOW"
        if rho < 0.35:
            label = "ORGANIC_SPOT_DEMAND"
        elif rho >= 0.60 and spread is not None and spread >= 0.08:
            label = "CARRY_DRIVEN_FLOW"
    elif net < 0:
        if change < 0 and (
            (spread is not None and spread <= 0.03) or (slope is not None and slope < 0)
        ):
            label = "BASIS_UNWIND_OUTFLOW"
        elif change >= 0 or abs(delta) / abs(net) < 0.35:
            label = "DIRECTIONAL_CAPITULATION"
        else:
            label = "UNCLASSIFIED_OUTFLOW"
    return Etf(**fields, net_flow_usd=net, rho_carry=rho, label=label)
