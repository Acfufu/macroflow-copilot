# P06_FIX 独立阶段验收报告 · RFC-001

## 第四次独立复审候选 · B01-C

三审裁决 FAIL。本节为实施方的专项验收，尚未放行。分支 `feat/rfc-001-efficiency-suite`，HEAD `f13204d`，本轮不提交。复审需使用当前工作树，包含未跟踪文件。

- **发布路径** Tx 1 提交 STAGED 和数据。Tx 2 原子写入不可变发布凭据并切换为 PUBLISHED。默认租期 1000 ms，提交前验时，提交后测量实际返回时间，按时则等待至发布时刻。移除独立确认和可变 EXPIRED 补偿。超租期追加永久撤销，PIT 两条读取路径、重复发布及后续离线基线均排除撤销批次。
- **范围** 本轮 18 个受审文件中仅 sync.py、db.py、schema_efficiency_versions.sql、test_efficiency_pit.py 及 test_efficiency_suite.py 有变化，后者仅调整五表迁移后的总表数。其余 13 个文件的归一化内容保持一致。文档边界见 [ADR](../adr/ADR-P06-001.md)、[KI-04](../../KNOWN_ISSUES.md)、[迁移 002](../migrations/002_efficiency_suite.md)及[交接单](../HANDOFF.md)。
- **文件指纹** 沿用文末的 18 文件及算法，第四次复审候选 SHA-256 为 `838e5b65d739f9aa8559f617b6e409e702458e3a3b2999ae2284b1cc14bc09dd`。

### 故障与边界验证

| 用例 | 验证结果 |
|---|---|
| test_uncommitted_publication_restart | 提交前超时及落盘前断连均仅留下 STAGED。新解释器重开临时文件后，历史和当前截面均不可见。 |
| test_final_commit_exceeds_lease_revoked | 超租期 1 微秒触发 PUBLICATION_LEASE_EXCEEDED，保留原凭据并写入撤销。新解释器重开后仍不可见。同 run_id 重试被拒绝，新批次独立重算。 |
| test_final_commit_exceeds_lease_revocation_failure | 撤销写失败抛出包含 run_id 的 PublicationQuarantineError，保留原始异常。同进程重开同一文件后效率查询仍被阻止。 |
| test_publication_boundary_after_reopen | 正常提前返回及恰好耗尽租期两种情形均只有两次 COMMIT。列表与日志在 published_at 前 1 微秒不可见，等时可见。 |
| test_commit_response_lost_after_persist | 模拟 COMMIT 落盘后断连。核验文件中的发布凭据并追加不确定提交撤销，拒绝将断连报成成功。 |
| test_quarantine_error_escapes_sync | 严重隔离异常穿透离线同步入口，不能降为普通失败统计。 |

原 156 项测试保留，旧 ack_late 故障注入点随协议收敛至 Tx 2 内状态更新。新增 8 项回归。指定离线测试 164 passed、1 deselected、306 条既有依赖警告。Ruff 通过，两份原 SQL 的指定差异为空。未跟踪的原增量表 SQL 对应 Git blob `d3e373c15b6bfd0da202ac7177e8beb63c5805c7`。迁移脚本在含合成旧数据的临时七表库连续执行两次，迁移后 12 表，原表内容摘要一致。

本轮未访问本地真实数据库。只使用临时库、内存库与注入时钟。未模拟物理断电。单文件架构下，若超租期提交落盘后、撤销落盘前崩溃，无法仅凭本库证明按时提交。若撤销介质不可写，进程内停服也不能代替持久隔离。两种情况均按 KI-04 处置。

---

## 历史记录 · 第三次独立复审候选 · 2026-12-20

二次复审判定 FAIL。本次只处理 B01–B03、N02–N04。用户要求暂停提交与合并，仍使用 `feat/rfc-001-efficiency-suite` 上未暂存的实现，HEAD 为 `f13204d`。本节为实施自测，等待第三次独立只读复审。下方保留的 141 项结果和实网抽样均属于上一轮。

| 项目 | 修复及离线验证 |
|---|---|
| B01 | sync.py 和 schema_efficiency_versions.sql 分离数据与发布凭据。test_commit_wait 的 6 个用例覆盖 Tx 1 延后、Tx 2 插入异常、提交前超时、提交异常、提交返回超时及确认超时。正常用例验证 Commit-Wait、提前 1 微秒不可见、等时可见，以及列表和入场匹配的时间一致性。 |
| B02 | market_data.py、schemas.py 传递实际覆盖边界。test_clamped_history_unchanged 先写入截断段完整历史，再发布请求 900 日、实际覆盖 720 日的输入，比较截断段全部输入行、结果行、可见记录及总数。test_no_inferred_gap_when_coverage_missing 证明无覆盖声明的残缺批次被拒绝。 |
| B03 | schemas.py、journal_tagger.py 和 tools_efficiency.py 保留交易对与场所，并区分账本及行情单位。test_journal_instrument_identity 双向验证精确交易对、裸 BTC 拒配、显式场所放行及 USD 账本与 USDT 行情分离。旧混合样本改用同一场所验证原有时点与盈亏金标。 |
| N02 | tools_efficiency.py 对列表及最新状态共享只读事务。test_read_snapshot_survives_concurrent_commit 在两次读取之间用第二连接提交，第一次查询仍得到原截面，下一次才看到新状态。 |
| N03 | test_report_failure_after_publish 注入统计异常，验证 CLI 单列 REPORT_FAILED、FAILED 数为零，数据库保留 PUBLISHED。 |
| N04 | db.py 用独立内存库编译唯一标准 DDL，test_contract_preflight 分别注入列类型、主键、外键不一致，均拒绝迁移。另在含旧增量记录的七表临时库执行文档脚本，重复迁移和旧表指纹校验通过。 |

### 复验范围

- 效率专项 65 项全部通过。指定的离线 pytest 和 uv run pytest 均通过 156 项，排除 1 项 live。原 141 项保留，新增 15 项。306 条警告来自 hmmlearn 对 NumPy 数组形状的弃用操作。
- Ruff 通过。两份原 SQL 的指定 git diff 无输出。未跟踪的 schema_mechanical_flows.sql 还与二次复审确认的 Git blob `d3e373c15b6bfd0da202ac7177e8beb63c5805c7` 一致。
- 默认租期 50 ms。不可变凭据只追加，Tx 2 提交返回后另以自动提交写入批次确认。已提交但迟到的凭据保留以供审查，未通过确认的批次不可见。时序测试使用注入时钟，未模拟机器断电、磁盘损坏或跨进程多写者。
- 限于临时库、内存库与合成日志。未访问本地真实数据库、未同步实网、未迁移正式库。正式迁移须先通过独立复审，参阅[迁移 002](../migrations/002_efficiency_suite.md)及[决策记录](../adr/ADR-P06-001.md)。
- 本次 18 文件指纹沿用文末相同文件集与算法，SHA-256 为 `8c383a201688138f1c8c8c85a495fa019514bd6b476e8bb9e1f1b23d5d673a24`。

---

## 历史记录 · 第二次独立复审前的实施自测

分支 `feat/rfc-001-efficiency-suite`，HEAD `f13204d`。用户明确要求保留当前分支且禁止提交，暂无独立功能提交。普通 git reset 已解除原 16 个文件暂存。原规格在本轮执行期间从工作区消失，用户再次确认继续按已读取的版本执行。未重建该文件。参阅[原始证据](P06_REVIEW.md)、[口径决定](../adr/ADR-P06-001.md)、[迁移说明](../migrations/002_efficiency_suite.md)。

## 实测与对照

修复前专项实测中 09:00 才可见的依赖在 05:00 就参与结果，缺库请求没有拒绝，7 次调用只产生 1 条审计。其他复现细节见原审查 D1 至 D4。下表列出本轮复验，所有列出的离线用例均通过。

| 编号 | 旧问题与实施位置 | 复验用例和结果 |
|---|---|---|
| R01 | 迟到与覆盖。efficiency_engine.py、sync.py、db.py 取全窗口最大可用时间，按批次追加版本 | test_late_dependency_no_early_label、test_versions_revision_gap_and_replay 验证提前一微秒不可见、相等可见、06:00 保留首版、09:00 修订和失效不回退 |
| R02 | 未来行与无关快照。tools_efficiency.py、journal_tagger.py 按同一应到周期查询，去除 snapshot 依赖 | test_fixed_hash_limit_and_journal 注入 2099 年行及快照，历史哈希和入场标签稳定，trace 变化。test_breakeven_and_late_older_period 验证旧周期迟发不挤掉新周期 |
| R03 | 缺数误判早收。market_data.py 使用交易日日历、精确子段与 UTC 边界 | test_grid_dst_half_day、test_partial_morning、test_regular_day_replay_duplicate_and_range 验证 DST、早收、缺任意子段、跨日复算、错价和数组长度 |
| R04 | 请求期建库。server.py、db.py 仅打开已有文件，检查审计表，保留注入内存库 | test_missing_file_and_missing_audit、test_dispatch_errors 验证缺文件保持不存在、缺表不建表、旧六表仅追加审计 |
| R05 | 错误未记录。server.py、audit_logger.py 先建调用上下文，SDK 校验与业务异常统一处理 | test_dispatch_errors 验证 1 次降级和 8 次错误共 9 条不同 trace，错误不回显文件名。test_audit_failure 验证写失败不返回业务内容 |
| R06 | 来源和参数混用。models.py、schemas.py、sync.py 区分场所、交易对、单位、粒度和配置 | test_source_and_environment_partitions 验证双源及自定义配置隔离，拒绝未验证输入，排除失败和模拟批次 |
| R07 | 备源超限。market_data.py 独立翻页重算 | test_independent_fallback_pagination 用模拟主源 HTTP 503，验证 30 日和 80 日分页、乱序、重复及越界裁剪 |
| R08 | 退化数据仍分类。efficiency_engine.py、sync.py 隔离缺段、零量、预热不足和零波幅 | test_all_up_all_down_flat_and_zero_volume_guards、test_sync_failure_isolated 验证空输出及失败批次隔离 |
| R09 | 日志歧义和过期。journal_tagger.py、schemas.py 校验时区、币种、净额、单标的声明及重复交易 | test_invalid_journal、test_journal_tagger_forbids_peeking_unclosed_bar_and_filters_symbol 验证分项拒绝和 +120/−60 的胜率 0.5、盈亏比 2、期望 30。空组比例为 null |
| R10 | 相对排名被解释为绝对因果。efficiency_engine.py 收窄文案，保留严格阈值 | test_midrank_direction_and_warmup、test_strict_thresholds 及原放量跨秩用例验证方向、并列秩、等比放量与阈值相等 |
| R11 | 全历史加载。market_prices.py 委托内核，db.py 在 SQL 选版本后计数、限量和批量匹配 | test_fixed_hash_limit_and_journal 核对 7 条可见仅返回 5 条，匹配率 0.5 |
| R12 | 迁移与交接缺失。独立 DDL、迁移 002、ADR 和交接单 | test_migrate_twice_rollback 验证空库、六表和七表副本事务中断、原内容一致和重复迁移。提交按用户要求延后 |

## 测试边界

- 两种 Ruff 入口均通过，git diff src/storage/schema.sql 为空。专项三文件 50 passed。uv run pytest 和 .venv 下 pytest -m "not live" 均为 **141 passed, 1 deselected, 306 warnings**。警告为 hmmlearn 对 NumPy 数组形状赋值的弃用提示。
- 保留原 103 个用例名，增加 38 个用例。旧断言按批准口径调整。覆盖式更新改验版本可见性，平价无波幅和零量不再发出分类，模拟旧指标不得通过生产查询。合成等间距算例改用连续 UTC 网格，收市改查 close_ts，日志增加明确单位声明。未降低数值金标和风险门控要求。
- 本次未改动原六表、旧增量 DDL、个人日志和本地实际数据库。旧表无可信来源版本，默认不读取。无原始首发档案时，新抓取的数据不能证明历史交易当时已知。

## 隔离公开源抽样

临时 DuckDB，默认回看长度，UTC 2026-12-20 06:25:30 至 06:26:12 形成版本。下表按 1H、4H、1D 顺序列出实际输入行数与当前质量。聚合时任何小时子段零量均使窗口无效，故最后一轮 Coinbase 4H 也降级。下表没有混入模拟响应。

| 来源 | 输入数 | 当前质量 | 最早观测日 |
|---|---|---|---|
| Yahoo SPY | 444 / 323 / 274 | GAP / GAP / OK | 2026-09-21 / 2026-04-24 / 2025-11-17 |
| Yahoo QQQ | 444 / 324 / 274 | GAP / GAP / OK | 同 SPY |
| Binance BTCUSDT | 719 / 479 / 259 | OK / OK / OK | 2026-11-20 / 2026-10-01 / 2026-04-05 |
| Coinbase BTC-USD | 719 / 479 / 259 | ZERO_VOLUME / ZERO_VOLUME / OK | 同 Binance |

美股截至 12 月 18 日，加密截至 12 月 20 日零时至 06:00 UTC 之间各自最近完整周期。SPY 缺 1 个小时及 8 个 4H 槽，QQQ 缺 1 个小时及 7 个 4H 槽。合计 6 组完整，6 组部分成功，0 组采集失败。同步后 12 次服务查询前后，批次 12、输入和结果各 5014，旧表与其他业务表均为 0，审计由 0 增至 12。没有测试真实供应商故障、历史修订来源真伪或个人交易日志。

## 第二次复审前文件指纹（历史）

以下实现、依赖及测试按 Windows Python sorted(Path 列表) 排序，逐项拼接 POSIX 相对路径 UTF-8、NUL、文件字节（CRLF 转 LF）、NUL。SHA-256 为 d2b4784d9c80a052407694f07d98069d02d948ff9ea2fd798aef25505adfbb7c。

- pyproject.toml
- src/analytics/efficiency_suite/__init__.py
- src/analytics/efficiency_suite/efficiency_engine.py
- src/analytics/efficiency_suite/journal_tagger.py
- src/analytics/efficiency_suite/market_data.py
- src/analytics/efficiency_suite/schemas.py
- src/analytics/efficiency_suite/sync.py
- src/ingestion/adapters/market_prices.py
- src/mcp_server/audit_logger.py
- src/mcp_server/server.py
- src/mcp_server/tools_efficiency.py
- src/storage/db.py
- src/storage/models.py
- src/storage/schema_efficiency_versions.sql
- tests/test_efficiency_pit.py
- tests/test_efficiency_sources.py
- tests/test_efficiency_suite.py
- uv.lock
