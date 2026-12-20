"use client";

import { useMemo } from "react";
import { Globe2, Landmark } from "lucide-react";
import type { EChartsCoreOption } from "@/lib/echarts";
import {
  fmtBasisBps,
  fmtBps,
  fmtNum,
  fmtPct,
  fmtUsdMillions,
} from "@/lib/format";
import type { FxOffshoreReport, RatesCreditReport } from "@/lib/types";
import { EChartBox } from "./EChartBox";

interface RatesCreditPanelProps {
  ratesCredit: RatesCreditReport;
  fxOffshore: FxOffshoreReport;
}

export function RatesCreditPanel({
  ratesCredit,
  fxOffshore,
}: RatesCreditPanelProps) {
  const quadrantOption = useMemo<EChartsCoreOption>(() => {
    const q5x = ratesCredit.quadrant_5d.delta_dgs2_bps ?? 0;
    const q5y = ratesCredit.quadrant_5d.delta_dgs10_bps ?? 0;
    const q20x = ratesCredit.quadrant_20d.delta_dgs2_bps ?? 0;
    const q20y = ratesCredit.quadrant_20d.delta_dgs10_bps ?? 0;
    const maxAbs = Math.max(
      25,
      Math.abs(q5x),
      Math.abs(q5y),
      Math.abs(q20x),
      Math.abs(q20y),
    );
    const bound = Math.ceil(maxAbs * 1.35);

    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "item",
        backgroundColor: "#0F1623",
        borderColor: "#334866",
        textStyle: { color: "#E5EDF8", fontSize: 12 },
        formatter: (param: unknown) => {
          const p = param as { name?: string; value?: [number, number] };
          if (!p.value) return "";
          return `${p.name}<br/>ΔDGS2: ${p.value[0] >= 0 ? "+" : ""}${p.value[0].toFixed(1)} bps<br/>ΔDGS10: ${p.value[1] >= 0 ? "+" : ""}${p.value[1].toFixed(1)} bps`;
        },
      },
      grid: { left: 54, right: 24, top: 30, bottom: 42 },
      xAxis: {
        type: "value",
        name: "ΔDGS2 (bps)",
        nameLocation: "middle",
        nameGap: 25,
        min: -bound,
        max: bound,
        nameTextStyle: { color: "#8BA0BC", fontSize: 11 },
        axisLabel: { color: "#8BA0BC", fontSize: 10 },
        axisLine: { lineStyle: { color: "#334866" } },
        splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
      },
      yAxis: {
        type: "value",
        name: "ΔDGS10 (bps)",
        min: -bound,
        max: bound,
        nameTextStyle: { color: "#8BA0BC", fontSize: 11 },
        axisLabel: { color: "#8BA0BC", fontSize: 10 },
        axisLine: { lineStyle: { color: "#334866" } },
        splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
      },
      series: [
        {
          type: "line",
          silent: true,
          symbol: "none",
          lineStyle: { color: "#64748B", width: 1.4, type: "dashed" },
          data: [
            [q20x, q20y],
            [q5x, q5y],
          ],
          markArea: {
            silent: true,
            label: { color: "#94A3B8", fontSize: 10, position: "inside" },
            data: [
              [
                {
                  name: "BULL STEEPENER\n牛陡",
                  xAxis: -bound,
                  yAxis: 0,
                  itemStyle: { color: "rgba(16, 185, 129, 0.06)" },
                },
                { xAxis: 0, yAxis: bound },
              ],
              [
                {
                  name: "BEAR STEEPENER\n熊陡 (长端上行)",
                  xAxis: 0,
                  yAxis: 0,
                  itemStyle: { color: "rgba(244, 63, 94, 0.07)" },
                },
                { xAxis: bound, yAxis: bound },
              ],
              [
                {
                  name: "BULL FLATTENER\n牛平 (低盈亏比警戒)",
                  xAxis: -bound,
                  yAxis: -bound,
                  itemStyle: { color: "rgba(245, 158, 11, 0.07)" },
                },
                { xAxis: 0, yAxis: 0 },
              ],
              [
                {
                  name: "BEAR FLATTENER\n熊平 (紧缩)",
                  xAxis: 0,
                  yAxis: -bound,
                  itemStyle: { color: "rgba(56, 189, 248, 0.06)" },
                },
                { xAxis: bound, yAxis: 0 },
              ],
            ],
          },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: "#475569", width: 1 },
            data: [{ xAxis: 0 }, { yAxis: 0 }],
          },
        },
        {
          name: "20D 迁移起点",
          type: "scatter",
          symbolSize: 13,
          itemStyle: { color: "#F59E0B", borderColor: "#FFF", borderWidth: 1.5 },
          label: {
            show: true,
            position: "top",
            formatter: `20D (${ratesCredit.quadrant_20d.quadrant})`,
            color: "#FCD34D",
            fontSize: 10,
          },
          data: [
            {
              name: `20D · ${ratesCredit.quadrant_20d.quadrant}`,
              value: [q20x, q20y],
            },
          ],
        },
        {
          name: "5D 当前位置",
          type: "scatter",
          symbolSize: 16,
          itemStyle: { color: "#38BDF8", borderColor: "#FFF", borderWidth: 2 },
          label: {
            show: true,
            position: "bottom",
            formatter: `5D (${ratesCredit.quadrant_5d.quadrant})`,
            color: "#7DD3FC",
            fontSize: 10,
          },
          data: [
            {
              name: `5D · ${ratesCredit.quadrant_5d.quadrant}`,
              value: [q5x, q5y],
            },
          ],
        },
      ],
    };
  }, [ratesCredit]);

  const auctionRows = ["3Y", "10Y", "30Y"]
    .map((term) => ratesCredit.auctions_by_term[term])
    .filter((row): row is NonNullable<typeof row> => Boolean(row));

  return (
    <section
      id="rates-credit"
      className="grid scroll-mt-48 grid-cols-1 gap-4 xl:grid-cols-12"
    >
      {/* Left: Yield Curve Four-Quadrant */}
      <div className="panel-card p-4 sm:p-5 xl:col-span-5">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <Landmark className="h-4 w-4 text-amber-400" />
              美债曲线四象限迁移
            </h2>
            <p className="mt-0.5 font-mono text-[11px] text-terminal-muted">
              5D / 20D ΔDGS2 与 ΔDGS10 离散分类
            </p>
          </div>
          {ratesCredit.quadrant_5d.equity_risk_reward_warning && (
            <span className="rounded border border-amber-500/50 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] text-amber-200">
              牛平低盈亏比警戒
            </span>
          )}
        </div>

        <div className="mt-3 rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-2">
          <EChartBox option={quadrantOption} height={290} />
        </div>

        <div className="mt-3 grid grid-cols-2 gap-2">
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">5D 象限 / 斜率变化</div>
            <div className="mt-1 font-mono text-xs font-semibold text-sky-200">
              {ratesCredit.quadrant_5d.quadrant}
            </div>
            <div className="mt-0.5 font-mono text-[10px] text-terminal-muted tabular-nums">
              ΔSlope {fmtBps(ratesCredit.quadrant_5d.delta_slope_bps, 1, true)}
            </div>
          </div>
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">20D 象限 / 斜率变化</div>
            <div className="mt-1 font-mono text-xs font-semibold text-amber-200">
              {ratesCredit.quadrant_20d.quadrant}
            </div>
            <div className="mt-0.5 font-mono text-[10px] text-terminal-muted tabular-nums">
              ΔSlope {fmtBps(ratesCredit.quadrant_20d.delta_slope_bps, 1, true)}
            </div>
          </div>
        </div>
      </div>

      {/* Right: Real Rates, Term Premium, Credit, Auctions, FX Basis */}
      <div className="panel-card flex flex-col gap-3 p-4 sm:p-5 xl:col-span-7">
        <h2 className="flex items-center gap-2 text-base font-semibold text-white">
          <Globe2 className="h-4 w-4 text-cyan-400" />
          实际利率、信用背离、拍卖微观与离岸美元基差
        </h2>

        {/* Rates & Credit KPIs */}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">DGS10 / DGS2</div>
            <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
              {fmtPct(ratesCredit.dgs10_pct, 2)} / {fmtPct(ratesCredit.dgs2_pct, 2)}
            </div>
            <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
              2s10s {fmtBps(ratesCredit.curve_2s10s_bps, 1, true)}
            </div>
          </div>

          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">隐含实际利率 10Y</div>
            <div className="mt-1 font-mono text-sm font-semibold text-cyan-200 tabular-nums">
              {fmtPct(ratesCredit.implied_real_10y_pct, 2)}
            </div>
            <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
              T10YIE {fmtPct(ratesCredit.t10yie_pct, 2)}
            </div>
          </div>

          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">ACM 10Y 期限溢价</div>
            <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
              {fmtBps(ratesCredit.acm_tp10_bps, 1, true)}
            </div>
            <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
              RNY10 {fmtPct(ratesCredit.acm_rny10_pct, 2)}
            </div>
          </div>

          <div
            className={`metric-chip ${
              ratesCredit.credit_divergence_flag
                ? "border-amber-500/50 bg-amber-950/30"
                : ""
            }`}
          >
            <div className="flex items-center justify-between text-[10px] text-terminal-muted">
              <span>EBP / HY OAS</span>
              {ratesCredit.credit_divergence_flag && (
                <span className="font-mono text-[9px] text-amber-300">背离</span>
              )}
            </div>
            <div className="mt-1 font-mono text-xs font-semibold text-white tabular-nums">
              {fmtBps(ratesCredit.ebp_bps, 1)} / {fmtBps(ratesCredit.hy_oas_bps, 1)}
            </div>
            <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
              Δ {fmtBps(ratesCredit.ebp_delta_bps, 1, true)} /{" "}
              {fmtBps(ratesCredit.hy_oas_delta_bps, 1, true)}
            </div>
          </div>
        </div>

        {/* Treasury Auctions Table */}
        <div className="overflow-x-auto rounded-lg border border-terminal-border/80">
          <table className="w-full text-left text-xs">
            <thead className="bg-terminal-elevated/80 font-mono text-[10px] uppercase tracking-wider text-terminal-muted">
              <tr>
                <th className="px-3 py-2">期限</th>
                <th className="px-3 py-2">拍卖日</th>
                <th className="px-3 py-2 text-right">接受总额</th>
                <th className="px-3 py-2 text-right">一级交易商占比</th>
                <th className="px-3 py-2 text-right">间接投标人占比</th>
                <th className="px-3 py-2 text-right">投标倍数</th>
                <th className="px-3 py-2 text-right">中标利率</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-terminal-border/60 font-mono tabular-nums">
              {auctionRows.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-3 py-3 text-center text-terminal-muted">
                    暂无美债拍卖微观数据
                  </td>
                </tr>
              ) : (
                auctionRows.map((a) => (
                  <tr key={a.term} className="hover:bg-terminal-elevated/40">
                    <td className="px-3 py-2 font-semibold text-white">{a.term}</td>
                    <td className="px-3 py-2 text-terminal-muted">{a.auction_date ?? "—"}</td>
                    <td className="px-3 py-2 text-right text-slate-200">
                      {fmtUsdMillions(a.total_accepted_usd_m)}
                    </td>
                    <td className="px-3 py-2 text-right text-slate-200">
                      {fmtPct(a.primary_dealer_takedown_pct, 1)}
                    </td>
                    <td className="px-3 py-2 text-right text-slate-200">
                      {fmtPct(a.indirect_bidder_pct, 1)}{" "}
                      <span className="text-[10px] text-terminal-muted">
                        ({a.indirect_trend})
                      </span>
                    </td>
                    <td className="px-3 py-2 text-right text-slate-200">
                      {fmtNum(a.bid_to_cover_ratio, 2)}x
                    </td>
                    <td className="px-3 py-2 text-right text-cyan-200">
                      {fmtPct(a.high_yield_pct, 3)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Offshore USD Basis & Triple Selloff */}
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <div className="rounded-lg border border-terminal-border/80 bg-terminal-bg/60 p-3">
            <div className="flex items-center justify-between text-[11px] text-terminal-muted">
              <span>CME 合成 EUR/USD 跨币种基差</span>
              <span className="rounded bg-terminal-elevated px-1.5 py-0.5 font-mono text-[10px]">
                {fxOffshore.basis?.is_mock ? "MOCK" : fxOffshore.basis?.quote_source ?? "—"}
              </span>
            </div>
            <div className="mt-1.5 flex items-baseline gap-3 font-mono tabular-nums">
              <span className="text-xl font-semibold text-white">
                {fmtBasisBps(fxOffshore.basis?.basis_bps)}
              </span>
              <span className="text-[11px] text-terminal-muted">
                隐含 EUR:{" "}
                {fxOffshore.basis
                  ? fmtPct(fxOffshore.basis.implied_eur_rate * 100, 4)
                  : "—"}
              </span>
            </div>
            <div className="mt-1 font-mono text-[10px] text-terminal-muted tabular-nums">
              DTWEXBGS {fmtNum(fxOffshore.dtwexbgs_latest, 2)} · 5D{" "}
              {fmtPct(fxOffshore.dtwexbgs_delta_5d_pct, 2, true)} · 20D{" "}
              {fmtPct(fxOffshore.dtwexbgs_delta_20d_pct, 2, true)}
            </div>
          </div>

          <div
            className={`rounded-lg border p-3 ${
              fxOffshore.triple_selloff.active
                ? "border-rose-500/50 bg-rose-950/30"
                : "border-terminal-border/80 bg-terminal-bg/60"
            }`}
          >
            <div className="flex items-center justify-between text-[11px] text-terminal-muted">
              <span>三杀背离诊断 (债跌/股跌/汇跌)</span>
              <span className="font-mono text-[10px] font-semibold text-slate-200">
                {fxOffshore.triple_selloff.tag}
              </span>
            </div>
            <div className="mt-1.5 grid grid-cols-3 gap-1 font-mono text-xs tabular-nums">
              <div>
                <div className="text-[10px] text-terminal-muted">Δ10Y 5D</div>
                <div className="text-slate-100">
                  {fmtBps(fxOffshore.triple_selloff.delta_dgs10_5d_bps, 1, true)}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-terminal-muted">股指 5D</div>
                <div className="text-slate-100">
                  {fmtPct(fxOffshore.triple_selloff.equity_5d_ret_pct, 2, true)}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-terminal-muted">美元 5D</div>
                <div className="text-slate-100">
                  {fmtPct(fxOffshore.triple_selloff.usd_5d_ret_pct, 2, true)}
                </div>
              </div>
            </div>
            <div className="mt-1 font-mono text-[10px] text-terminal-muted">
              基差平稳:{" "}
              {fxOffshore.triple_selloff.basis_stable === null
                ? "—"
                : fxOffshore.triple_selloff.basis_stable
                  ? "是（事后套保特征）"
                  : "否（离岸融资压力）"}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
