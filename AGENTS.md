# AGENTS.md — MacroFlow Copilot 全局开发与执行准则

> **生效范围**：本仓库内所有参与规划、编码、重构、测试与审查的 AI Agent（含 Google Antigravity）。  
> **优先级**：本文件规则为项目**最高硬约束（Non-Negotiable Rules）**。任何代码生成、架构调整或参数修改若与本文件冲突，必须立即中止并向人工开发者报告。

---

## 1. 七条最高红线（Non-Negotiable Rules）

1. **严禁技术分析污染（Zero Technical Analysis）**
   * 代码库（含后端计算与前端图表）中**严禁出现**任何 K 线形态、移动平均线（MA/EMA/SMA）、MACD、RSI、布林带、支撑/阻力位等启发式技术分析指标或组件。
   * LPPLS 与 BSADF/GSADF 严格定位于**内生正反馈与临界相变探测器**，严禁作为裸价格顶底择时信号单独触发交易建议。

2. **计算与语义物理隔离（Deterministic Math vs. LLM Reasoning）**
   * 所有数据采集、清洗、时间对齐、金融数学计算、临界态检验与 HMM 体制识别，必须在 `src/analytics/` 确定性 Python 内核中完成。
   * 大语言模型（LLM）**严禁直接进行数值计算或估算概率**，只能通过只读 MCP Server 消费不可篡改的结构化 `facts_payload`。

3. **强制人工风控闸门与只读 MCP（Human-in-the-Loop）**
   * 系统**严禁**对接任何自动下单接口、券商交易路由或修改账户状态的写操作。
   * `src/mcp_server/` 仅允许暴露只读 Resources 与只读推演 Tools；每一次调用必须生成唯一 `trace_id` 并写入 DuckDB `mcp_audit_logs` 表。

4. **双时间戳防穿越（Bi-Temporal / Point-in-Time）**
   * 所有落盘至 DuckDB `raw_series` 的数据必须强制包含 `observation_date`（统计周期日）与 `release_timestamp`（市场实际看到该数据的 UTC 发布时间）。
   * 回测或生成历史 `as_of_date` 快照时，BSADF、LPPLS、HMM 与宏观回归残差严禁触碰任何晚于 `as_of_date` 的数据点或全局极值缩放。

5. **官方数据统计口径硬对齐（Zero Data-Trap Tolerance）**
   * **美联储净流动性**：必须严格按周三时点对齐计算 `WALCL - WDTGAL - RRPONTSYD`。**严禁**使用周均值 TGA（`WTREGEN`）与周三时点 `WALCL` 混算。
   * **OFR FSI 滞后映射**：入库时 `release_timestamp` 必须设为 `observation_date + 2 个工作日`。
   * **CFTC TFF 发布映射**：原始周二统计日（`report_date_as_yyyy_mm_dd`）入库时必须映射为**当周五美东 15:30**作为 `release_timestamp`（节假日顺延）。
   * **Treasury Fiscal Data 清洗**：接口返回的数值均为字符串且包含字面量 `"null"`，必须通过 Pydantic v2 校验器统一转为 `Optional[float]`。
   * **SRF 取用量解读**：20 个工作日内单日 SRF 取用量超过 100 亿美元属于**货币市场管道压力信号（AMBER/RED）**，严禁解读为宽松利好。

6. **临界态模型使用纪律（Criticality Discipline）**
   * **GSADF** 仅限离线历史复盘，**严禁**参与实盘日度触发。
   * **BSADF** 实盘必须使用 **Phillips & Shi (2020) Wild Bootstrap 临界值**，严禁使用默认同方差渐近临界值，且**严禁使用 AIC 选择 ADF 滞后阶数**。
   * **LPPLS** 必须采用 **Filimonov & Sornette (2013) 线性化降维法**，实盘仅输出多窗口 **DS LPPLS 置信指标（0.0–1.0）** 与 $t_c$ 分布中位数/四分位区间，**严禁**将单窗口拟合的 $t_c$ 当作精确见顶日期。
   * **调度隔离**：Wild Bootstrap 重算仅允许在每周日离线调度执行并落盘 `bsadf_critical_values`，**严禁**在日度 API 或 MCP 工具请求时在线阻塞重跑。

7. **分阶段推进与测试先行（Phase-Gated & Test-First）**
   * 严格按照 `DEVELOPMENT_PLAN.md` 的 Phase 1 至 Phase 5 顺序执行。
   * 每个 Phase 结束必须运行 `uv run pytest` 全部通过，输出验收摘要并**暂停等待人工 Checkpoint 审批**，未获批准严禁跨阶段编码。

---

## 2. 确定性内核黄金测试基准（Golden Unit Tests）

修改 `src/analytics/` 任何代码后，以下黄金断言必须保持 100% 通过：

* **跨币种基差合成（`fx_offshore.py`）**：输入 $d = 91$、$P_{\text{SOFR}} = 95.74$、$P_{\text{€STR}} = 97.71$、$F_1 = 1.03525$、$F_2 = 1.040425$，断言 `implied_eur_rate` $\approx 2.2711\%$，`basis_bps` $= -1.89\text{ bps}$（容差 $\pm 0.02\text{ bps}$）。
* **双资产风险平价去杠杆（`positioning_flows.py`）**：输入 $\sigma_{\text{target}} = 10\%$、$\sigma_e = 12\%$、$\sigma_b = 5.5\%$，当 $\rho$ 从 $-0.35$ 翻转至 $+0.50$ 时，断言总杠杆从 $232.6\%$ 压缩至 $153.1\%$，强制去杠杆比例 $\approx 34.2\%$（容差 $\pm 0.2\%$）。
* **波动率缩放定仓（`risk_engine.py`）**：账户 $100{,}000$ 美元、单笔最大风险 $2\%$、$k \cdot \sigma_{\text{horizon}} = 7.6\%$，断言名义持仓上限为 `26315.79` 美元。
* **临界态合成校验（`tests/test_criticality.py`）**：
  1. 合成正泡沫（$t_c=220, m=0.45, \omega=8.5, B=-0.3$）在 $t_2=200$ 处断言 `lppls_pos_ci >= 0.70` 且中位数 $t_c$ 误差在 $\pm 5$ 日内。
  2. 500 步标准几何布朗运动（随机游走）断言 `bsadf_regime == 'NORMAL'` 且 `lppls_pos_ci < 0.15`、`lppls_neg_ci < 0.15`。
  3. 防穿越断言：在序列末尾注入极端暴涨点后，查询 $t_2 - 1$ 日的输出必须与注入前比特级一致。

---

## 3. 四类标的 LPPLS / BSADF 差异化参数铁律

所有临界态参数必须集中维护于 `src/config/criticality_profiles.yaml`，**严禁**对不同波动率与日历基数的标的硬编码同一套阈值。

### 3.1 输入序列预处理红线
* **严禁直接对 10Y 美债收益率取对数 $\ln(y_t)$**（低利率区间会产生虚假超指数畸变）。
* 10Y 美债运行 LPPLS 时，必须先变换为**合成恒定久期零息债对数价格**：
  $$\ln P_{10,t} = \ln(100) - 10 \cdot y_t \quad (y_t\text{ 为小数形式})$$
  此时美债收益率失控飙升（债市抛售）对应 $B \gt 0$ 负泡沫，避险逼空对应 $B \lt 0$ 正泡沫；运行 BSADF 时使用收益率水平值 $y_t$。
* **BTC** 必须严格按 **365 自然日/年** 计算窗口与步长，严禁套用传统市场 252 交易日参数。

### 3.2 核心参数对照矩阵

| 维度 / 参数 | QQQ（252 日） | GOLD（252 日） | US10Y（252 日） | BTC（365 日） |
| :--- | :--- | :--- | :--- | :--- |
| **LPPLS 正泡沫窗口** | $[60, 630]$ 交易日 | $[90, 750]$ 交易日 | $[45, 360]$ 交易日 | $[90, 900]$ 自然日 |
| **LPPLS 负泡沫窗口** | $[25, 150]$ 交易日 | $[35, 180]$ 交易日 | $[20, 180]$ 交易日 | $[30, 240]$ 自然日 |
| **窗口步长 $\Delta t_1$** | 5 日 | 5 日 | 5 日 | 7 日（周对齐） |
| **幂律指数 $m$** | $[0.15, 0.85]$ | $[0.15, 0.80]$ | $[0.10, 0.80]$ | $[0.10, 0.85]$ |
| **角频率 $\omega$** | $[6.0, 13.0]$ | $[5.0, 12.0]$ | $[6.0, 13.0]$ | $[6.0, 11.5]$ |
| **最小阻尼 $D$ / 振荡 $O$** | $D \ge 0.8$ / $O \ge 2.5$ | $D \ge 0.8$ / $O \ge 2.5$ | $D \ge 1.0$ / $O \ge 2.0$ | $D \ge 1.0$ / $O \ge 3.0$ |
| **最大相对残差 Max RelErr** | $\le 5.0\%$ | $\le 4.0\%$ | $\le 2.5\%$ | $\le 12.0\%$ |
| **CI 警戒 / 强警线** | $35\%$ / $60\%$ | $30\%$ / $55\%$ | $40\%$ / $65\%$ | $45\%$ / $70\%$ |
| **BSADF 滚动总长 $T$** | 756 交易日 | 1,008 交易日 | 756 交易日 | 1,095 自然日 |
| **BSADF 最小窗口 $r_0$** | $0.01 + 1.8/\sqrt{T}$ | $0.01 + 1.8/\sqrt{T}$ | $0.01 + 1.8/\sqrt{T}$ | 强制下限 `0.082`（$\approx 90$ 日） |
| **ADF 滞后阶数 $k$** | 固定 $k=1$ | 固定 $k=1$ | 固定 $k=1$ | BIC（上限 6，严禁 AIC） |
| **Wild Bootstrap $B$ / $S_b$** | $999$ / $252$ 日 | $999$ / $252$ 日 | $999$ / $252$ 日 | $1999$ / $365$ 日 |
| **最小持续滤波天数** | 7 交易日 | 9 交易日 | 5 交易日 | 11 自然日（仅 99% 分位） |

---

## 4. 防高频误报四层工程门控（Mandatory Gating Rules）

在 `src/analytics/bubble_criticality.py` 与 `src/analytics/risk_engine.py` 中，**必须强制实现**以下四道门控，缺一不可：

1. **多尺度共振门控**：LPPLS 窗口必须拆分为 Short / Medium / Long 三组。仅短尺报警而中长尺静默时，仅标记 `LOCAL_CROWDING`（不触发降仓）；仅当**中短尺或中长尺同步突破阈值**时，才升级为 `CRITICAL_PHASE`。
2. **纯计数持续性门控（严禁均线平滑）**：不得对 LPPLS CI 使用任何 MA/EMA 平滑；必须采用**滚动计数确认**（例如过去 5 个交易日内至少 3 日高于警戒线），才允许写入 `facts_payload` 触发报警。
3. **物理边界退化校验（防奇点假振荡漏洞）**：
   * 计算有效振荡次数 $O = \frac{\omega}{2\pi} \ln \left|\frac{t_c - t_1}{t_c - t_2}\right|$ 时，分母必须强制截断为 $\max(t_c - t_2, 3\text{ 天})$，防止 $t_c \to t_2$ 导致 $O \to \infty$ 绕过过滤。
   * 必须增加相对振幅下限校验 $\frac{\sqrt{C_1^2 + C_2^2}}{|B|} \ge 0.05$，过滤无明显振荡的光滑曲线。
4. **双轨与宏观管道交叉门控**：
   * 正泡沫 + 管道收紧/拥挤 $\rightarrow$ `HIGH_FRAGILITY_PHASE_TRANSITION`（多头定仓上限下调 50%，禁追高，建议凸性看跌价差）。
   * 正泡沫 + 管道充裕/宏观脱锚轨未报警 $\rightarrow$ `LIQUIDITY_DRIVEN_MELTUP`（**严禁裸空**，提示以期权替代线性多头）。
   * 负泡沫 + 机械去杠杆尾声/政策兜底 $\rightarrow$ `FORCED_LIQUIDATION_EXHAUSTION`（触发空头拥挤出清熔断）。

---

## 5. 工程规范与 Antigravity 协作协议

* **环境与依赖**：统一使用 `uv` 管理 Python 3.11+ 环境；禁止在全局 Python 环境直接 `pip install`。
* **代码风格**：所有公开函数必须带完整类型注解（Type Hints）与 Pydantic v2 数据模型；禁止裸 `except:` 吞掉 API 解析错误。
* **任务执行流**：
  1. 收到新需求或进入新 Phase 时，先输出文件级修改清单与测试计划，获批后再写代码。
  2. 每次改动后必须运行 `uv run pytest` 并汇报真实测试结果，严禁伪造测试通过日志。
  3. 遇到公式歧义、数据源接口变更或阈值冲突时，优先向用户提问确认，严禁私自放宽红线约束。

---

## 6. 架构修正与 Git 红线（Phase 0 补充准则）

* **架构修正**：本项目不使用 IBKR，移除 `ib_async` / TWS 依赖，Phase 1 的行情适配器改为免券商多源结构（`MockFuturesProvider` + 预留 `CMESettlementProvider` / `DatabentoProvider` + `market_prices.py` 用 `yfinance` / `Stooq` 拉 `QQQ` / `GLD` / `SPY` / `TLT`、`Binance` / `Coinbase` 公开接口拉 `BTC` UTC 日线、复用 FRED `DGS10`）。
* **Git 红线**：严禁擅自 `git push`、`git push --force` 或 `git reset --hard`；每次提交前必须跑通 `pytest` 且确保不提交 `.env`、`*.duckdb`、`*.parquet`。

---

## Context Isolation Protocol

1. 每个独立对话仅允许实施一个 Phase。
2. 每个 Phase 使用独立 Git 分支和 Worktree。
3. 禁止未经批准跨阶段开发或提前实现未来功能。
4. 新对话不依赖历史聊天记录恢复项目状态。
5. 仓库源码、测试、有效规格及决策记录为事实依据。
6. 按需读取相关模块，避免无关历史文档污染上下文。
7. 发现跨阶段问题时登记至 KNOWN_ISSUES.md。
8. 当前阶段结束必须运行新增测试与全量回归。
9. 必须生成独立阶段验收报告。
10. 必须更新 HANDOFF.md 并记录 Git Commit。
11. 完成当前阶段后停止，等待人工 Checkpoint。
12. 下一阶段必须在全新对话中启动。
13. 禁止将未经验证的金融假设写成既定事实。
14. 重大的架构与数学模型变更必须记录 ADR。
