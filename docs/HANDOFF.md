# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 4（只读 MCP Server 与 LLM 语义/多空辩论工作流）` — Checkpoint 已通过，已合入 `main`
- **工作分支**：`main`（`v0.4-phase4` 已合入并推送 `origin`）
- **更新时间（UTC）**：`2026-12-20 01:22Z`
- **人工 Checkpoint 状态**：`已通过`（Windows `stdio` 实测 5 Resources + 5 Tools、5 业务表零变动、`mcp_audit_logs` +7 审计落盘、真实快照简报 `consistency_audit.passed=True`）

## 2. 数据库 Schema 与 `db.py` 增量（v1.0.0，零 DDL 变更）

- `src/storage/schema.sql` 6 表一字未动：`raw_series`、`bsadf_critical_values`、`criticality_signals`、`facts_snapshots`、`macro_theses`、`mcp_audit_logs`。
- **Phase 3 已有 `macro_theses` 接口**：`upsert_macro_thesis`、`query_macro_theses`、`update_macro_thesis_status`。
- **Phase 4 新增 `mcp_audit_logs` 接口（`src/storage/db.py`）**：
  - `insert_mcp_audit_log(record: McpAuditLogRecord) -> None`（严格只追加 `INSERT`，无 `UPDATE`/`DELETE`）
  - `query_mcp_audit_logs(*, limit: int = 50, endpoint_name: str | None = None) -> list[McpAuditLogRecord]`（按 `called_at DESC` 只读查询）

## 3. Phase 4 核心模块契约（供 Phase 5 直接复用）

### 3.1 只读 MCP Server（`src/mcp_server/`，基于 `mcp>=2.0.0` `MCPServer`）
- **依赖版本**：`mcp==2.4.0`（官方 2.x 已将 `FastMCP` 重命名为 `mcp.server.mcpserver.MCPServer`）、`google-genai==3.12.0`、`openai==3.74.1`。
- **Windows `stdio` 零污染与短连接释放锁**：
  - `server.py` 顶部导入第三方库前即调用 `_configure_stdio_hygiene()` 将 `logging`/`warnings` 强制定向至 `sys.stderr`（子进程导入 `stdout == b""`）。
  - 每次 MCP 请求复用单个短生命周期 DuckDB 连接（`_open_request_db` 含锁冲突退避重试），依次完成业务只读查询与 `insert_mcp_audit_log`，并在 `finally` 立即 `close()` 释放 Windows 文件锁。
- **`audit_logger.py`**：
  - `generate_trace_id() -> str`、`compute_response_sha256(*, data, as_of_timestamp, snapshot_id, data_freshness_warnings) -> str`（仅哈希规范化业务载荷，排除 `trace_id` 与 `response_hash`）。
  - `McpAuditLogger.record_and_wrap(db, *, endpoint_type, endpoint_name, request_args, data, as_of_timestamp, snapshot_id=None, data_freshness_warnings=()) -> McpResponseEnvelope`（Fail-Closed，`read_only=True`）。
- **`server.py`**（`create_mcp_server(db_path=None, *, db=None) -> tuple[MCPServer, MacroFlowReadOnlyService]`、`main()`）：
  - **5 只读 Resources**：`macro://snapshot/latest`、`macro://plumbing/daily`、`macro://positioning/weekly`、`macro://criticality/daily`、`macro://risk/kill-switches`（硬锁 `mutate_status=False`）。
  - **5 只读 Tools**（均显式声明 `ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)`）：
    - `simulate_deleveraging_shock(rho_new, vol_multiplier=1.0, rp_pool_bn=400.0, vc_pool_bn=300.0, target_vol=0.10, equity_vol=None, bond_vol=None, rho_old=None)`
    - `calculate_position_size(equity, max_risk_pct, horizon_vol, k_sigma=1.0, direction="LONG", cross_validation_tag=None, asset_key=None)`
    - `run_cross_currency_basis(sofr_price, estr_price, fx_near, fx_far, days=91)`
    - `run_criticality_scan(series_id, as_of_date)`（兼容 `QQQ`/`GOLD`/`US10Y`/`BTC`/`QQQ_VS_REAL10Y` 与完整 ID；`YYYY-MM-DD` 统一规范化为 `23:59:59Z`；强制 `persist=False`，严禁在线 Wild Bootstrap / 实盘 GSADF）
    - `query_point_in_time(series_id, as_of_date, start_date=None, end_date=None, limit=200)`（`FRED:WTREGEN` 自动附口径告警）

### 3.2 LLM 语义与多空辩论层（`src/reasoning/`）
- **`llm_client.py`**：`BaseLLMClient`、`GeminiLLMClient`、`OpenAICompatibleLLMClient`、`MockLLMClient`（确定性离线默认）、`create_llm_client(config=None, *, settings=None) -> BaseLLMClient`；`Settings` 新增 `LLM_PROVIDER`（默认 `mock`）、`LLM_MODEL`、`GEMINI_API_KEY`、`OPENAI_API_KEY`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_TEMPERATURE`、`LLM_TIMEOUT_SECONDS`。
- **`policy_scorer.py`**：先 `difflib` 抽句/词组差异，再 LLM 五档评分（`-1.0/-0.5/0.0/0.5/1.0`），后置强校验 `score <-> tier` 与原文引文存在性。
  - `compute_policy_sentence_diffs(previous_text, current_text) -> list[RawSentenceDiff]`
  - `score_policy_document(*, source, current_text, llm_client, previous_text=None, document_date=None) -> PolicyScoreResult`
- **`debate_workflow.py`**（3 节点顺序辩论 + 确定性防幻觉硬门控）：
  - `extract_ground_truth_registry(facts, *, policy_context=()) -> dict[str, RegistryValue]`（含 `policy.<SOURCE>.hawk_dove_score`/`tier` 白名单）
  - `verify_debate_numeric_consistency(facts, bull, bear, judge, *, policy_context=()) -> ConsistencyAuditReport`（支持小数↔百分比等价换算、英文词边界 `\b...\b` 与中文精确技术分析禁用词拦截、正文未支撑概率与违规裸空阻断）
  - `run_macro_debate_workflow(facts, llm_client, *, policy_context=(), strict_block=True) -> DebateWorkflowReport`
  - `render_macro_briefing_markdown(facts, report, *, trace_id=None) -> str`；CLI：`python -m src.reasoning.debate_workflow --db data/macroflow.duckdb --provider mock`

## 4. Phase 3 既有契约摘要（`FactsPayload` `schema_version="phase3_v1"`）

- 顶层字段：`snapshot_id`、`as_of_timestamp`、`plumbing_status`、`regime`（`RegimeAssessment`，`HMM_3STATE_GAUSSIAN` 6 维含 `FRED:BAA10Y`，升险 2 日/退回 5 日）、`cross_validation_tags`、`risk_controls`（默认 `mutate_status=False`）、`liquidity_plumbing`、`rates_credit`、`fx_offshore`、`positioning_flows`、`criticality`、`data_freshness_warnings`、`metadata`。
- 核心计算与调度：`regime_hmm.py`（`evaluate_regime_hmm`、`run_walkforward_hmm_backtest`）、`risk_engine.py`（`calculate_volatility_scaled_size`、`audit_effective_independent_bets`、`evaluate_cross_validation_action`、`evaluate_all_active_theses`）、`feature_panel.py`（Tier 1 主干独立 `dropna`，Tier 2 `LEFT JOIN`）、`scheduler/jobs.py`（APScheduler 6 任务，仅周日跑 Wild Bootstrap）。

## 5. 本地 DuckDB 覆盖与测试基线

- **DuckDB（`data/macroflow.duckdb`）**：`raw_series` `83,422` 行（`CFTC` 2015–2026、Tier 1 主干 `2018-04-03..2026-12-18`、DTS/Repo 零断档；`BAMLH0A0HYM2` Tier 2、`RDE` 0 行降级）、`bsadf_critical_values` `5`、`criticality_signals` `5`、`facts_snapshots` `2`（最新 `snap_20261219T235900Z_511e96cf`）、`macro_theses` `0`、`mcp_audit_logs` `7`（实测留痕）。
- **代码质量与离线回归基线**：`ruff check src tests` 全绿；`src/storage/schema.sql` 零改动；`pytest -m "not live"` → **`78 passed, 1 deselected`**（Phase 1–3 共 65 条 + Phase 4 共 13 条）。

## 6. Phase 5 待办入口

- 构建无 K 线宏观指挥舱：`src/api/`（FastAPI 只读封装 `FactsPayload` / `MacroFlowReadOnlyService` / `debate_workflow` / `policy_scorer` / `simulate_deleveraging_shock` / `calculate_position_size`）+ `web/`（Next.js App Router + Tailwind + ECharts），严禁任何 K 线/均线/RSI/MACD 等技术分析图表组件，并完成内置浏览器全页面巡检与回归验收。
