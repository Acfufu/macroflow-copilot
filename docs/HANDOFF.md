# MacroFlow Copilot — 阶段研发交接单（HANDOFF）

## 1. 当前阶段与状态

- **当前所处阶段**：`Phase 1（脚手架、双时间戳存储与官方数据管道）` — Checkpoint 已通过，已合入 `main`
- **工作分支**：`main`（标签 `v0.1-phase1`）
- **更新时间（UTC）**：`2026-12-19 12:52Z`
- **人工 Checkpoint 状态**：`已通过`

## 2. 数据库 Schema 与规范单位（v1.0.0）

- 文件：`src/storage/schema.sql`（详见 `docs/migrations/001_initial_schema.md`）
- 6 张核心表：`raw_series`（PK `(series_id, observation_date, release_timestamp)`）、`bsadf_critical_values`、`criticality_signals`、`facts_snapshots`、`macro_theses`、`mcp_audit_logs`
- 统一单位：美元余额/成交/拍卖 → `USD_MILLIONS`（`WALCL`/`WDTGAL`/`WRESBAL`/`DTS_TGA` ×1；`RRPONTSYD` ×1000；NY Fed Repo/SOMA 与 Treasury Auctions 原始 USD ×1e-6）；利率 → `PERCENT`；原单位存 `metadata.raw_unit`
- 防穿越时钟：H.4.1 周四 16:30 ET、H.10（`DTWEXBGS`）次周一 16:15 ET、OFR FSI T+2 工作日 17:00 ET、CFTC 当周五 15:30 ET（均经 `America/New_York` 节假日顺延转 UTC）

## 3. 核心模块与公开接口签名

- `src/config/settings.py`: `Settings(BaseSettings)`（无 IBKR 配置）
- `src/config/series_registry.py`: `FRED_SERIES_REGISTRY`, `normalize_value()`, `assert_allowed_net_liquidity_series()`, `load_criticality_profiles()`
- `src/config/criticality_profiles.yaml`: QQQ / GOLD / US10Y / BTC 差异化 LPPLS & BSADF 参数矩阵
- `src/storage/models.py`: `parse_optional_float()`, `ensure_utc_timestamp()`, 6 张表 Pydantic v2 模型
- `src/storage/db.py`: `MacroFlowDB.init_schema()`, `upsert_raw_series()`, `query_pit()`, `query_wednesday_net_liquidity_alignment()`, `export_table_to_parquet()`
- `src/ingestion/base.py`: `compute_release_timestamp()`, `TokenBucketRateLimiter`, `BaseIngestor`
- `src/ingestion/fred_alfred.py`: `FredAlfredIngestor.fetch_series()`, `fetch_net_liquidity_components()`, `fetch_all_core()`
- `src/ingestion/nyfed_markets.py`: `NyFedMarketsIngestor.fetch_reference_rate()`, `fetch_repo_operations()`, `fetch_soma_summary()`, `fetch_acm_10y()`, `fetch_rde_monthly()`
- `src/ingestion/treasury_fiscal.py`: `TreasuryFiscalIngestor.fetch_dts_tga()`, `fetch_auctions()`
- `src/ingestion/ofr_fed_ebp.py`: `OfrFedEbpIngestor.fetch_ofr_stfm()`, `fetch_ofr_fsi()`, `fetch_fed_ebp()`
- `src/ingestion/cftc_soda.py`: `CftcSodaIngestor.fetch_dataset()`（覆盖 4 个 SODA 端点）
- `src/ingestion/adapters/futures_provider.py`: `FuturesQuoteProvider`, `MockFuturesProvider`, `CMESettlementProvider`, `DatabentoProvider`
- `src/ingestion/adapters/market_prices.py`: `MarketPricesAdapter.fetch_equity_daily()`, `fetch_btc_daily()`, `resolve_us10y_series_id()`
- `src/ingestion/pipeline.py`: `run_phase1_ingestion(days=30)`

## 4. 自动化测试与实网 30 天冒烟结果

- **Lint**：`ruff check src tests` → `All checks passed!`
- **离线单测**：`.venv\Scripts\pytest.exe -v` → **`23 passed, 1 deselected`**
- **实网冒烟**：`uv run pytest -m live -v` → **`1 passed`**（109.31s，1 条 Pandas4Warning: `xlrd` 未来建议切 `calamine`）
- **数量级硬核查（`USD_MILLIONS` / `PERCENT`）**：
  - `FRED:WALCL` `6,749,679.0` | `FRED:WRESBAL` `2,995,713.0` | `FRED:WDTGAL` `924,399.0` | `FRED:RRPONTSYD` `468.0`（2026-12-18）
  - `NYFED:ONRRP_TAKEUP` 与 `FRED:RRPONTSYD` 近 5 日完全一致（468 / 19,502 / 9,871 / 332 / 329）
  - `NYFED:SOMA_TOTAL` `6,369,048.34` | `NYFED:SRF_TAKEUP` `1,002.0` | `TREASURY:DTS_TGA` 仅含 `Closing Balance`（每日 1 行，12-16 值 `924,399.0` 与 `WDTGAL` 精确对齐）
  - 利率类全部位于 `[0, 15]`（`DGS10=4.99`, `DGS2=4.81`, `IORB=4.15`, `SOFR=4.17`, `EFFR=4.14`, `OFR:REPO-DVP_AR_G30-P=4.26`）
- **周三净流动性对齐（近 3 周，`WTREGEN` = 0 行）**：
  - `2026-12-16`: `6,749,679 - 924,399 - 9,871 = 5,815,409.00`
  - `2026-12-09`: `6,743,107 - 823,025 - 281 = 5,919,801.00`
  - `2026-12-02`: `6,737,773 - 944,665 - 876 = 5,792,232.00`
- **入库行数摘要**：CFTC `4,572`（4 数据集）、NY Fed `ACMTP10=20`/`ACMRNY10=20`/`ONRRP=30`/`SRF=15`/`SOMA=7`、OFR `FSI=20`/`FSI_FUNDING=20`/`STFM=20`、Fed `EBP=11`、Treasury `DTS=20`/`AUCTION=4`、`MKT:QQQ/GLD/SPY/TLT=21`、`MKT:BTC=30`（含周日 4 日、周六 4 日）

## 5. 实网修复记录与已知限制

- 已修复 3 项真实接口差异：① NY Fed ON RRP 补齐独立端点 `/rp/reverserepo/all/results/last/{n}.json`；② Treasury Auctions v2 适配新字段 `grand_total_par_awarded` / `prim_deal_comp_par_awarded` / `indir_bid_comp_par_awarded` / `dir_bid_comp_par_awarded` / `comp_auction_close_date`；③ 美股 ETF 链路加入 `Yahoo Finance v8 chart JSON`（`httpx`）作为备用源，规避 Windows 中文路径下 `curl_cffi` 的 `curl (77)` 证书报错及 Stooq JS 反爬页。
- **已知限制与 Phase 2 备忘**：
  - `NYFED:RDE` 因官网改版为客户端 JS 交互暂为 0 行（已显式抛出 `SchemaDriftError` 拦截，不绕过反爬），Phase 2 需将其设为可选降级项；
  - `NYFED:SRF_TAKEUP` 因每日多场操作，`/last/30.json` 仅覆盖约 15 个工作日，Phase 2 计算 20 日 SRF 峰值与历史回填时需改用按日期区间或扩大条数抓取；
  - 已复核 `CFTC:TFF_FUT_020601` 样本 `observation_date=2026-12-16`（周三）系 SODA 原始字段 `report_date_as_yyyy_mm_dd`，无日期解析偏移 Bug；`data/` 与 `.env` 已严格 gitignore。

## 6. 下一阶段待办（Phase 2 — 待获批后启动）

1. 实现 `src/analytics/`：`liquidity_plumbing.py`、`rates_credit.py`、`fx_offshore.py`、`positioning_flows.py`、`bubble_criticality.py`（BSADF + Wild Bootstrap + 降维 LPPLS）。
2. 通过全部黄金单元测试（`-1.89 bps`、`34.2%`、合成 LPPLS 正泡沫、随机游走零误报、防穿越断言）并输出真实 `facts_payload.json`。
