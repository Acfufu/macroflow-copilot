"use client";

import { useMemo, useState } from "react";
import { Flame, History, Loader2, X } from "lucide-react";
import { fetchCriticalityHistory } from "@/lib/api";
import type { EChartsCoreOption } from "@/lib/echarts";
import { fmtBsadf, fmtRatioPct, fmtTcRange } from "@/lib/format";
import type {
  CriticalityHistoryResponse,
  CriticalitySignalDetail,
  CriticalitySummaryReport,
  CrossValidationDecision,
  CrossValidationTag,
} from "@/lib/types";
import { EChartBox } from "./EChartBox";

interface CriticalityPanelProps {
  criticality: CriticalitySummaryReport;
  crossValidationTags: Record<string, CrossValidationTag>;
  crossValidationDecisions: Record<string, CrossValidationDecision>;
}

const ORDERED_ASSETS = ["QQQ", "GOLD", "US10Y", "BTC"];
const ORDERED_DEANCHOR = ["QQQ_VS_REAL10Y"];

function tagBadgeClass(tag: CrossValidationTag | undefined): string {
  switch (tag) {
    case "HIGH_FRAGILITY_PHASE_TRANSITION":
      return "border-rose-500/50 bg-rose-500/15 text-rose-200";
    case "LIQUIDITY_DRIVEN_MELTUP":
      return "border-amber-500/50 bg-amber-500/15 text-amber-200";
    case "FORCED_LIQUIDATION_EXHAUSTION":
      return "border-cyan-500/50 bg-cyan-500/15 text-cyan-200";
    default:
      return "border-terminal-border bg-terminal-elevated text-slate-300";
  }
}

export function CriticalityPanel({
  criticality,
  crossValidationTags,
  crossValidationDecisions,
}: CriticalityPanelProps) {
  const [selectedHistory, setSelectedHistory] =
    useState<CriticalityHistoryResponse | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);

  const orderedRows = useMemo<CriticalitySignalDetail[]>(() => {
    const assets = ORDERED_ASSETS.map((k) => criticality.assets[k]).filter(
      (d): d is CriticalitySignalDetail => Boolean(d),
    );
    const extraAssets = Object.keys(criticality.assets)
      .filter((k) => !ORDERED_ASSETS.includes(k))
      .map((k) => criticality.assets[k]);
    const deanchors = ORDERED_DEANCHOR.map(
      (k) => criticality.macro_deanchor[k],
    ).filter((d): d is CriticalitySignalDetail => Boolean(d));
    const extraDeanchors = Object.keys(criticality.macro_deanchor)
      .filter((k) => !ORDERED_DEANCHOR.includes(k))
      .map((k) => criticality.macro_deanchor[k]);
    return [...assets, ...extraAssets, ...deanchors, ...extraDeanchors];
  }, [criticality]);

  const heatmapOption = useMemo<EChartsCoreOption>(() => {
    const xLabels = [
      "Pos 短尺",
      "Pos 中尺",
      "Pos 长尺",
      "Neg 短尺",
      "Neg 中尺",
      "Neg 长尺",
    ];
    const yLabels = orderedRows.map((d) =>
      d.track_type === "MACRO_DEANCHOR_RATIO" ? `${d.asset_key} (脱锚)` : d.asset_key,
    );
    const data: Array<[number, number, number | string]> = [];
    orderedRows.forEach((d, yIdx) => {
      const vals = [
        d.pos_scale_breakdown.short_ci,
        d.pos_scale_breakdown.medium_ci,
        d.pos_scale_breakdown.long_ci,
        d.neg_scale_breakdown.short_ci,
        d.neg_scale_breakdown.medium_ci,
        d.neg_scale_breakdown.long_ci,
      ];
      vals.forEach((v, xIdx) => {
        data.push([
          xIdx,
          yIdx,
          v !== null && v !== undefined ? Number((v * 100).toFixed(1)) : "-",
        ]);
      });
    });

    return {
      backgroundColor: "transparent",
      tooltip: {
        position: "top",
        backgroundColor: "#0F1623",
        borderColor: "#334866",
        textStyle: { color: "#E5EDF8", fontSize: 12 },
        formatter: (params: unknown) => {
          const p = params as { value: [number, number, number | string] };
          const [x, y, v] = p.value;
          return `${yLabels[y]} · ${xLabels[x]}<br/>置信度 CI: ${
            typeof v === "number" ? `${v.toFixed(1)}%` : "—"
          }`;
        },
      },
      grid: { left: 132, right: 20, top: 18, bottom: 52 },
      xAxis: {
        type: "category",
        data: xLabels,
        splitArea: { show: true, areaStyle: { color: ["transparent", "rgba(255,255,255,0.015)"] } },
        axisLabel: { color: "#9FB3CC", fontSize: 10 },
        axisLine: { lineStyle: { color: "#2D3F59" } },
      },
      yAxis: {
        type: "category",
        data: yLabels,
        axisLabel: { color: "#E5EDF8", fontSize: 11, fontFamily: "monospace" },
        axisLine: { lineStyle: { color: "#2D3F59" } },
      },
      visualMap: {
        min: 0,
        max: 80,
        calculable: false,
        orient: "horizontal",
        left: "center",
        bottom: 0,
        itemWidth: 12,
        itemHeight: 160,
        text: ["高危 80%+", "0%"],
        textStyle: { color: "#8BA0BC", fontSize: 10 },
        inRange: {
          color: ["#111C2D", "#1E3A5F", "#0284C7", "#F59E0B", "#E11D48"],
        },
      },
      series: [
        {
          name: "LPPLS 多尺度 CI (%)",
          type: "heatmap",
          data,
          label: {
            show: true,
            color: "#F8FAFC",
            fontSize: 10,
            fontFamily: "monospace",
            formatter: (params: unknown) => {
              const p = params as { value: [number, number, number | string] };
              return typeof p.value[2] === "number" ? `${p.value[2].toFixed(1)}%` : "—";
            },
          },
          itemStyle: {
            borderColor: "#080C14",
            borderWidth: 2,
          },
        },
      ],
    };
  }, [orderedRows]);

  const bsadfOption = useMemo<EChartsCoreOption>(() => {
    const labels = orderedRows.map((d) => d.asset_key);
    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        backgroundColor: "#0F1623",
        borderColor: "#334866",
        textStyle: { color: "#E5EDF8", fontSize: 12 },
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const head = (list[0] as { axisValueLabel?: string }).axisValueLabel ?? "";
          const lines = list.map((item) => {
            const p = item as { seriesName: string; value: number | null; marker: string };
            return `${p.marker}${p.seriesName}: ${
              p.value !== null && p.value !== undefined ? Number(p.value).toFixed(3) : "—"
            }`;
          });
          return [head, ...lines].join("<br/>");
        },
      },
      legend: { top: 0, textStyle: { color: "#9FB3CC", fontSize: 10 } },
      grid: { left: 48, right: 16, top: 34, bottom: 32 },
      xAxis: {
        type: "category",
        data: labels,
        axisLabel: { color: "#E5EDF8", fontSize: 10, fontFamily: "monospace" },
        axisLine: { lineStyle: { color: "#2D3F59" } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: "#8BA0BC", fontSize: 10 },
        splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
      },
      series: [
        {
          name: "BSADF Stat",
          type: "bar",
          barMaxWidth: 22,
          data: orderedRows.map((d) => ({
            value: d.bsadf_stat,
            itemStyle: {
              color:
                d.bsadf_regime === "EXPLOSIVE_99"
                  ? "#F43F5E"
                  : d.bsadf_regime === "EXPLOSIVE_95"
                    ? "#F59E0B"
                    : "#38BDF8",
            },
          })),
        },
        {
          name: "CV90",
          type: "line",
          symbol: "circle",
          symbolSize: 6,
          data: orderedRows.map((d) => d.bsadf_cv90),
          lineStyle: { color: "#94A3B8", width: 1.2, type: "dotted" },
          itemStyle: { color: "#94A3B8" },
        },
        {
          name: "CV95",
          type: "line",
          symbol: "circle",
          symbolSize: 6,
          data: orderedRows.map((d) => d.bsadf_cv95),
          lineStyle: { color: "#F59E0B", width: 1.5, type: "dashed" },
          itemStyle: { color: "#F59E0B" },
        },
        {
          name: "CV99",
          type: "line",
          symbol: "diamond",
          symbolSize: 7,
          data: orderedRows.map((d) => d.bsadf_cv99),
          lineStyle: { color: "#F43F5E", width: 1.5 },
          itemStyle: { color: "#F43F5E" },
        },
      ],
    };
  }, [orderedRows]);

  const historyOption = useMemo<EChartsCoreOption | null>(() => {
    if (!selectedHistory || selectedHistory.history.length === 0) return null;
    const dates = selectedHistory.history.map((r) => r.as_of_date);
    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: "#0F1623",
        borderColor: "#334866",
        textStyle: { color: "#E5EDF8", fontSize: 12 },
      },
      legend: { top: 0, textStyle: { color: "#9FB3CC", fontSize: 10 } },
      grid: { left: 48, right: 48, top: 32, bottom: 26 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: "#8BA0BC", fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          name: "BSADF",
          nameTextStyle: { color: "#8BA0BC", fontSize: 10 },
          axisLabel: { color: "#8BA0BC", fontSize: 10 },
          splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
        },
        {
          type: "value",
          name: "LPPLS CI %",
          min: 0,
          max: 100,
          nameTextStyle: { color: "#8BA0BC", fontSize: 10 },
          axisLabel: { color: "#8BA0BC", fontSize: 10, formatter: "{value}%" },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "BSADF",
          type: "line",
          yAxisIndex: 0,
          data: selectedHistory.history.map((r) => r.bsadf_stat),
          lineStyle: { color: "#38BDF8", width: 2 },
        },
        {
          name: "CV95",
          type: "line",
          yAxisIndex: 0,
          data: selectedHistory.history.map((r) => r.bsadf_cv95),
          lineStyle: { color: "#F59E0B", width: 1.2, type: "dashed" },
          showSymbol: false,
        },
        {
          name: "Pos CI %",
          type: "bar",
          yAxisIndex: 1,
          barMaxWidth: 12,
          data: selectedHistory.history.map((r) =>
            r.lppls_pos_ci !== null ? Number((r.lppls_pos_ci * 100).toFixed(1)) : null,
          ),
          itemStyle: { color: "rgba(244, 63, 94, 0.55)" },
        },
        {
          name: "Neg CI %",
          type: "bar",
          yAxisIndex: 1,
          barMaxWidth: 12,
          data: selectedHistory.history.map((r) =>
            r.lppls_neg_ci !== null ? Number((r.lppls_neg_ci * 100).toFixed(1)) : null,
          ),
          itemStyle: { color: "rgba(34, 211, 238, 0.55)" },
        },
      ],
    };
  }, [selectedHistory]);

  async function handleOpenHistory(assetKey: string) {
    setHistoryLoading(true);
    setHistoryError(null);
    try {
      const resp = await fetchCriticalityHistory(assetKey, 90);
      setSelectedHistory(resp);
    } catch (err) {
      setHistoryError(err instanceof Error ? err.message : String(err));
    } finally {
      setHistoryLoading(false);
    }
  }

  return (
    <section id="criticality" className="panel-card scroll-mt-48 p-4 sm:p-5">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold text-white">
            <Flame className="h-4 w-4 text-rose-400" />
            双轨 BSADF / DS LPPLS 临界态置信度矩阵 (4+1 标的)
          </h2>
          <p className="mt-0.5 font-mono text-[11px] text-terminal-muted">
            仅消费离线周度 Wild Bootstrap 临界值（严禁实盘在线重跑 / 严禁实盘 GSADF）· 纯计数持续性确认（零平滑）
          </p>
        </div>

        <div className="flex flex-wrap gap-1.5 text-[10px] font-mono">
          <span className="rounded border border-terminal-border bg-terminal-elevated px-2 py-0.5 text-slate-300">
            US10Y: 合成零息债 ln(100)−10y（收益率飙升 = 负泡沫 B&gt;0）
          </span>
          <span className="rounded border border-terminal-border bg-terminal-elevated px-2 py-0.5 text-slate-300">
            BTC: 365 自然日历
          </span>
        </div>
      </div>

      {/* Dual Charts */}
      <div className="mt-3 grid grid-cols-1 gap-3 xl:grid-cols-12">
        <div className="rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-2 xl:col-span-7">
          <div className="px-2 pt-1 text-[11px] font-medium text-terminal-muted">
            多尺度 DS LPPLS 置信度热力图（Short / Medium / Long，%）
          </div>
          <EChartBox option={heatmapOption} height={270} />
        </div>
        <div className="rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-2 xl:col-span-5">
          <div className="px-2 pt-1 text-[11px] font-medium text-terminal-muted">
            实时 BSADF 统计量 vs Wild Bootstrap CV90 / CV95 / CV99
          </div>
          <EChartBox option={bsadfOption} height={270} />
        </div>
      </div>

      {/* Structured 4+1 Matrix Table */}
      <div className="mt-3 overflow-x-auto rounded-lg border border-terminal-border/80">
        <table className="w-full text-left text-xs">
          <thead className="bg-terminal-elevated/80 font-mono text-[10px] uppercase tracking-wider text-terminal-muted">
            <tr>
              <th className="px-3 py-2">标的 / 轨道</th>
              <th className="px-3 py-2">BSADF / 临界态</th>
              <th className="px-3 py-2 text-right">Pos CI</th>
              <th className="px-3 py-2 text-right">Neg CI</th>
              <th className="px-3 py-2">tc 距离中位数 [IQR]</th>
              <th className="px-3 py-2 text-center">5D 纯计数</th>
              <th className="px-3 py-2">共振 / 交叉验证标签</th>
              <th className="px-3 py-2 text-right">历史</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-terminal-border/60 font-mono tabular-nums">
            {orderedRows.map((d) => {
              const tag = crossValidationTags[d.asset_key];
              const decision = crossValidationDecisions[d.asset_key];
              const calUnit = d.asset_key === "BTC" ? "自然日" : "交易日";
              return (
                <tr key={d.series_id} className="hover:bg-terminal-elevated/40">
                  <td className="px-3 py-2.5">
                    <div className="font-semibold text-white">{d.asset_key}</div>
                    <div className="text-[10px] text-terminal-muted">
                      {d.series_id} ·{" "}
                      {d.track_type === "MACRO_DEANCHOR_RATIO" ? "脱锚轨" : "资产轨"}
                    </div>
                    {d.yield_polarity_note && (
                      <div className="mt-0.5 text-[9px] text-amber-300/90">
                        {d.yield_polarity_note}
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-2.5">
                    <div className="text-slate-100">
                      {fmtBsadf(d.bsadf_stat)}{" "}
                      <span className="text-[10px] text-terminal-muted">
                        (95%: {fmtBsadf(d.bsadf_cv95)})
                      </span>
                    </div>
                    <span
                      className={`mt-0.5 inline-block rounded px-1.5 py-0.5 text-[10px] ${
                        d.bsadf_regime === "EXPLOSIVE_99"
                          ? "bg-rose-500/20 text-rose-200"
                          : d.bsadf_regime === "EXPLOSIVE_95"
                            ? "bg-amber-500/20 text-amber-200"
                            : "bg-slate-700/40 text-slate-300"
                      }`}
                    >
                      {d.bsadf_regime}
                    </span>
                  </td>
                  <td className="px-3 py-2.5 text-right text-rose-200">
                    {fmtRatioPct(d.lppls_pos_ci, 1)}
                    <div className="text-[9px] text-terminal-muted">
                      {d.lppls_alert_confirmed ? "已确认" : "未确认"}
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-right text-cyan-200">
                    {fmtRatioPct(d.lppls_neg_ci, 1)}
                    <div className="text-[9px] text-terminal-muted">
                      {d.lppls_neg_alert_confirmed ? "已确认" : "未确认"}
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-slate-200">
                    {fmtTcRange(d.lppls_tc_median_days, d.lppls_tc_iqr_days, calUnit)}
                    <div className="text-[9px] text-terminal-muted">
                      有效窗口 {d.valid_windows_count}/{d.total_windows_count}（非精确见顶日）
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-center text-slate-200">
                    <div>
                      P:{d.ci_persistence_count_5d}/5 · N:{d.neg_ci_persistence_count_5d}/5
                    </div>
                    <div className="text-[9px] text-terminal-muted">
                      BSADF 连续 {d.bsadf_persistence_days}D
                    </div>
                  </td>
                  <td className="px-3 py-2.5">
                    <div className="flex flex-wrap items-center gap-1">
                      <span className="rounded border border-terminal-border bg-terminal-bg px-1.5 py-0.5 text-[10px] text-slate-300">
                        {d.pos_scale_breakdown.resonance_state}
                      </span>
                      {tag && (
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] ${tagBadgeClass(tag)}`}
                        >
                          {tag}
                        </span>
                      )}
                    </div>
                    {decision && (
                      <div className="mt-1 max-w-[280px] text-[10px] text-terminal-muted">
                        {decision.action_summary}
                      </div>
                    )}
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <button
                      type="button"
                      onClick={() => void handleOpenHistory(d.asset_key)}
                      className="inline-flex items-center gap-1 rounded border border-terminal-border bg-terminal-elevated px-2 py-1 text-[10px] text-slate-200 hover:border-cyan-500/60 hover:text-cyan-200"
                    >
                      <History className="h-3 w-3" />
                      轨迹
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* On-demand Read-Only History Drawer */}
      {(historyLoading || historyError || selectedHistory) && (
        <div className="mt-3 rounded-lg border border-cyan-500/35 bg-terminal-bg/90 p-3">
          <div className="flex items-center justify-between">
            <div className="font-mono text-xs text-cyan-200">
              {selectedHistory
                ? `${selectedHistory.asset_key} (${selectedHistory.series_id}) 历史临界态轨迹 · ${selectedHistory.count} 条 · online_bootstrap=false · gsadf_live=false`
                : "加载临界态历史轨迹..."}
            </div>
            <button
              type="button"
              onClick={() => {
                setSelectedHistory(null);
                setHistoryError(null);
              }}
              className="rounded p-1 text-terminal-muted hover:bg-terminal-elevated hover:text-white"
              aria-label="关闭历史轨迹"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
          {historyLoading && (
            <div className="flex items-center gap-2 py-4 text-xs text-terminal-muted">
              <Loader2 className="h-4 w-4 animate-spin" />
              读取 DuckDB criticality_signals（只读）...
            </div>
          )}
          {historyError && (
            <div className="py-2 text-xs text-rose-300">{historyError}</div>
          )}
          {!historyLoading && historyOption && (
            <div className="mt-2">
              <EChartBox option={historyOption} height={220} />
            </div>
          )}
          {!historyLoading &&
            selectedHistory &&
            selectedHistory.history.length === 0 && (
              <div className="py-3 text-xs text-terminal-muted">
                该标的暂无历史 criticality_signals 记录。
              </div>
            )}
        </div>
      )}
    </section>
  );
}
