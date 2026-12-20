const MISSING = "—";

function isFiniteNum(v: number | null | undefined): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/** Correlation coefficient: strictly 3 decimals with explicit sign (e.g. -0.350, +0.500). */
export function fmtCorr(v: number | null | undefined): string {
  if (!isFiniteNum(v)) return MISSING;
  const sign = v > 0 ? "+" : "";
  return `${sign}${v.toFixed(3)}`;
}

/** Basis points: 1 decimal for curve/credit spreads, 2 decimals for fine FX/plumbing basis. */
export function fmtBps(
  v: number | null | undefined,
  decimals = 1,
  signed = false,
): string {
  if (!isFiniteNum(v)) return MISSING;
  const sign = signed && v > 0 ? "+" : "";
  return `${sign}${v.toFixed(decimals)} bps`;
}

export function fmtBasisBps(v: number | null | undefined): string {
  return fmtBps(v, 2, false);
}

/** Format value already expressed in percent units (e.g. 4.28 -> "4.28%"). */
export function fmtPct(
  v: number | null | undefined,
  decimals = 2,
  signed = false,
): string {
  if (!isFiniteNum(v)) return MISSING;
  const sign = signed && v > 0 ? "+" : "";
  return `${sign}${v.toFixed(decimals)}%`;
}

/** Format 0..1 ratio/probability/leverage as percentage (e.g. 2.326 -> "232.6%"). */
export function fmtRatioPct(
  v: number | null | undefined,
  decimals = 1,
  signed = false,
): string {
  if (!isFiniteNum(v)) return MISSING;
  const pct = v * 100;
  const sign = signed && pct > 0 ? "+" : "";
  return `${sign}${pct.toFixed(decimals)}%`;
}

/** BSADF statistic and Wild Bootstrap critical values: 3 decimals. */
export function fmtBsadf(v: number | null | undefined): string {
  if (!isFiniteNum(v)) return MISSING;
  return v.toFixed(3);
}

/** LPPLS critical time distance median + IQR interval (never a single exact top date). */
export function fmtTcRange(
  median: number | null | undefined,
  iqr: [number, number] | null | undefined,
  unitLabel = "日",
): string {
  if (!isFiniteNum(median)) return MISSING;
  if (!iqr || !isFiniteNum(iqr[0]) || !isFiniteNum(iqr[1])) {
    return `${median.toFixed(1)} ${unitLabel}`;
  }
  return `${median.toFixed(1)} ${unitLabel} [${iqr[0].toFixed(1)}, ${iqr[1].toFixed(1)}]`;
}

/** Canonical USD millions formatter: T (3 decimals), B (2 decimals), M (1 decimal). */
export function fmtUsdMillions(
  v: number | null | undefined,
  signed = false,
): string {
  if (!isFiniteNum(v)) return MISSING;
  const abs = Math.abs(v);
  const sign = v < 0 ? "-" : signed && v > 0 ? "+" : "";
  if (abs >= 1_000_000) {
    return `${sign}$${(abs / 1_000_000).toFixed(3)} T`;
  }
  if (abs >= 1_000) {
    return `${sign}$${(abs / 1_000).toFixed(2)} B`;
  }
  return `${sign}$${abs.toFixed(1)} M`;
}

/** Position sizing notional cap: USD with thousands separator and 2 decimals. */
export function fmtUsdNotional(v: number | null | undefined): string {
  if (!isFiniteNum(v)) return MISSING;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(v);
}

export function fmtUsdBillions(
  v: number | null | undefined,
  signed = false,
): string {
  if (!isFiniteNum(v)) return MISSING;
  const sign = v < 0 ? "-" : signed && v > 0 ? "+" : "";
  return `${sign}$${Math.abs(v).toFixed(2)} B`;
}

export function fmtInt(v: number | null | undefined, signed = false): string {
  if (!isFiniteNum(v)) return MISSING;
  const rounded = Math.round(v);
  const sign = signed && rounded > 0 ? "+" : "";
  return `${sign}${new Intl.NumberFormat("en-US").format(rounded)}`;
}

export function fmtUtcShort(iso: string | null | undefined): string {
  if (!iso) return MISSING;
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toISOString().replace("T", " ").slice(0, 19) + "Z";
}

export function fmtNum(
  v: number | null | undefined,
  decimals = 2,
): string {
  if (!isFiniteNum(v)) return MISSING;
  return v.toFixed(decimals);
}
