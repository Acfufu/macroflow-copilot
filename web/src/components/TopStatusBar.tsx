"use client";

import {
  Activity,
  AlertTriangle,
  Gauge,
  RefreshCw,
  ShieldCheck,
  Waves,
} from "lucide-react";
import { fmtBasisBps, fmtBps, fmtRatioPct, fmtUtcShort } from "@/lib/format";
import type {
  DataFreshnessWarning,
  FactsPayload,
  PlumbingStatus,
  RegimeState,
  SnapshotSummaryItem,
} from "@/lib/types";

interface TopStatusBarProps {
  snapshot: FactsPayload;
  snapshotsList: SnapshotSummaryItem[];
  selectedSnapshotId: string;
  onSelectSnapshot: (snapshotId: string) => void;
  onRefresh: () => void;
  refreshing: boolean;
  warnings: DataFreshnessWarning[];
}

function plumbingBadgeClass(status: PlumbingStatus): string {
  if (status === "GREEN") {
    return "border-emerald-500/50 bg-emerald-500/15 text-emerald-300";
  }
  if (status === "AMBER") {
    return "border-amber-500/50 bg-amber-500/15 text-amber-300";
  }
  return "border-rose-500/60 bg-rose-500/20 text-rose-200";
}

function plumbingDotClass(status: PlumbingStatus): string {
  if (status === "GREEN") return "bg-emerald-400 shadow-emerald-400/60";
  if (status === "AMBER") return "bg-amber-400 shadow-amber-400/60";
  return "bg-rose-400 shadow-rose-400/70";
}

function regimeBadgeClass(state: RegimeState): string {
  if (state === "CALM") {
    return "border-sky-500/50 bg-sky-500/15 text-sky-200";
  }
  if (state === "FRICTION") {
    return "border-amber-500/50 bg-amber-500/15 text-amber-200";
  }
  return "border-rose-500/60 bg-rose-500/20 text-rose-200";
}

function warningClass(severity: DataFreshnessWarning["severity"]): string {
  if (severity === "DEGRADED") {
    return "border-rose-500/40 bg-rose-950/50 text-rose-200";
  }
  if (severity === "WARNING") {
    return "border-amber-500/40 bg-amber-950/40 text-amber-200";
  }
  return "border-sky-500/30 bg-sky-950/40 text-sky-200";
}

const NAV_ITEMS = [
  { href: "#plumbing", label: "管道与净流动性" },
  { href: "#rates-credit", label: "曲线四象限与基差" },
  { href: "#criticality", label: "临界态矩阵" },
  { href: "#simulators", label: "去杠杆与定仓" },
  { href: "#kill-switches", label: "四层证伪熔断" },
  { href: "#debate", label: "多空辩论简报" },
];

export function TopStatusBar({
  snapshot,
  snapshotsList,
  selectedSnapshotId,
  onSelectSnapshot,
  onRefresh,
  refreshing,
  warnings,
}: TopStatusBarProps) {
  const calmProb = snapshot.regime.regime_probs.calm ?? 0;
  const frictionProb = snapshot.regime.regime_probs.friction ?? 0;
  const delProb = snapshot.regime.regime_probs.deleveraging ?? 0;

  const assetDetails = Object.values(snapshot.criticality.assets);
  const deanchorDetails = Object.values(snapshot.criticality.macro_deanchor);
  const explosiveAssets = assetDetails.filter(
    (d) => d.bsadf_regime === "EXPLOSIVE_95" || d.bsadf_regime === "EXPLOSIVE_99",
  );
  const lpplsAlertAssets = assetDetails.filter(
    (d) => d.lppls_alert_confirmed || d.lppls_neg_alert_confirmed,
  );
  const deanchorAlert = deanchorDetails.some(
    (d) => d.bsadf_regime === "EXPLOSIVE_95" || d.bsadf_regime === "EXPLOSIVE_99",
  );

  const ratesLampStatus: PlumbingStatus =
    snapshot.rates_credit.credit_divergence_flag ||
    snapshot.fx_offshore.triple_selloff.active
      ? "AMBER"
      : "GREEN";
  const critLampStatus: PlumbingStatus =
    explosiveAssets.length > 0 && lpplsAlertAssets.length > 0
      ? "RED"
      : explosiveAssets.length > 0 || lpplsAlertAssets.length > 0 || deanchorAlert
        ? "AMBER"
        : "GREEN";

  return (
    <header className="z-30 border-b border-terminal-border bg-terminal-bg/95 backdrop-blur-md lg:sticky lg:top-0">
      <div className="mx-auto max-w-[1600px] px-4 py-3 sm:px-6">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-cyan-500/40 bg-cyan-500/10 text-cyan-300">
                <Activity className="h-4 w-4" />
              </div>
              <div>
                <h1 className="text-base font-semibold tracking-tight text-white sm:text-lg">
                  MacroFlow Copilot
                </h1>
                <p className="text-[11px] text-terminal-muted">
                  无技术分析 · 宏观与机构流指挥舱
                </p>
              </div>
            </div>

            <span className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/35 bg-cyan-500/10 px-2.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wider text-cyan-200">
              <ShieldCheck className="h-3 w-3" />
              READ-ONLY ADVISORY · ZERO TA · ZERO EXECUTION
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="选择历史快照"
              value={selectedSnapshotId}
              onChange={(e) => onSelectSnapshot(e.target.value)}
              className="rounded-lg border border-terminal-border bg-terminal-elevated px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
            >
              {snapshotsList.length === 0 ? (
                <option value={snapshot.snapshot_id}>{snapshot.snapshot_id}</option>
              ) : (
                snapshotsList.map((s) => (
                  <option key={s.snapshot_id} value={s.snapshot_id}>
                    {s.snapshot_id} ({s.regime_state}/{s.plumbing_status})
                  </option>
                ))
              )}
            </select>

            <button
              type="button"
              onClick={onRefresh}
              disabled={refreshing}
              className="inline-flex items-center gap-1.5 rounded-lg border border-terminal-border bg-terminal-elevated px-3 py-1.5 text-xs font-medium text-slate-100 transition hover:border-cyan-500/60 hover:text-cyan-200 disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`}
              />
              刷新快照
            </button>

            <div className="rounded-lg border border-terminal-border/70 bg-terminal-surface px-2.5 py-1 font-mono text-[11px] text-terminal-muted tabular-nums">
              AS-OF {fmtUtcShort(snapshot.as_of_timestamp)}
            </div>
          </div>
        </div>

        <nav className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-terminal-border/60 pt-2">
          {NAV_ITEMS.map((item) => (
            <a
              key={item.href}
              href={item.href}
              className="rounded-md px-2.5 py-1 text-xs text-terminal-muted transition hover:bg-terminal-elevated hover:text-slate-100"
            >
              {item.label}
            </a>
          ))}
        </nav>

        {/* Four Status Lamps */}
        <div className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
          {/* Lamp 1: Plumbing */}
          <div className={`rounded-lg border p-2.5 ${plumbingBadgeClass(snapshot.plumbing_status)}`}>
            <div className="flex items-center justify-between text-[11px] uppercase tracking-wider opacity-85">
              <span className="flex items-center gap-1.5">
                <span
                  className={`h-2.5 w-2.5 rounded-full shadow-sm ${plumbingDotClass(snapshot.plumbing_status)}`}
                />
                1. 货币市场管道灯
              </span>
              <span className="font-mono font-semibold">
                {snapshot.plumbing_status}
              </span>
            </div>
            <div className="mt-1.5 flex items-baseline justify-between gap-2 font-mono text-xs tabular-nums">
              <span>
                SOFR-IORB:{" "}
                {fmtBps(snapshot.liquidity_plumbing.sofr_iorb_spread_bps, 2, true)}
              </span>
              <span>Repo: {snapshot.liquidity_plumbing.repo_dispersion_regime}</span>
            </div>
          </div>

          {/* Lamp 2: HMM 3-State Regime */}
          <div className={`rounded-lg border p-2.5 ${regimeBadgeClass(snapshot.regime.regime_state)}`}>
            <div className="flex items-center justify-between text-[11px] uppercase tracking-wider opacity-85">
              <span className="flex items-center gap-1.5">
                <Gauge className="h-3.5 w-3.5" />
                2. HMM 三状态体制
              </span>
              <span className="font-mono font-semibold">
                {snapshot.regime.regime_state}
              </span>
            </div>
            <div className="mt-1.5 flex h-1.5 w-full overflow-hidden rounded-full bg-black/40">
              <div
                style={{ width: `${Math.max(0, calmProb * 100)}%` }}
                className="bg-sky-400"
                title={`CALM ${fmtRatioPct(calmProb, 1)}`}
              />
              <div
                style={{ width: `${Math.max(0, frictionProb * 100)}%` }}
                className="bg-amber-400"
                title={`FRICTION ${fmtRatioPct(frictionProb, 1)}`}
              />
              <div
                style={{ width: `${Math.max(0, delProb * 100)}%` }}
                className="bg-rose-400"
                title={`DELEVERAGING ${fmtRatioPct(delProb, 1)}`}
              />
            </div>
            <div className="mt-1 flex items-center justify-between font-mono text-[10px] tabular-nums opacity-90">
              <span>
                C {fmtRatioPct(calmProb, 1)} / F {fmtRatioPct(frictionProb, 1)} / D{" "}
                {fmtRatioPct(delProb, 1)}
              </span>
              <span>
                {snapshot.regime.escalate_confirm_days}D↑ /{" "}
                {snapshot.regime.deescalate_confirm_days}D↓
              </span>
            </div>
          </div>

          {/* Lamp 3: Rates / Credit / FX */}
          <div className={`rounded-lg border p-2.5 ${plumbingBadgeClass(ratesLampStatus)}`}>
            <div className="flex items-center justify-between text-[11px] uppercase tracking-wider opacity-85">
              <span className="flex items-center gap-1.5">
                <span
                  className={`h-2.5 w-2.5 rounded-full shadow-sm ${plumbingDotClass(ratesLampStatus)}`}
                />
                3. 利率 / 信用 / 离岸基差
              </span>
              <span className="font-mono font-semibold">
                {snapshot.rates_credit.quadrant_5d.quadrant}
              </span>
            </div>
            <div className="mt-1.5 flex items-baseline justify-between gap-2 font-mono text-xs tabular-nums">
              <span>
                EUR/USD 基差: {fmtBasisBps(snapshot.fx_offshore.basis?.basis_bps)}
              </span>
              <span>
                信用背离:{" "}
                {snapshot.rates_credit.credit_divergence_flag ? "触发" : "未触发"}
              </span>
            </div>
          </div>

          {/* Lamp 4: Criticality 4+1 */}
          <div className={`rounded-lg border p-2.5 ${plumbingBadgeClass(critLampStatus)}`}>
            <div className="flex items-center justify-between text-[11px] uppercase tracking-wider opacity-85">
              <span className="flex items-center gap-1.5">
                <Waves className="h-3.5 w-3.5" />
                4. 双轨临界态 (4+1)
              </span>
              <span className="font-mono font-semibold">
                BSADF {explosiveAssets.length}/4
              </span>
            </div>
            <div className="mt-1.5 flex items-baseline justify-between gap-2 font-mono text-xs tabular-nums">
              <span>LPPLS 确认: {lpplsAlertAssets.length}/4</span>
              <span>宏观脱锚轨: {deanchorAlert ? "警报" : "正常"}</span>
            </div>
          </div>
        </div>

        {/* Data Freshness Warning Strip */}
        {warnings.length > 0 && (
          <div className="mt-2.5 space-y-1.5">
            {warnings.map((w, idx) => (
              <div
                key={`${w.code}-${w.series_id ?? "global"}-${idx}`}
                className={`flex flex-wrap items-center gap-2 rounded-md border px-2.5 py-1.5 text-[11px] ${warningClass(w.severity)}`}
              >
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                <span className="font-mono font-semibold">[{w.severity}]</span>
                <span className="font-mono opacity-90">{w.code}</span>
                {w.series_id && (
                  <span className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-[10px]">
                    {w.series_id}
                  </span>
                )}
                <span className="opacity-95">{w.message}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </header>
  );
}
