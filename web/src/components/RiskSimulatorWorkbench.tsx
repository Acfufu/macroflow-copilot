"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Calculator, Loader2, SlidersHorizontal } from "lucide-react";
import {
  runDeleveragingSimulation,
  runPositionSizeCalculation,
} from "@/lib/api";
import type { EChartsCoreOption } from "@/lib/echarts";
import {
  fmtCorr,
  fmtInt,
  fmtPct,
  fmtRatioPct,
  fmtUsdBillions,
  fmtUsdNotional,
} from "@/lib/format";
import type {
  CrossValidationTag,
  DeleveragingCurvePoint,
  DeleveragingSimulationResponse,
  PositioningFlowsReport,
  PositionSizeResponse,
  ThesisDirection,
} from "@/lib/types";
import { EChartBox } from "./EChartBox";

interface RiskSimulatorWorkbenchProps {
  positioning: PositioningFlowsReport;
  crossValidationTags: Record<string, CrossValidationTag>;
}

const CV_TAG_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "自动读取快照标签 / 无" },
  {
    value: "HIGH_FRAGILITY_PHASE_TRANSITION",
    label: "HIGH_FRAGILITY_PHASE_TRANSITION (多头折半/禁追高)",
  },
  {
    value: "LIQUIDITY_DRIVEN_MELTUP",
    label: "LIQUIDITY_DRIVEN_MELTUP (严禁裸空)",
  },
  {
    value: "FORCED_LIQUIDATION_EXHAUSTION",
    label: "FORCED_LIQUIDATION_EXHAUSTION (空头出清熔断)",
  },
  { value: "ORDERLY_REPRICING", label: "ORDERLY_REPRICING (常规体制)" },
];

function interpolatePreviewFromCurve(
  curve: DeleveragingCurvePoint[],
  rho: number,
  volMultiplier: number,
  baselineVolMultiplier: number,
): { leverage: number; forcedPct: number; rpSupplyBn: number } | null {
  if (curve.length === 0) return null;
  const volRatio = baselineVolMultiplier > 0 ? volMultiplier / baselineVolMultiplier : 1;
  const scale = volRatio > 0 ? 1 / volRatio : 1;

  const sorted = [...curve].sort((a, b) => a.rho - b.rho);
  let point = sorted[sorted.length - 1];
  if (rho <= sorted[0].rho) {
    point = sorted[0];
  } else if (rho < sorted[sorted.length - 1].rho) {
    for (let i = 0; i < sorted.length - 1; i++) {
      const a = sorted[i];
      const b = sorted[i + 1];
      if (rho >= a.rho && rho <= b.rho) {
        const t = (rho - a.rho) / (b.rho - a.rho || 1);
        point = {
          rho,
          gross_leverage: a.gross_leverage + t * (b.gross_leverage - a.gross_leverage),
          forced_deleveraging_pct:
            a.forced_deleveraging_pct +
            t * (b.forced_deleveraging_pct - a.forced_deleveraging_pct),
          rp_estimated_supply_bn:
            a.rp_estimated_supply_bn +
            t * (b.rp_estimated_supply_bn - a.rp_estimated_supply_bn),
        };
        break;
      }
    }
  }
  const adjustedLev = point.gross_leverage * scale;
  const baseLev =
    point.forced_deleveraging_pct < 100
      ? point.gross_leverage / Math.max(0.01, 1 - point.forced_deleveraging_pct / 100)
      : point.gross_leverage;
  const adjForcedPct = Math.max(0, (1 - adjustedLev / Math.max(0.01, baseLev)) * 100);
  return {
    leverage: adjustedLev,
    forcedPct: adjForcedPct,
    rpSupplyBn: point.rp_estimated_supply_bn,
  };
}

export function RiskSimulatorWorkbench({
  positioning,
  crossValidationTags,
}: RiskSimulatorWorkbenchProps) {
  // --- Deleveraging Simulator State ---
  const defaultRhoOld = positioning.spy_tlt_corr_60d ?? -0.35;
  const defaultEqVol = positioning.spy_realized_vol_60d ?? 0.12;
  const defaultBdVol = positioning.tlt_realized_vol_60d ?? 0.055;

  const [rhoOld, setRhoOld] = useState<number>(Number(defaultRhoOld.toFixed(3)));
  const [rhoNew, setRhoNew] = useState<number>(0.5);
  const [volMultiplier, setVolMultiplier] = useState<number>(1.0);
  const [eqVol, setEqVol] = useState<number>(Number(defaultEqVol.toFixed(4)));
  const [bdVol, setBdVol] = useState<number>(Number(defaultBdVol.toFixed(4)));
  const [targetVol, setTargetVol] = useState<number>(0.1);
  const [rpPoolBn, setRpPoolBn] = useState<number>(400);
  const [vcPoolBn, setVcPoolBn] = useState<number>(300);
  const [isDraggingSlider, setIsDraggingSlider] = useState(false);

  const [delResp, setDelResp] = useState<DeleveragingSimulationResponse | null>(null);
  const [delLoading, setDelLoading] = useState(false);
  const [delError, setDelError] = useState<string | null>(null);
  const delDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const executeDeleveraging = useCallback(
    async (params: {
      rho_new: number;
      vol_multiplier: number;
      rp_pool_bn: number;
      vc_pool_bn: number;
      target_vol: number;
      equity_vol: number;
      bond_vol: number;
      rho_old: number;
    }) => {
      setDelLoading(true);
      setDelError(null);
      try {
        const res = await runDeleveragingSimulation(params);
        setDelResp(res);
      } catch (err) {
        setDelError(err instanceof Error ? err.message : String(err));
      } finally {
        setDelLoading(false);
      }
    },
    [],
  );

  // Initial audited run once on mount so the curve and baseline trace_id populate.
  useEffect(() => {
    void executeDeleveraging({
      rho_new: 0.5,
      vol_multiplier: 1.0,
      rp_pool_bn: 400,
      vc_pool_bn: 300,
      target_vol: 0.1,
      equity_vol: Number(defaultEqVol.toFixed(4)),
      bond_vol: Number(defaultBdVol.toFixed(4)),
      rho_old: Number(defaultRhoOld.toFixed(3)),
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const scheduleDeleveraging = useCallback(
    (next: {
      rho_new: number;
      vol_multiplier: number;
      rp_pool_bn: number;
      vc_pool_bn: number;
      target_vol: number;
      equity_vol: number;
      bond_vol: number;
      rho_old: number;
    }) => {
      if (delDebounceRef.current) clearTimeout(delDebounceRef.current);
      delDebounceRef.current = setTimeout(() => {
        void executeDeleveraging(next);
      }, 300);
    },
    [executeDeleveraging],
  );

  const handleApplyGoldenDeleveraging = () => {
    if (delDebounceRef.current) clearTimeout(delDebounceRef.current);
    const params = {
      rho_old: -0.35,
      rho_new: 0.5,
      vol_multiplier: 1.0,
      equity_vol: 0.12,
      bond_vol: 0.055,
      target_vol: 0.1,
      rp_pool_bn: 400,
      vc_pool_bn: 300,
    };
    setRhoOld(params.rho_old);
    setRhoNew(params.rho_new);
    setVolMultiplier(params.vol_multiplier);
    setEqVol(params.equity_vol);
    setBdVol(params.bond_vol);
    setTargetVol(params.target_vol);
    setRpPoolBn(params.rp_pool_bn);
    setVcPoolBn(params.vc_pool_bn);
    void executeDeleveraging(params);
  };

  const handleResetSnapshotBaseline = () => {
    if (delDebounceRef.current) clearTimeout(delDebounceRef.current);
    const params = {
      rho_old: Number(defaultRhoOld.toFixed(3)),
      rho_new: Math.min(0.8, Number((defaultRhoOld + 0.35).toFixed(2))),
      vol_multiplier: 1.0,
      equity_vol: Number(defaultEqVol.toFixed(4)),
      bond_vol: Number(defaultBdVol.toFixed(4)),
      target_vol: 0.1,
      rp_pool_bn: 400,
      vc_pool_bn: 300,
    };
    setRhoOld(params.rho_old);
    setRhoNew(params.rho_new);
    setVolMultiplier(params.vol_multiplier);
    setEqVol(params.equity_vol);
    setBdVol(params.bond_vol);
    setTargetVol(params.target_vol);
    setRpPoolBn(params.rp_pool_bn);
    setVcPoolBn(params.vc_pool_bn);
    void executeDeleveraging(params);
  };

  const livePreview = useMemo(() => {
    if (!delResp || !isDraggingSlider) return null;
    return interpolatePreviewFromCurve(
      delResp.rho_curve,
      rhoNew,
      volMultiplier,
      delResp.result.baseline_inputs.vol_multiplier,
    );
  }, [delResp, isDraggingSlider, rhoNew, volMultiplier]);

  // --- Position Sizing Calculator State ---
  const [equity, setEquity] = useState<number>(100000);
  const [maxRiskPctInput, setMaxRiskPctInput] = useState<number>(2.0);
  const [horizonVolPctInput, setHorizonVolPctInput] = useState<number>(7.6);
  const [kSigma, setKSigma] = useState<number>(1.0);
  const [direction, setDirection] = useState<ThesisDirection>("LONG");
  const [assetKey, setAssetKey] = useState<string>("");
  const [cvTagOverride, setCvTagOverride] = useState<string>("");

  const [posResp, setPosResp] = useState<PositionSizeResponse | null>(null);
  const [posLoading, setPosLoading] = useState(false);
  const [posError, setPosError] = useState<string | null>(null);
  const posDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const executePositionSizing = useCallback(
    async (params: {
      equity: number;
      max_risk_pct: number;
      horizon_vol: number;
      k_sigma: number;
      direction: ThesisDirection;
      asset_key?: string | null;
      cross_validation_tag?: CrossValidationTag | null;
    }) => {
      setPosLoading(true);
      setPosError(null);
      try {
        const res = await runPositionSizeCalculation(params);
        setPosResp(res);
      } catch (err) {
        setPosError(err instanceof Error ? err.message : String(err));
      } finally {
        setPosLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    void executePositionSizing({
      equity: 100000,
      max_risk_pct: 0.02,
      horizon_vol: 0.076,
      k_sigma: 1.0,
      direction: "LONG",
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const schedulePositionSizing = useCallback(
    (next: {
      equity: number;
      maxRiskPct: number;
      horizonVolPct: number;
      kSigma: number;
      direction: ThesisDirection;
      assetKey: string;
      cvTagOverride: string;
    }) => {
      if (posDebounceRef.current) clearTimeout(posDebounceRef.current);
      posDebounceRef.current = setTimeout(() => {
        if (next.equity > 0 && next.maxRiskPct > 0 && next.horizonVolPct > 0 && next.kSigma > 0) {
          void executePositionSizing({
            equity: next.equity,
            max_risk_pct: next.maxRiskPct / 100,
            horizon_vol: next.horizonVolPct / 100,
            k_sigma: next.kSigma,
            direction: next.direction,
            asset_key: next.assetKey || null,
            cross_validation_tag: (next.cvTagOverride || null) as CrossValidationTag | null,
          });
        }
      }, 300);
    },
    [executePositionSizing],
  );

  // --- CFTC TFF 3Y Percentile Bar Chart ---
  const cftcRows = useMemo(
    () => Object.values(positioning.cftc_crowding),
    [positioning.cftc_crowding],
  );

  const cftcOption = useMemo<EChartsCoreOption>(() => {
    return {
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        backgroundColor: "#0F1623",
        borderColor: "#334866",
        textStyle: { color: "#E5EDF8", fontSize: 12 },
      },
      legend: { top: 0, textStyle: { color: "#9FB3CC", fontSize: 10 } },
      grid: { left: 46, right: 16, top: 32, bottom: 28 },
      xAxis: {
        type: "category",
        data: cftcRows.map((r) => r.contract_key),
        axisLabel: { color: "#E5EDF8", fontSize: 10, fontFamily: "monospace" },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 100,
        axisLabel: { color: "#8BA0BC", fontSize: 10, formatter: "{value}%" },
        splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
      },
      series: [
        {
          name: "杠杆基金 3Y 分位",
          type: "bar",
          barMaxWidth: 20,
          data: cftcRows.map((r) => r.lev_money_percentile),
          itemStyle: { color: "#38BDF8" },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: "#F59E0B", type: "dashed", width: 1 },
            data: [{ yAxis: 10 }, { yAxis: 90 }],
          },
        },
        {
          name: "资产管理机构 3Y 分位",
          type: "bar",
          barMaxWidth: 20,
          data: cftcRows.map((r) => r.asset_mgr_percentile),
          itemStyle: { color: "#A78BFA" },
        },
      ],
    };
  }, [cftcRows]);

  const rhoCurveOption = useMemo<EChartsCoreOption>(() => {
    const pts = delResp?.rho_curve ?? [];
    const beforeRho = delResp?.result.baseline_inputs.rho_old ?? rhoOld;
    const beforeLev = delResp
      ? Number((delResp.result.risk_parity.before.gross_leverage * 100).toFixed(1))
      : null;
    const activeLev = livePreview
      ? Number((livePreview.leverage * 100).toFixed(1))
      : delResp
        ? Number((delResp.result.risk_parity.after.gross_leverage * 100).toFixed(1))
        : null;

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
          const p = list[0] as { data?: [number, number] };
          if (!p.data) return "";
          return `ρ = ${p.data[0] > 0 ? "+" : ""}${p.data[0].toFixed(3)}<br/>总杠杆: ${p.data[1].toFixed(1)}%`;
        },
      },
      grid: { left: 52, right: 20, top: 24, bottom: 38 },
      xAxis: {
        type: "value",
        name: "股债相关性 ρ",
        nameLocation: "middle",
        nameGap: 22,
        min: -0.6,
        max: 0.8,
        nameTextStyle: { color: "#8BA0BC", fontSize: 10 },
        axisLabel: {
          color: "#8BA0BC",
          fontSize: 10,
          formatter: (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)}`,
        },
        splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
      },
      yAxis: {
        type: "value",
        name: "总杠杆 %",
        nameTextStyle: { color: "#8BA0BC", fontSize: 10 },
        axisLabel: { color: "#8BA0BC", fontSize: 10, formatter: "{value}%" },
        splitLine: { lineStyle: { color: "#1A2538", type: "dashed" } },
      },
      series: [
        {
          name: "杠杆-相关性曲线",
          type: "line",
          smooth: true,
          showSymbol: false,
          lineStyle: { color: "#38BDF8", width: 2.2 },
          data: pts.map((p) => [p.rho, Number((p.gross_leverage * 100).toFixed(2))]),
        },
        ...(beforeLev !== null
          ? [
              {
                name: "基线状态",
                type: "scatter",
                symbolSize: 11,
                itemStyle: { color: "#10B981", borderColor: "#FFF", borderWidth: 1.5 },
                data: [[beforeRho, beforeLev]],
              },
            ]
          : []),
        ...(activeLev !== null
          ? [
              {
                name: "冲击后",
                type: "scatter",
                symbolSize: 14,
                itemStyle: { color: "#F43F5E", borderColor: "#FFF", borderWidth: 2 },
                data: [[rhoNew, activeLev]],
              },
            ]
          : []),
      ],
    };
  }, [delResp, livePreview, rhoNew, rhoOld]);

  const displayedAfterLev = livePreview
    ? livePreview.leverage
    : delResp?.result.risk_parity.after.gross_leverage ?? null;
  const displayedForcedPct = livePreview
    ? livePreview.forcedPct
    : delResp?.result.risk_parity.forced_deleveraging_pct ?? null;
  const displayedRpSupply = livePreview
    ? livePreview.rpSupplyBn
    : delResp?.result.estimated_systematic_supply_bn.rp_estimated_supply_bn ?? null;

  return (
    <section
      id="simulators"
      className="grid scroll-mt-48 grid-cols-1 gap-4 xl:grid-cols-12"
    >
      {/* Left: CFTC Crowding + Month-End Rebalance */}
      <div className="panel-card flex flex-col gap-3 p-4 sm:p-5 xl:col-span-4">
        <div>
          <h2 className="text-base font-semibold text-white">
            CFTC TFF 拥挤度与月末再平衡
          </h2>
          <p className="mt-0.5 font-mono text-[11px] text-terminal-muted">
            周二统计日映射周五美东 15:30 · 3 年滚动百分位
          </p>
        </div>

        <div className="grid grid-cols-2 gap-2 font-mono tabular-nums">
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">60D 股债相关性</div>
            <div className="mt-1 text-base font-semibold text-white">
              {fmtCorr(positioning.spy_tlt_corr_60d)}
            </div>
            <div className="text-[10px] text-terminal-muted">
              SPY {fmtRatioPct(positioning.spy_realized_vol_60d, 2)} · TLT{" "}
              {fmtRatioPct(positioning.tlt_realized_vol_60d, 2)}
            </div>
          </div>
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">风险平价 / Vol-Ctrl</div>
            <div className="mt-1 text-base font-semibold text-sky-200">
              {fmtRatioPct(positioning.current_risk_parity?.gross_leverage, 1)}
            </div>
            <div className="text-[10px] text-terminal-muted">
              VC: {fmtRatioPct(positioning.vol_control_leverage, 1)}
            </div>
          </div>
        </div>

        <div className="rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-2">
          <EChartBox option={cftcOption} height={220} />
        </div>

        <div className="overflow-x-auto rounded-lg border border-terminal-border/70">
          <table className="w-full text-left font-mono text-[11px] tabular-nums">
            <thead className="bg-terminal-elevated/80 text-[10px] text-terminal-muted">
              <tr>
                <th className="px-2.5 py-1.5">合约</th>
                <th className="px-2.5 py-1.5 text-right">杠杆净仓</th>
                <th className="px-2.5 py-1.5 text-right">周变动</th>
                <th className="px-2.5 py-1.5 text-right">分位</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-terminal-border/50">
              {cftcRows.map((c) => (
                <tr key={c.contract_key}>
                  <td className="px-2.5 py-1.5 text-white">{c.contract_key}</td>
                  <td className="px-2.5 py-1.5 text-right text-slate-200">
                    {fmtInt(c.lev_money_net, true)}
                  </td>
                  <td className="px-2.5 py-1.5 text-right text-slate-300">
                    {fmtInt(c.lev_money_delta_1w, true)}
                  </td>
                  <td className="px-2.5 py-1.5 text-right text-cyan-200">
                    {fmtPct(c.lev_money_percentile, 1)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Month-End Rebalance Card */}
        <div className="rounded-lg border border-terminal-border/80 bg-terminal-bg/70 p-3">
          <div className="flex items-center justify-between text-[11px]">
            <span className="text-terminal-muted">60/40 月末养老金再平衡 (T-8..T-1)</span>
            <span className="rounded bg-terminal-elevated px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
              {positioning.month_end_rebalance?.direction ?? "INACTIVE"}
            </span>
          </div>
          <div className="mt-1 font-mono text-[11px] text-terminal-muted tabular-nums">
            距月末 {positioning.month_end_rebalance?.trading_days_to_month_end ?? "—"} 交易日 ·
            MTD 股债差 {fmtPct(positioning.month_end_rebalance?.spread_mtd_pct, 2, true)}
          </div>
        </div>
      </div>

      {/* Middle: Interactive Deleveraging Stress Simulator */}
      <div className="panel-card flex flex-col gap-3 p-4 sm:p-5 xl:col-span-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <SlidersHorizontal className="h-4 w-4 text-rose-400" />
              交互式去杠杆压力模拟器
            </h2>
            <p className="mt-0.5 text-[11px] text-terminal-muted">
              拖动滑块即时预览（零请求）；松手触发审计测算
            </p>
          </div>
          <div className="flex gap-1.5">
            <button
              type="button"
              onClick={handleApplyGoldenDeleveraging}
              className="rounded border border-amber-500/50 bg-amber-500/15 px-2 py-1 font-mono text-[10px] text-amber-200 hover:bg-amber-500/25"
            >
              黄金基准 (-0.35→+0.50)
            </button>
            <button
              type="button"
              onClick={handleResetSnapshotBaseline}
              className="rounded border border-terminal-border bg-terminal-elevated px-2 py-1 font-mono text-[10px] text-slate-300 hover:text-white"
            >
              快照基线
            </button>
          </div>
        </div>

        {/* Sliders */}
        <div className="space-y-2.5 rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-3 text-xs">
          <div>
            <div className="flex items-center justify-between font-mono">
              <span className="text-terminal-muted">目标股债相关性 ρ_new</span>
              <span className="font-semibold text-rose-200 tabular-nums">
                {fmtCorr(rhoNew)}
              </span>
            </div>
            <input
              type="range"
              aria-label="目标股债相关性"
              min={-0.6}
              max={0.8}
              step={0.01}
              value={rhoNew}
              onPointerDown={() => setIsDraggingSlider(true)}
              onChange={(e) => setRhoNew(Number(e.target.value))}
              onPointerUp={() => {
                setIsDraggingSlider(false);
                void executeDeleveraging({
                  rho_new: rhoNew,
                  vol_multiplier: volMultiplier,
                  rp_pool_bn: rpPoolBn,
                  vc_pool_bn: vcPoolBn,
                  target_vol: targetVol,
                  equity_vol: eqVol,
                  bond_vol: bdVol,
                  rho_old: rhoOld,
                });
              }}
              onKeyUp={() => {
                setIsDraggingSlider(false);
                void executeDeleveraging({
                  rho_new: rhoNew,
                  vol_multiplier: volMultiplier,
                  rp_pool_bn: rpPoolBn,
                  vc_pool_bn: vcPoolBn,
                  target_vol: targetVol,
                  equity_vol: eqVol,
                  bond_vol: bdVol,
                  rho_old: rhoOld,
                });
              }}
              className="mt-1 w-full accent-rose-400"
            />
          </div>

          <div>
            <div className="flex items-center justify-between font-mono">
              <span className="text-terminal-muted">波动率冲击倍数</span>
              <span className="font-semibold text-amber-200 tabular-nums">
                {volMultiplier.toFixed(2)}x
              </span>
            </div>
            <input
              type="range"
              aria-label="波动率冲击倍数"
              min={0.5}
              max={3.0}
              step={0.05}
              value={volMultiplier}
              onPointerDown={() => setIsDraggingSlider(true)}
              onChange={(e) => setVolMultiplier(Number(e.target.value))}
              onPointerUp={() => {
                setIsDraggingSlider(false);
                void executeDeleveraging({
                  rho_new: rhoNew,
                  vol_multiplier: volMultiplier,
                  rp_pool_bn: rpPoolBn,
                  vc_pool_bn: vcPoolBn,
                  target_vol: targetVol,
                  equity_vol: eqVol,
                  bond_vol: bdVol,
                  rho_old: rhoOld,
                });
              }}
              onKeyUp={() => {
                setIsDraggingSlider(false);
                void executeDeleveraging({
                  rho_new: rhoNew,
                  vol_multiplier: volMultiplier,
                  rp_pool_bn: rpPoolBn,
                  vc_pool_bn: vcPoolBn,
                  target_vol: targetVol,
                  equity_vol: eqVol,
                  bond_vol: bdVol,
                  rho_old: rhoOld,
                });
              }}
              className="mt-1 w-full accent-amber-400"
            />
          </div>

          <div className="grid grid-cols-2 gap-2 pt-1 font-mono text-[11px]">
            <label className="block">
              <span className="text-[10px] text-terminal-muted">ρ_old 基线</span>
              <input
                type="number"
                step={0.01}
                min={-0.95}
                max={0.99}
                value={rhoOld}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setRhoOld(val);
                  if (val > -1 && val <= 1) {
                    scheduleDeleveraging({
                      rho_new: rhoNew,
                      vol_multiplier: volMultiplier,
                      rp_pool_bn: rpPoolBn,
                      vc_pool_bn: vcPoolBn,
                      target_vol: targetVol,
                      equity_vol: eqVol,
                      bond_vol: bdVol,
                      rho_old: val,
                    });
                  }
                }}
                className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1 text-slate-100 tabular-nums"
              />
            </label>
            <label className="block">
              <span className="text-[10px] text-terminal-muted">RP / VC 池 ($B)</span>
              <div className="mt-0.5 flex gap-1">
                <input
                  type="number"
                  value={rpPoolBn}
                  onChange={(e) => {
                    const val = Math.max(0, Number(e.target.value));
                    setRpPoolBn(val);
                    scheduleDeleveraging({
                      rho_new: rhoNew,
                      vol_multiplier: volMultiplier,
                      rp_pool_bn: val,
                      vc_pool_bn: vcPoolBn,
                      target_vol: targetVol,
                      equity_vol: eqVol,
                      bond_vol: bdVol,
                      rho_old: rhoOld,
                    });
                  }}
                  className="w-1/2 rounded border border-terminal-border bg-terminal-elevated px-1.5 py-1 text-slate-100 tabular-nums"
                />
                <input
                  type="number"
                  value={vcPoolBn}
                  onChange={(e) => {
                    const val = Math.max(0, Number(e.target.value));
                    setVcPoolBn(val);
                    scheduleDeleveraging({
                      rho_new: rhoNew,
                      vol_multiplier: volMultiplier,
                      rp_pool_bn: rpPoolBn,
                      vc_pool_bn: val,
                      target_vol: targetVol,
                      equity_vol: eqVol,
                      bond_vol: bdVol,
                      rho_old: rhoOld,
                    });
                  }}
                  className="w-1/2 rounded border border-terminal-border bg-terminal-elevated px-1.5 py-1 text-slate-100 tabular-nums"
                />
              </div>
            </label>
          </div>
        </div>

        {/* Simulation Output KPIs */}
        <div className="grid grid-cols-3 gap-2 font-mono tabular-nums">
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">冲击前 → 后总杠杆</div>
            <div className="mt-1 text-xs font-semibold text-white">
              {fmtRatioPct(delResp?.result.risk_parity.before.gross_leverage, 1)} →{" "}
              <span className="text-rose-200">
                {fmtRatioPct(displayedAfterLev, 1)}
              </span>
            </div>
          </div>
          <div className="metric-chip border-rose-500/40 bg-rose-950/25">
            <div className="text-[10px] text-terminal-muted">强制去杠杆比例</div>
            <div className="mt-1 text-lg font-semibold text-rose-200">
              {fmtPct(displayedForcedPct, 1)}
            </div>
          </div>
          <div className="metric-chip">
            <div className="text-[10px] text-terminal-muted">预计机械抛压</div>
            <div className="mt-1 text-xs font-semibold text-amber-200">
              RP {fmtUsdBillions(displayedRpSupply)}
            </div>
            <div className="text-[9px] text-terminal-muted">
              总计{" "}
              {fmtUsdBillions(
                delResp?.result.estimated_systematic_supply_bn
                  .total_estimated_supply_bn,
              )}
            </div>
          </div>
        </div>

        <div className="rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-1.5">
          <EChartBox option={rhoCurveOption} height={195} />
        </div>

        <div className="flex items-center justify-between font-mono text-[10px] text-terminal-muted">
          <span className="truncate">
            {isDraggingSlider
              ? "预览模式（基于曲线插值，松手提交审计）"
              : delResp
                ? `trace_id: ${delResp.trace_id}`
                : "等待计算..."}
          </span>
          {delLoading && <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />}
        </div>
        {delError && <div className="text-xs text-rose-300">{delError}</div>}
      </div>

      {/* Right: Volatility-Scaled Position Sizing Calculator */}
      <div className="panel-card flex flex-col gap-3 p-4 sm:p-5 xl:col-span-4">
        <div className="flex items-start justify-between gap-2">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <Calculator className="h-4 w-4 text-emerald-400" />
              波动率缩放定仓计算器
            </h2>
            <p className="mt-0.5 text-[11px] text-terminal-muted">
              Notional = (Equity × MaxRisk%) / (k · σ_horizon) × 交叉验证系数
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              setEquity(100000);
              setMaxRiskPctInput(2.0);
              setHorizonVolPctInput(7.6);
              setKSigma(1.0);
              setDirection("LONG");
              setAssetKey("");
              setCvTagOverride("");
              void executePositionSizing({
                equity: 100000,
                max_risk_pct: 0.02,
                horizon_vol: 0.076,
                k_sigma: 1.0,
                direction: "LONG",
              });
            }}
            className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-1 font-mono text-[10px] text-emerald-200 hover:bg-emerald-500/25"
          >
            黄金算例
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2.5 rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-3 font-mono text-xs">
          <label className="block">
            <span className="text-[10px] text-terminal-muted">账户净值 (USD)</span>
            <input
              type="number"
              min={1000}
              step={1000}
              value={equity}
              onChange={(e) => {
                const v = Number(e.target.value);
                setEquity(v);
                schedulePositionSizing({
                  equity: v,
                  maxRiskPct: maxRiskPctInput,
                  horizonVolPct: horizonVolPctInput,
                  kSigma,
                  direction,
                  assetKey,
                  cvTagOverride,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100 tabular-nums"
            />
          </label>
          <label className="block">
            <span className="text-[10px] text-terminal-muted">单笔最大风险 (%)</span>
            <input
              type="number"
              min={0.1}
              max={20}
              step={0.1}
              value={maxRiskPctInput}
              onChange={(e) => {
                const v = Number(e.target.value);
                setMaxRiskPctInput(v);
                schedulePositionSizing({
                  equity,
                  maxRiskPct: v,
                  horizonVolPct: horizonVolPctInput,
                  kSigma,
                  direction,
                  assetKey,
                  cvTagOverride,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100 tabular-nums"
            />
          </label>
          <label className="block">
            <span className="text-[10px] text-terminal-muted">周期波动率 σ (%)</span>
            <input
              type="number"
              min={0.1}
              max={200}
              step={0.1}
              value={horizonVolPctInput}
              onChange={(e) => {
                const v = Number(e.target.value);
                setHorizonVolPctInput(v);
                schedulePositionSizing({
                  equity,
                  maxRiskPct: maxRiskPctInput,
                  horizonVolPct: v,
                  kSigma,
                  direction,
                  assetKey,
                  cvTagOverride,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100 tabular-nums"
            />
          </label>
          <label className="block">
            <span className="text-[10px] text-terminal-muted">乘数 k_σ</span>
            <input
              type="number"
              min={0.1}
              max={10}
              step={0.1}
              value={kSigma}
              onChange={(e) => {
                const v = Number(e.target.value);
                setKSigma(v);
                schedulePositionSizing({
                  equity,
                  maxRiskPct: maxRiskPctInput,
                  horizonVolPct: horizonVolPctInput,
                  kSigma: v,
                  direction,
                  assetKey,
                  cvTagOverride,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100 tabular-nums"
            />
          </label>

          <label className="block">
            <span className="text-[10px] text-terminal-muted">方向</span>
            <select
              value={direction}
              onChange={(e) => {
                const v = e.target.value as ThesisDirection;
                setDirection(v);
                schedulePositionSizing({
                  equity,
                  maxRiskPct: maxRiskPctInput,
                  horizonVolPct: horizonVolPctInput,
                  kSigma,
                  direction: v,
                  assetKey,
                  cvTagOverride,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100"
            >
              <option value="LONG">LONG</option>
              <option value="SHORT">SHORT</option>
              <option value="CONVEX_SPREAD">CONVEX_SPREAD</option>
            </select>
          </label>

          <label className="block">
            <span className="text-[10px] text-terminal-muted">联动标的</span>
            <select
              value={assetKey}
              onChange={(e) => {
                const v = e.target.value;
                setAssetKey(v);
                schedulePositionSizing({
                  equity,
                  maxRiskPct: maxRiskPctInput,
                  horizonVolPct: horizonVolPctInput,
                  kSigma,
                  direction,
                  assetKey: v,
                  cvTagOverride,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100"
            >
              <option value="">不联动</option>
              {Object.entries(crossValidationTags).map(([k, tag]) => (
                <option key={k} value={k}>
                  {k} ({tag})
                </option>
              ))}
            </select>
          </label>

          <label className="col-span-2 block">
            <span className="text-[10px] text-terminal-muted">显式覆盖交叉验证标签（可选）</span>
            <select
              value={cvTagOverride}
              onChange={(e) => {
                const v = e.target.value;
                setCvTagOverride(v);
                schedulePositionSizing({
                  equity,
                  maxRiskPct: maxRiskPctInput,
                  horizonVolPct: horizonVolPctInput,
                  kSigma,
                  direction,
                  assetKey,
                  cvTagOverride: v,
                });
              }}
              className="mt-0.5 w-full rounded border border-terminal-border bg-terminal-elevated px-2 py-1.5 text-slate-100"
            >
              {CV_TAG_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {/* Sizing Output Card */}
        <div className="rounded-lg border border-emerald-500/35 bg-emerald-950/20 p-3.5 font-mono tabular-nums">
          <div className="text-[11px] text-emerald-200/80">修正后名义持仓上限</div>
          <div className="mt-1 text-3xl font-bold tracking-tight text-white">
            {fmtUsdNotional(posResp?.result.adjusted_notional_usd)}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-terminal-muted">
            <span>
              基础上限: {fmtUsdNotional(posResp?.result.base_notional_usd)}
            </span>
            <span>
              系数:{" "}
              {posResp ? `${posResp.result.sizing_multiplier.toFixed(2)}x` : "—"}
            </span>
            <span>
              有效波幅: {fmtRatioPct(posResp?.result.effective_vol_band, 2)}
            </span>
          </div>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {posResp?.result.forbid_chasing_highs && (
              <span className="rounded border border-rose-500/50 bg-rose-500/20 px-2 py-0.5 text-[10px] text-rose-200">
                严禁追高
              </span>
            )}
            {posResp?.result.forbid_naked_short && (
              <span className="rounded border border-amber-500/50 bg-amber-500/20 px-2 py-0.5 text-[10px] text-amber-200">
                严禁裸空
              </span>
            )}
            <span className="rounded border border-cyan-500/35 bg-cyan-500/10 px-2 py-0.5 text-[10px] text-cyan-200">
              {posResp?.result.recommended_structure ?? "—"}
            </span>
          </div>
        </div>

        {posResp && posResp.result.hard_constraints.length > 0 && (
          <ul className="space-y-1 rounded-lg border border-terminal-border/80 bg-terminal-bg/60 p-2.5 text-[11px] text-amber-200">
            {posResp.result.hard_constraints.map((c, idx) => (
              <li key={`${c}-${idx}`}>• {c}</li>
            ))}
          </ul>
        )}

        <div className="mt-auto flex items-center justify-between font-mono text-[10px] text-terminal-muted">
          <span className="truncate">
            {posResp ? `trace_id: ${posResp.trace_id}` : "等待计算..."}
          </span>
          {posLoading && <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-400" />}
        </div>
        {posError && <div className="text-xs text-rose-300">{posError}</div>}
      </div>
    </section>
  );
}
