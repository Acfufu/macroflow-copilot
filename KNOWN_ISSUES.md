# 跨阶段问题登记

2026-12-20 · 由 [P06 审查](docs/reviews/P06_REVIEW.md) 发现。以下均为 OPEN，仅作历史问题登记。工作区曾记录取消，用户随后确认继续 P06_FIX。

| 编号与严重度 | 源码位置 | 复现证据 | 影响范围 | 修复建议 | 关闭标准 |
|---|---|---|---|---|---|
| KI-01 高 | src/api/deps.py 60–86，src/storage/db.py 49–72 | 在临时目录用不存在的路径进入 ApiRuntime(db_path=path).open_request_db()，未执行任何业务查询即出现文件及 7 张表 | Phase 5 API 共用只读连接，旧初始化路径会附带创建 RFC-001 表 | 将建库及迁移限制在显式离线入口，API 缺库时明确报告未初始化 | 缺文件、缺核心表时零建库和零 DDL；已初始化库读请求保持结构和业务内容不变 |
| KI-02 高 | src/mcp_server/server.py 472–480、571，src/mcp_server/audit_logger.py 99–117 | 已初始化内存库执行 await mcp.call_tool("simulate_deleveraging_shock", {"rho_new": 2})，收到 UnexpectedToolError，审计增量 0 | Phase 4 的既有推演工具参数错误，其他旧入口尚未逐项核验 | 在共用分发层统一追踪、脱敏错误及失败关闭，逐端点核对 | 该反例产生唯一可查询的失败记录，成功路径无双写，审计不可用时无业务响应 |
| KI-03 高 | src/ingestion/adapters/market_prices.py 130、173、239，src/ingestion/base.py 213–215 | 对 2026-11-27 调用 US_EQUITY_CLOSE_1600_ET 规则固定得到美东 16:00。[NYSE 当日日历](https://www.nyse.com/trade/hours-calendars)的核心时段 13:00 结束 | Phase 1 美股日频的预定收市映射，实际首发仍需独立证据。P06 同类缺陷见 R03 | 在既有数据链路区分日历收市和真实可知时刻，评估历史影响，禁止无证据回填 | 正常日、早收市、休市与夏令测试通过，旧快照可复现且时间来源可追踪 |

## 2026-12-20 复测补记

KI-02 非法 rho 已纳入 `tests/test_efficiency_pit.py::test_dispatch_errors`，通过共用分发入口验证一请求一条脱敏审计。保留 OPEN 等待复审，其余既有入口未逐项独立复验。KI-01、KI-03 属于原 API 和旧日频链路，本次未修改。详见[验收报告](docs/reviews/P06_FIX_ACCEPTANCE.md)。

## KI-04 · B01-C 单文件发布故障域（架构师已签收残余边界）

发布协议见 [ADR-P06-001](docs/adr/ADR-P06-001.md)。Tx 2 同时提交凭据与 PUBLISHED，消除多步确认裂脑和前序提交时间误用。默认租期 1000 ms，保证覆盖从 Tx 2 开始至 COMMIT 返回观测的 commit_duration <= commit_lease。超时由存续进程在解除读保护前追加撤销，所有截面排除已撤销批次。

**高影响残余边界。** 单文件 DuckDB 未接入外部 TrueTime 或协调服务。当最终原子 COMMIT 系统调用阻塞超过租期，且在落盘后、撤销持久化前发生崩溃或断电，库内可能留有 PUBLISHED 与凭据，但没有可证的提交完成时间。这属于断电或磁盘故障域。撤销介质不可写时同样无法承诺跨进程隔离。故障注入仅验证进程存续路径，未做物理断电试验。

**处置。** 发生 PublicationQuarantineError 或上述异常停机时，停止受影响文件的效率服务与同步，保留 run_id、错误链、数据库和 WAL，在隔离副本核查故障时间内的批次。进程内禁用标志不跨重启。未能证明按时提交的批次不得放行，需人工审查后持久撤销或保持文件隔离，并用新 run_id 重算。不得改写凭据、结果或回填推测的时间。参见[迁移与回退步骤](docs/migrations/002_efficiency_suite.md)。
