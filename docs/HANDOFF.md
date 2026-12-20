# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 3（体制识别 HMM、无技术风控与美东节律调度）` — Checkpoint 已通过，已合入 `main`
- **工作分支**：`main`（轻量标签 `v0.3-phase3`，已同步推送至 `origin`）
- **更新时间（UTC）**：`2026-12-19 16:15Z`
- **人工 Checkpoint 状态**：`已通过`（6 维特征含 `FRED:BAA10Y`，非对称门槛升险 2 日 / 退回 5 日定稿）

## 2. 数据库 Schema 与 `db.py` 增量（v1.0.0，零 DDL 变更）

- `src/storage/schema.sql` 6 表一字未动：`raw_series`、`bsadf_critical_values`、`criticality_signals`、`facts_snapshots`、`macro_theses`、`mcp_audit_logs`
- **`src/storage/db.py` Phase 3 新增 `macro_theses` 读写方法**：
  - `upsert_macro_thesis(record: MacroThesisRecord) -> None`
  - `query_macro_theses(status: ThesisStatusLiteral | None = "ACTIVE") -> list[MacroThesisRecord]`
  - `update_macro_thesis_status(thesis_id: str, status: ThesisStatusLiteral) -> bool`
- **`mcp_audit_logs` 准备状态**：表结构与 Pydantic 模型 `McpAuditLogRecord`（`src/storage/models.py`）已就绪；Phase 4 仅需在 `db.py` 新增只追加写入方法并在 `src/mcp_server/audit_logger.py` 落盘每次只读调用的 `trace_id`、`snapshot_id`、`response_hash`（零 DDL 变更）。
- **新增 FRED 发布时钟**（`src/config/series_registry.py`）：`FRED:SOFR`（T+1 biz 08:00 ET）、`FRED:IOER`（生效日 09:00 ET）、`FRED:EFFR`（T+1 biz 09:00 ET）、`FRED:BAA10Y`（T+1 biz 17:00 ET）。

## 3. Phase 3 核心模块函数签名

- **`src/analytics/regime_hmm.py`**（6 维特征：`funding_spread_bps`、`ofr_fsi_funding`、`baa10y_spread_bps`、`spy_tlt_corr_60d`、`spy_realized_vol_20d`、`tlt_realized_vol_20d`）：
  - `compute_mad_zscore(values, *, reference_values=None, clip_z=None) -> tuple[np.ndarray, float, float]`
  - `fit_mad_scaler(x_train, columns, *, clip_z=6.0) -> tuple[np.ndarray, MadScalerParams]`
  - `transform_with_mad_scaler(x_values, scaler: MadScalerParams) -> np.ndarray`
  - `splice_policy_floor_rate(iorb_records, ioer_records, *, cutoff_date=date(2021, 7, 29)) -> dict[date, float]`
  - `splice_sofr_rate(nyfed_sofr_records, fred_sofr_records, fred_effr_records=()) -> dict[date, float]`
  - `build_regime_feature_frame(db, as_of_timestamp, *, vol_window=20, corr_window=60) -> tuple[pd.DataFrame, list[DataFreshnessWarning]]`
  - `fit_three_state_hmm(z_train, *, random_state=42, n_iter=200, min_covar=0.05) -> FittedRegimeHMM`
  - `forward_filter_posteriors(model, z_matrix) -> np.ndarray`（全程 log 空间 + `logsumexp`，纯前向因果滤波）
  - `apply_asymmetric_regime_confirmation(raw_states, *, escalate_confirm_days=2, deescalate_confirm_days=5) -> list[RegimeConfirmationStep]`
  - `evaluate_regime_hmm(db, as_of_timestamp, *, plumbing_fallback=None, min_train_obs=120, clip_z=6.0, min_covar=0.05) -> RegimeAssessment`
  - `run_walkforward_hmm_backtest(db, start_date, end_date, *, refit_interval_days=21, min_train_obs=120) -> WalkforwardBacktestReport`
- **`src/analytics/risk_engine.py`**（零技术分析，默认严格只读）：
  - `calculate_volatility_scaled_size(account_equity, max_risk_pct, horizon_vol, *, k_sigma=1.0, direction="LONG", cross_validation_tag=None) -> PositionSizingResult`
  - `audit_effective_independent_bets(weights, vols, normal_corr, crisis_corr, *, asset_names=None, min_enb_threshold=1.5) -> EffectiveBetsAuditResult`
  - `estimate_crisis_correlation_matrix(db, series_ids, as_of_timestamp, *, lookback_days=756, stress_quantile=0.80) -> tuple[np.ndarray, np.ndarray, int]`
  - `evaluate_cross_validation_action(detail, *, plumbing_status, positive_corr_crowded, basis_stable, deanchor_explosive, policy_backstop_active=False, crowding_washed_out=False) -> CrossValidationDecision`（正泡沫 + GREEN + 基差平稳必出 `LIQUIDITY_DRIVEN_MELTUP`）
  - `evaluate_kill_switches(thesis, *, db, as_of_timestamp, plumbing, rates, positioning, criticality, policy_backstop_events=(), mutate_status=False) -> ThesisKillSwitchEvaluation`（Layer 1 WALCL 阈值后缀 `_usd_m`）
  - `evaluate_all_active_theses(db, as_of_timestamp, *, plumbing, rates, positioning, criticality, mutate_status=False) -> list[ThesisKillSwitchEvaluation]`
- **`src/scheduler/jobs.py`**（APScheduler 3.x，`America/New_York`，共享 DuckDB 写锁）：
  - `JOB_REGISTRY`（6 任务：`morning_rates_plumbing`、`afternoon_srf_rrp`、`post_close_market_criticality`、`thursday_h41_liquidity`、`friday_cftc_positioning`、`sunday_offline_bootstrap`——仅周日任务调用 Wild Bootstrap）
  - `build_scheduler(db_path=None, *, background=False, settings=None) -> BaseScheduler`
  - `list_registered_jobs(*, reference_time=None) -> list[ScheduledJobSpec]`
  - `run_job_once(job_id, *, db_path=None, dry_run=False, as_of_timestamp=None, ingestor_overrides=None) -> JobExecutionResult`

## 4. `FactsPayload`（`schema_version = "phase3_v1"`）顶层契约

- 顶层字段：`snapshot_id`、`as_of_timestamp`、`plumbing_status`、`regime`、`cross_validation_tags`、`risk_controls`、`liquidity_plumbing`、`rates_credit`、`fx_offshore`、`positioning_flows`、`criticality`、`data_freshness_warnings`、`metadata`
- **`regime`（`RegimeAssessment`）**：`source`（`"HMM_3STATE_GAUSSIAN"` 或冷启动降级 `"FALLBACK_PLUMBING_PROXY"`，旧占位已移除）、`regime_state`、`raw_regime_state`、`regime_probs`、`pending_regime`、`pending_streak_days`、`feature_zscores`、`feature_values`、`state_risk_scores`、`training_window_obs`
- **`risk_controls`（`RiskControlsReport`）**：`cross_validation_decisions`（逐标的行动与折减倍率）、`active_thesis_evaluations`（默认 `mutate_status=False` 只读评估）、`any_kill_switch_triggered`、`warnings`
- 月末再平衡已修复美国联邦节假日扣减（`2026-12-19` → 剩余 `8` 个交易日，`BUY_EQUITY_SELL_BONDS`）；`rates_credit.hy_oas_bps` 仍保留 `FRED:BAMLH0A0HYM2`。

## 5. 本地 DuckDB 覆盖与验收基准

- **8.5 年历史覆盖**（`2018-04-03` → `2026-12-19`，总 `~72,051` 行，`errors={}`）：`FRED:SOFR`/`NYFED:SOFR=2,175`、`FRED:IOER=1,213`（至 `2021-07-28`）、`FRED:IORB=1,970`（`2021-07-29` 起）、`FRED:BAA10Y=2,174`、`OFR:FSI_FUNDING=2,235`、`MKT:SPY/TLT=2,192`、`NYFED:SRF_TAKEUP=82`（`/rp/results/search.json` 实网 HTTP 200）；`FRED:BAMLH0A0HYM2=786`（ICE 免费版权限近 3 年，仅 `rates_credit.py` 使用）；`NYFED:RDE=0`（优雅降级）。
- **`bsadf_critical_values`（5 条离线标定保留，未重跑在线 Bootstrap）**：`MKT:QQQ`、`MKT:GLD`、`FRED:DGS10`、`MKT:BTC`、`DEANCHOR:QQQ_VS_REAL10Y`。
- **2019–2026 防穿越 HMM 回测**（`2,003` OOS 交易日）：`2019-09`、`2020-03`、`2022-09`、`2024-08`、`2025-04` 全部 5/5 有效非 `CALM`；三态 `CALM 31.30% / FRICTION 52.92% / DELEVERAGING 15.78%`；总切换 `36` 次（年均 **`4.53` 次/年**）；最新风险得分 `CALM -0.3280 < FRICTION +0.0458 < DELEVERAGING +0.8330`。
- **代码质量**：`ruff check src tests` 全绿；`pytest -m "not live"` → **`60 passed, 1 deselected`**；`src/analytics/` 与 `src/scheduler/` 零技术分析污染物。

## 6. Phase 4 待办入口

- 构建只读 `FastMCP` Server（`src/mcp_server/server.py` + `audit_logger.py`，5 Resources + 5 Tools，每次调用写 `mcp_audit_logs`）及 LLM 语义层（`src/reasoning/policy_scorer.py` + `debate_workflow.py`），严格消费不可篡改的 `facts_payload`。
