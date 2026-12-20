# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 3（体制识别 HMM、无技术风控与美东节律调度）` — Checkpoint 已通过，已合入 `main`
- **工作分支**：`main`（`v0.3-phase3` + `chore/data-coverage-tier-guard` 已合入并推送 `origin`）
- **更新时间（UTC）**：`2026-12-20 00:46Z`
- **人工 Checkpoint 状态**：`已通过`（6 维特征含 `FRED:BAA10Y`；升险 2 日 / 退回 5 日；全库 Tier 1/2 防截断验收通过）

## 2. 数据库 Schema 与 `db.py` 增量（v1.0.0，零 DDL 变更）

- `src/storage/schema.sql` 6 表一字未动：`raw_series`、`bsadf_critical_values`、`criticality_signals`、`facts_snapshots`、`macro_theses`、`mcp_audit_logs`
- **`src/storage/db.py` Phase 3 新增 `macro_theses` 读写方法**：
  - `upsert_macro_thesis(record: MacroThesisRecord) -> None`
  - `query_macro_theses(status: ThesisStatusLiteral | None = "ACTIVE") -> list[MacroThesisRecord]`
  - `update_macro_thesis_status(thesis_id: str, status: ThesisStatusLiteral) -> bool`
- **`mcp_audit_logs` 准备状态**：表结构与 Pydantic 模型 `McpAuditLogRecord`（`src/storage/models.py`）已就绪；Phase 4 仅需在 `db.py` 新增只追加写入方法并在 `src/mcp_server/audit_logger.py` 落盘每次只读调用的 `trace_id`、`snapshot_id`、`response_hash`（零 DDL 变更）。
- **新增 FRED 发布时钟与 Tier 1/2 分层守卫**（`src/config/series_registry.py`）：`FRED:SOFR`（T+1 biz 08:00 ET）、`FRED:IOER`（生效日 09:00 ET）、`FRED:EFFR`（T+1 biz 09:00 ET）、`FRED:BAA10Y`（T+1 biz 17:00 ET）；固化 `TIER1_BACKBONE_SERIES`、`TIER2_OVERLAY_SERIES = {"FRED:BAMLH0A0HYM2", "NYFED:RDE"}` 及 `assert_no_tier2_in_backbone()`（严禁 Tier 2 进入主干 `dropna`）。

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
- **`src/analytics/feature_panel.py`**（双层防截断 PIT 面板）：`align_series_pit_asof()`（严格按 `release_timestamp <= min(as_of_utc, t_eod_utc)` 对齐，严禁按 `observation_date` ffill）、`compute_cftc_pit_rolling_percentiles(window_weeks=156)`、`build_long_horizon_research_panel(db, as_of_timestamp, start_date=date(2018, 4, 3), include_tier2=True)`（Tier 1 主干独立 `dropna`，Tier 2 `LEFT JOIN` + `<col>__available` 掩码）。
- **历史采集器加固**：`treasury_fiscal.py` 兼容三代 TGA 历史账户名（`Federal Reserve Account` → `TGA` → `TGA Closing Balance`）；`nyfed_markets.py` 区分隔夜/定期回购（`SRF_TAKEUP.value` 仅计隔夜，`term_repo_usd_m`/`total_repo_usd_m` 存 `metadata`）+ `fill_zero_repo_business_days()` 防覆盖安全锁。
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

- **全库历史覆盖（无断档）**：
  - `CFTC:TFF_{FUT,CMB}`（4 追踪合约）：**`2015-01-06` → `2026-12-16`**（各 `625` 周，支撑 2018 起 156 周滚动分位）；
  - `TREASURY:DTS_TGA`：**`2018-04-03` → `2026-12-17`**（`2,187` 日，周三对账 `FRED:WDTGAL` 匹配 `447/455`、`98.24%`，中位/最大绝对差均 **`0.00 USD_M`**）；
  - `NYFED:SRF_TAKEUP` & `ONRRP_TAKEUP`：**`2018-04-03` → `2026-12-18`**（各 `2,185` 日，重复日 `0`，`2019-09-17` 隔夜 `53,150.0` / `2020-03-17` 隔夜 `152,750.0` + 定期 `45,000.0`）；
  - `MKT:BTC`：**`2018-04-03` → `2026-12-18`**（`3,182` 个 365 UTC 自然日）；其余 Tier 1 主干（`FRED:SOFR`/`IOER`/`IORB`/`BAA10Y`/`OFR:FSI_FUNDING`/`MKT:SPY/TLT` 等）全部 `2018-04-03` 起无缝覆盖；仅 `FRED:BAMLH0A0HYM2`（`2023-12-19..2026-12-17`，`786` 日，Tier 2）与 `NYFED:RDE`（`0` 行，降级）受限。
- **双层研究面板**：共 **`2,124` 个 Tier 1 交易日**（`2018-06-27` → `2026-12-18`，零截断；`hy_oas_bps__available = 748 / 2,124`）。
- **`bsadf_critical_values`（5 条离线标定保留）**：`MKT:QQQ`、`MKT:GLD`、`FRED:DGS10`、`MKT:BTC`、`DEANCHOR:QQQ_VS_REAL10Y`。
- **2019–2026 防穿越 HMM 回测**（`2,003` OOS 交易日）：5/5 断层窗口有效非 `CALM`，年均切换 `4.53` 次/年，最新得分 `CALM -0.3280 < FRICTION +0.0458 < DELEVERAGING +0.8330`。
- **代码质量**：`ruff check src tests` 全绿；`pytest -m "not live"` → **`65 passed, 1 deselected`**；`src/analytics/` 与 `src/scheduler/` 零技术分析污染物。

## 6. Phase 4 待办入口

- 构建只读 `FastMCP` Server（`src/mcp_server/server.py` + `audit_logger.py`，5 Resources + 5 Tools，每次调用写 `mcp_audit_logs`）及 LLM 语义层（`src/reasoning/policy_scorer.py` + `debate_workflow.py`），严格消费不可篡改的 `facts_payload`。
