import type {
  CriticalityHistoryResponse,
  CrossValidationTag,
  DebateBriefingResponse,
  DebateProvider,
  DeleveragingSimulationResponse,
  KillSwitchesResponse,
  PositionSizeResponse,
  SnapshotEnvelopeResponse,
  SnapshotListResponse,
  ThesisDirection,
} from "./types";

const API_BASE = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000"
).replace(/\/$/, "");

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // Ignore JSON decode error and surface HTTP status text.
    }
    throw new Error(`API ${path} failed: ${detail}`);
  }
  return (await res.json()) as T;
}

export function fetchLatestSnapshot(): Promise<SnapshotEnvelopeResponse> {
  return requestJson<SnapshotEnvelopeResponse>("/api/v1/snapshot/latest");
}

export function fetchSnapshots(limit = 30): Promise<SnapshotListResponse> {
  return requestJson<SnapshotListResponse>(`/api/v1/snapshots?limit=${limit}`);
}

export function fetchSnapshotById(
  snapshotId: string,
): Promise<SnapshotEnvelopeResponse> {
  return requestJson<SnapshotEnvelopeResponse>(
    `/api/v1/snapshots/${encodeURIComponent(snapshotId)}`,
  );
}

export function fetchCriticalityHistory(
  assetKey: string,
  limit = 90,
): Promise<CriticalityHistoryResponse> {
  return requestJson<CriticalityHistoryResponse>(
    `/api/v1/criticality/${encodeURIComponent(assetKey)}/history?limit=${limit}`,
  );
}

export function fetchKillSwitches(): Promise<KillSwitchesResponse> {
  return requestJson<KillSwitchesResponse>("/api/v1/risk/kill-switches");
}

export interface DeleveragingRequestBody {
  rho_new: number;
  vol_multiplier: number;
  rp_pool_bn: number;
  vc_pool_bn: number;
  target_vol: number;
  equity_vol?: number | null;
  bond_vol?: number | null;
  rho_old?: number | null;
}

export function runDeleveragingSimulation(
  body: DeleveragingRequestBody,
): Promise<DeleveragingSimulationResponse> {
  return requestJson<DeleveragingSimulationResponse>(
    "/api/v1/simulate/deleveraging",
    {
      method: "POST",
      body: JSON.stringify(body),
    },
  );
}

export interface PositionSizeRequestBody {
  equity: number;
  max_risk_pct: number;
  horizon_vol: number;
  k_sigma: number;
  direction: ThesisDirection;
  cross_validation_tag?: CrossValidationTag | null;
  asset_key?: string | null;
}

export function runPositionSizeCalculation(
  body: PositionSizeRequestBody,
): Promise<PositionSizeResponse> {
  return requestJson<PositionSizeResponse>("/api/v1/simulate/position-size", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function fetchLatestDebate(
  provider: DebateProvider = "mock",
  snapshotId?: string | null,
): Promise<DebateBriefingResponse> {
  const qs = new URLSearchParams({ provider });
  if (snapshotId) {
    qs.set("snapshot_id", snapshotId);
  }
  return requestJson<DebateBriefingResponse>(
    `/api/v1/debate/latest?${qs.toString()}`,
  );
}

export function runDebateBriefing(
  provider: DebateProvider = "mock",
  snapshotId?: string | null,
): Promise<DebateBriefingResponse> {
  return requestJson<DebateBriefingResponse>("/api/v1/debate/run", {
    method: "POST",
    body: JSON.stringify({
      provider,
      snapshot_id: snapshotId ?? null,
      include_markdown: true,
    }),
  });
}
