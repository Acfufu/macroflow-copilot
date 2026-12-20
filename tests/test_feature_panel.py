"""Offline unit tests for two-tier PIT research feature panel and anti-truncation guards."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from src.analytics.feature_panel import build_long_horizon_research_panel
from src.config.series_registry import assert_no_tier2_in_backbone
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord


def _seed_tier1_panel_db(
    db: MacroFlowDB,
    *,
    start: date = date(2019, 11, 1),
    n_bdays: int = 120,
) -> list[date]:
    rng = np.random.default_rng(2020)
    bdays: list[date] = []
    cur = start
    while len(bdays) < n_bdays:
        if cur.weekday() < 5:
            bdays.append(cur)
        cur += timedelta(days=1)

    spy = 300.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, len(bdays))))
    tlt = 140.0 * np.exp(np.cumsum(rng.normal(0.0, 0.007, len(bdays))))
    rows: list[RawSeriesRecord] = []

    for i, d in enumerate(bdays):
        rel = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        rows.extend(
            [
                RawSeriesRecord(series_id="MKT:SPY", source="MARKET", observation_date=d, release_timestamp=rel, value=float(spy[i])),
                RawSeriesRecord(series_id="MKT:TLT", source="MARKET", observation_date=d, release_timestamp=rel, value=float(tlt[i])),
                RawSeriesRecord(series_id="NYFED:SOFR", source="NYFED", observation_date=d, release_timestamp=rel, value=1.55),
                RawSeriesRecord(series_id="FRED:IOER", source="FRED", observation_date=d, release_timestamp=rel, value=1.55),
                RawSeriesRecord(series_id="OFR:FSI_FUNDING", source="OFR", observation_date=d, release_timestamp=rel, value=-0.2),
                RawSeriesRecord(series_id="FRED:BAA10Y", source="FRED", observation_date=d, release_timestamp=rel, value=2.10),
                RawSeriesRecord(series_id="FRED:DGS10", source="FRED", observation_date=d, release_timestamp=rel, value=1.80),
                RawSeriesRecord(series_id="FRED:DGS2", source="FRED", observation_date=d, release_timestamp=rel, value=1.50),
                RawSeriesRecord(series_id="FRED:T10YIE", source="FRED", observation_date=d, release_timestamp=rel, value=1.70),
                RawSeriesRecord(series_id="FRED:DTWEXBGS", source="FRED", observation_date=d, release_timestamp=rel, value=115.0),
                RawSeriesRecord(series_id="TREASURY:DTS_TGA", source="TREASURY", observation_date=d, release_timestamp=rel, value=400_000.0),
                RawSeriesRecord(series_id="NYFED:SRF_TAKEUP", source="NYFED", observation_date=d, release_timestamp=rel, value=0.0),
            ]
        )
        if d.weekday() == 2:  # Wednesday H.4.1 released Thu 16:30 ET (21:30 UTC)
            thu = d + timedelta(days=1)
            rel_h41 = datetime(thu.year, thu.month, thu.day, 21, 30, tzinfo=UTC)
            rows.extend(
                [
                    RawSeriesRecord(series_id="FRED:WALCL", source="FRED", observation_date=d, release_timestamp=rel_h41, value=4_200_000.0),
                    RawSeriesRecord(series_id="FRED:WDTGAL", source="FRED", observation_date=d, release_timestamp=rel_h41, value=400_000.0),
                    RawSeriesRecord(series_id="FRED:RRPONTSYD", source="FRED", observation_date=d, release_timestamp=rel_h41, value=10_000.0),
                ]
            )
    db.upsert_raw_series(rows)
    return bdays


def test_tier1_guard_blocks_bamlh0a0hym2() -> None:
    with pytest.raises(ValueError, match="BAMLH0A0HYM2"):
        assert_no_tier2_in_backbone(["FRED:BAA10Y", "FRED:BAMLH0A0HYM2"])
    with pytest.raises(ValueError, match="NYFED:RDE"):
        assert_no_tier2_in_backbone(["NYFED:RDE"])
    # Tier 1 series pass cleanly
    assert_no_tier2_in_backbone(["FRED:BAA10Y", "FED:EBP", "FRED:SOFR"])


def test_tier2_left_join_never_truncates_tier1_and_sets_availability_mask(db: MacroFlowDB) -> None:
    bdays = _seed_tier1_panel_db(db, start=date(2019, 11, 1), n_bdays=120)
    rows: list[RawSeriesRecord] = [
        RawSeriesRecord(
            series_id="FED:EBP",
            source="FED",
            observation_date=date(2020, 1, 1),
            release_timestamp=datetime(2020, 2, 18, 17, 0, tzinfo=UTC),
            value=0.10,
        ),
        RawSeriesRecord(
            series_id="FED:EBP",
            source="FED",
            observation_date=date(2020, 2, 1),
            release_timestamp=datetime(2020, 3, 16, 16, 0, tzinfo=UTC),
            value=0.25,
        ),
        RawSeriesRecord(
            series_id="FED:EBP",
            source="FED",
            observation_date=date(2020, 3, 1),
            release_timestamp=datetime(2020, 4, 15, 16, 0, tzinfo=UTC),
            value=1.99,
        ),
    ]
    # Weekly CFTC every Tuesday
    tue = date(2020, 1, 7)
    while tue <= bdays[-1]:
        fri = tue + timedelta(days=3)
        rel_cftc = datetime(fri.year, fri.month, fri.day, 20, 30, tzinfo=UTC)
        for sid in (
            "CFTC:TFF_FUT_043602",
            "CFTC:TFF_FUT_13874A",
            "CFTC:TFF_FUT_097741",
            "CFTC:TFF_FUT_099741",
        ):
            val = 10_000.0 if tue == date(2020, 2, 25) else (99_999.0 if tue == date(2020, 3, 3) else 5_000.0)
            rows.append(
                RawSeriesRecord(
                    series_id=sid,
                    source="CFTC",
                    observation_date=tue,
                    release_timestamp=rel_cftc,
                    value=val,
                    metadata={"lev_money_net": val},
                )
            )
        tue += timedelta(days=7)

    # Inject SHORT Tier 2 overlay ONLY on last 10 trading days
    for d in bdays[-10:]:
        rows.append(
            RawSeriesRecord(
                series_id="FRED:BAMLH0A0HYM2",
                source="FRED",
                observation_date=d,
                release_timestamp=datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC),
                value=4.50,
            )
        )
    db.upsert_raw_series(rows)

    as_of = datetime(bdays[-1].year, bdays[-1].month, bdays[-1].day, 23, 59, tzinfo=UTC)
    p_t1 = build_long_horizon_research_panel(db, as_of, start_date=date(2020, 2, 18), include_tier2=False)
    p_t2 = build_long_horizon_research_panel(db, as_of, start_date=date(2020, 2, 18), include_tier2=True)

    # ZERO row truncation from short Tier 2 series!
    assert len(p_t2) == len(p_t1)
    assert len(p_t2) >= 40
    assert int(p_t2["hy_oas_bps__available"].sum()) == 10
    assert np.all(np.isnan(p_t2.iloc[:-10]["hy_oas_bps"].to_numpy()))
    assert np.all(p_t2.iloc[-10:]["hy_oas_bps"].to_numpy() == pytest.approx(450.0))


def test_strict_pit_asof_no_ebp_or_cftc_lookahead(db: MacroFlowDB) -> None:
    bdays = _seed_tier1_panel_db(db, start=date(2019, 11, 1), n_bdays=130)
    rows: list[RawSeriesRecord] = [
        # 2020-01 EBP released 2020-02-18 -> visible on 2020-03-05
        RawSeriesRecord(
            series_id="FED:EBP",
            source="FED",
            observation_date=date(2020, 1, 1),
            release_timestamp=datetime(2020, 2, 18, 17, 0, tzinfo=UTC),
            value=0.12,
        ),
        # 2020-03 EBP (observation_date=2020-03-01) released 2020-04-15 -> MUST NOT appear on 2020-03-05!
        RawSeriesRecord(
            series_id="FED:EBP",
            source="FED",
            observation_date=date(2020, 3, 1),
            release_timestamp=datetime(2020, 4, 15, 16, 0, tzinfo=UTC),
            value=2.50,
        ),
    ]
    # Seed weekly CFTC continuously through bdays[-1], with exact sentinel values on Feb 25 / Mar 3
    tue = date(2020, 2, 18)
    while tue <= bdays[-1]:
        fri = tue + timedelta(days=3)
        rel_cftc = datetime(fri.year, fri.month, fri.day, 20, 30, tzinfo=UTC)
        if tue == date(2020, 2, 25):
            val = 12_345.0
        elif tue == date(2020, 3, 3):
            val = 88_888.0
        elif tue == date(2020, 3, 10):
            val = 50_000.0
        else:
            val = 1_000.0
        for sid in (
            "CFTC:TFF_FUT_043602",
            "CFTC:TFF_FUT_13874A",
            "CFTC:TFF_FUT_097741",
            "CFTC:TFF_FUT_099741",
        ):
            rows.append(
                RawSeriesRecord(
                    series_id=sid,
                    source="CFTC",
                    observation_date=tue,
                    release_timestamp=rel_cftc,
                    value=val,
                    metadata={"lev_money_net": val},
                )
            )
        tue += timedelta(days=7)
    db.upsert_raw_series(rows)

    as_of = datetime(bdays[-1].year, bdays[-1].month, bdays[-1].day, 23, 59, tzinfo=UTC)
    panel = build_long_horizon_research_panel(db, as_of, start_date=date(2020, 2, 21), include_tier2=True)

    # On 2020-03-05: MUST see 2020-01 EBP (12.0 bps), NEVER 2020-03 EBP (250.0 bps released 2020-04-15)
    assert date(2020, 3, 5) in panel.index
    assert panel.loc[date(2020, 3, 5), "fed_ebp_bps"] == pytest.approx(12.0)

    # On Wednesday 2020-03-04: MUST see prior week's 2020-02-25 CFTC (12,345), NEVER Tuesday's 2020-03-03 (88,888)
    assert date(2020, 3, 4) in panel.index
    assert panel.loc[date(2020, 3, 4), "cftc_sp500_lev_net"] == pytest.approx(12_345.0)

    # On Friday 2020-03-06 (released at 15:30 ET = 20:30 UTC <= eod): NOW sees 88,888
    assert date(2020, 3, 6) in panel.index
    assert panel.loc[date(2020, 3, 6), "cftc_sp500_lev_net"] == pytest.approx(88_888.0)

    # Once 2020-04-15 arrives, EBP jumps to 250.0 bps
    assert date(2020, 4, 15) in panel.index
    assert panel.loc[date(2020, 4, 15), "fed_ebp_bps"] == pytest.approx(250.0)
