"""Offline FastAPI TestClient suite and static Zero-TA/Zero-Candlestick compliance checks."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TypeVar

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

from src.api.app import create_app
from src.reasoning.debate_workflow import DebateArgument, MetricCitation, RiskJudgeVerdict
from src.reasoning.llm_client import BaseLLMClient, LLMStructuredResponse, LLMUsage
from src.storage.db import MacroFlowDB
from src.storage.models import (
    CriticalitySignalRecord,
    FactsSnapshotRecord,
    MacroThesisRecord,
)
from tests.test_mcp_server import _make_sample_facts, _seed_snapshot_db, _table_row_counts

TModel = TypeVar("TModel", bound=BaseModel)


class _HallucinatingLLMClient(BaseLLMClient):
    """Test double that injects a fabricated numeric claim to verify hard blocking."""

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        task_name: str = "",
    ) -> LLMStructuredResponse[TModel]:
        del system_prompt, user_prompt
        if response_model is DebateArgument:
            role = "BULL_LIQUIDITY_ANALYST" if "bull" in task_name else "BEAR_BALANCE_SHEET_AUDITOR"
            parsed = DebateArgument(
                role=role,  # type: ignore[arg-type]
                thesis_summary="LPPLS 正泡沫置信度达到 99.7% 即将崩盘。",
                key_points=["Fabricated test claim."],
                criticality_assessment="Unbacked claim.",
                rebuttal_points=[],
                citations=[MetricCitation(metric_key="criticality.QQQ.lppls_pos_ci", cited_value=0.997)],
            )
            return LLMStructuredResponse(
                parsed=parsed,  # type: ignore[arg-type]
                raw_text=parsed.model_dump_json(),
                usage=LLMUsage(provider="mock", model="hallucinator"),
            )
        if response_model is RiskJudgeVerdict:
            parsed = RiskJudgeVerdict(
                executive_summary="Synthetic verdict that must be blocked.",
                regime_and_plumbing_synthesis="Should never be shown.",
                citations=[],
                human_approval_required=True,
            )
            return LLMStructuredResponse(
                parsed=parsed,  # type: ignore[arg-type]
                raw_text=parsed.model_dump_json(),
                usage=LLMUsage(provider="mock", model="hallucinator"),
            )
        raise ValueError(f"Unexpected response_model: {response_model}")


def test_health_and_readonly_route_whitelist() -> None:
    with MacroFlowDB(":memory:") as db:
        db.init_schema()
        app = create_app(db=db)
        client = TestClient(app)

        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["read_only"] is True
        assert body["connection_mode"] == "short_lived_per_request"
        assert body["db_available"] is True

        forbidden_methods = {"PUT", "PATCH", "DELETE"}
        forbidden_path_tokens = ("order", "trade", "broker", "execute", "submit", "cancel")
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            methods = set(route.methods or set())
            assert not (methods & forbidden_methods), f"Forbidden HTTP verb on {route.path}: {methods}"
            path_l = route.path.lower()
            for tok in forbidden_path_tokens:
                assert tok not in path_l, f"Forbidden execution route detected: {route.path}"


def test_empty_db_graceful_degradation() -> None:
    with MacroFlowDB(":memory:") as db:
        db.init_schema()
        client = TestClient(create_app(db=db))

        resp = client.get("/api/v1/snapshot/latest")
        assert resp.status_code == 200
        body = resp.json()
        assert body["available"] is False
        assert body["snapshot"] is None
        assert any(w["code"] == "NO_PERSISTED_SNAPSHOT" for w in body["data_freshness_warnings"])

        assert client.get("/api/v1/snapshots").json()["count"] == 0
        assert client.get("/api/v1/plumbing/net-liquidity").json()["available"] is False
        assert client.get("/api/v1/rates-credit").json()["available"] is False
        assert client.get("/api/v1/criticality").json()["available"] is False
        assert _table_row_counts(db)["facts_snapshots"] == 0


def test_snapshot_endpoints_and_history_lookup() -> None:
    facts1 = _make_sample_facts(datetime(2026, 12, 17, 22, 0, 0, tzinfo=UTC))
    facts1 = facts1.model_copy(update={"snapshot_id": "snap_older_001"})
    facts2 = _make_sample_facts(datetime(2026, 12, 18, 22, 0, 0, tzinfo=UTC))
    facts2 = facts2.model_copy(update={"snapshot_id": "snap_newer_002"})

    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts1)
        _seed_snapshot_db(db, facts2)
        client = TestClient(create_app(db=db))

        latest = client.get("/api/v1/snapshot/latest")
        assert latest.status_code == 200
        assert latest.json()["snapshot_id"] == "snap_newer_002"

        listing = client.get("/api/v1/snapshots?limit=10")
        assert listing.status_code == 200
        snaps = listing.json()["snapshots"]
        assert [s["snapshot_id"] for s in snaps] == ["snap_newer_002", "snap_older_001"]

        older = client.get("/api/v1/snapshots/snap_older_001")
        assert older.status_code == 200
        assert older.json()["snapshot"]["snapshot_id"] == "snap_older_001"

        missing = client.get("/api/v1/snapshots/does_not_exist")
        assert missing.status_code == 404

        # Pure GET snapshot endpoints must produce ZERO audit log writes.
        assert len(db.query_mcp_audit_logs(limit=50)) == 0


def test_plumbing_rates_and_criticality_history_readonly() -> None:
    facts = _make_sample_facts(datetime(2026, 12, 18, 22, 0, 0, tzinfo=UTC))
    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts)
        db.upsert_criticality_signals(
            [
                CriticalitySignalRecord(
                    series_id="MKT:QQQ",
                    track_type="ASSET_PRICE",
                    as_of_date=date(2026, 12, 17),
                    bsadf_stat=1.05,
                    bsadf_cv95=2.10,
                    bsadf_cv99=2.85,
                    bsadf_regime="NORMAL",
                    lppls_pos_ci=0.10,
                    lppls_neg_ci=0.02,
                    valid_windows_count=2,
                    total_windows_count=100,
                ),
                CriticalitySignalRecord(
                    series_id="MKT:QQQ",
                    track_type="ASSET_PRICE",
                    as_of_date=date(2026, 12, 18),
                    bsadf_stat=1.15,
                    bsadf_cv95=2.10,
                    bsadf_cv99=2.85,
                    bsadf_regime="NORMAL",
                    lppls_pos_ci=0.12,
                    lppls_neg_ci=0.03,
                    valid_windows_count=2,
                    total_windows_count=100,
                ),
            ]
        )
        client = TestClient(create_app(db=db))

        plumb = client.get("/api/v1/plumbing/net-liquidity?limit=100")
        assert plumb.status_code == 200
        assert "WALCL - WDTGAL - RRPONTSYD" in plumb.json()["formula_note"]
        assert "WTREGEN" in plumb.json()["formula_note"]
        assert len(plumb.json()["net_liquidity_history"]) == 1

        rc = client.get("/api/v1/rates-credit")
        assert rc.status_code == 200
        assert rc.json()["fx_offshore"]["basis"]["basis_bps"] == -1.89

        crit = client.get("/api/v1/criticality")
        assert crit.status_code == 200
        assert "QQQ" in crit.json()["criticality"]["assets"]

        hist = client.get("/api/v1/criticality/QQQ/history?limit=30")
        assert hist.status_code == 200
        hb = hist.json()
        assert hb["online_bootstrap_executed"] is False
        assert hb["gsadf_live_triggered"] is False
        assert hb["count"] == 2
        assert hb["history"][-1]["bsadf_stat"] == 1.15

        bad = client.get("/api/v1/criticality/UNKNOWN_TICKER/history")
        assert bad.status_code == 422

        # Pure GET endpoints must NOT write mcp_audit_logs.
        assert len(db.query_mcp_audit_logs(limit=50)) == 0


def test_kill_switches_strict_readonly_and_audit_log() -> None:
    facts = _make_sample_facts(
        datetime(2026, 12, 18, 22, 0, 0, tzinfo=UTC),
        plumbing_status="GREEN",
    )
    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts)
        db.upsert_macro_thesis(
            MacroThesisRecord(
                thesis_id="th_api_001",
                created_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC),
                instrument="QQQ",
                direction="SHORT",
                sizing_params={"equity": 100000.0},
                kill_switches={"policy_backstop": {"active": True}},
                status="ACTIVE",
            )
        )
        before_counts = _table_row_counts(db)
        client = TestClient(create_app(db=db))

        resp = client.get("/api/v1/risk/kill-switches")
        assert resp.status_code == 200
        body = resp.json()
        assert body["read_only"] is True
        assert body["mutate_status_locked"] is False
        assert body["any_kill_switch_triggered"] is True
        assert len(body["layer_contexts"]) == 4
        assert body["active_thesis_evaluations"][0]["status_mutated"] is False

        # Business table status must remain untouched.
        theses = db.query_macro_theses(status="ACTIVE")
        assert len(theses) == 1
        assert theses[0].status == "ACTIVE"
        assert _table_row_counts(db) == before_counts

        # Audited call MUST log trace_id into mcp_audit_logs.
        logs = db.query_mcp_audit_logs(limit=10)
        assert len(logs) == 1
        assert logs[0].trace_id == body["trace_id"]


def test_simulate_deleveraging_golden_and_curve() -> None:
    facts = _make_sample_facts()
    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts)
        client = TestClient(create_app(db=db))

        resp = client.post(
            "/api/v1/simulate/deleveraging",
            json={
                "rho_old": -0.35,
                "rho_new": 0.50,
                "vol_multiplier": 1.0,
                "target_vol": 0.10,
                "equity_vol": 0.12,
                "bond_vol": 0.055,
                "rp_pool_bn": 400.0,
                "vc_pool_bn": 300.0,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        rp = body["result"]["risk_parity"]
        assert abs(rp["before"]["gross_leverage"] * 100.0 - 232.6) <= 0.2
        assert abs(rp["after"]["gross_leverage"] * 100.0 - 153.1) <= 0.2
        assert abs(rp["forced_deleveraging_pct"] - 34.2) <= 0.2
        assert len(body["rho_curve"]) == 29

        logs = db.query_mcp_audit_logs(limit=10)
        assert any(log.trace_id == body["trace_id"] for log in logs)


def test_simulate_position_size_golden_and_cv_guards() -> None:
    facts = _make_sample_facts(qqq_tag="HIGH_FRAGILITY_PHASE_TRANSITION", qqq_pos_alert=True)
    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts)
        client = TestClient(create_app(db=db))

        golden = client.post(
            "/api/v1/simulate/position-size",
            json={
                "equity": 100000.0,
                "max_risk_pct": 0.02,
                "horizon_vol": 0.076,
                "k_sigma": 1.0,
                "direction": "LONG",
            },
        )
        assert golden.status_code == 200
        assert golden.json()["result"]["adjusted_notional_usd"] == 26315.79

        fragile = client.post(
            "/api/v1/simulate/position-size",
            json={
                "equity": 100000.0,
                "max_risk_pct": 0.02,
                "horizon_vol": 0.076,
                "k_sigma": 1.0,
                "direction": "LONG",
                "asset_key": "QQQ",
            },
        )
        assert fragile.status_code == 200
        fr = fragile.json()["result"]
        assert abs(fr["adjusted_notional_usd"] - 13157.89) <= 0.02
        assert fr["forbid_chasing_highs"] is True

        meltup = client.post(
            "/api/v1/simulate/position-size",
            json={
                "equity": 100000.0,
                "max_risk_pct": 0.02,
                "horizon_vol": 0.076,
                "k_sigma": 1.0,
                "direction": "SHORT",
                "cross_validation_tag": "LIQUIDITY_DRIVEN_MELTUP",
            },
        )
        assert meltup.status_code == 200
        assert meltup.json()["result"]["forbid_naked_short"] is True


def test_debate_run_mock_approved_and_strict_block_locked() -> None:
    facts = _make_sample_facts(qqq_tag="LIQUIDITY_DRIVEN_MELTUP", qqq_pos_alert=True)
    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts)
        client = TestClient(create_app(db=db))

        # Request body MUST NOT accept strict_block override.
        reject = client.post(
            "/api/v1/debate/run",
            json={"provider": "mock", "strict_block": False},
        )
        assert reject.status_code == 422

        ok = client.post("/api/v1/debate/run", json={"provider": "mock"})
        assert ok.status_code == 200
        ob = ok.json()
        assert ob["strict_block_enforced"] is True
        assert ob["human_approval_required"] is True
        assert ob["report"]["status"] == "APPROVED_FOR_HUMAN_REVIEW"
        assert ob["report"]["consistency_audit"]["passed"] is True
        assert ob["report"]["judge_verdict"] is not None
        assert ob["markdown"] is not None

        # Cached read via GET /debate/latest must hit in-memory cache with zero DB writes.
        cached = client.get("/api/v1/debate/latest?provider=mock")
        assert cached.status_code == 200
        assert cached.json()["cached"] is True
        assert len(db.query_mcp_audit_logs(limit=10)) == 0

    # Hallucinating LLM MUST be blocked and judge_verdict scrubbed.
    with MacroFlowDB(":memory:") as db:
        _seed_snapshot_db(db, facts)
        bad_client = TestClient(create_app(db=db, llm_client=_HallucinatingLLMClient()))
        blocked = bad_client.post("/api/v1/debate/run", json={"provider": "mock"})
        assert blocked.status_code == 200
        bb = blocked.json()
        assert bb["report"]["status"] == "BLOCKED_HALLUCINATION_DETECTED"
        assert bb["report"]["verdict_approved_for_display"] is False
        assert bb["report"]["judge_verdict"] is None
        assert len(bb["report"]["consistency_audit"]["violations"]) > 0


def test_windows_short_lived_lock_release_and_concurrent_requests(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent_api.duckdb"
    facts = _make_sample_facts()
    with MacroFlowDB(db_path) as db:
        _seed_snapshot_db(db, facts)

    client = TestClient(create_app(db_path=db_path))

    def _hit(idx: int) -> int:
        if idx % 3 == 0:
            return client.get("/api/v1/snapshot/latest").status_code
        if idx % 3 == 1:
            return client.get("/api/v1/risk/kill-switches").status_code
        return client.get("/api/v1/plumbing/net-liquidity").status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(_hit, range(12)))
    assert all(c == 200 for c in codes)

    # Immediately open an independent write connection to prove zero lingering file lock.
    with MacroFlowDB(db_path) as writer:
        extra = facts.model_copy(update={"snapshot_id": "snap_lock_release_check"})
        writer.upsert_facts_snapshot(
            FactsSnapshotRecord(
                snapshot_id=extra.snapshot_id,
                as_of_timestamp=extra.as_of_timestamp,
                regime_state=extra.regime.regime_state,
                regime_probs=extra.regime.regime_probs,
                plumbing_status=extra.plumbing_status,
                payload=extra.model_dump(mode="json"),
            )
        )
        assert writer.get_facts_snapshot_by_id("snap_lock_release_check") is not None


def test_static_zero_candlestick_and_zero_ta_compliance() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    scan_dirs = [repo_root / "src" / "api", repo_root / "web" / "src"]

    # Word-boundary regex avoids false positives on normal English words (e.g. "normal", "email", "markLine").
    ta_word_re = re.compile(
        r"\b(?:RSI|MACD|EMA|SMA|KDJ|VWAP|OBV|STOCH|ICHIMOKU|FIBONACCI|kline|klinecharts)\b",
        re.IGNORECASE,
    )
    explicit_forbidden_tokens = (
        "candlestick",
        "CandlestickChart",
        "lightweight-charts",
        "tradingview",
        "bollinger",
        "均线",
        "布林带",
        "金叉",
        "死叉",
        "头肩顶",
        "头肩底",
    )

    scanned_files = 0
    for root in scan_dirs:
        if not root.exists():
            continue
        for file_path in root.rglob("*"):
            if file_path.suffix not in {".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".mjs"}:
                continue
            scanned_files += 1
            text = file_path.read_text(encoding="utf-8")
            word_hit = ta_word_re.search(text)
            assert word_hit is None, f"Forbidden TA term {word_hit.group(0)!r} in {file_path}"
            text_l = text.lower()
            for tok in explicit_forbidden_tokens:
                assert tok.lower() not in text_l, f"Forbidden token {tok!r} in {file_path}"

    assert scanned_files > 0

    pkg_json_path = repo_root / "web" / "package.json"
    if pkg_json_path.exists():
        pkg = json.loads(pkg_json_path.read_text(encoding="utf-8"))
        all_deps = {
            **pkg.get("dependencies", {}),
            **pkg.get("devDependencies", {}),
        }
        dep_names = " ".join(all_deps.keys()).lower()
        for bad_pkg in ("lightweight-charts", "tradingview", "klinecharts", "talib", "technicalindicators"):
            assert bad_pkg not in dep_names, f"Forbidden charting/TA package in package.json: {bad_pkg}"
