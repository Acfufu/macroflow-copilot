# 项目开发计划书：MacroFlow Copilot（无技术分析个人宏观与机构流交易助手）

> **版本**：v2.0（已整合 LPPLS + GSADF / BSADF 内生正反馈与临界态探测模块）  
> **适用环境**：Google Antigravity（反重力 IDE）  
> **使用方式**：将本文件保存至项目根目录 `DEVELOPMENT_PLAN.md`，在 Antigravity 中输入 `/plan 请严格按照 DEVELOPMENT_PLAN.md 生成分阶段实施计划并等待我的审查`，即可触发规划模式并按阶段推进。

---

## 1. 项目定位与给 Agent 的最高指令（Non-Negotiable Rules）

本项目为个人交易员构建一套**完全剥离技术分析**的宏观与机构流监测系统，核心目标是追踪**金融中介资产负债表约束、货币市场融资管道、美债期限溢价、离岸美元基差、系统化机械对冲流**以及**内生正反馈临界态（LPPLS / BSADF）**，在价格发生非线性相变前识别机构平衡瓦解信号。

**所有参与开发的 Agent 必须无条件遵守以下七条硬约束：**

1. **严禁技术分析污染**：代码库中不得出现任何 K 线形态、均线（MA/EMA）、MACD、RSI、布林带等启发式技术分析计算或图表组件。LPPLS 与 BSADF/GSADF 严格定位于**内生正反馈与临界相变探测器**，严禁作为裸价格顶底择时信号单独触发交易。
2. **计算与语义物理隔离**：所有数据抓取、清洗、对齐、金融数学运算、临界态检验与体制识别必须在确定性 Python 内核中完成；大语言模型（LLM）**严禁直接计算数值**，只能通过**只读 MCP Server** 读取结构化 `facts_payload` 进行文本解码与多空对抗分析。
3. **强制人工风控闸门（Human-in-the-Loop）**：系统严禁对接任何自动下单路由，MCP Server 仅暴露只读资源（Resources）与只读推演工具（Tools），每次查询必须写入带 `trace_id` 的审计日志。
4. **双时间戳防穿越（Bi-temporal / Point-in-Time）**：所有时序数据表必须强制存储 `observation_date`（统计周期日）与 `release_timestamp`（市场实际看到该数据的 UTC 发布时间）。BSADF 与 LPPLS 历史回测或快照计算时，窗口右端点 $t_2$ 严禁使用任何未来数据或全局极值缩放。
5. **统计口径硬对齐**：计算美联储净流动性时，严禁混用周均值 TGA（`WTREGEN`）与周三时点总资产（`WALCL`），必须严格使用周三时点对齐公式：`WALCL - WDTGAL - RRPONTSYD`。
6. **严禁实盘使用 GSADF 与单窗口 LPPLS $t_c$**：GSADF 仅用于离线历史体制复盘；实盘日度监测仅允许使用 **BSADF（配合 Wild Bootstrap 临界值）** 与 **多窗口 DS LPPLS 置信指标（Confidence Indicator）**。
7. **分阶段提交与测试先行**：每个 Phase 完成后必须运行 `pytest` 全部通过，并暂停等待人工 Review 后再进入下一阶段。

---

## 2. 系统架构与推荐技术栈

```text
macroflow-copilot/
├── AGENTS.md                        # Antigravity 全局规则与口径约束
├── DEVELOPMENT_PLAN.md              # 本开发计划书 (v2.0)
├── pyproject.toml                   # uv + Python 3.11+ 依赖管理
├── .env.example                     # FRED_API_KEY / CFTC_APP_TOKEN / IBKR 等配置
├── src/
│   ├── config/                      # 环境变量、指标字典、告警阈值与临界态标的池配置
│   ├── storage/                     # DuckDB 数据库连接、双时间戳表结构、Parquet 归档
│   ├── ingestion/                   # 第一层：官方免费 API 采集器 + 商业接口预留适配器
│   │   ├── fred_alfred.py           # FRED / ALFRED (含历史初值 Vintage 支持)
│   │   ├── nyfed_markets.py         # NY Fed Markets Data API + ACM / RDE 抓取
│   │   ├── treasury_fiscal.py       # Fiscal Data API (DTS日度TGA + 美债拍卖)
│   │   ├── ofr_fed_ebp.py           # OFR STFM / OFR FSI / Fed EBP
│   │   ├── cftc_soda.py             # CFTC SODA API (TFF金融 + 商品细化)
│   │   └── adapters/                # 预留扩展：ibkr_futures.py / market_prices.py (含Mock)
│   ├── analytics/                   # 第二层：确定性 Python 计算内核
│   │   ├── liquidity_plumbing.py    # 净流动性对齐、准备金缓冲、SRF/SOFR管道诊断
│   │   ├── rates_credit.py          # 实际利率、曲线四象限、拍卖微观、EBP/OAS背离
│   │   ├── fx_offshore.py           # 广义美元拆解、CME期货合成跨币种基差、亚盘套保流
│   │   ├── positioning_flows.py     # 风险平价杠杆、波动率控制、CFTC双溢价、月末再平衡
│   │   ├── bubble_criticality.py    # [新增] GSADF / BSADF (Wild Bootstrap) + 降维 LPPLS 置信指标
│   │   ├── regime_hmm.py            # MAD 稳健 Z-Score + 3状态 HMM 体制识别
│   │   └── risk_engine.py           # 波动率缩放定仓、临界态交叉验证矩阵、四层证伪熔断器
│   ├── mcp_server/                  # 第三层：只读 FastMCP 服务与审计日志
│   │   ├── server.py                # 暴露只读 Resources 与情景推演/临界扫描 Tools
│   │   └── audit_logger.py          # 全链路 trace_id 落盘
│   ├── reasoning/                   # 第四层：LLM 语义与多空对抗辩论工作流
│   │   ├── policy_scorer.py         # FOMC / QRA / BOJ 文本 -1.0 ~ +1.0 鹰鸽评分
│   │   └── debate_workflow.py       # 多头流动性分析师 / 空头账本审计员 / 风控裁判
│   ├── scheduler/                   # 美东时间节律调度 (日度BSADF/LPPLS + 周度Wild Bootstrap重算)
│   └── api/                         # FastAPI 后端，供 Web 仪表盘调用
├── web/                             # 第五层：无 K 线宏观指挥舱 (Next.js + ECharts)
└── tests/                           # 单元测试、数值黄金样本验证、防穿越与临界态合成测试
```

| 层级 | 技术选型 | 选型理由 |
| :--- | :--- | :--- |
| **运行环境与包管理** | Python 3.11+、`uv` | 依赖解析极快、锁文件确定性强，适合 Agent 频繁跑测试 |
| **时序存储** | `DuckDB` + Parquet | 单文件零运维，支持极速时间点连接（ASOF JOIN）与双时间戳查询 |
| **数据校验** | `Pydantic v2` + `httpx` | 强制处理官方接口返回字符串 `"null"`、分页、限流退避与类型安全 |
| **量化与临界计算** | `numpy`、`pandas`、`scipy`、`hmmlearn`、`numba` | 覆盖 MAD 标准化、3 状态 HMM、向量化 BSADF 与降维 LPPLS 快速拟合 |
| **AI 协议层** | `FastMCP`（Python MCP SDK） | 与 Antigravity 及外部 LLM 客户端原生无缝对接，强制只读隔离 |
| **前端仪表盘** | `FastAPI` + `Next.js`（App Router）+ `Tailwind` + `ECharts` | 便于 Antigravity 启动开发服务并用内置浏览器做端到端视觉验收 |

---

## 3. 数据库双时间戳与临界态扩展设计（Point-in-Time Schema）

在 `src/storage/schema.sql` 中实现以下六张核心表：

```sql
-- 1. 通用宏观与市场原始时序表（强制双时间戳）
CREATE TABLE IF NOT EXISTS raw_series (
    series_id VARCHAR NOT NULL,             -- 如 'FRED:WALCL', 'NYFED:SOFR', 'MKT:QQQ'
    source VARCHAR NOT NULL,                -- 'FRED', 'NYFED', 'TREASURY', 'OFR', 'CFTC', 'MARKET'
    observation_date DATE NOT NULL,         -- 经济或持仓统计周期日
    release_timestamp TIMESTAMPTZ NOT NULL, -- 市场实际看到该数据的发布时间
    value DOUBLE,                           -- 清洗后的浮点值（允许 NULL）
    metadata JSON,                          -- 扩展字段（如SOFR分位、成交量、拍卖尾差）
    ingested_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, observation_date, release_timestamp)
);

-- 2. [新增] BSADF Wild Bootstrap 临界值缓存表（每周离线重算，避免日度在线阻塞）
CREATE TABLE IF NOT EXISTS bsadf_critical_values (
    series_id VARCHAR NOT NULL,
    as_of_date DATE NOT NULL,               -- 临界值标定基准日
    window_size INTEGER NOT NULL,           -- 样本总长度 T
    r0 DOUBLE NOT NULL,                     -- 最小初始窗口比例 0.01 + 1.8 / sqrt(T)
    bootstrap_replications INTEGER NOT NULL,-- 自举次数（如 500 或 1000）
    cv_90 DOUBLE NOT NULL,                  -- 90% Wild Bootstrap 临界值
    cv_95 DOUBLE NOT NULL,                  -- 95% Wild Bootstrap 临界值
    cv_99 DOUBLE NOT NULL,                  -- 99% Wild Bootstrap 临界值
    computed_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, as_of_date)
);

-- 3. [新增] 日度临界态信号表（存储 BSADF 与多窗口 LPPLS 置信指标）
CREATE TABLE IF NOT EXISTS criticality_signals (
    series_id VARCHAR NOT NULL,
    track_type VARCHAR NOT NULL,            -- 'ASSET_PRICE' 或 'MACRO_DEANCHOR_RATIO'
    as_of_date DATE NOT NULL,
    bsadf_stat DOUBLE,                      -- 当日实时 BSADF 统计量
    bsadf_cv95 DOUBLE,                      -- 对应 95% Wild Bootstrap 临界值
    bsadf_cv99 DOUBLE,                      -- 对应 99% Wild Bootstrap 临界值
    bsadf_regime VARCHAR NOT NULL,          -- 'NORMAL', 'EXPLOSIVE_95', 'EXPLOSIVE_99'
    lppls_pos_ci DOUBLE,                    -- 正泡沫置信指标 [0.0, 1.0] (B < 0)
    lppls_neg_ci DOUBLE,                    -- 负泡沫置信指标 [0.0, 1.0] (B > 0)
    lppls_tc_median_days DOUBLE,            -- 合格窗口预计相变距离中位数（交易日）
    lppls_tc_iqr_days JSON,                 -- [q25_days, q75_days] 四分位区间
    valid_windows_count INTEGER NOT NULL,   -- 通过物理过滤的窗口数
    total_windows_count INTEGER NOT NULL,   -- 扫描总窗口数
    computed_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, as_of_date)
);

-- 4. 确定性指标快照表（每日/每周计算固化结果，供 MCP 只读消费）
CREATE TABLE IF NOT EXISTS facts_snapshots (
    snapshot_id VARCHAR PRIMARY KEY,
    as_of_timestamp TIMESTAMPTZ NOT NULL,
    regime_state VARCHAR NOT NULL,          -- 'CALM', 'FRICTION', 'DELEVERAGING'
    regime_probs JSON NOT NULL,             -- {"calm": 0.15, "friction": 0.65, "deleveraging": 0.20}
    plumbing_status VARCHAR NOT NULL,       -- 'GREEN', 'AMBER', 'RED'
    payload JSON NOT NULL                   -- 完整结构化 facts_payload（含 criticality 模块）
);

-- 5. 宏观交易日志与证伪熔断器表（替代技术止损）
CREATE TABLE IF NOT EXISTS macro_theses (
    thesis_id VARCHAR PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL,
    instrument VARCHAR NOT NULL,
    direction VARCHAR NOT NULL,             -- 'LONG', 'SHORT', 'CONVEX_SPREAD'
    sizing_params JSON NOT NULL,            -- 账户净值、风险预算、周期波动率、名义上限
    kill_switches JSON NOT NULL,            -- 绑定的四层宏观证伪条件 + 负泡沫出清条件
    status VARCHAR NOT NULL                 -- 'ACTIVE', 'TRIGGERED', 'CLOSED'
);

-- 6. MCP 审计日志表
CREATE TABLE IF NOT EXISTS mcp_audit_logs (
    trace_id VARCHAR PRIMARY KEY,
    called_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    endpoint_type VARCHAR NOT NULL,         -- 'RESOURCE' or 'TOOL'
    endpoint_name VARCHAR NOT NULL,
    request_args JSON,
    snapshot_id VARCHAR,
    response_hash VARCHAR NOT NULL
);
```

---

## 4. 核心数据源接口规范（零成本官方原生 API + 双轨临界输入）

| 模块文件 | 数据源 | 精确接口端点与核心序列 | 采集工程必避陷阱 |
| :--- | :--- | :--- | :--- |
| `fred_alfred.py` | FRED & ALFRED | `WALCL`, `WDTGAL`, `WRESBAL`, `RRPONTSYD`, `IORB`, `DGS10`, `DGS2`, `T10Y2Y`, `T10YIE`, `DTWEXBGS`, `BAMLH0A0HYM2` | 令牌桶限流低于 120 次/分钟；支持传入 `realtime_start`/`realtime_end` 拉取 ALFRED 历史初值；禁用 `WTREGEN` 计算净流动性 |
| `nyfed_markets.py` | NY Fed Markets API | 免 Key：`.../api/rates/secured/sofr/last/30.json`、`.../unsecured/effr/last/30.json`、`.../secured/tgcr/last/30.json`、`.../secured/bgcr/last/30.json`、`.../rp/repo/all/results/last/30.json`、`.../soma/summary.json`、`.../pd/get/{key}.json` | 解析 SOFR 全分位字段（99th vs median）；分离 SRF 隔夜取用量与 ON RRP，计算 20 个工作日内 SRF 单日最大值；单独解析 NY Fed 研究页 ACM 10Y 期限溢价与月度 RDE |
| `treasury_fiscal.py` | Treasury Fiscal Data | 免 Key：`https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance` 与 `.../v1/accounting/od/treasury_securities_auctions_v2` | 所有数值字段均为字符串且存在字面量 `"null"`，必须用 Pydantic 校验器统一转 `Optional[float]`；实现 `page[number]` 自动翻页 |
| `ofr_fed_ebp.py` | OFR & Fed | 免 Key：`https://data.financialresearch.gov/v1/series/full?mnemonic=REPO-DVP_AR_G30-P`、`https://www.financialresearch.gov/financial-stress-index/data/fsi.csv`、`https://www.federalreserve.gov/econres/notes/feds-notes/ebp_csv.csv` | OFR FSI 存在 T+2 工作日滞后，入库时 `release_timestamp` 必须设为 `observation_date + 2 个工作日`；同时拆解 FSI 的 Funding（融资）子项 |
| `cftc_soda.py` | CFTC SODA API | `https://publicreporting.cftc.gov/resource/`：`gpe5-46if.json`（TFF 仅期货）、`yw9f-hn96.json`（TFF 合并）、`72hh-3qpy.json`（商品细化仅期货）、`kh3c-gbw2.json`（商品细化合并） | 原始行仅提供周二统计日（`report_date_as_yyyy_mm_dd`），入库时必须映射为当周五美东 15:30 作为 `release_timestamp`（节假日顺延） |
| `adapters/ibkr_futures.py` | 商业预留（Mock/IBKR） | 抽象基类 `FuturesQuoteProvider`：获取 CME 3M SOFR、3M €STR、EUR/USD 近次月期货及日度宏观受体收盘价（QQQ、SPX、GLD、USD/JPY、BTC） | Phase 1-4 提供确定性 `MockFuturesProvider` 保障测试无外部付费依赖，后续无缝切换 `ib_async` 对接 IBKR |

---

## 5. 确定性计算内核规范与黄金验证测试用例

Agent 在实现 `src/analytics/` 时，必须同步在 `tests/` 中编写以下**数值黄金单元测试**，确保零浮点逻辑漂移：

### 5.1 货币市场管道诊断（`liquidity_plumbing.py`）
* **周三时点净流动性**：`net_liquidity = WALCL - WDTGAL - RRPONTSYD`（仅对严格匹配同一周三日期的记录计算）。
* **缓冲垫占比**：`on_rrp_ratio = RRPONTSYD / WALCL`（低于 1% 标记为“缓冲垫耗尽预警”）。
* **管道利率贴顶检测**：计算 `sofr_iorb_spread = SOFR - IORB`、`effr_iorb_spread = EFFR - IORB`、`sofr_tail_dispersion = SOFR_99th - SOFR_median`。
* **SRF 压力触发器**：计算过去 20 个工作日内单日 SRF 取用量最大值；单日超过 **100 亿美元** 触发 `AMBER/RED` 管道压力状态（严禁解读为宽松利好）。
* **分市场离散度**：支持计算 `GCF Repo - TGCR` 利差以区分“局部去杠杆（约 5 bps）”与“全局融资冻结（接近 60 bps）”。

### 5.2 美债曲线与信用拆解（`rates_credit.py`）
* **实际利率与期限溢价**：计算 `implied_real_10y = DGS10 - T10YIE`；整合 ACM `ACMTP10`（期限溢价）与 `ACMRNY10`（风险中性预期路径）。
* **四象限曲线分类器**：基于滚动 5 日/20 日的 $\Delta\text{DGS2}$ 与 $\Delta\text{DGS10}$ 符号与相对幅度，自动输出 `BEAR_FLATTENER`（熊平）、`BEAR_STEEPENER`（熊陡）、`BULL_FLATTENER`（牛平，标记权益低盈亏比警戒）、`BULL_STEEPENER`（牛陡）。
* **美债拍卖微观监控**：由 Treasury Auctions 数据计算每次 3Y/10Y/30Y 拍卖的一级交易商承接占比（Primary Dealer Takedown）与间接投标人占比趋势。

### 5.3 美元与合成跨币种基差（`fx_offshore.py`）
* **跨币种基差合成公式**（CME/ClarusFT 标准）：
  $$r_{\text{USD}} = \frac{100 - P_{\text{SOFR}}}{100}, \quad r_{\text{EUR}} = \frac{100 - P_{\text{€STR}}}{100}$$
  $$r^{\text{implied}}_{\text{EUR}} = \left[ \frac{F_1}{F_2} \left( 1 + r_{\text{USD}} \cdot \frac{d}{360} \right) - 1 \right] \cdot \frac{360}{d}, \quad \text{Basis (bps)} = \left( r^{\text{implied}}_{\text{EUR}} - r_{\text{EUR}} \right) \times 10{,}000$$
* **强制单元测试用例（黄金样本）**：输入 $d = 91$、$P_{\text{SOFR}} = 95.74$、$P_{\text{€STR}} = 97.71$、$F_1 = 1.03525$、$F_2 = 1.040425$，断言 `implied_eur_rate` 约等于 `2.2711%`，`basis_bps` 精确等于 **`-1.89 bps`**（容差 0.02 bps）。
* **三杀背离诊断规则**：当出现“10Y 收益率上行 + 股市下跌 + 美元下跌”时，自动联动检查跨币种基差是否平稳及亚盘美元时段跌幅，输出“非美机构事后外汇套保（Ex-Post Hedging）”诊断标签。

### 5.4 系统化去杠杆与仓位模型（`positioning_flows.py`）
* **双资产风险平价杠杆公式**：
  $$w_e = \frac{\sigma_{\text{target}}}{\sigma_e \sqrt{2(1 + \rho)}}, \quad w_b = \frac{\sigma_{\text{target}}}{\sigma_b \sqrt{2(1 + \rho)}}, \quad L_{\text{gross}} = w_e + w_b$$
* **强制单元测试用例（黄金样本）**：输入 $\sigma_{\text{target}} = 10\%$、$\sigma_e = 12\%$、$\sigma_b = 5.5\%$，断言当股债相关性 $\rho$ 从 `-0.35` 翻转至 `+0.50` 时，总杠杆从 **`232.6%`** 压缩至 **`153.1%`**，强制去杠杆比例精确约等于 **`34.2%`**（容差 0.2%）。
* **CFTC TFF 拥挤度与双溢价**：计算杠杆基金与资产管理机构在美债、股指、日元、欧元期货上的 3 年滚动百分位（Percentile Rank）及周度净变动。
* **月末养老金再平衡预估**：在每月最后 8 个交易日（T-8 至 T-1）对比当月/当季股债基准收益差，输出 60/40 组合的机械买卖方向提示。

### 5.5 [新增] 内生正反馈与临界态探测器（`bubble_criticality.py`）

本模块采用**双轨输入**：
* **资产价格轨道**：监控 QQQ、SPX、黄金、10Y 美债收益率、USD/JPY、BTC。
* **宏观脱锚轨道**：监控“权益指数 / 隐含实际利率因子”、“USD/JPY 与美日 10Y 利差残差”、“OFR 赞助回购规模”等剥离基本面锚定的比率序列。

#### A. GSADF 与 BSADF（Phillips & Shi 2020 Wild Bootstrap 规范）
* **最小初始窗口**：严格采用标准公式 $r_0 = 0.01 + \frac{1.8}{\sqrt{T}}$。
* **BSADF 实时统计量**：在当前评估日 $r_2$ 上，对所有合法起点 $r_1 \in [0, r_2 - r_0]$ 计算右尾 ADF 统计量并取上确界：
  $$\text{BSADF}_{r_2}(r_0) = \sup_{r_1 \in [0, r_2 - r_0]} \text{ADF}_{r_1}^{r_2}$$
* **GSADF 离线统计量**：$\text{GSADF}(r_0) = \sup_{r_2 \in [r_0, 1]} \text{BSADF}_{r_2}(r_0)$，仅用于离线历史回测表，严禁参与实盘信号触发。
* **Wild Bootstrap 临界值（防条件异方差假阳性）**：
  * 在零假设 $y_t = y_{t-1} + \epsilon_t$ 下拟合滞后差分残差 $\hat{e}_t$，生成满足零均值单位方差的独立随机乘子 $w_t$（Rademacher 或标准正态分布），构造自举样本 $y_t^* = y_{t-1}^* + w_t \hat{e}_t$，重复 $B \ge 500$ 次提取 90%/95%/99% 分位数。
  * **计算调度隔离**：Wild Bootstrap 仅由 `scheduler` 在每周日离线重算并落盘 `bsadf_critical_values`；日度仅增量计算最新交易日的 `bsadf_stat`（使用 `numpy` 矩阵化或 `numba` 加速）。

#### B. LPPLS（Filimonov & Sornette 2013 降维 + 多窗口置信指标）
* **线性化降维方程**：将 7 参数非线性模型拆分为 3 个非线性参数 $(t_c, m, \omega)$ 与 4 个线性参数 $(A, B, C_1, C_2)$：
  $$\ln p(t) = A + B(t_c - t)^m + C_1(t_c - t)^m \cos(\omega \ln(t_c - t)) + C_2(t_c - t)^m \sin(\omega \ln(t_c - t))$$
  内层固定 $(t_c, m, \omega)$ 用解析 OLS 精确求解 $(A, B, C_1, C_2)$；外层仅对 3 个非线性参数执行确定性网格初筛 + Nelder-Mead / L-BFGS-B 精修。
* **多窗口批量扫描与物理过滤**：在评估日 $t_2$ 上，对多组回看窗口长度 $L = t_2 - t_1 \in [30, 750]$（按步长采样）批量拟合，仅保留同时满足以下硬条件的合格解：
  1. 幂律指数：$0.1 \le m \le 0.9$
  2. 对数角频率：$6.0 \le \omega \le 13.0$
  3. 阻尼条件（保证崩盘风险率非负）：$D = \frac{m |B|}{\omega \sqrt{C_1^2 + C_2^2}} \ge 0.5$
  4. 有效振荡次数（防平滑曲线硬凑周期）：$O = \frac{\omega}{2\pi} \ln \left| \frac{t_c - t_1}{t_c - t_2} \right| \ge 2.5$
  5. 奇点窗口边界：$t_2 \lt t_c \le t_2 + 0.2 \cdot (t_2 - t_1)$
* **置信指标输出**：
  * 正泡沫置信度 `lppls_pos_ci`：合格解中满足 $B \lt 0$ 的窗口数 / 扫描总窗口数。
  * 负泡沫置信度 `lppls_neg_ci`：合格解中满足 $B \gt 0$ 的窗口数 / 扫描总窗口数。
  * 同时输出合格解的 $t_c - t_2$ 中位数及四分位区间 `[q25, q75]`。

#### C. 强制黄金单元测试（`tests/test_criticality.py`）
1. **合成正泡沫检出测试**：构造已知真值 $t_c = 220, m = 0.45, \omega = 8.5, B = -0.3$ 的纯 LPPLS 合成对数价格序列（叠加微小高斯噪声），在 $t_2 = 200$ 处运行扫描，断言 `lppls_pos_ci >= 0.70` 且估算 `lppls_tc_median_days` 误差在 $\pm 5$ 个交易日内。
2. **随机游走零误报测试**：构造 500 步标准几何布朗运动（AR(1) 单位根）序列，断言 `bsadf_regime == 'NORMAL'` 且 `lppls_pos_ci < 0.15`、`lppls_neg_ci < 0.15`。
3. **防穿越测试**：在序列末尾人为注入极端暴涨点，验证查询 $t_2 - 1$ 日的 BSADF 与 LPPLS 输出结果与未注入前比特级完全一致。

### 5.6 体制识别、无技术风控与临界态交叉验证（`regime_hmm.py` & `risk_engine.py`）
* **MAD 稳健标准化**：
  $$Z_{\text{MAD}} = \frac{0.6745 \cdot (x - \text{median}(x))}{\text{MAD}(x)}$$
* **三状态 HMM**：输入融资利差、60 日股债相关性与股债已实现波动率，输出 `CALM` / `FRICTION` / `DELEVERAGING` 后验概率，配置非对称切换门槛（转入高风险态 2 日确认，退回平静态 5 日确认）。
* **波动率缩放定仓公式**：
  $$\text{Notional} = \frac{\text{AccountEquity} \times \text{MaxRiskPct}}{k \cdot \sigma_{\text{horizon}}}$$
  * **强制单元测试用例**：账户 100,000 美元、单笔最大风险 2%、$k \cdot \sigma_{\text{horizon}} = 7.6\%$，断言名义持仓上限为 **`26,315.79`** 美元。
* **[新增] 临界态与宏观管道交叉验证矩阵（强制编码至 `risk_engine.py`）**：

| BSADF / LPPLS 状态 | 宏观管道与系统化仓位状态 | 确定性诊断标签 | 风控引擎输出动作 |
| :--- | :--- | :--- | :--- |
| **正泡沫报警**<br>（BSADF 破 95% 且 `pos_ci >= 0.35`） | **管道收紧 + 拥挤**<br>（`AMBER/RED` 或 股债正相关） | `HIGH_FRAGILITY_PHASE_TRANSITION` | 下调线性多头定仓上限 50%；禁止追高；建议以风险锁定型**凸性看跌价差**左侧对冲 |
| **正泡沫报警**<br>（BSADF 破 95% 且 `pos_ci >= 0.35`） | **管道充裕 + 信用温和**<br>（`GREEN` 且 基差平稳） | `LIQUIDITY_DRIVEN_MELTUP` | **严禁裸空**；提示将线性多头逐步替换为上行期权（保留凸性、锁定回撤） |
| **负泡沫报警**<br>（`neg_ci >= 0.35`） | **机械去杠杆尾声**<br>（拥挤度出清或政策兜底出现） | `FORCED_LIQUIDATION_EXHAUSTION` | 触发空头“拥挤出清熔断”；提示准备分批布局非对称右侧反弹结构 |
| **无爆炸信号** | **管道摩擦升温** | `ORDERLY_REPRICING` | 交由原有 HMM 体制与收益率曲线四象限主导判断 |

* **四层宏观证伪熔断检查器（Kill-Switch Engine）**：定期核验活跃仓位绑定的四类熔断条件（1. 央行/政策兜底事件标记；2. 连续 5 日管道利差修复与 SRF 归零；3. CFTC/系统化拥挤度回归中性或负泡沫置信度飙升；4. 实际利率与 EBP/HY OAS 持续背离）。

---

## 6. 只读 MCP Server 与 LLM 多空辩论工作流

### 6.1 MCP 契约设计（`src/mcp_server/server.py`）
仅暴露以下只读接口，所有返回对象必须附带 `trace_id`、`as_of_timestamp` 与 `data_freshness_warnings`：

* **Resources（只读上下文）**
  * `macro://snapshot/latest`：最新完整 `facts_payload`（含四维宏观管道、HMM 体制概率、**`criticality` 临界态汇总与交叉验证标签**）。
  * `macro://plumbing/daily`：货币市场管道明细（SOFR 分位、SRF 20日峰值、准备金缓冲、净流动性对齐值）。
  * `macro://positioning/weekly`：CFTC TFF 分位数、OFR 赞助回购趋势、月末养老金再平衡方向。
  * `macro://criticality/daily`：**[新增]** 全标的池（资产价格轨 + 宏观脱锚轨）最新 BSADF 统计量、Wild Bootstrap 临界值与正/负 LPPLS 置信指标。
  * `macro://risk/kill-switches`：当前所有活跃宏观头寸的证伪熔断器评估状态。
* **Tools（只读计算与推演，严禁修改交易账户）**
  * `simulate_deleveraging_shock(rho_new, vol_multiplier, rp_pool_bn, vc_pool_bn)`：推演相关性翻转或波动率翻倍下的系统化抛压。
  * `calculate_position_size(equity, max_risk_pct, horizon_vol, k_sigma)`：返回精确名义仓位上限。
  * `run_cross_currency_basis(sofr_price, estr_price, fx_near, fx_far, days)`：实时合成 EUR/USD 跨币种基差。
  * `run_criticality_scan(series_id, as_of_date)`：**[新增]** 读取指定标的在 `as_of_date` 的双时间戳防穿越 BSADF 与 LPPLS 置信度明细及交叉验证建议（不触发在线重跑 Wild Bootstrap）。
  * `query_point_in_time(series_id, as_of_date)`：按双时间戳防穿越逻辑回溯历史上某一天市场当时实际看到的数值。

### 6.2 LLM 语义层（`src/reasoning/`）
* **政策文本鹰鸽评分器（`policy_scorer.py`）**：输入 FOMC 声明、财政部 QRA 原文（捕捉如删除 `"at least"` 等措辞变化）或日本央行纪要，输出 `-1.0`（极度鸽派）至 `+1.0`（极度鹰派）的五档结构化 JSON 评分与逐句差异高亮。
* **确定性多空辩论工作流（`debate_workflow.py`）**：基于同一份不可篡改的 `facts_payload`，按顺序运行三个独立 Prompt 节点：
  1. **多头流动性分析师**：基于数据寻找管道缓解、信用稳健与流动性熔涨证据（若 `LIQUIDITY_DRIVEN_MELTUP` 触发，重点论证为何不宜过早裸空）。
  2. **空头资产负债表审计员**：基于数据专攻准备金斜率、期限溢价扩张、基差、系统化去杠杆尾险，以及高脆性正泡沫（`HIGH_FRAGILITY_PHASE_TRANSITION`）下的相变风险。
  3. **风控裁判**：核对双方引用的每一个数字是否与 `facts_payload` 完全一致（阻断幻觉），结合当前 HMM 体制、临界态交叉验证矩阵与四层证伪条件，输出**凸性表达建议**与**本周核心观察红线**。

---

## 7. 分阶段开发路线图与验收检查点（Antigravity 执行顺序）

请在 Google Antigravity 中按以下 5 个 Phase 顺序推进，**每完成一个 Phase 必须输出测试报告并等待人工审批（Checkpoint）**：

| 阶段 | 核心交付物 | 自动化验收标准（Definition of Done） | 人工检查点（Checkpoint） |
| :--- | :--- | :--- | :--- |
| **Phase 1**<br>脚手架与官方数据管道 | `AGENTS.md`、DuckDB 6 表双时间戳 Schema、五大官方 API 采集器（FRED/NYFed/Treasury/OFR/CFTC）、Mock 期货与行情适配器 | 1. 运行 `uv run pytest tests/test_ingestion.py` 全绿；<br>2. 实网拉取最近 30 天真实官方数据落盘 DuckDB；<br>3. 验证 Treasury 字符串 `"null"`、OFR T+2 滞后、CFTC 周五发布时间戳映射无误 | 抽检 DuckDB 中 `WALCL` 与 `WDTGAL` 是否严格按周三对齐，确认无 `WTREGEN` 混用 |
| **Phase 2**<br>确定性金融与临界态内核 | `liquidity_plumbing.py`、`rates_credit.py`、`fx_offshore.py`、`positioning_flows.py`、**`bubble_criticality.py`** 及每日快照生成器 | 1. ClarusFT 基差（`-1.89 bps`）与风险平价去杠杆（`34.2%`）黄金算例通过；<br>2. **合成 LPPLS 正泡沫高置信检出、随机游走零误报、BSADF 防穿越测试全绿**；<br>3. 生成一份基于真实数据的 `facts_payload.json` | 人工审核 `facts_payload.json` 指标数值与官方网页一致；核查 LPPLS 物理过滤参数与 Wild Bootstrap 运行耗时 |
| **Phase 3**<br>体制识别、风控与美东调度 | `regime_hmm.py`（MAD + 3 状态 HMM）、`risk_engine.py`（波动率定仓 + **临界态交叉验证矩阵** + 四层熔断）、`scheduler` 美东定时任务（含周日 Wild Bootstrap 离线重算） | 1. 历史回测 2019-2026 数据，验证 HMM 在 2020-03、2022-09、2024-08、2025-04 能有效切换至非平静态；<br>2. 定仓计算器、交叉验证矩阵与熔断器边界单元测试全通过 | 检查体制切换频率是否过拟合，确认日度增量 BSADF 与周度 Bootstrap 调度无阻塞 |
| **Phase 4**<br>只读 MCP Server 与 LLM 辩论流 | `FastMCP` 服务（含 `macro://criticality/daily` 与 `run_criticality_scan`）、DuckDB `trace_id` 审计日志、`policy_scorer.py`、`debate_workflow.py` | 1. 验证所有 Resources/Tools 返回合法 JSON 且严格只读；<br>2. 验证审计表正确记录每次调用的 `trace_id` 与哈希；<br>3. 端到端跑通一份包含临界态辩论的真实宏观简报 | 在 Antigravity 内挂载本地 MCP Server 实测问答，核对 LLM 严禁自行编造泡沫概率或未提供数字 |
| **Phase 5**<br>无 K 线宏观指挥舱 UI | `FastAPI` 接口 + `Next.js` 仪表盘（四维状态灯、管道斜率图、曲线四象限雷达、**BSADF/LPPLS 临界态置信度热力图**、去杠杆压力模拟器、定仓与熔断面板、辩论简报） | 1. 启动前后端服务无报错；<br>2. 利用 Antigravity 内置浏览器完成全页面巡检与交互回归测试，验证页面不含任何 K 线技术图表 | 人工终验 UI 信息密度、数据刷新节律与移动端/桌面端可读性 |

---

## 8. 在 Google Antigravity 中的启动操作提示

1. **新建空仓库并放入计划书**：创建 `macroflow-copilot` 目录，将本文件保存为 `DEVELOPMENT_PLAN.md`。
2. **首次调用 `/plan` 生成实施蓝图**：在 Antigravity 对话框中执行：
   ```text
   /plan 阅读 DEVELOPMENT_PLAN.md，先不要编写业务代码。请先创建 AGENTS.md 固化所有 7 条硬约束，并输出 Phase 1 的详细文件级实施计划和测试用例清单，等待我审核。
   ```
3. **逐阶段验收推进**：每个 Phase 结束时，让 Agent 运行 `pytest` 并输出 `facts_payload` 样本供您核对；仅在确认数据口径与临界态过滤逻辑 100% 准确后，再指令进入下一个 Phase。