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
  if (v <= 0) return "$0";
  // Small caps: 4 significant digits in plain decimals, e.g. $0.0002874, never $1.9e-7
  const digits = Math.min(20, Math.max(4, 3 - Math.floor(Math.log10(v))));
  return "$" + v.toFixed(digits).replace(/0+$/, "").replace(/\.$/, "");
}

export function pct(v: number | null, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v.toFixed(digits)}%`;
}

/** Colour for a loss in percent: under 1% neutral, 1-5% amber, over 5% red; a gain is green. */
export function sev(lossPct: number | null): string {
  if (lossPct == null || !Number.isFinite(lossPct)) return "text-muted";
  if (lossPct < -0.05) return "gain";
  if (lossPct < 1) return "text-ink-2";
  return lossPct <= 5 ? "warn" : "loss";
}

/** A loss as "−3.4%", or "+2.1%" when it's actually a gain; two decimals under 10% when `fine`. */
export function lossText(lossPct: number, fine = false): string {
  const d = fine && Math.abs(lossPct) < 10 ? 2 : 1;
  if (Math.abs(lossPct) < 0.5 * 10 ** -d) return pct(0, d);
  return lossPct < 0 ? `+${pct(-lossPct, d)}` : `−${pct(lossPct, d)}`;
}

export function signedPct(v: number | null, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const text = Math.abs(v).toFixed(digits);
  if (Number(text) === 0) return `${text}%`; // never "−0.00%"
  return `${v > 0 ? "+" : "−"}${text}%`;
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
