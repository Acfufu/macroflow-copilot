# RFC-002 · BTC 机械资金流与 ETH/BTC 离线验收报告

B01 修复已完成离线验证，等待只读增量复审。此前 208 条测试通过后的隔离实网抽样和单轮只读复审均已完成。本次仅运行离线测试，未连接生产库，未重跑实网。

| 项目 | 记录 |
|---|---|
| Worktree | `F:\交易\macroflow-rfc-002` |
| 分支 | `feat/rfc-002-crypto-mechanical` |
| 基线与当前 HEAD | `8b4879aaabf0881ed8423fe8b07f4d42d3df9687`，与 `main`、`v3.0-rfc001` 一致 |
| 实现提交 | 按用户要求保持未暂存、未提交，包含未跟踪新文件。仅检出 HEAD 无法复现实装 |
| 决策 | [ADR-RFC-002-001](../adr/ADR-RFC-002-001.md)，D01–D10 |
| 迁移 | [003_crypto_mechanical.sql](../migrations/003_crypto_mechanical.sql) |

## 验收命令与结果

在独立 Worktree 使用离线缓存和 Python 3.12.13、pytest 9.2.0、exchange-calendars 4.13.4。设置 `UV_OFFLINE=1` 与 `UV_PYTHON_DOWNLOADS=never`。HTTP 采集测试使用 MockTransport，写入测试使用内存库与 pytest 临时目录。

| 执行项 | 真实结果 |
|---|---|
| 实施前 `.venv\Scripts\pytest.exe -m "not live"` | 164 passed，1 deselected，306 warnings |
| `.venv\Scripts\pytest.exe tests/test_crypto_mechanical.py -q --tb=short` | 61 passed |
| `.venv\Scripts\pytest.exe tests/test_crypto_mechanical.py -k b01 -q --tb=short` | 17 passed，44 deselected |
| `.venv\Scripts\ruff.exe check --no-cache src tests` | All checks passed! |
| `git diff src/storage/schema.sql src/storage/schema_efficiency_versions.sql` | 空输出 |
| `.venv\Scripts\pytest.exe -m "not live"` | 225 passed，1 deselected，306 warnings，155.08s |
| `uv run pytest -m "not live"` | 225 passed，1 deselected，306 warnings，151.54s |

全量结果包含原有 164 条和 RFC-002 的 61 条（含本次 B01 的 17 条），零失败。排除的 1 条为 live。306 条警告均来自 hmmlearn 对 NumPy 已弃用行为的调用，与基线一致。

两份受保护文件的工作区字节与原 Worktree 一致。SHA-256 分别为

- `schema.sql` — `F8ED672C61C5FA75C1174D927C52375E87942F43591AAFCCD4F0E7C01D6B163F`
- `schema_efficiency_versions.sql` — `3EF6DC9F97971E39347F5282FFAE480B609811F3C6E7D24B5D41B14ECAEAA11A`

## B01 修复与回归证据

单轮复审发现 Binance BTCUSDT 被直接用于美元估值。修复前首批 12 条专项测试全部失败，其中非平价样本出现基差符号反转。修复保留旧 `MKT:BTC` 的数值与单位字段，为新记录补充真实报价币。日同步新增 Coinbase 原生 `MKT:BTC_USD` 与 `FX:USDTUSD`，两者都复用 raw_series。

美元估值在各序列完成双时间戳过滤及选取最新可见版本之后进行。CME 与 CFTC 共用同一按日解析结果。输出可通过 `spot_usd` 和 `spot_audit` 追溯现货、汇率及其发布时间。无可验证美元估值时记录 `BTC_USD_SPOT:MISSING_FX_CONVERSION`。本次未改动 HMM、原始六表、RFC-001 版本表、原有 164 条测试或 MCP 分发逻辑。

| 专项断言 | 结果 |
|---|---|
| 非平价与主备切换 | 100 USDT 与 0.98 USD/USDT 的组合和 98 USD 原生价格给出相同的 D02 基差、利差、D03 美元空头增量与 D04 占比。独立期望误差均小于 1e-9，主备计算结果精确相等。D09 流出分类使用换算后增量。 |
| PIT 与降级 | 缺失、无报价币、异常报价币、异日汇率、未来发布及无效修订均有覆盖。不可复用旧日有效合约掩盖当前缺价，不以 1.0 代替汇率。 |
| 采集与兼容 | Mock 覆盖原生产品、收盘时间、主备源报价币及原值。有合规现货输入时，CFTC 美元估值不依赖 CME 合约是否存在。旧版 Carry 和 Etf 允许缺少新增字段。 |
| CFTC | 对 2026-12-14 / 12-16 异常组合、前一期非周二、两期非 7 天和单条非周二均校验 `CFTC:NON_TUESDAY_REPORT`。报告发布前不提前暴露此原因码。 |

本轮只调整下列 13 个既有工作区文件。RFC-002 的总清单仍为 29 个文件。

- 行情与同步涉及 `src/config/series_registry.py`、`src/ingestion/adapters/market_prices.py`、`src/analytics/crypto_mechanical/sync.py`。
- 存储与查询涉及 `src/storage/crypto_models.py`、`src/storage/db.py`。
- 分析模块涉及 `src/analytics/crypto_mechanical/` 下的 `schemas.py`、`carry_basis_engine.py`、`aggregator.py`、`etf_flow_engine.py`。
- 测试与文档涉及 `tests/test_crypto_mechanical.py`、`docs/adr/ADR-RFC-002-001.md`、`docs/reviews/RFC_002_ACCEPTANCE.md`、`docs/HANDOFF.md`。

## RFC-002 初版测试证据

本轮先写测试，再实现缺失模块。第一批测试在缺少 crypto_mechanical 包时收集失败，补充的同步测试在缺少 sync 模块时失败。随后通过额外反例验证并修正了以下行为。

- 四个场所分别返回 HTTP 429。即使同一小时已有失败场所旧记录，当前有效的其余三所仍重新归一化，早期截面保留原数据。另行覆盖多所失败、超时和 CSV 兜底。
- 1h、8h 年化按美元 OI 加权，误差小于 1e-9。固定 BTC 数量、价格翻倍后币本位 OI 一致。对称阶梯的买盘深度减半时下行 CIR 精确翻倍，168 小时后新增桶权重减半。
- 周四 22:00 UTC 排除周五 CFTC 和周四 ETF，周五 12:00 UTC 验证 ETF 发布时间下界。XNYS 普通周、元旦和马丁·路德·金纪念日短周、缺报及窗口外数据均已覆盖。CFTC 7 月 4 日假日顺延和原始空头手数经过 Mock 验证。
- CME DTE 6/5 日边界、滚月同合约差分、缺前值标签和历史 SOFR 回填截断。Deribit 单序列同日小时版本、Gamma 美元单位、无过零与唯一过零。ETHBTC 原生主备源、当日过滤、20D/60D 与死区端点。
- 迁移脚本一致、旧库增量、异构同名表拒绝、事务回滚。两个 DuckDB 连接在查询中交错写入时，本次 MCP 读取保持一致视图，下一次读取才能看到新数据。
- MCP 5 个资源与 9 个工具。验证缺库不建文件、缺表不建表、参数拒绝、查询失败、审计写失败、每次独立 trace 与固定截面响应哈希。审计设施不可用时拒绝业务响应。

## 文件清单

| 范围 | 文件 |
|---|---|
| 新增确定性内核与 CLI，位于 `src/analytics/crypto_mechanical/` | `__init__.py`、`schemas.py`、`crypto_derivatives.py`、`crypto_etf_flows.py`、`cme_futures.py`、`deribit_options.py`、`carry_basis_engine.py`、`etf_flow_engine.py`、`oi_liq_engine.py`、`aggregator.py`、`sync.py` |
| 快照与数据源 | `src/analytics/models.py`、`src/analytics/snapshot.py`、`src/config/series_registry.py`、`src/ingestion/adapters/market_prices.py` |
| 存储 | `src/storage/crypto_models.py`、`src/storage/db.py`、`src/storage/schema_mechanical_flows.sql` |
| MCP | `src/mcp_server/tools_crypto_mechanical.py`、`src/mcp_server/server.py` |
| 测试 | `tests/test_crypto_mechanical.py`、`tests/test_storage.py`、`tests/test_mcp_server.py`、`tests/test_efficiency_suite.py`、`tests/test_efficiency_pit.py` |
| 文档 | `docs/adr/ADR-RFC-002-001.md`、`docs/migrations/003_crypto_mechanical.sql`、`docs/HANDOFF.md`、本报告 |

复用已有 `cftc_soda.py` 与 `audit_logger.py`，二者未改。存储输入模型独立放置以避免反向导入分析包。RFC-001 测试只调整默认表数与历史 7 表夹具，保留 0/6/7 表迁移场景。没有调整 HMM、风险引擎、临界态模型或发布协议。

## 运行边界和留待审核事项

- 独立入口为 `python -m src.analytics.crypto_mechanical.sync`。必须显式给出 `--db` 指向已初始化的隔离副本。迁移单独使用 `--migrate`。回退时停止同步和相关工具，恢复迁移前副本，不删除生产表。
- `--csv-only --etf-csv <文件>` 只读本地来源。CSV 列为 ticker、observation_date、net_flow_usd，可选 release_timestamp（带时区）与 aum_usd。请包含 TOTAL 行。无发布时间证据时保守使用首次取得时刻。其余采集模式会访问网络，`--dry-run` 仅禁止业务写入。
- 此前隔离抽样中 CME 日历超时、ETF 公开页面 403、三家中心化场所盘口不足。本次新增的 Coinbase 日线仅做离线 Mock 验证。CME 结算和同日 BTC UTC 收盘存在定价时刻差异。无完整 ±2% 深度或连续 721 个小时观测时，相应 CIR 留空。资金流、强平、Gamma 符号均有代理假设，详见 ADR。
- 单机物理故障边界沿用 [KI-04](../../KNOWN_ISSUES.md)。未做断电试验。下一步等待只读增量复审。
