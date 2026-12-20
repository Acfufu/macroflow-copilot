"use client";

import { useState } from "react";
import {
  FileText,
  Loader2,
  Scale,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { runDebateBriefing } from "@/lib/api";
import type { DebateBriefingResponse, DebateProvider } from "@/lib/types";

interface DebateBriefingPanelProps {
  initialBriefing: DebateBriefingResponse | null;
  snapshotId: string;
}

export function DebateBriefingPanel({
  initialBriefing,
  snapshotId,
}: DebateBriefingPanelProps) {
  const [provider, setProvider] = useState<DebateProvider>("mock");
  const [briefing, setBriefing] = useState<DebateBriefingResponse | null>(
    initialBriefing,
  );
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"cards" | "markdown">("cards");

  async function handleRunDebate() {
    setLoading(true);
    setError(null);
    try {
      const res = await runDebateBriefing(provider, snapshotId);
      setBriefing(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  const report = briefing?.report ?? null;
  const auditPassed = report?.consistency_audit.passed ?? false;

  return (
    <section id="debate" className="panel-card scroll-mt-48 p-4 sm:p-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold text-white">
            <Scale className="h-4 w-4 text-cyan-400" />
            多空对抗辩论简报（确定性防幻觉门控）
          </h2>
          <p className="mt-0.5 font-mono text-[11px] text-terminal-muted">
            HUMAN-IN-THE-LOOP ADVISORY ONLY · strict_block=True 服务端硬锁 · 无自动下单
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg border border-terminal-border bg-terminal-bg p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setViewMode("cards")}
              className={`rounded px-2.5 py-1 ${
                viewMode === "cards"
                  ? "bg-cyan-500/20 text-cyan-200"
                  : "text-terminal-muted hover:text-white"
              }`}
            >
              三栏视图
            </button>
            <button
              type="button"
              onClick={() => setViewMode("markdown")}
              className={`inline-flex items-center gap-1 rounded px-2.5 py-1 ${
                viewMode === "markdown"
                  ? "bg-cyan-500/20 text-cyan-200"
                  : "text-terminal-muted hover:text-white"
              }`}
            >
              <FileText className="h-3 w-3" />
              Markdown
            </button>
          </div>

          <select
            aria-label="选择辩论模型提供方"
            value={provider}
            onChange={(e) => setProvider(e.target.value as DebateProvider)}
            className="rounded-lg border border-terminal-border bg-terminal-elevated px-2.5 py-1.5 font-mono text-xs text-slate-200"
          >
            <option value="mock">mock (离线确定性默认)</option>
            <option value="gemini">gemini (需本地 API Key)</option>
            <option value="openai_compat">openai_compat (需本地 API Key)</option>
          </select>

          <button
            type="button"
            onClick={() => void handleRunDebate()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/50 bg-cyan-500/15 px-3 py-1.5 text-xs font-medium text-cyan-100 transition hover:bg-cyan-500/25 disabled:opacity-50"
          >
            {loading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" />
            )}
            生成/刷新宏观辩论简报
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-3 rounded-lg border border-rose-500/50 bg-rose-950/35 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Consistency Gate Banner */}
      {report && (
        <div
          className={`mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 font-mono text-[11px] ${
            auditPassed
              ? "border-emerald-500/45 bg-emerald-950/25 text-emerald-200"
              : "border-rose-500/60 bg-rose-950/40 text-rose-200"
          }`}
        >
          <div className="flex items-center gap-2">
            {auditPassed ? (
              <ShieldCheck className="h-4 w-4 shrink-0" />
            ) : (
              <ShieldAlert className="h-4 w-4 shrink-0" />
            )}
            <span className="font-semibold">{report.status}</span>
            <span>
              核验引用 {report.consistency_audit.checked_citations_count} 条
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[10px] opacity-90">
            <span>provider: {briefing?.provider}</span>
            <span>cached: {String(briefing?.cached)}</span>
            <span className="truncate">
              sha256: {report.facts_sha256.slice(0, 16)}…
            </span>
          </div>
        </div>
      )}

      {!report && !loading && (
        <div className="mt-3 rounded-lg border border-terminal-border/80 bg-terminal-bg/60 px-4 py-6 text-center text-xs text-terminal-muted">
          点击右上角“生成/刷新宏观辩论简报”运行 3 节点对抗辩论（默认 mock 离线安全模式）。
        </div>
      )}

      {/* Blocked State: NEVER display judge_verdict */}
      {report && !auditPassed && (
        <div className="mt-3 rounded-lg border border-rose-500/50 bg-rose-950/30 p-3.5">
          <div className="text-xs font-semibold text-rose-200">
            防幻觉硬门控已拦截裁判结论（violations: {report.consistency_audit.violations.length}）
          </div>
          <ul className="mt-2 space-y-1 font-mono text-[11px] text-rose-100">
            {report.consistency_audit.violations.map((v, i) => (
              <li key={`${v.code}-${i}`}>
                [{v.code}] {v.node}.{v.field}: {v.detail}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Markdown Mode */}
      {report && auditPassed && viewMode === "markdown" && (
        <pre className="mt-3 max-h-[520px] overflow-auto rounded-lg border border-terminal-border bg-terminal-bg p-4 font-mono text-xs leading-relaxed text-slate-200">
          {briefing?.markdown ?? ""}
        </pre>
      )}

      {/* 3-Column Adversarial Cards */}
      {report && auditPassed && viewMode === "cards" && (
        <div className="mt-3 grid grid-cols-1 gap-3 xl:grid-cols-3">
          {/* Bull Liquidity Analyst */}
          <div className="rounded-lg border border-emerald-500/30 bg-terminal-bg/70 p-3.5">
            <div className="text-[11px] font-mono uppercase tracking-wider text-emerald-300">
              1. 多头流动性分析师 (Bull)
            </div>
            <p className="mt-2 text-xs leading-relaxed text-slate-100">
              {report.bull_argument.thesis_summary}
            </p>
            <div className="mt-2 rounded bg-emerald-950/30 p-2 text-[11px] text-emerald-100">
              <span className="font-mono text-[10px] text-emerald-300">临界态视角：</span>
              {report.bull_argument.criticality_assessment}
            </div>
            <ul className="mt-2 space-y-1 text-[11px] text-terminal-muted">
              {report.bull_argument.key_points.map((pt, i) => (
                <li key={`bull-${i}`}>• {pt}</li>
              ))}
            </ul>
            <details className="mt-2.5 border-t border-terminal-border/60 pt-2">
              <summary className="cursor-pointer font-mono text-[10px] text-terminal-muted hover:text-slate-200">
                可审计引用 ({report.bull_argument.citations.length})
              </summary>
              <ul className="mt-1 space-y-0.5 font-mono text-[10px] text-slate-300">
                {report.bull_argument.citations.map((c, i) => (
                  <li key={`bc-${i}`}>
                    {c.metric_key} = {String(c.cited_value)} {c.unit ?? ""}
                  </li>
                ))}
              </ul>
            </details>
          </div>

          {/* Bear Balance-Sheet Auditor */}
          <div className="rounded-lg border border-rose-500/30 bg-terminal-bg/70 p-3.5">
            <div className="text-[11px] font-mono uppercase tracking-wider text-rose-300">
              2. 空头资产负债表审计员 (Bear)
            </div>
            <p className="mt-2 text-xs leading-relaxed text-slate-100">
              {report.bear_argument.thesis_summary}
            </p>
            <div className="mt-2 rounded bg-rose-950/30 p-2 text-[11px] text-rose-100">
              <span className="font-mono text-[10px] text-rose-300">临界态视角：</span>
              {report.bear_argument.criticality_assessment}
            </div>
            <ul className="mt-2 space-y-1 text-[11px] text-terminal-muted">
              {report.bear_argument.key_points.map((pt, i) => (
                <li key={`bear-${i}`}>• {pt}</li>
              ))}
              {report.bear_argument.rebuttal_points.map((rb, i) => (
                <li key={`reb-${i}`} className="text-amber-200/90">
                  ↳ 反驳: {rb}
                </li>
              ))}
            </ul>
            <details className="mt-2.5 border-t border-terminal-border/60 pt-2">
              <summary className="cursor-pointer font-mono text-[10px] text-terminal-muted hover:text-slate-200">
                可审计引用 ({report.bear_argument.citations.length})
              </summary>
              <ul className="mt-1 space-y-0.5 font-mono text-[10px] text-slate-300">
                {report.bear_argument.citations.map((c, i) => (
                  <li key={`rc-${i}`}>
                    {c.metric_key} = {String(c.cited_value)} {c.unit ?? ""}
                  </li>
                ))}
              </ul>
            </details>
          </div>

          {/* Risk Judge Synthesis */}
          <div className="rounded-lg border border-cyan-500/35 bg-terminal-bg/70 p-3.5">
            <div className="text-[11px] font-mono uppercase tracking-wider text-cyan-300">
              3. 独立风控裁判 (Risk Judge)
            </div>
            {report.judge_verdict && (
              <>
                <p className="mt-2 text-xs leading-relaxed text-slate-100">
                  {report.judge_verdict.executive_summary}
                </p>
                <div className="mt-2.5 text-[10px] font-mono uppercase text-cyan-200">
                  凸性结构建议（仅建议，人工审批）
                </div>
                <ul className="mt-1 space-y-1.5">
                  {report.judge_verdict.convex_expression_recommendations.map(
                    (idea, i) => (
                      <li
                        key={`idea-${i}`}
                        className="rounded border border-terminal-border/80 bg-terminal-elevated/70 p-2 text-[11px]"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-1 font-mono text-[10px]">
                          <span className="font-semibold text-white">
                            {idea.asset_or_theme}
                          </span>
                          <span className="text-cyan-200">
                            {idea.structure_type}
                          </span>
                        </div>
                        <div className="mt-1 text-terminal-muted">{idea.rationale}</div>
                        <div className="mt-0.5 text-[10px] text-amber-200">
                          护栏: {idea.sizing_guardrail}
                        </div>
                      </li>
                    ),
                  )}
                </ul>

                <div className="mt-2.5 text-[10px] font-mono uppercase text-amber-200">
                  本周核心观察红线
                </div>
                <ul className="mt-1 space-y-1 font-mono text-[10px] text-slate-200">
                  {report.judge_verdict.weekly_watch_redlines.map((rl, i) => (
                    <li key={`rl-${i}`} className="rounded bg-terminal-elevated/50 px-2 py-1">
                      <span className="text-cyan-200">{rl.metric_key}</span>{" "}
                      ({String(rl.current_value ?? "—")}): {rl.trigger_condition}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
