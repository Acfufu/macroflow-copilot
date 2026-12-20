# MacroFlow Copilot · RFC-002 离线交接

**B01 已修复，等待只读增量复审。** 独立 Worktree 位于 `F:\交易\macroflow-rfc-002`，分支 `feat/rfc-002-crypto-mechanical`。基线与 HEAD 均为 `8b4879aaabf0881ed8423fe8b07f4d42d3df9687`（`main` / `v3.0-rfc001`）。按本轮指令未提交，保留未暂存改动与未跟踪新文件，不能仅检出 HEAD 复现。未合并、打标或推送。

- [验收报告](reviews/RFC_002_ACCEPTANCE.md) 列出全部文件、测试命令和限制。[ADR](adr/ADR-RFC-002-001.md) 记录 D01–D10。[迁移 003](migrations/003_crypto_mechanical.sql) 只追加两表，未在真实数据库执行。
- 两个离线 pytest 入口各 225 passed、1 deselected、306 warnings（与基线相同的 hmmlearn 依赖弃用警告）。既有 164 条，RFC-002 共 61 条，其中 B01 专项 17 条。Ruff 通过。两份受保护 SQL 无差异。
- 独立 CLI 为 `src.analytics.crypto_mechanical.sync`，必须显式指定库路径。MCP 保持 5 个资源，现有 9 个只读工具。加密模块不进入宏观 HMM。物理故障域沿用 KI-04。
- 单轮复审发现 B01。现优先使用 Coinbase 原生 MKT:BTC_USD，备选 MKT:BTC 必须有明确报价币。USDT 仅按同日 PIT 可见的 FX:USDTUSD 换算。原 MKT:BTC 数值及宏观输入保持不变。
- carry_basis 和 etf_flow 新增可选 spot_usd 与 spot_audit。缺估值时记录 BTC_USD_SPOT:MISSING_FX_CONVERSION。CFTC 非周二或两期非 7 天时记录 CFTC:NON_TUESDAY_REPORT，rho_carry 留空。
- 此前已做隔离实网抽样及 stdio 冒烟。B01 本轮只做离线验证，未访问真实库。新增 Coinbase 日线尚未实网复验。未提交，等待增量复审。

---

以下为 RFC-001 当时的交接原文。其待复审说明早于本次指定的已合并标签。

# MacroFlow Copilot · RFC-001 交接

## 2026-12-20 当前状态

- **等待第四次（终局）独立只读复审，未放行。** 三审结论为 FAIL，本轮只收敛 B01-C 发布协议。
- 分支 `feat/rfc-001-efficiency-suite`，HEAD 为 `f13204d`，仅含 RFC 归档。实现保留在未暂存的工作树，单独检出 HEAD 无法复现。依用户要求没有功能提交、合并、标签或推送。
- 执行期间工作区中的 `docs/specs/P06_FIX.md` 消失，本轮未改写或恢复该文件。实施依据为消失前已读取的批准内容、[原始复审](reviews/P06_REVIEW.md)与 [ADR](adr/ADR-P06-001.md)。
- 先看[验收报告](reviews/P06_FIX_ACCEPTANCE.md)、[迁移 002](migrations/002_efficiency_suite.md)及[已知问题](../KNOWN_ISSUES.md)。禁止提前启动 RFC-002/003。

## 实现与复验

- 核心六表及 `schema_mechanical_flows.sql` 保持原样。旧 `market_efficiency_metrics` 只作未验证存档。离线迁移新增批次、输入、结果、发布凭据和撤销五表。本轮未访问本地真实库。旧试验版同名异构表会触发 SCHEMA_MISMATCH，禁止直接覆盖。
- `src/analytics/efficiency_suite/` 负责清洗、时段聚合、正交效率、双时间戳日志打标及离线同步。日历固定 exchange-calendars 4.13.4。没有首次取得证据时禁止回填。
- MCP 保留 5 个资源与 7 个只读工具。`get_market_efficiency_regime` 按应到周期查询。BTC 指 Binance，BTC-USD 指 Coinbase。过期、零量、缺段或尚未预热时无当前分类。
- `audit_trading_journal_by_efficiency` 需声明 currency 与 fees=NET，缺标的列还需 single_symbol=true。个人日志仅放本地白名单目录。
- Tx 1 静默落数，Tx 2 同时提交凭据与 PUBLISHED。默认租期 1000 ms，按时提交后等待至 published_at。过期则追加撤销并报错。没有独立确认写入。
- PIT 只读 PROD、PUBLISHED、有凭据、无撤销、满足可用时间和发布时间双截止的版本。历史列表和最新状态共享只读事务。REPORT_FAILED 表示发布成功但统计失败。
- 遇到 PublicationQuarantineError 或提交窗口异常断电，立即停服隔离。进程内禁用不能替代持久撤销，恢复前参阅 KI-04。
- Yahoo 日内超过 720 日的部分标注 coverage_clamped，截断段不生成失效版本。日志 BTCUSDT 与 BTC-USD 分场所过滤，裸 BTC 无场所进入未匹配组。账本 pnl_ccy 与行情 quote_ccy 独立。
- 工具分发前分配 trace。审计可写时成功、降级和拒绝均单次记录。文件缺失、缺审计表或审计不可写时拒绝请求，不执行 DDL。
- Ruff 通过，核心 SQL 无差异。全量离线 164 通过，1 项 live 未选，306 条依赖弃用警告。文件指纹见验收报告。本轮仅离线验证，未使用私人日志或重跑实网采集。

## 既有接口

- FastAPI 通过 `uv run python -m src.api.main` 启动。前端在 `web/` 执行 `npm.cmd run dev`。
- 风控检查锁定 `mutate_status=False`，辩论锁定 `strict_block=True`，默认 mock。系统不提供交易路由。
