"use client";

import { Lock, ShieldAlert, ShieldCheck } from "lucide-react";
import type { KillSwitchesResponse } from "@/lib/types";

interface KillSwitchPanelProps {
  data: KillSwitchesResponse | null;
}

export function KillSwitchPanel({ data }: KillSwitchPanelProps) {
  const cvDecisions = data ? Object.values(data.cross_validation_decisions) : [];

  return (
    <section id="kill-switches" className="panel-card scroll-mt-48 p-4 sm:p-5">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold text-white">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            四层宏观证伪熔断审计（替代传统价格止损）
          </h2>
          <p className="mt-0.5 font-mono text-[11px] text-terminal-muted">
            硬锁只读审计（mutate_status=False）· 严禁自动修改 macro_theses 或触发平仓
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 font-mono text-[10px]">
          <span className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-emerald-200">
            <Lock className="h-3 w-3" />
            mutate_status = false
          </span>
          {data?.trace_id && (
            <span className="rounded border border-terminal-border bg-terminal-elevated px-2 py-0.5 text-terminal-muted">
              trace_id: {data.trace_id}
            </span>
          )}
        </div>
      </div>

      {/* Four-Layer Live Ruleboard */}
      <div className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
        {(data?.layer_contexts ?? []).map((ctx, idx) => (
          <div
            key={ctx.layer}
            className={`rounded-lg border p-3 ${
              ctx.live_signal_active
                ? "border-amber-500/50 bg-amber-950/25"
                : "border-terminal-border/80 bg-terminal-bg/60"
            }`}
          >
            <div className="flex items-center justify-between text-[10px] font-mono">
              <span className="text-terminal-muted">LAYER {idx + 1}</span>
              <span
                className={`rounded px-1.5 py-0.5 ${
                  ctx.live_signal_active
                    ? "bg-amber-500/20 text-amber-200"
                    : "bg-slate-700/40 text-slate-300"
                }`}
              >
                {ctx.live_signal_active ? "信号活跃" : "未触发"}
              </span>
            </div>
            <div className="mt-1 text-xs font-semibold text-white">{ctx.title}</div>
            <div className="mt-1 text-[11px] leading-relaxed text-terminal-muted">
              {ctx.description}
            </div>
            <div className="mt-2 rounded bg-terminal-elevated/80 px-2 py-1 font-mono text-[10px] text-slate-200 tabular-nums">
              {ctx.current_metric_summary}
            </div>
          </div>
        ))}
      </div>

      {/* Active Theses Read-Only Table */}
      <div className="mt-3 overflow-x-auto rounded-lg border border-terminal-border/80">
        <div className="flex items-center justify-between border-b border-terminal-border/70 bg-terminal-elevated/70 px-3 py-2 text-xs">
          <span className="font-medium text-slate-200">
            活跃宏观仓位证伪核验（macro_theses）
          </span>
          <span className="font-mono text-[11px] text-terminal-muted">
            当前活跃: {data?.active_thesis_evaluations.length ?? 0} 条
          </span>
        </div>
        {!data || data.active_thesis_evaluations.length === 0 ? (
          <div className="flex items-center justify-center gap-2 px-4 py-6 text-xs text-terminal-muted">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            当前 DuckDB 中暂无 ACTIVE 宏观头寸；四层证伪规则实时就绪，无任何状态被修改。
          </div>
        ) : (
          <table className="w-full text-left font-mono text-xs tabular-nums">
            <thead className="bg-terminal-bg text-[10px] text-terminal-muted">
              <tr>
                <th className="px-3 py-2">Thesis ID</th>
                <th className="px-3 py-2">标的 / 方向</th>
                <th className="px-3 py-2">当前状态</th>
                <th className="px-3 py-2">触发层级</th>
                <th className="px-3 py-2">建议动作</th>
                <th className="px-3 py-2 text-right">库状态变更</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-terminal-border/50">
              {data.active_thesis_evaluations.map((ev) => (
                <tr key={ev.thesis_id}>
                  <td className="px-3 py-2 text-white">{ev.thesis_id}</td>
                  <td className="px-3 py-2 text-slate-200">
                    {ev.instrument} · {ev.direction}
                  </td>
                  <td className="px-3 py-2 text-slate-200">{ev.current_status}</td>
                  <td className="px-3 py-2 text-amber-200">
                    {ev.triggered_layers.length > 0
                      ? ev.triggered_layers.join(", ")
                      : "无"}
                  </td>
                  <td className="px-3 py-2 text-cyan-200">{ev.recommended_status}</td>
                  <td className="px-3 py-2 text-right text-emerald-300">
                    {ev.status_mutated ? "ERROR" : "FALSE (只读)"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Cross-Validation Guardrail Decisions */}
      {cvDecisions.length > 0 && (
        <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4">
          {cvDecisions.map((dec) => (
            <div
              key={dec.asset_key}
              className="rounded-lg border border-terminal-border/70 bg-terminal-bg/60 p-2.5 font-mono text-[11px]"
            >
              <div className="flex items-center justify-between">
                <span className="font-semibold text-white">{dec.asset_key}</span>
                <span className="text-[10px] text-cyan-200">
                  Cap {dec.linear_long_cap_multiplier.toFixed(1)}x
                </span>
              </div>
              <div className="mt-1 text-[10px] text-amber-200">{dec.tag}</div>
              <div className="mt-1 font-sans text-[11px] text-terminal-muted">
                {dec.action_summary}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
