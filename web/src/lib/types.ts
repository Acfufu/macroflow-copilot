export type PlumbingStatus = "GREEN" | "AMBER" | "RED";
export type RegimeState = "CALM" | "FRICTION" | "DELEVERAGING";
export type WarningSeverity = "INFO" | "WARNING" | "DEGRADED";
export type BsadfRegime = "NORMAL" | "EXPLOSIVE_95" | "EXPLOSIVE_99";
export type ResonanceState = "NONE" | "LOCAL_CROWDING" | "CRITICAL_PHASE";
export type CrossValidationTag =
  | "HIGH_FRAGILITY_PHASE_TRANSITION"
  | "LIQUIDITY_DRIVEN_MELTUP"
  | "FORCED_LIQUIDATION_EXHAUSTION"
  | "ORDERLY_REPRICING";
export type CurveQuadrant =
  | "BEAR_FLATTENER"
  | "BEAR_STEEPENER"
  | "BULL_FLATTENER"
  | "BULL_STEEPENER"
  | "UNAVAILABLE";
export type ThesisDirection = "LONG" | "SHORT" | "CONVEX_SPREAD";
export type DebateProvider = "mock" | "gemini" | "openai_compat";

export interface DataFreshnessWarning {
  code: string;
  series_id: string | null;
  severity: WarningSeverity;
  message: string;
}

export interface NetLiquidityPoint {
  observation_date: string;
  walcl_usd_m: number;
  wdtgal_usd_m: number;
  rrpontsyd_usd_m: number;
  net_liquidity_usd_m: number;
  delta_1w_usd_m: number | null;
  delta_4w_usd_m: number | null;
  delta_13w_usd_m: number | null;
}

export interface LiquidityPlumbingReport {
  as_of_timestamp: string;
  plumbing_status: PlumbingStatus;
  latest_net_liquidity: NetLiquidityPoint | null;
  net_liquidity_history: NetLiquidityPoint[];
  wresbal_usd_m: number | null;
  on_rrp_usd_m: number | null;
  on_rrp_ratio: number | null;
  buffer_exhaustion_warning: boolean;
  sofr_pct: number | null;
  effr_pct: number | null;
  tgcr_pct: number | null;
  iorb_pct: number | null;
  sofr_iorb_spread_bps: number | null;
  effr_iorb_spread_bps: number | null;
  sofr_tail_dispersion_bps: number | null;
  gcf_tgcr_spread_bps: number | null;
  spread_basis_source: string | null;
  repo_dispersion_regime: string;
  srf_20d_max_usd_m: number | null;
  srf_20d_max_date: string | null;
  srf_20d_obs_count: number;
  srf_pressure_triggered: boolean;
  ofr_fsi_latest: number | null;
  ofr_fsi_funding_latest: number | null;
  rde_value: number | null;
  rde_status: "OK" | "DEGRADED_UNAVAILABLE";
  status_reasons: string[];
  warnings: DataFreshnessWarning[];
}

export interface CurveQuadrantResult {
  horizon_days: number;
  delta_dgs2_bps: number | null;
  delta_dgs10_bps: number | null;
  delta_slope_bps: number | null;
  quadrant: CurveQuadrant;
  equity_risk_reward_warning: boolean;
}

export interface AuctionMicrostructureSummary {
  series_id: string;
  term: string;
  auction_date: string | null;
  total_accepted_usd_m: number | null;
  primary_dealer_takedown_pct: number | null;
  primary_dealer_delta_pct: number | null;
  indirect_bidder_pct: number | null;
  indirect_bidder_delta_pct: number | null;
  indirect_trend: string;
  bid_to_cover_ratio: number | null;
  high_yield_pct: number | null;
  observation_count: number;
}

export interface RatesCreditReport {
  as_of_timestamp: string;
  dgs10_pct: number | null;
  dgs2_pct: number | null;
  t10yie_pct: number | null;
  implied_real_10y_pct: number | null;
  curve_2s10s_bps: number | null;
  acm_tp10_bps: number | null;
  acm_rny10_pct: number | null;
  quadrant_5d: CurveQuadrantResult;
  quadrant_20d: CurveQuadrantResult;
  auctions_by_term: Record<string, AuctionMicrostructureSummary>;
  ebp_bps: number | null;
  ebp_delta_bps: number | null;
  hy_oas_bps: number | null;
  hy_oas_delta_bps: number | null;
  credit_divergence_flag: boolean;
  warnings: DataFreshnessWarning[];
}

export interface CrossCurrencyBasisResult {
  sofr_price: number;
  estr_price: number;
  fx_near: number;
  fx_far: number;
  days: number;
  r_usd: number;
  r_eur: number;
  implied_eur_rate: number;
  basis_bps: number;
  quote_source: string;
  is_mock: boolean;
}

export interface TripleSelloffDiagnostic {
  active: boolean;
  tag: string;
  delta_dgs10_5d_bps: number | null;
  equity_5d_ret_pct: number | null;
  usd_5d_ret_pct: number | null;
  basis_bps: number | null;
  basis_stable: boolean | null;
  asian_session_usd_change_pct: number | null;
}

export interface FxOffshoreReport {
  as_of_timestamp: string;
  basis: CrossCurrencyBasisResult | null;
  dtwexbgs_latest: number | null;
  dtwexbgs_delta_5d_pct: number | null;
  dtwexbgs_delta_20d_pct: number | null;
  triple_selloff: TripleSelloffDiagnostic;
  warnings: DataFreshnessWarning[];
}

export interface RiskParityState {
  target_vol: number;
  equity_vol: number;
  bond_vol: number;
  corr: number;
  weight_equity: number;
  weight_bond: number;
  gross_leverage: number;
}

export interface CftcContractCrowding {
  contract_key: string;
  series_id: string;
  observation_date: string | null;
  weeks_available: number;
  lev_money_net: number | null;
  lev_money_delta_1w: number | null;
  lev_money_percentile: number | null;
  asset_mgr_net: number | null;
  asset_mgr_delta_1w: number | null;
  asset_mgr_percentile: number | null;
}

export interface MonthEndRebalanceSignal {
  active: boolean;
  trading_days_to_month_end: number;
  equity_mtd_ret_pct: number | null;
  bond_mtd_ret_pct: number | null;
  spread_mtd_pct: number | null;
  equity_qtd_ret_pct: number | null;
  bond_qtd_ret_pct: number | null;
  direction: string;
}

export interface PositioningFlowsReport {
  as_of_timestamp: string;
  spy_tlt_window_obs: number;
  spy_realized_vol_60d: number | null;
  tlt_realized_vol_60d: number | null;
  spy_tlt_corr_60d: number | null;
  current_risk_parity: RiskParityState | null;
  vol_control_leverage: number | null;
  cftc_crowding: Record<string, CftcContractCrowding>;
  month_end_rebalance: MonthEndRebalanceSignal | null;
  warnings: DataFreshnessWarning[];
}

export interface LpplsScaleBreakdown {
  short_ci: number | null;
  medium_ci: number | null;
  long_ci: number | null;
  resonance_state: ResonanceState;
}

export interface CriticalitySignalDetail {
  series_id: string;
  asset_key: string;
  track_type: "ASSET_PRICE" | "MACRO_DEANCHOR_RATIO";
  as_of_date: string;
  transform_lppls: string | null;
  transform_bsadf: string;
  yield_polarity_note: string | null;
  bsadf_stat: number | null;
  bsadf_cv90: number | null;
  bsadf_cv95: number | null;
  bsadf_cv99: number | null;
  bsadf_regime: BsadfRegime;
  bsadf_r0: number | null;
  bsadf_lag_k: number | null;
  lppls_pos_ci: number | null;
  lppls_neg_ci: number | null;
  lppls_tc_median_days: number | null;
  lppls_tc_iqr_days: [number, number] | null;
  valid_windows_count: number;
  total_windows_count: number;
  pos_scale_breakdown: LpplsScaleBreakdown;
  neg_scale_breakdown: LpplsScaleBreakdown;
  ci_persistence_count_5d: number;
  neg_ci_persistence_count_5d: number;
  lppls_alert_confirmed: boolean;
  lppls_neg_alert_confirmed: boolean;
  bsadf_persistence_days: number;
  bsadf_alert_confirmed: boolean;
  degraded_reason: string | null;
  warnings: DataFreshnessWarning[];
}

export interface CriticalitySummaryReport {
  as_of_timestamp: string;
  assets: Record<string, CriticalitySignalDetail>;
  macro_deanchor: Record<string, CriticalitySignalDetail>;
  warnings: DataFreshnessWarning[];
}

export interface RegimeAssessment {
  regime_state: RegimeState;
  raw_regime_state: RegimeState;
  regime_probs: Record<string, number>;
  source: string;
  pending_regime: RegimeState | null;
  pending_streak_days: number;
  escalate_confirm_days: number;
  deescalate_confirm_days: number;
  transition_confirmed_today: boolean;
  feature_zscores: Record<string, number>;
  feature_values: Record<string, number | null>;
  training_window_obs: number;
  training_start_date: string | null;
  training_end_date: string | null;
  warnings: DataFreshnessWarning[];
}

export interface CrossValidationDecision {
  asset_key: string;
  tag: CrossValidationTag;
  linear_long_cap_multiplier: number;
  forbid_chasing_highs: boolean;
  forbid_naked_short: boolean;
  short_exhaustion_circuit_breaker: boolean;
  deanchor_priority_warning: boolean;
  recommended_structure: string;
  action_summary: string;
}

export interface KillSwitchLayerResult {
  layer: string;
  triggered: boolean;
  summary: string;
  metrics: Record<string, unknown>;
}

export interface ThesisKillSwitchEvaluation {
  thesis_id: string;
  instrument: string;
  direction: ThesisDirection;
  current_status: string;
  triggered_any: boolean;
  triggered_layers: string[];
  layers: KillSwitchLayerResult[];
  recommended_status: string;
  status_mutated: boolean;
}

export interface RiskControlsReport {
  cross_validation_decisions: Record<string, CrossValidationDecision>;
  active_thesis_evaluations: ThesisKillSwitchEvaluation[];
  any_kill_switch_triggered: boolean;
  warnings: DataFreshnessWarning[];
}

export interface FactsPayload {
  snapshot_id: string;
  as_of_timestamp: string;
  plumbing_status: PlumbingStatus;
  regime: RegimeAssessment;
  cross_validation_tags: Record<string, CrossValidationTag>;
  risk_controls: RiskControlsReport | null;
  liquidity_plumbing: LiquidityPlumbingReport;
  rates_credit: RatesCreditReport;
  fx_offshore: FxOffshoreReport;
  positioning_flows: PositioningFlowsReport;
  criticality: CriticalitySummaryReport;
  data_freshness_warnings: DataFreshnessWarning[];
  metadata: Record<string, unknown>;
}

export interface SnapshotSummaryItem {
  snapshot_id: string;
  as_of_timestamp: string;
  regime_state: RegimeState;
  regime_probs: Record<string, number>;
  plumbing_status: PlumbingStatus;
}

export interface SnapshotListResponse {
  read_only: true;
  count: number;
  snapshots: SnapshotSummaryItem[];
}

export interface SnapshotEnvelopeResponse {
  read_only: true;
  available: boolean;
  snapshot_id: string | null;
  as_of_timestamp: string | null;
  snapshot: FactsPayload | null;
  data_freshness_warnings: DataFreshnessWarning[];
}

export interface CriticalityHistoryRecord {
  series_id: string;
  track_type: string;
  as_of_date: string;
  bsadf_stat: number | null;
  bsadf_cv95: number | null;
  bsadf_cv99: number | null;
  bsadf_regime: BsadfRegime;
  lppls_pos_ci: number | null;
  lppls_neg_ci: number | null;
  lppls_tc_median_days: number | null;
  lppls_tc_iqr_days: [number, number] | null;
  valid_windows_count: number;
  total_windows_count: number;
}

export interface CriticalityHistoryResponse {
  read_only: true;
  asset_key: string;
  series_id: string;
  track_type: string | null;
  online_bootstrap_executed: false;
  gsadf_live_triggered: false;
  count: number;
  history: CriticalityHistoryRecord[];
}

export interface KillSwitchLayerContext {
  layer: string;
  title: string;
  description: string;
  live_signal_active: boolean;
  current_metric_summary: string;
}

export interface KillSwitchesResponse {
  read_only: true;
  mutate_status_locked: false;
  trace_id: string;
  response_hash: string;
  available: boolean;
  snapshot_id: string | null;
  as_of_timestamp: string | null;
  any_kill_switch_triggered: boolean;
  active_thesis_evaluations: ThesisKillSwitchEvaluation[];
  cross_validation_decisions: Record<string, CrossValidationDecision>;
  layer_contexts: KillSwitchLayerContext[];
  data_freshness_warnings: DataFreshnessWarning[];
}

export interface DeleveragingCurvePoint {
  rho: number;
  gross_leverage: number;
  forced_deleveraging_pct: number;
  rp_estimated_supply_bn: number;
}

export interface DeleveragingSimulationResult {
  baseline_inputs: {
    target_vol: number;
    equity_vol: number;
    bond_vol: number;
    rho_old: number;
    rho_new: number;
    vol_multiplier: number;
  };
  risk_parity: {
    before: RiskParityState;
    after: RiskParityState;
    forced_deleveraging_pct: number;
    leverage_change_pct: number;
  };
  vol_control: {
    leverage_before: number;
    leverage_after: number;
    forced_deleveraging_pct: number;
  };
  estimated_systematic_supply_bn: {
    rp_pool_bn: number;
    vc_pool_bn: number;
    rp_estimated_supply_bn: number;
    vc_estimated_supply_bn: number;
    total_estimated_supply_bn: number;
  };
}

export interface DeleveragingSimulationResponse {
  read_only: true;
  trace_id: string;
  response_hash: string;
  snapshot_id: string | null;
  as_of_timestamp: string;
  result: DeleveragingSimulationResult;
  rho_curve: DeleveragingCurvePoint[];
  data_freshness_warnings: DataFreshnessWarning[];
}

export interface PositionSizingResult {
  account_equity_usd: number;
  max_risk_pct: number;
  horizon_vol: number;
  k_sigma: number;
  effective_vol_band: number;
  direction: ThesisDirection;
  cross_validation_tag: CrossValidationTag | null;
  base_notional_usd: number;
  sizing_multiplier: number;
  adjusted_notional_usd: number;
  forbid_chasing_highs: boolean;
  forbid_naked_short: boolean;
  hard_constraints: string[];
  recommended_structure: string;
}

export interface PositionSizeResponse {
  read_only: true;
  trace_id: string;
  response_hash: string;
  snapshot_id: string | null;
  as_of_timestamp: string;
  result: PositionSizingResult;
  data_freshness_warnings: DataFreshnessWarning[];
}

export interface MetricCitation {
  metric_key: string;
  cited_value: number | string | boolean;
  unit: string | null;
}

export interface DebateArgument {
  role: string;
  thesis_summary: string;
  key_points: string[];
  criticality_assessment: string;
  rebuttal_points: string[];
  citations: MetricCitation[];
}

export interface ConvexExpressionIdea {
  asset_or_theme: string;
  structure_type: string;
  rationale: string;
  sizing_guardrail: string;
  linked_cross_validation_tag: CrossValidationTag | null;
}

export interface WatchRedline {
  metric_key: string;
  current_value: number | string | boolean | null;
  trigger_condition: string;
  linked_kill_switch_layer: string | null;
  action_if_breached: string;
}

export interface RiskJudgeVerdict {
  executive_summary: string;
  regime_and_plumbing_synthesis: string;
  bull_points_validated: string[];
  bear_points_validated: string[];
  rejected_claims: string[];
  convex_expression_recommendations: ConvexExpressionIdea[];
  weekly_watch_redlines: WatchRedline[];
  citations: MetricCitation[];
  human_approval_required: true;
}

export interface HallucinationViolation {
  code: string;
  severity: "BLOCK" | "WARNING";
  node: string;
  field: string;
  detail: string;
}

export interface ConsistencyAuditReport {
  passed: boolean;
  checked_citations_count: number;
  facts_snapshot_id: string;
  facts_sha256: string;
  violations: HallucinationViolation[];
}

export interface DebateWorkflowReport {
  status: "APPROVED_FOR_HUMAN_REVIEW" | "BLOCKED_HALLUCINATION_DETECTED";
  verdict_approved_for_display: boolean;
  snapshot_id: string;
  as_of_timestamp: string;
  facts_sha256: string;
  bull_argument: DebateArgument;
  bear_argument: DebateArgument;
  judge_verdict: RiskJudgeVerdict | null;
  consistency_audit: ConsistencyAuditReport;
  human_approval_required: true;
}

export interface DebateBriefingResponse {
  read_only: true;
  human_approval_required: true;
  strict_block_enforced: true;
  available: boolean;
  provider: DebateProvider;
  cached: boolean;
  snapshot_id: string | null;
  as_of_timestamp: string | null;
  report: DebateWorkflowReport | null;
  markdown: string | null;
  data_freshness_warnings: DataFreshnessWarning[];
}
