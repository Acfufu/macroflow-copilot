# RFC-002：BTC 加密机械资金流与 ETH/BTC 风险偏好（crypto_mechanical）

> **前置依赖**：`v2.0-mvp`（建议在 `RFC-001` 之后）
> **目标分支**：`feat/rfc-002-crypto-mechanical`（独立 Worktree，遵循“只增不破”原则）
> **核心定位**：量化 BTC 期货基差套利、多所永续资金费率、现货 ETF 热钱剥离、币本位 OI/合成强平级联冲击、Deribit 期权 GEX，以及原生 `ETH/BTC` 加密内部流动性外溢温度计。

---

## 1. 数据口径、防坑约束与增量存储

### 1.1 数据源复用与防坑硬规则
* **复用 `cftc_soda.py`**：严禁新建重复 CFTC 采集器；直接在 `series_registry.py` 增补 **CME BTC 杠杆基金合约（代码 `133741`）**，沿用周二截点 $\rightarrow$ 周五 15:30 ET 发布时钟。
* **原生 `MKT:ETHBTC` 入库**：通过 Binance Vision 原生 `ETHBTC`（主源）与 Coinbase `ETH-BTC`（备源）拉取 365 UTC 自然日线落盘 `raw_series`（单位 `RATIO`，划入 Tier 1）；**严禁使用 `ETHUSDT/BTCUSDT` 相除合成**，且严禁将 `ETH/BTC` 塞入现有 6 维宏观 HMM。
* **CME BTC 期货滚月**：按具体交割月份解析主力/次月合约（当主力 $\text{DTE} \le 5$ 时自动滚切次月），避免依赖无法区分交割日的连续合约 `BTC=F`；通过 DuckDB PIT `ASOF JOIN` 复用 `NYFED:SOFR`。
* **现货 ETF 净流防反爬兜底**：`crypto_etf_flows.py`（T 日交易、T+1 发布）若遇页面反爬或限流，支持本地 CSV 导入回退并标注 `degraded_components`，绝不阻断整体快照。
* **多交易所优雅降级**：`crypto_derivatives.py` 覆盖 Binance / OKX / Bybit / Hyperliquid 公开接口；任一交易所超时/429 时自动重归一化剩余交易所权重并记录降级告警。

### 1.2 DuckDB 增量迁移（`docs/migrations/003_crypto_mechanical.sql`）
```sql
CREATE TABLE IF NOT EXISTS crypto_venue_metrics (
    venue VARCHAR NOT NULL,                  -- 'binance', 'okx', 'bybit', 'hyperliquid'
    symbol VARCHAR NOT NULL,                 -- 'BTCUSDT', 'BTC-USD'
    observation_ts TIMESTAMPTZ NOT NULL,
    release_timestamp TIMESTAMPTZ NOT NULL,
    spot_price DOUBLE NOT NULL,
    oi_usd DOUBLE NOT NULL,
    oi_btc DOUBLE NOT NULL,
    funding_rate_interval DOUBLE NOT NULL,
    funding_interval_hours INTEGER NOT NULL, -- 8 (CEX) 或 1 (Hyperliquid)
    funding_rate_ann DOUBLE NOT NULL,
    bid_depth_2pct_usd DOUBLE,
    ask_depth_2pct_usd DOUBLE,
    ingested_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (venue, symbol, observation_ts)
);

CREATE TABLE IF NOT EXISTS crypto_etf_daily_flows (
    ticker VARCHAR NOT NULL,                 -- 'IBIT', 'FBTC', 'BITB', 'ARKB', 'GBTC', 'TOTAL'
    observation_date DATE NOT NULL,
    release_timestamp TIMESTAMPTZ NOT NULL,  -- T+1 实际发布 UTC
    net_flow_usd DOUBLE NOT NULL,
    aum_usd DOUBLE,
    ingested_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticker, observation_date, release_timestamp)
);
```

---

## 2. 确定性数学内核（`src/analytics/crypto_mechanical/`）

1. **CME 基差与多所资金费率（`carry_basis_engine.py`）**
   * 年化基差与套利净利差：$b_{\text{ann}}(t) = \frac{F_t - S_t}{S_t} \cdot \frac{365}{\text{DTE}}$，$\text{CarrySpread}_t = b_{\text{ann}}(t) - \text{SOFR}_t$（$\ge 8\%$ 为 `CARRY_OVERHEATED`；$\le 1.5\%$ 且斜率为负为 `CARRY_UNWIND_ZONE`；$b_{\text{ann}} < 0$ 为 `BACKWARDATION_STRESS`）。
   * 多所 OI 加权年化费率：8h 乘 $3 \times 365$、1h 乘 $24 \times 365$，按美元 OI 加权并计算 30 日 MAD Z-Score 与永续-CME 利差。
2. **现货 ETF 净流与热钱剥离（`etf_flow_engine.py`）**
   * **窗口对齐铁律**：计算套利对冲占比 $\rho_{\text{carry}} = \text{clip}\!\left(\frac{\max(0, \Delta \text{Short}_{\text{CME,usd}})}{\max(\epsilon, \text{Flow}_{\text{ETF, Tue-to-Tue}})}, 0, 1\right)$ 时，分母的 5 日 ETF 净流必须**严格对齐 CFTC 同一周二至周二统计窗**，严禁拿最新周四 ETF 累计流错配周二 CFTC 持仓。
   * 输出需求性质：`ORGANIC_SPOT_DEMAND`（$<0.35$）、`CARRY_DRIVEN_FLOW`（$\ge 0.60$ 且高基差）、`BASIS_UNWIND_OUTFLOW`、`DIRECTIONAL_CAPITULATION`。
3. **币本位 OI、合成强平 CIR、Deribit GEX 与 `ETH/BTC` 外溢（`oi_liq_engine.py`）**
   * **杠杆脆弱度**：$\text{LFI}_t = 0.45 Z_{\text{MAD}}(\text{OI}_{\text{btc}}) + 0.35 Z_{\text{MAD}}(\bar{f}_{\text{ann}}) + 0.20 Z_{\text{MAD}}(b_{\text{ann}})$。
   * **合成强平阶梯与冲击比**：近 30 天（720 根 1H）净增仓桶 $\Delta \text{OI}_{\text{usd},\tau} > 0$（7 日半衰期），按杠杆 $L \in \{5, 10, 20, 50\}$（权重 $\{0.35, 0.35, 0.20, 0.10\}$，$\text{mmr}=0.005$）计算强平价，结合聚合 $\pm 2\%$ 盘口深度计算 $\text{CIR}_{\text{down}}$ 与 $\text{CIR}_{\text{up}}$。
   * **Deribit GEX**：基于公开期权摘要算币本位美元敞口（单位显式标注 `_usd_per_1pct`）与 `deribit_gamma_flip`。
   * **`ETH/BTC` 风险外溢指标**：输出 `ETH/BTC` 20D/60D 离散对数变动率与已实现波动率，辅助区分“BTC 单点配置”与“全市场杠杆外溢”。

---

## 3. 只读 MCP 增量与黄金单元测试

* **只读 FastMCP 工具**（`src/mcp_server/tools_crypto_mechanical.py`，`readOnlyHint: true` + `audit_logger`）：
  1. `get_btc_mechanical_snapshot(as_of_ts=None)`
  2. `get_btc_liquidation_fragility_map()`
* **Snapshot 挂载**：在 `facts_payload` 根下追加可选键 `crypto_mechanical`。
* **必过黄金单元测试**（`tests/test_crypto_mechanical.py`）：
  1. 1h 与 8h 结算费率 OI 加权年化误差 $< 10^{-9}$；
  2. 币价翻倍时，同等币本位 OI 不受价格通胀干扰；盘口深度减半时 $\text{CIR}_{\text{down}}$ 精确翻倍；
  3. 双时间戳防穿越：在周四 22:00 UTC 查询时，严格屏蔽周五发布的 CFTC CME BTC 持仓与周五凌晨发布的周四 ETF 净流；
  4. 单一交易所 Mock HTTP 429 时权重自动重归一化并准确标注 `degraded_components`；
  5. 全量既有 `pytest` 回归通过。