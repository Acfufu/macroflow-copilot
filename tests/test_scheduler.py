"""Offline unit tests for the US Eastern APScheduler job orchestrator."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

from src.scheduler.jobs import (
    ET_TZ,
    JOB_REGISTRY,
    build_scheduler,
    list_registered_jobs,
    run_job_once,
)
from src.storage.models import RawSeriesRecord


def test_scheduler_timezone_and_bootstrap_isolation(tmp_path: Path) -> None:
    jobs = list_registered_jobs(reference_time=datetime(2026, 12, 18, 12, 0, tzinfo=UTC))
    assert len(jobs) == 6
    for spec in jobs:
        assert spec.timezone == "America/New_York"
        assert spec.next_run_et is not None
        assert spec.next_run_utc is not None

    heavy_jobs = [j.job_id for j in jobs if j.runs_wild_bootstrap]
    assert heavy_jobs == ["sunday_offline_bootstrap"]
    for spec in jobs:
        if spec.job_id != "sunday_offline_bootstrap":
            assert spec.is_offline_heavy is False

    sched = build_scheduler(db_path=tmp_path / "sched.duckdb", background=True)
    assert str(sched.timezone) == str(ET_TZ)
    assert len(sched.get_jobs()) == 6


def test_all_jobs_dry_run_no_network_no_db_mutation(tmp_path: Path) -> None:
    db_file = tmp_path / "dry.duckdb"
    for job_id in JOB_REGISTRY:
        res = run_job_once(job_id, db_path=db_file, dry_run=True)
        assert res.status == "DRY_RUN"
        assert res.dry_run is True
        assert res.rows_upserted == 0
        assert res.details["timezone"] == "America/New_York"
    assert not db_file.exists()


def test_single_job_manual_trigger_mocked(tmp_path: Path) -> None:
    db_file = tmp_path / "manual.duckdb"
    as_of = datetime(2026, 12, 18, 22, 30, tzinfo=UTC)
    sample_rec = RawSeriesRecord(
        series_id="NYFED:SOFR",
        source="NYFED",
        observation_date=date(2026, 12, 18),
        release_timestamp=datetime(2026, 12, 21, 13, 0, tzinfo=UTC),
        value=4.16,
    )
    mock_nyfed = MagicMock()
    mock_nyfed.fetch_reference_rate.return_value = [sample_rec]
    mock_fred = MagicMock()
    mock_fred.fetch_series.return_value = []

    res = run_job_once(
        "morning_rates_plumbing",
        db_path=db_file,
        dry_run=False,
        as_of_timestamp=as_of,
        ingestor_overrides={"nyfed": mock_nyfed, "fred": mock_fred},
    )
    assert res.status == "OK"
    assert res.runs_wild_bootstrap is False
    assert res.rows_upserted >= 1
    assert res.snapshot_id is not None

    # Sunday offline bootstrap invokes injected callable without touching daily paths
    mock_boot = MagicMock(return_value={"QQQ": {"status": "OK", "cv_95": 2.1}})
    res_sun = run_job_once(
        "sunday_offline_bootstrap",
        db_path=db_file,
        dry_run=False,
        as_of_timestamp=as_of,
        ingestor_overrides={"bootstrap_fn": mock_boot},
    )
    assert res_sun.status == "OK"
    assert res_sun.runs_wild_bootstrap is True
    assert res_sun.rows_upserted == 1
    mock_boot.assert_called_once()
