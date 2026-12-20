"""Simple annual rates. Each dated contract is already joined to its PIT inputs."""

from collections.abc import Sequence
from statistics import median

from src.storage.crypto_models import SpotAudit, UsdValuation
from src.storage.models import RawSeriesRecord

from .schemas import Carry, Contract, Funding, Venue


def resolve_usd_spot(
    native: RawSeriesRecord | None,
    legacy: RawSeriesRecord | None,
    fx: RawSeriesRecord | None,
) -> UsdValuation:
    """Resolve one already PIT-filtered day. Never infer a quote from USD_PRICE."""
    if (
        native is not None
        and native.value is not None
        and native.value > 0
        and native.metadata.get("quote_ccy", "USD") == "USD"
    ):
        price = native
        quote = "USD"
    elif legacy is not None and legacy.value is not None and legacy.value > 0:
        price = legacy
        quote = legacy.metadata.get("quote_ccy")
    else:
        return UsdValuation()
    audit = dict(
        observation_date=price.observation_date,
        source=price.series_id,
        provider=price.metadata.get("provider"),
        quote_ccy=quote,
        raw_price=price.value,
        release_timestamp=price.release_timestamp,
    )
    if quote == "USD":
        return UsdValuation(
            spot_usd=price.value, spot_audit=SpotAudit(**audit, conversion_method="NATIVE_USD")
        )
    if (
        quote == "USDT"
        and fx is not None
        and fx.observation_date == price.observation_date
        and fx.value is not None
        and fx.value > 0
        and fx.metadata.get("quote_ccy", "USD") == "USD"
    ):
        return UsdValuation(
            spot_usd=price.value * fx.value,
            spot_audit=SpotAudit(
                **audit,
                conversion_method="PIT_USDT_USD_FX",
                fx_rate=fx.value,
                fx_source=fx.series_id,
                fx_provider=fx.metadata.get("provider"),
                fx_release_timestamp=fx.release_timestamp,
            ),
        )
    return UsdValuation(spot_audit=SpotAudit(**audit))


def mad_z(history: Sequence[float]) -> float | None:
    if not history:
        return None
    center = median(history)
    scale = median(abs(v - center) for v in history)
    return (history[-1] - center) / (1.4826 * scale) if scale else None


def funding(rows: Sequence[Venue]) -> Funding:
    if not rows:
        return Funding()
    total = sum(v.oi_usd for v in rows)
    weights = {v.key: v.oi_usd / total for v in rows}
    if len(weights) != len(rows) or len({v.observation_ts for v in rows}) != 1:
        raise ValueError("Expected one aligned observation per market")
    return Funding(
        annual=sum(weights[v.key] * v.funding_rate_ann for v in rows),
        weights=weights,
        oi_btc=sum(v.oi_btc for v in rows),
    )


def _basis(c: Contract) -> float:
    if c.spot is None:
        raise ValueError("Missing USD spot")
    return (c.price - c.spot) / c.spot * 365 / (c.expiry_date - c.day).days


def carry(rows: Sequence[Contract]) -> Carry:
    if not rows:
        return Carry()
    day = max(c.day for c in rows)
    active = [c for c in rows if c.day == day and (c.expiry_date - day).days > 5]
    if not active:
        return Carry(day=day)
    leg = min(active, key=lambda c: c.expiry_date)
    if leg.spot is None:
        return Carry(day=day, spot_audit=leg.spot_audit)
    basis = _basis(leg)
    spread = basis - leg.sofr if leg.sofr is not None else None
    past = [
        c
        for c in rows
        if c.day < day
        and c.spot is not None
        and c.sofr is not None
        and (c.expiry_date - c.day).days > 5
    ]
    slope = transition = None
    if past:
        prev = max(c.day for c in past)
        same = next((c for c in past if c.day == prev and c.expiry_date == leg.expiry_date), None)
        if same is None:
            transition = "ROLL_TRANSITION"
        elif spread is not None:
            slope = spread - (_basis(same) - same.sofr)
    label = "NEUTRAL" if spread is not None else "UNAVAILABLE"
    if basis < 0:
        label = "BACKWARDATION_STRESS"
    elif spread is not None and spread >= 0.08:
        label = "CARRY_OVERHEATED"
    elif spread is not None and spread <= 0.015 and slope is not None and slope < 0:
        label = "CARRY_UNWIND_ZONE"
    return Carry(
        day=day,
        spot_usd=leg.spot,
        spot_audit=leg.spot_audit,
        contract=f"CME:BTC_FUT_{leg.expiry_date:%Y%m}",
        dte=(leg.expiry_date - day).days,
        basis_ann=basis,
        sofr=leg.sofr,
        spread=spread,
        slope=slope,
        transition=transition,
        label=label,
    )
