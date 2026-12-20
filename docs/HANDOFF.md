# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 5（FastAPI 只读后端与无 K 线宏观指挥舱 UI，v2.0-mvp）` — Checkpoint 已通过，已合入 `main`
- **工作分支 / 标签**：`main`（标签 `v2.0-mvp`）
- **更新时间（UTC）**：`2026-12-20 02:10Z`
- **人工 Checkpoint 状态**：`已通过`（桌面端 `1440×900` 与移动端 `390×844` 零 Console 报错、零 HTTP 失败、真实快照与全部黄金算例/防幻觉辩论简报通过、5 张业务表行数零变动、`mcp_audit_logs` `7 → 15`）

## 2. 数据库 Schema 与 `db.py` 增量（v1.0.0，零 DDL 变更）

- `src/storage/schema.sql` 6 表一字未动：`raw_series`、`bsadf_critical_values`、`criticality_signals`、`facts_snapshots`、`macro_theses`、`mcp_audit_logs`。
- **Phase 5 新增只读方法（`src/storage/db.py`）**：
  - `list_facts_snapshots(*, limit: int = 30) -> list[dict[str, Any]]`（仅查元数据列，不拉取大字段 `payload`）
  - `get_facts_snapshot_by_id(snapshot_id: str) -> FactsSnapshotRecord | None`
- **既有增量**：Phase 3 `upsert_macro_thesis` / `query_macro_theses` / `update_macro_thesis_status`；Phase 4 只追加 `insert_mcp_audit_log` / 只读 `query_mcp_audit_logs`。

## 3. Phase 5 核心模块契约（`v2.0-mvp`）

### 3.1 FastAPI 严格只读后端（`src/api/`）
- **启动入口**：`uv run python -m src.api.main` 或 `uv run uvicorn src.api.app:app --host 127.0.0.1 --port 8000`；`create_app(db_path=..., db=..., llm_client=..., cors_origins=...)`。
- **Windows 并发与释锁（`deps.py`）**：进程级 `threading.RLock()` 串行保护短生命周期 `MacroFlowDB(db_path)`（统一连接配置，不混开 `read_only=True/False`），含 5 次 `duckdb.IOException` 指数退避重试与 `finally: db.close()` 即时释锁；内存有界 LRU 辩论缓存（16 条）。
- **硬安全门控**：全部 POST 模型启用 `ConfigDict(extra="forbid")`；无 `PUT`/`PATCH`/`DELETE` 与交易路由；`risk/kill-switches` 硬锁 `mutate_status=False`；`debate/run` 服务端硬锁 `strict_block=True` 且默认 `provider="mock"`。
- **13 个 `/api/v1/*` 只读端点**：
  - 纯展示零库写（10）：`GET /health`、`GET /snapshot/latest`、`GET /snapshots`、`GET /snapshots/{snapshot_id}`、`GET /plumbing/net-liquidity`、`GET /rates-credit`、`GET /criticality`、`GET /criticality/{asset_key}/history`（禁在线 Wild Bootstrap / 实盘 GSADF）、`GET /debate/latest`、`POST /debate/run`。
  - 经 `McpAuditLogger` 写 `mcp_audit_logs`（3）：`GET /risk/kill-switches`、`POST /simulate/deleveraging`（附 29 点 `rho_curve`）、`POST /simulate/position-size`。

### 3.2 Next.js 15 无 K 线宏观指挥舱（`web/`）
- **技术栈与启动**：Next.js `15.5.31`（默认 Webpack 构建）+ React 19 + TypeScript + Tailwind CSS 3.4 + 按需注册 ECharts `5.6`（`src/lib/echarts.ts` 仅注册 `Line`/`Bar`/`Scatter`/`Heatmap`，物理排除 K 线模块）。Windows 命令使用 `npm.cmd run dev` / `build` / `start` / `lint`（`127.0.0.1:3000`）。
- **核心组件与防抖控频**：`EChartBox`（`'use client'` + `useEffect` + `ResizeObserver` + `dispose()`）；`TopStatusBar`（四灯 + 时效预警条，桌面端 `lg:sticky lg:top-0`、移动端自然滚动无遮挡）；`PlumbingPanel`（周三对齐净流动性 446 期 + SRF > $10B 压力警示）；`RatesCreditPanel`（曲线四象限 + 拍卖微观 + 合成 EUR/USD 基差）；`CriticalityPanel`（4+1 多尺度 LPPLS 热力图 + BSADF 对比 + 历史抽屉）；`RiskSimulatorWorkbench`（滑块拖动中基于 `rho_curve` 即时插值预览，松手/`300ms` 防抖/预设才发后端请求 + 波动率定仓）；`KillSwitchPanel`；`DebateBriefingPanel`（三栏 + Markdown + 拦截态隐藏 `judge_verdict`）。
- **静态合规防线**：`tests/test_api.py` 以英文单词边界正则与禁用词列表扫描 `src/api/`、`web/src/` 与 `web/package.json`，确保零 K 线/零 TradingView/零 TA 指标。

## 4. Phase 3–4 既有契约摘要

- **`FactsPayload`（`schema_version="phase3_v1"`）**：`snapshot_id`、`as_of_timestamp`、`plumbing_status`、`regime`（`HMM_3STATE_GAUSSIAN` 6 维含 `FRED:BAA10Y`）、`cross_validation_tags`、`risk_controls`（`mutate_status=False`）、`liquidity_plumbing`、`rates_credit`、`fx_offshore`、`positioning_flows`、`criticality`、`data_freshness_warnings`、`metadata`。
- **只读 MCP Server（`src/mcp_server/`，基于 `mcp==2.4.0`）**：5 只读 Resources（`macro://snapshot/latest`、`macro://plumbing/daily`、`macro://positioning/weekly`、`macro://criticality/daily`、`macro://risk/kill-switches`）+ 5 只读 Tools（`simulate_deleveraging_shock`、`calculate_position_size`、`run_cross_currency_basis`、`run_criticality_scan`、`query_point_in_time`），`stdio` 日志全定向 `stderr`。
- **LLM 语义层（`src/reasoning/`）**：`llm_client.py`（`GeminiLLMClient`/`OpenAICompatibleLLMClient`/`MockLLMClient`）、`policy_scorer.py`（`difflib` + 五档评分）、`debate_workflow.py`（Bull → Bear → Judge + 确定性防幻觉硬门控）。

## 5. 本地 DuckDB 覆盖与验收基线（`v2.0-mvp`）

- **DuckDB（`data/macroflow.duckdb`）**：`raw_series` `83,422` 行、`bsadf_critical_values` `5`、`criticality_signals` `5`、`facts_snapshots` `2`（最新 `snap_20261219T235900Z_511e96cf`）、`macro_theses` `0`、`mcp_audit_logs` `15`。
- **纯净代码树质量基线**：`ruff check src tests` 全绿；`src/storage/schema.sql` 零改动；`pytest -m "not live"` → **`88 passed, 1 deselected`**（Phase 1–4 共 78 条 + Phase 5 新增 10 条）；`web/` `tsc --noEmit`、`npm.cmd run lint`、`npm.cmd run build` 全绿（`First Load JS: 356 kB`）。
- **里程碑状态**：`v2.0-mvp` 五阶段闭环完成；后续增强需先经人工规划评审。
