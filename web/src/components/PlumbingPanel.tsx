"use client";

import { useMemo, useState } from "react";
import { AlertOctagon, Droplets } from "lucide-react";
import type { EChartsCoreOption } from "@/lib/echarts";
import {
  fmtBps,
  fmtPct,
  fmtRatioPct,
  fmtUsdBillions,
  fmtUsdMillions,
} from "@/lib/format";
import type { LiquidityPlumbingReport } from "@/lib/types";
import { EChartBox } from "./EChartBox";

interface PlumbingPanelProps {
  plumbing: LiquidityPlumbingReport;
}

type RangeKey = "1Y" | "3Y" | "ALL";

export function PlumbingPanel({ plumbing }: PlumbingPanelProps) {
  const [range, setRange] = useState<RangeKey>("3Y");

  const filteredHistory = useMemo(() => {
    const all = plumbing.net_liquidity_history;
    if (range === "1Y") return all.slice(-52);
    if (range === "3Y") return all.slice(-156);
    return all;
  }, [plumbing.net_liquidity_history, range]);

  const chartOption = useMemo<EChartsCoreOption>(() => {
    const dates = filteredHistory.map((p) => p.observation_date);
    const netLiqT = filteredHistory.map((p) =>
      Number((p.net_liquidity_usd_m / 1_000_000).toFixed(4)),
    );
    const delta4wB = filteredHistory.map((p) =>
      p.delta_4w_usd_m !== null
        ? Number((p.delta_4w_usd_m / 1_000).toFixed(2))
        : null,
    );
    const delta13wB = filteredHistory.map((p) =>
      p.delta_13w_usd_m !== null
        ? Number((p.delta_13w_usd_m / 1_000).toFixed(2))
        : null,
    );

    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: "#0F1623",
        borderColor: "#334866",
        textStyle: { color: "#E5EDF8", fontSize: 12 },
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const head = (list[0] as { axisValueLabel?: string }).axisValueLabel ?? "";
          const rows = list.map((item) => {
            const p = item as { seriesName: string; value: number | null; marker: string };
            if (p.value === null || p.value === undefined) return `${p.marker}${p.seriesName}: —`;
            if (p.seriesName.includes("净流动性")) {
              return `${p.marker}${p.seriesName}: $${Number(p.value).toFixed(3)} T`;
            }
            const sign = Number(p.value) > 0 ? "+" : "";
            return `${p.marker}${p.seriesName}: ${sign}$${Number(p.value).toFixed(2)} B`;
          });
          return [head, ...rows].join("<br/>");
        },
      },
      legend: {
        top: 4,
        textStyle: { color: "#9FB3CC", fontSize: 11 },
      },
      grid: { left: 56, right: 56, top: 38, bottom: 32 },
      xAxis: {
        type: "category",
        data: dates,
        axisLine: { lineStyle: { color: "#2D3F59" } },
        axisLabel: { color: "#8BA0BC", fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          name: "净流动性 ($T)",
          scale: true,
          nameTextStyle: { color: "#8BA0BC", fontSize: 10 },
          axisLabel: {
            color: "#8BA0BC",
            fontSize: 10,
            formatter: (v: number) => `$${v.toFixed(2)}T`,
          },
          splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
        },
        {
          type: "value",
          name: "变动 ($B)",
          nameTextStyle: { color: "#8BA0BC", fontSize: 10 },
          axisLabel: {
            color: "#8BA0BC",
            fontSize: 10,
            formatter: (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(0)}B`,
          },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "4W 变动 ($B)",
          type: "bar",
          yAxisIndex: 1,
          data: delta4wB.map((v) => ({
            value: v,
            itemStyle: {
              color:
                v !== null && v >= 0
                  ? "rgba(52, 211, 153, 0.40)"
                  : "rgba(244, 63, 94, 0.40)",
            },
          })),
          barMaxWidth: 8,
        },
        {
          name: "13W 变动 ($B)",
          type: "line",
          yAxisIndex: 1,
          data: delta13wB,
          showSymbol: false,
          lineStyle: { color: "#F59E0B", width: 1.5, type: "dashed" },
        },
        {
          name: "周三净流动性 ($T)",
          type: "line",
          yAxisIndex: 0,
          data: netLiqT,
          showSymbol: false,
          lineStyle: { color: "#38BDF8", width: 2.2 },
          areaStyle: {
            color: {
              type: "linear",
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: "rgba(56, 189, 248, 0.24)" },
                { offset: 1, color: "rgba(56, 189, 248, 0.01)" },
              ],
            },
          },
        },
      ],
    };
  }, [filteredHistory]);

  const latest = plumbing.latest_net_liquidity;
  const srfBn =
    plumbing.srf_20d_max_usd_m !== null
      ? plumbing.srf_20d_max_usd_m / 1000
      : null;

  return (
    <section id="plumbing" className="panel-card scroll-mt-48 p-4 sm:p-5">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold text-white">
            <Droplets className="h-4 w-4 text-sky-400" />
            周三净流动性与货币市场管道
          </h2>
          <p className="mt-0.5 font-mono text-[11px] text-terminal-muted">
            严格周三时点对齐：WALCL − WDTGAL − RRPONTSYD（严禁混用周均值 WTREGEN） · 样本 {plumbing.net_liquidity_history.length} 期
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-terminal-border bg-terminal-bg p-0.5">
          {(["1Y", "3Y", "ALL"] as RangeKey[]).map((key) => (
            <button
              key={key}
              type="button"
              onClick={() => setRange(key)}
              className={`rounded-md px-2.5 py-1 font-mono text-xs transition ${
                range === key
                  ? "bg-sky-500/20 text-sky-200"
                  : "text-terminal-muted hover:text-slate-100"
              }`}
            >
              {key}
            </button>
          ))}
        </div>
      </div>

      {/* Summary Headline Strip */}
      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <div className="metric-chip">
          <div className="text-[11px] text-terminal-muted">最新净流动性 ({latest?.observation_date ?? "—"})</div>
          <div className="mt-1 font-mono text-lg font-semibold text-sky-200 tabular-nums">
            {fmtUsdMillions(latest?.net_liquidity_usd_m)}
          </div>
          <div className="mt-0.5 font-mono text-[10px] text-terminal-muted tabular-nums">
            1W {fmtUsdMillions(latest?.delta_1w_usd_m, true)} · 4W{" "}
            {fmtUsdMillions(latest?.delta_4w_usd_m, true)}
          </div>
        </div>

        <div className="metric-chip">
          <div className="text-[11px] text-terminal-muted">WALCL / WDTGAL / RRP</div>
          <div className="mt-1 font-mono text-xs text-slate-200 tabular-nums">
            {fmtUsdMillions(latest?.walcl_usd_m)} / {fmtUsdMillions(latest?.wdtgal_usd_m)}
          </div>
          <div className="mt-0.5 font-mono text-xs text-slate-300 tabular-nums">
            ON RRP: {fmtUsdMillions(latest?.rrpontsyd_usd_m)}
          </div>
        </div>

        <div
          className={`metric-chip ${
            plumbing.buffer_exhaustion_warning ? "border-amber-500/50 bg-amber-950/30" : ""
          }`}
        >
          <div className="flex items-center justify-between text-[11px] text-terminal-muted">
            <span>ON RRP 缓冲占比</span>
            {plumbing.buffer_exhaustion_warning && (
              <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                缓冲耗尽预警
              </span>
            )}
          </div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-white">
            {fmtRatioPct(plumbing.on_rrp_ratio, 2)}
          </div>
          <div className="mt-0.5 font-mono text-[10px] text-terminal-muted tabular-nums">
            准备金 WRESBAL: {fmtUsdMillions(plumbing.wresbal_usd_m)}
          </div>
        </div>

        <div
          className={`metric-chip ${
            plumbing.srf_pressure_triggered ? "border-rose-500/60 bg-rose-950/40" : ""
          }`}
        >
          <div className="flex items-center justify-between text-[11px] text-terminal-muted">
            <span>SRF 20D 单日峰值</span>
            {plumbing.srf_pressure_triggered && (
              <span className="inline-flex items-center gap-1 rounded bg-rose-500/25 px-1.5 py-0.5 font-mono text-[10px] text-rose-200">
                <AlertOctagon className="h-3 w-3" />
                管道压力 AMBER/RED
              </span>
            )}
          </div>
          <div className="mt-1 font-mono text-lg font-semibold tabular-nums text-white">
            {fmtUsdBillions(srfBn)}
          </div>
          <div className="mt-0.5 font-mono text-[10px] text-terminal-muted">
            {plumbing.srf_20d_max_date ?? "—"}（&gt; $10B 为融资压力，非宽松）
          </div>
        </div>
      </div>

      {/* Main Net Liquidity Chart */}
      <div className="mt-3 rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-2">
        <EChartBox option={chartOption} height={300} />
      </div>

      {/* Plumbing Microstructure Cards */}
      <div className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-6">
        <div className="metric-chip">
          <div className="text-[10px] text-terminal-muted">SOFR / IORB / EFFR</div>
          <div className="mt-1 font-mono text-xs text-slate-100 tabular-nums">
            {fmtPct(plumbing.sofr_pct, 2)} / {fmtPct(plumbing.iorb_pct, 2)}
          </div>
          <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
            EFFR {fmtPct(plumbing.effr_pct, 2)} · TGCR {fmtPct(plumbing.tgcr_pct, 2)}
          </div>
        </div>

        <div className="metric-chip">
          <div className="text-[10px] text-terminal-muted">SOFR − IORB 贴顶</div>
          <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
            {fmtBps(plumbing.sofr_iorb_spread_bps, 2, true)}
          </div>
          <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
            EFFR−IORB: {fmtBps(plumbing.effr_iorb_spread_bps, 2, true)}
          </div>
        </div>

        <div className="metric-chip">
          <div className="text-[10px] text-terminal-muted">SOFR 尾部离散度 (99−50)</div>
          <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
            {fmtBps(plumbing.sofr_tail_dispersion_bps, 2)}
          </div>
          <div className="font-mono text-[10px] text-terminal-muted">
            源: {plumbing.spread_basis_source ?? "—"}
          </div>
        </div>

        <div className="metric-chip">
          <div className="text-[10px] text-terminal-muted">GCF − TGCR 利差</div>
          <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
            {fmtBps(plumbing.gcf_tgcr_spread_bps, 2, true)}
          </div>
          <div className="font-mono text-[10px] text-amber-300">
            {plumbing.repo_dispersion_regime}
          </div>
        </div>

        <div className="metric-chip">
          <div className="text-[10px] text-terminal-muted">OFR FSI / Funding 子项</div>
          <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
            {plumbing.ofr_fsi_latest !== null
              ? plumbing.ofr_fsi_latest.toFixed(2)
              : "—"}
          </div>
          <div className="font-mono text-[10px] text-terminal-muted tabular-nums">
            Funding:{" "}
            {plumbing.ofr_fsi_funding_latest !== null
              ? plumbing.ofr_fsi_funding_latest.toFixed(2)
              : "—"}
          </div>
        </div>

        <div className="metric-chip">
          <div className="text-[10px] text-terminal-muted">准备金需求弹性 (RDE)</div>
          <div className="mt-1 font-mono text-sm font-semibold text-white tabular-nums">
            {plumbing.rde_value !== null ? plumbing.rde_value.toFixed(3) : "—"}
          </div>
          <div
            className={`font-mono text-[10px] ${
              plumbing.rde_status === "OK" ? "text-emerald-300" : "text-amber-300"
            }`}
          >
            {plumbing.rde_status}
          </div>
        </div>
      </div>

      {plumbing.status_reasons.length > 0 && (
        <div className="mt-3 rounded-lg border border-terminal-border/80 bg-terminal-bg/70 px-3 py-2">
          <div className="text-[10px] font-medium uppercase tracking-wider text-terminal-muted">
            管道状态判定依据
          </div>
          <ul className="mt-1 flex flex-wrap gap-1.5">
            {plumbing.status_reasons.map((r, i) => (
              <li
                key={`${r}-${i}`}
                className="rounded border border-terminal-border bg-terminal-elevated px-2 py-0.5 font-mono text-[11px] text-slate-200"
              >
                {r}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
