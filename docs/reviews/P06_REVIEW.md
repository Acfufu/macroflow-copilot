# P06 独立技术与量化审查 · RFC-001

**历史审查结论为 FAIL。** 受审实现会将尚不可用的行情写进过去的标签，也能在只读请求中建表。用户已取消 P06_FIX。下文仅保留审查证据与建议，不作为开发任务或阶段授权。

## 证据边界与独立性

- 2026-12-20 UTC，Phase 5 对应 `bbaffc6` / `v2.0-mvp`。之后有 `9cd465e` 和归档三份 RFC 的 `f13204d94247206e3d90c2f009b45e7e0bd9e69d`。初查时 `main`、`feat/rfc-001-efficiency-suite` 均指向后者。P06 是本次对 Phase 5 后首个增量的文档编号。审查对象包括未暂存差异和未跟踪文件，单独检出当时的 HEAD 无法复现。
- 初读交接单记录至 Phase 5。先读 AGENTS、开发计划相关条款、[RFC-001 草案](../specs/rfc_001.md)、[迁移 001](../migrations/001_initial_schema.md)、Git 差异、源码和测试，实施独立反例并形成 FAIL，再核对更新后的交接单。未将另两份 RFC 的提案视为已批准例外。
- 审查文件集为 `src/analytics/efficiency_suite/*.py` 五个文件、`src/ingestion/adapters/market_prices.py`、`src/storage/{db.py,models.py,schema_mechanical_flows.sql}`、`src/mcp_server/{server.py,tools_efficiency.py}`、`tests/{test_efficiency_suite,test_mcp_server,test_storage}.py`。对这 14 个文件按 Windows Python `sorted(Path列表)` 排序，各取 POSIX 相对路径 UTF-8、NUL、文件字节（CRLF 转 LF）、NUL 顺序拼接，SHA-256 为 `91d514ad74a37910aad9826af47a8b1dc7f7abfcf321e3f3c2ad83abb394a4f7`。另查共用审计器、API 连接、数据源基类、工作区规则及忽略项。
- Windows / Python 3.12.13，独立运行 `uv run pytest tests/test_efficiency_suite.py -q` 得 12 passed，`uv run ruff check src tests` 通过，`uv run pytest` 得 103 passed、1 deselected、306 条 hmmlearn / NumPy 弃用警告。默认排除 live。测试之外用 `uv run python -` 运行临时诊断，使用内存库、临时目录和 httpx.MockTransport。现有库仅用 DuckDB read_only 连接，未向供应商发实网行情请求，未读取个人交易日志。
- 只读扫描本地 `market_efficiency_metrics` 共 2,243 行，SPY、QQQ、BTC 各 1H/4H/1D。逐行按默认 N 核对归一关系（绝对容差 1e-12）和现有分类器映射，失配 0，发布时间不晚于开盘的行数 0。缺少原始输入、批次及源版本，不能由此认证行情真伪或首发时间。

## 裁决依据

B 为阻塞，H 为高风险，M 为中等风险。下表路径以仓库根为起点，E 指 `src/analytics/efficiency_suite/`，A 指 `src/ingestion/adapters/market_prices.py`，T 指 `src/mcp_server/tools_efficiency.py`，S 指 `src/mcp_server/server.py`。行号对应审查快照。

| 编号与严重度 | 源码位置 | 复现证据 | 影响范围 | 修复建议 | 可判定的验收标准 |
|---|---|---|---|---|---|
| R01 B 依赖晚到与覆盖修订 | E/efficiency_engine.py 113–126、162–226，src/storage/schema_mechanical_flows.sql 4–15，src/storage/db.py 684–765，tests/test_efficiency_suite.py 97–123 | D1 第二条输入 09:00Z 才可见，结果却标 05:00Z。将同一输出的可用时刻更新为 09:00Z，06:00Z 历史查询从有值变空。现有测试要求读到覆盖值 | 全部历史回放、重跑与日志标签 | 保存来源、首次可知时间及不可变版本，取全依赖最大可用时刻，按截面选版本 | 晚到前无值，修订前可重现旧版，修订后才切换，同批重跑无新增 |
| R02 B 截面与快照错配 | T 121–151、173–193、220–248，S 239–243，E/journal_tagger.py 259–291 | D1 默认查询返回 2099 年行。向库中添加 12 月快照，1 月查询数据未变但 snapshot_id 和 response_hash 改变。日志按最后发布时间选择，旧周期迟发能挤掉较新周期 | MCP 历史证明、默认查询、交易归因 | 单一 cutoff 下先选版本再选最新周期，解绑无关宏观快照，分开报告截止与数据时点 | 未来注入不改变固定截面业务哈希，乱序修订后 MCP 和同刻日志一致 |
| R03 B 美股时段和残缺聚合 | A 466–548、608–676，src/ingestion/base.py 213–215，tests/test_efficiency_suite.py 289–368 | D2 正常日只缺下午时，含 13:30 才结束子段的聚合被提前标为 13:00。仅一个 11:30 子段也发出 4H。本地 11 月 27 日 SPY 日频标 16:00，SPY、QQQ 各有一条 13:00 开始的 1H | 早收市误判、前视、非同质时段比较 | 版本化交易所日历，验证精确子段、时长与可用时间，隔离历史坏行 | 正常、半日、夏令、缺段、当日与次日重放一致，父段不早于任一子段 |
| R04 B 只读请求改变业务结构 | S 212–236，src/storage/db.py 49–72，T 1–6，tests/test_efficiency_suite.py 590–598 | D3 不存在的文件路径首次查询后出现文件与 7 张表。现有旧库测试注入连接，绕开实际初始化路径 | 首次部署、误配路径、缺审计表的存量库 | 仅离线初始化，打开前校验已存在，审计不可用则关闭服务或拒绝调用 | 文件缺失不创建，缺审计表零 DDL，无未审计业务响应；完整旧六表只追加审计 |
| R05 B 错误调用无审计 | S 852–879，T 105–110、205–212、269–306，src/mcp_server/audit_logger.py 99–117 | D3 通过 MCP 分发，成功后审计为 1，连续三次错误后仍为 1。测试 565–585 行只在错误前数日志 | 两个新工具的合规追溯 | 在参数校验前分配 trace，统一成功、降级、失败的单次追加，脱敏 | 可写审计库下四次调用四条唯一记录，错误可按 trace 查询，审计失败不泄露结果 |
| R06 H 来源、单位及配置丢失 | A 686–734、756–790、851–854，src/storage/models.py 173–222，E/schemas.py 60–71，T 119、179 | D1 用 N=2、M=3 落库，工具报告 24、240。BTCUSDT 和 BTC-USD 映射同一键，表无供应商、币种、环境或配置字段。合成记录与同步记录使用相同写接口 | 跨源重算、Mock 混入风险、结果解释 | 分区并持久化来源、交易对、计价、配置、环境与输入指纹，生产只接纳可验证批次 | 两个场所及自定义配置互不覆盖，生产拒绝合成或未知来源，如实回显参数 |
| R07 H 默认备源不可用 | A 692–746、756–795、810–854，E/sync.py 36–40、75–99 | D2 主源空时，Coinbase 单请求跨度为 720 或 1,920 个小时，超过 300。未裁掉 start 之前数据，Binance 页数耗尽也无完整性判定 | BTC 1H/4H 默认同步、缺口与回暖 | 逐页限额、范围裁切、去重、完整性及状态报告，禁止隐式拼源 | 默认跨度在模拟上限下可完成，重叠乱序无重复，短页缺段或超限明确降级 |
| R08 H 无效行情生成有效结论 | A 438–453、611、642，E/efficiency_engine.py 113–126、154–155、219，E/sync.py 82–99 | 高低价 98/102、开收 100/101 被静默改为 101/100。D1 最后两段量为零，输出 e_liq=1 与 VACUUM_TREND。缺值跳过后按剩余行连续计算 | 错误行情进入分类，空批次可留下旧结果 | 严格校验数组和价格，记录缺口，零成交及无效窗口不分类 | 反例均有明确质量码，窗口重新完整后才恢复，旧值不能伪装为新鲜值 |
| R09 H 日志失真 | E/journal_tagger.py 75–85、139–185、197–212、272–324，E/schemas.py 145–151，T 225–249 | D4 重复 ID、空标的、离场早于入场均通过，字符串 1,25 被读为 125，两笔都匹配 744 小时前的 BTC 小时指标，空组胜率显示 0 | 样本数、总盈亏、胜率、期望和标签 | 明确单位、交易唯一性与数字格式，按应到周期检查陈旧度，无样本用 null | 拒绝歧义输入，过期标 UNMATCHED 并报告原因，空组不产生零胜率，分组对账 |
| R10 H 经济含义与黄金命题过强 | docs/specs/rfc_001.md 46–66、76–77，E/efficiency_engine.py 25–31、90–100、173–194，tests/test_efficiency_suite.py 165–189 | D1 全量和末两段放量后排名仍为 0；测试只选了跨秩样本。D1 开收相等仍得到 a_time=1。描述直接断言被动吸收和盘口深度 | 研究解释、未来选择偏差与误导性标签 | 明示代理属性、方向集合与秩条件，保留公式待确认，禁用因果或显著性断言 | 样本跨秩、同秩、等比缩放与跳空都覆盖，文案仅陈述观测量及研究假设 |
| R11 M 边界与重复处理 | A 426–548、608–676、800–828，E/sync.py 72–84，T 126–174、229 | 交易时段清洗聚合在适配器，两个缺数分支重复构造同一响应。lookback_bars=1 仍先查全部再切片，日志也加载全历史 | 内核职责、重复逻辑、历史规模扩大后的资源成本 | 适配器仅传输，确定性校验聚合归 analytics，合并缺数路径，数据库按需限量 | 相同输入离线复算一致，查询只物化请求行数，单独返回准确总数，日志按需要的周期取数 |
| R12 M 交付不可复现 | docs/specs/rfc_001.md 3–5、22–24，src/storage/db.py 27–28、67–72，docs/HANDOFF.md 原版本与范围 | 初查只有草案，SQL 实际位于 src/storage，指定迁移路径缺失，未找到独立验收报告及 ADR。初查 HEAD 不含实现 | 新工作树还原、迁移与审批依据 | 唯一可执行 DDL、迁移索引、ADR、独立报告与实际 Git 对象互链 | 从可定位功能提交复现，迁移可重放，验收报告标明实测与未验证范围 |

## 独立诊断复现卡

**D1 · 时间、配置和秩。** 取 2026-01-01 00:00Z 起五个连续 BTC 1H，初始 release 为开盘加一小时，四价均等于各自的 [100,101,102,103,104]，量全 1，N=2、M=3。每次变体从原样本重置。用 `compute_efficiency_series` 观察唯一输出。追加第六条价格 9999，首条输出保持相等，这是通过的正对照。单独将索引 1 的 release 延至 09:00Z，结果仍为 05:00Z。全量乘十、仅末两条乘十均不改变末秩。将末两条置零得到 R08。

将原输出写入初始化内存库，通过 `create_mcp_server(db=db)` 的服务以 06:00Z 查询。用 tests/test_mcp_server.py 的 `_seed_snapshot_db(db, _make_sample_facts())` 添加 2026-12-18 快照后重查。再将原记录同键的 release 改为 09:00Z 并 upsert，重查。另写 2099-01-01 00:00Z 开盘、01:00Z 可见的记录，省略 as_of 查询。R01、R02、R06 均可复现。

**D2 · 时段与备源。** 通过 MockTransport 返回 2026-12-17 美东 09:30 起每小时一条的 Yahoo 格式数组，开高低收量为 100/102/98/101/1，截止取次日 09:30。比较前四条、仅第三条以及全七条的 1H 与 4H 结果。全七条上午正常结束于 13:30。另交换高低价复核静默改写。加密测试改用 UTC 锚点，令 Binance 返回空数组，按默认 30/80 天分别请求 1H/4H，捕获备源的 (end−start)/granularity，超过 300 时模拟 400。两次均抛 IngestionError，未将模拟响应当作实网错误。

**D3 · 请求路径。** 在临时目录指定不存在的 db_path，调用服务 BTC 查询后用只读连接列举表。另用已初始化内存库实际调用 `await mcp.call_tool(name, args)`，顺序为查询 BTC、查询 ^SPX、BTC 日志空路径、查询缺 symbol。返回一次正常降级和三次 ToolError，逐次计数 1/1/1/1。独立复查旧工具和 API 见 [跨阶段登记](../../KNOWN_ISSUES.md)。

**D4 · 日志。** 临时 CSV 指定 target_symbol=BTC，用 D1 原输出调用 `tag_journal_trades`，时框 1H。读得两行同 ID，合计 105，两个标签均匹配。原始最小输入如下。

```csv
trade_id,symbol,entry_ts,exit_ts,pnl
X,,2026-02-01T05:00Z,2026-01-01T00:00Z,"1,25"
X,BTC,2026-02-01T05:00Z,,-20
```

## 量化复核与事实来源

- 高低价和前收有效时，各段 LTR 至少为该段对数收益绝对值。三角不等式给出原始效率上界 1，单调无额外波幅时取等。归一化上界为 2√N，无法直接解读为概率或不同交易时长下统一的显著性。A_vol 共同缩放两侧分母在非退化区间代数等价。现有方向分组按相邻收盘收益符号，RFC 的阳阴描述有歧义。
- Λ 与路径效率共享波幅项。全样本成交量同比例放大将同比例缩小所有 Λ，排序可完全不变。固定参考下，只有越过比较值或改变并列关系才会改变秩。成交额代理 C×V 与逐笔成交额可能不同。[Binance 现货字段](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market)另列 quote asset volume。使用 USDT 报价无法直接声称测得美元盘口深度。
- [NYSE 交易日历](https://www.nyse.com/trade/hours-calendars)及 [Nasdaq 日历](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule)均列出 2026-11-27 美东 13:00 提前收市。[Coinbase Exchange 接口](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles)规定单次最多 300 条，可能含起点前记录和无成交缺口。Yahoo 的 720 天限制只核实为本地截断策略，未核实为稳定服务承诺。交易结束时间也无法证明历史供应商首次发布时间。
- 未见阈值预注册、独立样本外验证或盘口实测对照。重叠窗口、重复交易与事后挑选分组会妨碍独立样本推断。现有固定阈值只可作描述分区，不推断收益改善、最优参数或因果关系。检查未发现本增量接入交易路由、前端图表或自动决策。测试用临时库与 MockTransport；未发现实际合成数据混入本地库的直接证据，当前字段也无法排除。

## 与开发者验收材料对照

独立结论形成后复查用户指定的 `docs/specs`，当时只有三份 RFC 和占位文件。更新后的 `docs/HANDOFF.md` 包含 RFC-001 验收摘要。离线计数、Ruff 与 `git diff HEAD -- src/storage/schema.sql` 为空均复核一致。摘要记录了用户实网确认，本轮未获得独立验收报告、实网样本或首发档案，无法复核其覆盖范围。仅比较 release 与 entry 不能防止写入时的倒填；仅验证成功审计也不能证明所有请求可追溯。Git 实际状态以交接单审查补记为准。上述证据维持 FAIL。
