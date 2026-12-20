"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { CriticalityPanel } from "@/components/CriticalityPanel";
import { DebateBriefingPanel } from "@/components/DebateBriefingPanel";
import { KillSwitchPanel } from "@/components/KillSwitchPanel";
import { PlumbingPanel } from "@/components/PlumbingPanel";
import { RatesCreditPanel } from "@/components/RatesCreditPanel";
import { RiskSimulatorWorkbench } from "@/components/RiskSimulatorWorkbench";
import { TopStatusBar } from "@/components/TopStatusBar";
import {
  fetchKillSwitches,
  fetchLatestDebate,
  fetchLatestSnapshot,
  fetchSnapshotById,
  fetchSnapshots,
} from "@/lib/api";
import type {
  DataFreshnessWarning,
  DebateBriefingResponse,
  FactsPayload,
  KillSwitchesResponse,
  SnapshotSummaryItem,
} from "@/lib/types";

export default function MacroCockpitPage() {
  const [snapshot, setSnapshot] = useState<FactsPayload | null>(null);
  const [warnings, setWarnings] = useState<DataFreshnessWarning[]>([]);
  const [snapshotsList, setSnapshotsList] = useState<SnapshotSummaryItem[]>([]);
  const [selectedSnapshotId, setSelectedSnapshotId] = useState<string>("");
  const [killSwitches, setKillSwitches] = useState<KillSwitchesResponse | null>(null);
  const [debate, setDebate] = useState<DebateBriefingResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async (isRefresh = false) => {
    if (isRefresh) setRefreshing(true);
    else setLoading(true);
    setError(null);
    try {
      const [latestEnv, listResp, ksResp, debateResp] = await Promise.all([
        fetchLatestSnapshot(),
        fetchSnapshots(30),
        fetchKillSwitches(),
        fetchLatestDebate("mock"),
      ]);
      setSnapshotsList(listResp.snapshots);
      setWarnings(latestEnv.data_freshness_warnings);
      setSnapshot(latestEnv.snapshot);
      setSelectedSnapshotId(latestEnv.snapshot_id ?? "");
      setKillSwitches(ksResp);
      setDebate(debateResp);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadAll(false);
  }, [loadAll]);

  const handleSelectSnapshot = useCallback(async (snapshotId: string) => {
    if (!snapshotId) return;
    setRefreshing(true);
    setError(null);
    try {
      const [snapEnv, debateResp] = await Promise.all([
        fetchSnapshotById(snapshotId),
        fetchLatestDebate("mock", snapshotId),
      ]);
      setSnapshot(snapEnv.snapshot);
      setWarnings(snapEnv.data_freshness_warnings);
      setSelectedSnapshotId(snapshotId);
      setDebate(debateResp);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setRefreshing(false);
    }
  }, []);

  if (loading) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-3 bg-terminal-bg text-slate-200">
        <Loader2 className="h-7 w-7 animate-spin text-cyan-400" />
        <p className="font-mono text-xs text-terminal-muted">
          正在读取 MacroFlow Copilot 只读快照...
        </p>
      </div>
    );
  }

  if (error || !snapshot) {
    return (
      <div className="mx-auto flex min-h-screen max-w-2xl flex-col items-center justify-center gap-4 px-6 text-center">
        <AlertTriangle className="h-9 w-9 text-amber-400" />
        <h1 className="text-lg font-semibold text-white">
          无法加载宏观快照（只读模式，不触发隐式构建）
        </h1>
        <p className="font-mono text-xs text-terminal-muted">
          {error ?? "DuckDB facts_snapshots 表中暂无快照记录。"}
        </p>
        <button
          type="button"
          onClick={() => void loadAll(false)}
          className="rounded-lg border border-cyan-500/50 bg-cyan-500/15 px-4 py-2 text-xs font-medium text-cyan-100 hover:bg-cyan-500/25"
        >
          重试连接 FastAPI
        </button>
      </div>
    );
  }

  const cvDecisions = snapshot.risk_controls?.cross_validation_decisions ?? {};

  return (
    <div className="min-h-screen bg-terminal-bg pb-12">
      <TopStatusBar
        snapshot={snapshot}
        snapshotsList={snapshotsList}
        selectedSnapshotId={selectedSnapshotId}
        onSelectSnapshot={(id) => void handleSelectSnapshot(id)}
        onRefresh={() => void loadAll(true)}
        refreshing={refreshing}
        warnings={warnings}
      />

      <main className="mx-auto flex max-w-[1600px] flex-col gap-4 px-4 pt-4 sm:px-6">
        <PlumbingPanel plumbing={snapshot.liquidity_plumbing} />

        <RatesCreditPanel
          ratesCredit={snapshot.rates_credit}
          fxOffshore={snapshot.fx_offshore}
        />

        <CriticalityPanel
          criticality={snapshot.criticality}
          crossValidationTags={snapshot.cross_validation_tags}
          crossValidationDecisions={cvDecisions}
        />

        <RiskSimulatorWorkbench
          positioning={snapshot.positioning_flows}
          crossValidationTags={snapshot.cross_validation_tags}
        />

        <KillSwitchPanel data={killSwitches} />

        <DebateBriefingPanel
          key={snapshot.snapshot_id}
          initialBriefing={debate}
          snapshotId={snapshot.snapshot_id}
        />

        <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-terminal-border/70 pt-4 font-mono text-[10px] text-terminal-muted">
          <span>
            MacroFlow Copilot v2.0-mvp · 严格只读 · 零技术分析 · 强制人工风控闸门
          </span>
          <span>
            Snapshot: {snapshot.snapshot_id} · HMM Source: {snapshot.regime.source}
          </span>
        </footer>
      </main>
    </div>
  );
}
