const usd0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const usd2 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

/** $12,345 for large values, $12.34 under $100, compact ($1.2M) when asked. */
export function usd(v: number, opts: { compact?: boolean } = {}): string {
  if (!Number.isFinite(v)) return "—";
  if (opts.compact && Math.abs(v) >= 10_000) return "$" + compact.format(v);
  return Math.abs(v) < 100 ? usd2.format(v) : usd0.format(v);
}

/** Always two decimals, for comparing two close dollar amounts. */
export function cents(v: number): string {
  return Number.isFinite(v) ? usd2.format(v) : "—";
}

export function price(v: number | null): string {
  if (v == null) return "no price";
  if (v >= 1) return usd2.format(v);
  // Small caps: keep 4 significant digits, e.g. $0.0002874
  return "$" + v.toPrecision(4).replace(/0+$/, "").replace(/\.$/, "");
}

export function pct(v: number | null, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v.toFixed(digits)}%`;
}

export function signedPct(v: number | null, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(digits)}%`;
}

export function tokens(v: number): string {
  return compact.format(v);
}

export function short(address: string): string {
  return `${address.slice(0, 4)}…${address.slice(-4)}`;
}

/** Escape text for safe interpolation into innerHTML templates. */
export function esc(s: string | null | undefined): string {
  return (s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

/** "$1,500" -> 1500, "1,5" -> 1.5 (a lone comma before 1-2 digits is a decimal comma), junk -> NaN. */
export function parseAmount(raw: string): number {
  let t = raw.replace(/[$\s]/g, "");
  if (/^\d+,\d{1,2}$/.test(t)) t = t.replace(",", ".");
  else t = t.replace(/,/g, "");
  return /^\d*\.?\d+$/.test(t) ? Number(t) : NaN;
}

/** A dollar amount the API accepts. */
export const validAmount = (v: number) => Number.isFinite(v) && v >= 1 && v <= 10_000_000;
