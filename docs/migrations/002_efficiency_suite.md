# 002 · RFC-001 版本表离线迁移

唯一 DDL 为 [schema_efficiency_versions.sql](../../src/storage/schema_efficiency_versions.sql)。保留核心六表及旧 `market_efficiency_metrics` 的结构和内容。旧行按 LEGACY_UNVERIFIED 处理，不复制到新表。无需重建旧表。

## 第四次复审版契约

迁移只涉及以下五张表。以链接中的 SQL 为唯一结构来源，应用层不提供改写既有输入、结果或发布凭据的接口。

| 表 | 主键 | 说明 |
|---|---|---|
| efficiency_runs | run_id | requested_start、effective_start、effective_end 为 TIMESTAMPTZ，coverage_clamped 为 BOOLEAN |
| efficiency_inputs | run_id, observation_ts | 规范输入或明确缺口，按版本追加 |
| efficiency_results | run_id, observation_ts | 全窗口结果、依赖摘要和质量，发布后不回写 available_at |
| efficiency_run_publications | run_id | data_committed_at、publish_started_at、published_at 为 TIMESTAMPTZ，manifest_sha256 为 VARCHAR |
| efficiency_run_revocations | run_id | reason 为 VARCHAR，detected_at 为 TIMESTAMPTZ，仅追加一次，适用于所有截面 |

输入、结果、发布凭据分别以 run_id 外键引用 efficiency_runs，撤销记录以 run_id 外键引用 efficiency_run_publications。migrate_efficiency 先在独立内存库加载标准结构，再在目标事务中对照同名表的有序列名、类型、可空性、主键和外键（含引用目标）。目标 DDL 前拒绝冲突，执行后再校验五表，失败回滚。

旧三表试验版使用 request_start、request_end。旧四表试验版含已废弃的 publish_committed_at。二者均不能直接视为五表契约。遇到 SCHEMA_MISMATCH 必须停止。保留原副本，改在迁移前的六表或七表副本上重新演练。没有合适备份时，保持旧库隔离并另行审查数据保留方案。禁止自动删除旧表或为旧行伪造发布时间。

## 操作步骤

1. 复审通过后再安排迁移。暂停写入及服务，正常关闭 DuckDB，确认没有未合并的 WAL。保留独立备份，先用副本演练。以下命令从仓库根执行，示例指向已存在的副本。
2. 执行离线迁移。脚本遇到不存在的文件会停止，前后比较原表行数和行哈希汇总。不会调用 init_schema。

```powershell
@'
from src.storage.db import MacroFlowDB
with MacroFlowDB("data/macroflow-review.duckdb", existing_only=True) as db:
    old = set(db.list_tables())
    new = {"efficiency_runs", "efficiency_inputs", "efficiency_results", "efficiency_run_publications",
           "efficiency_run_revocations"}
    def fingerprint():
        return {t: db.conn.execute(f'SELECT count(*), bit_xor(hash(r)) FROM "{t}" r').fetchone()
                for t in old - new}
    before = fingerprint()
    db.migrate_efficiency()
    db.migrate_efficiency()
    assert before == fingerprint() and set(db.list_tables()) == old | new
    print("Migration 002 verified")
'@ | uv run python -
```

3. 在副本上同步并核对每组来源、缺口和最新状态。PARTIAL、FAILED 和 REPORT_FAILED 均使 CLI 非零退出。REPORT_FAILED 表示发布已完成，需单独核查统计查询，处理数据缺口后重跑。不得用旧表补齐。

```powershell
uv run python -m src.analytics.efficiency_suite.sync --db-path data/macroflow-review.duckdb --symbols SPY QQQ BTC --timeframes 1H 4H 1D
```

4. 核验后如需迁移本地正式库，将副本路径换成 `data/macroflow.duckdb` 再按相同步骤执行。六表库可直接执行 002。空库只生成五张版本表，缺审计能力时 MCP 仍拒绝请求。

## 发布后只读核查

Tx 1 的 STAGED 行缺少凭据，不可用。Tx 2 原子提交凭据和 PUBLISHED。撤销保留原批次和凭据，查询时必须排除，不能只检查 PUBLISHED。检查各批状态可使用以下只读语句。

```sql
SELECT r.run_id, r.status, r.environment, p.data_committed_at,
       p.publish_started_at, p.published_at, x.reason, x.detected_at
FROM efficiency_runs r
LEFT JOIN efficiency_run_publications p ON p.run_id=r.run_id
LEFT JOIN efficiency_run_revocations x ON x.run_id=r.run_id
ORDER BY r.acquired_at DESC;
```

只允许 PROD、PUBLISHED、存在凭据且不存在撤销的批次。PIT 还要求结果 available_at、凭据 published_at 均不晚于查询截面。撤销不受历史截止时间过滤。STAGED、已撤销及提交结果未知的批次禁止复用，排查后使用新 run_id。

对 coverage_clamped 为真的批次，核查 effective_start 之前没有该批生成的输入缺口。对比原六表及旧增量表摘要时应在测试 MCP 调用前完成，MCP 会按契约追加审计。

## B01-C 架构师签收边界

单文件 DuckDB 不使用外部 TrueTime 或协调服务。凭据和状态在同一事务生效，消除多次确认裂脑及前序时间戳误用。commit_duration 从 Tx 2 开始计至 COMMIT 返回观测，默认 commit_lease 为 1000 ms。保证覆盖 commit_duration <= commit_lease 和进程存续时的超租期撤销隔离。撤销失败时 PublicationQuarantineError 要求停服，不能直接重启放行。

若最终原子 COMMIT 阻塞超租期，且在落盘时进程崩溃或断电，撤销未落盘，单靠五表无法识别全部迟到批次。此项归入断电与磁盘故障域。按 [KI-04](../../KNOWN_ISSUES.md) 保留证据、隔离数据库及 WAL，核验后再恢复。禁止按旧时间戳推断异常批次有效。

## 回退

DDL 异常自动回滚。发布后若要停用，停止同步及效率工具服务，隔离版本数据，保留审计、核心表及旧表。禁止自动切回未验证行，禁止用旧备份覆盖迁移后的审计和其他新增数据。先在隔离副本核对增量再决定恢复方案。
