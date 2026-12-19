# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 2（确定性金融与临界态计算内核）` — Checkpoint 已通过，已合入 `main`
- **工作分支**：`main`（轻量标签 `v0.2-phase2`）
- **更新时间（UTC）**：`2026-12-19 15:22Z`
- **人工 Checkpoint 状态**：`已通过`

## 2. 数据库 Schema 与存储增量（v1.0.0，零 DDL 变更）

- 文件：`src/storage/schema.sql`（6 张核心表未修改：`raw_series`、`bsadf_critical_values`、`criticality_signals`、`facts_snapshots`、`macro_theses`、`mcp_audit_logs`）
- `src/storage/db.py` 新增方法：`upsert_bsadf_critical_values()`、`query_latest_bsadf_cv()`、`upsert_criticality_signals()`、`query_criticality_history()`、`upsert_facts_snapshot()`、`get_latest_facts_snapshot()`
- `src/ingestion/nyfed_markets.py` 新增：`_aggregate_repo_operations()`（修复空 `operationId` 同日多场 SRF 加总）、`fetch_repo_operations_range()`、`fetch_reference_rate_range()`
- 配置：`src/config/criticality_profiles.yaml` 已补齐 `tc_horizon_frac`（`US10Y=0.15`，其余 `0.20`）与 `tc_horizon_max_days`（`QQQ=60`、`GOLD=75`、`US10Y=45`、`BTC=90`）

## 3. Phase 2 `src/analytics/` 模块与公开接口

- `src/analytics/models.py`：Pydantic v2 全量模型（利差统一 `_bps`，美元统一 `_usd_m`，利率/比率统一 `_pct`/`_ratio`）
- `src/analytics/liquidity_plumbing.py`：`compute_net_liquidity_series(db, as_of_timestamp)`、`evaluate_liquidity_plumbing(db, as_of_timestamp)`
- `src/analytics/rates_credit.py`：`classify_yield_curve_quadrant(delta_dgs2_bps, delta_dgs10_bps, horizon_days)`、`evaluate_rates_credit(db, as_of_timestamp)`（对接 `TREASURY:AUCTION_3Y/10Y/30Y`）
- `src/analytics/fx_offshore.py`：`compute_cross_currency_basis(sofr_price, estr_price, fx_near, fx_far, days=91)`、`compute_basis_from_provider(provider)`、`evaluate_fx_offshore(db, as_of_timestamp, futures_provider, asian_session_usd_change_pct)`
- `src/analytics/positioning_flows.py`：`compute_risk_parity_leverage()`、`simulate_risk_parity_deleveraging()`、`compute_vol_control_leverage()`、`compute_aligned_log_return_stats()`（SPY/TLT 严格日期交集，零 ffill，`sqrt(252)` 年化）、`evaluate_month_end_rebalance()`、`evaluate_positioning_flows(db, as_of_timestamp)`（CFTC `043602`/`13874A`/`097741`/`099741`）
- `src/analytics/bubble_criticality.py`：`transform_series_for_criticality()`、`compute_r0()`、`select_adf_lag_bic()`（禁 AIC）、`compute_bsadf_stat()`、`compute_gsadf_offline()`（仅离线复盘）、`run_wild_bootstrap_calibration()`（Numba 前缀和，BTC 固定单次 BIC 滞后）、`compute_tc_horizon()`、`fit_lppls_window()`、`scan_lppls_confidence()`、`classify_multiscale_resonance()`、`evaluate_lppls_persistence_count()`、`evaluate_asset_criticality_daily()`、`evaluate_macro_deanchor_track()`、`evaluate_criticality_suite()`（独立前缀 `DEANCHOR:QQQ_VS_REAL10Y`）
- `src/analytics/snapshot.py`：`build_facts_payload(db, as_of_timestamp, futures_provider=None, assets=("QQQ","GOLD","US10Y","BTC"), persist=True, export_json_path=None) -> FactsPayload`
- `src/analytics/backfill.py`：`run_historical_backfill(years=5, include_cftc=True)`、`run_weekly_bootstrap_calibration(db, as_of_date)`

### `facts_payload` 顶层字段与 Regime 占位契约

- 顶层字段：`snapshot_id`、`as_of_timestamp`、`plumbing_status`、`regime`、`cross_validation_tags`、`liquidity_plumbing`、`rates_credit`、`fx_offshore`、`positioning_flows`、`criticality`、`data_freshness_warnings`、`metadata`
- **重要占位**：`facts_snapshots.regime_state` 与 `payload.regime` 当前由 `plumbing_status` 确定性映射（`GREEN→CALM`、`AMBER→FRICTION`、`RED→DELEVERAGING`），且 `payload.regime.source == "PHASE2_PLUMBING_PROXY_PENDING_HMM"`，**待 Phase 3 `regime_hmm.py` 正式替换为 3 状态 HMM**。

## 4. 实网回填、标定与验收结果

- **Lint & 离线单测**：`ruff check src tests` → `All checks passed!` | `pytest -m "not live"` → **`46 passed, 1 deselected`**（含 P1 全部 23 条回归 + P2 黄金与边界测试；`src/analytics/` 零技术分析污染物）
- **黄金基准**：ClarusFT `-1.89 bps`（`implied_eur=2.2711%`）| 风险平价去杠杆 `34.17%`（`232.55%→153.09%`）| 合成 LPPLS `pos_ci=0.831`、`tc_med=19.97` 日 | 500 步 GBM `bsadf=-1.513 < cv_95=2.223`、`ci=0.000` | 防穿越比特级一致
- **5 年实网回填**（`2021-12-15` → `2026-12-19`，`errors={}`，总 `41,259` 行）：`MKT:QQQ/GLD/SPY/TLT=1,258`、`MKT:BTC=1,464`、`FRED:DGS10=1,307`、`CFTC tff_futures/combined=736/736`（满 `156` 周）、`NYFED:SRF_TAKEUP=50` 个工作日（每日 `op_count=2` 加总）、`NYFED:RDE=0`（优雅降级 `DEGRADED_UNAVAILABLE`）
- **`bsadf_critical_values`（5 条标定，总耗时 ~11.3s）**：
  - `MKT:QQQ`（`T=756, k=1, B=999`）：`cv_95=2.6453`, `cv_99=3.2487`（`1.62s`）
  - `MKT:GLD`（`T=1008, k=1, B=999`）：`cv_95=2.2069`, `cv_99=2.9450`（`1.37s`）
  - `FRED:DGS10`（`T=756, k=1, B=999`）：`cv_95=2.0785`, `cv_99=2.7477`（`1.41s`）
  - `MKT:BTC`（`T=1095, k=0[BIC], r0=0.082, B=1999`）：`cv_95=2.2512`, `cv_99=2.7779`（`5.36s`）
  - `DEANCHOR:QQQ_VS_REAL10Y`（`T=756, k=1, B=999`）：`cv_95=2.0743`, `cv_99=2.4620`（`1.54s`）
- **真实快照**：`data/snapshots/facts_payload.json`（已被 `.gitignore` 忽略），`plumbing_status=RED`（20 日 SRF 峰值 `41,668.0 USD_M` on `2026-11-30`），4+1 临界态全部 `NORMAL`/`ORDERLY_REPRICING`

## 5. Phase 3 待办与顺手修复备忘

1. 实现 `src/analytics/regime_hmm.py`（MAD + 3 状态 HMM，替换 `PHASE2_PLUMBING_PROXY_PENDING_HMM`）、`src/analytics/risk_engine.py`（波动率定仓 + 临界态交叉验证矩阵 + 四层熔断）及美东定时 `scheduler`（周日离线 Wild Bootstrap）。
2. **顺手处理备忘 ①**：`positioning_flows._business_days_remaining_in_month()` 目前用 `np.busday_count`（未扣美国联邦节假日），Phase 3 请复用 `src/ingestion/base.py` 节假日日历。
3. **顺手处理备忘 ②**：NY Fed Repo `search.json` 实网返回 HTTP 400（当前已自动回退 `/last/100.json` 覆盖 50 日），Phase 3 接定时调度前核查官方查询参数名。
