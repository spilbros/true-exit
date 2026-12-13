// Types mirror backend/app/schemas.py.

export type Confidence = "high" | "medium" | "low";
export type CheckStatus = "ok" | "flagged" | "unavailable";

export interface SellOutcome {
  fraction: number;
  amount: number;
  paper_usd: number;
  receive_usd: number;
  receive_low_usd: number;
  receive_high_usd: number;
  loss_pct: number;
}
export interface CurvePoint {
  sell_usd: number;
  receive_usd: number;
  loss_pct: number;
}
export interface MaxSell {
  max_loss_pct: number;
  sell_usd: number;
  share_of_position: number | null;
}
export interface PoolView {
  address: string;
  dex: string;
  liquidity_usd: number;
  fee_pct: number;
  fee_source: string;
  model: "constant-product" | "concentrated (approximated)";
  two_hop: boolean;
  share_of_exit: number;
  url: string;
  locked_pct?: number | null;
}
/** Stress scenario: the same sell without the pool holding the most liquidity (pool model only). */
export interface LiquidityPull {
  pool_address: string;
  dex: string;
  liquidity_usd: number;
  share_of_liquidity: number;
  locked_pct: number | null;
  only_pool: boolean;
  receive_usd: number;
  receive_without_usd: number;
  drop_pct: number;
}
export interface ExitableCap {
  cap_usd: number;
  cap_kind: "market cap" | "FDV";
  max_loss_pct: number;
  exitable_usd: number;
  share: number;
}
export interface JupiterCheck {
  quote_usd: number | null;
  model_usd: number;
  diff_pct: number | null;
  flagged: boolean;
  vs_range: RangePosition | null;
}
export type RangePosition = "inside" | "below" | "above";
export interface Flag {
  code: string;
  severity: "high" | "medium" | "info";
  title: string;
  detail: string;
  links: string[];
}
export interface ExitPlan {
  budget_pct: number;
  chunk_usd: number;
  sells: number;
  receive_usd: number;
  loss_usd: number;
  now_loss_usd: number;
  volume_24h_usd: number | null;
  daily_usd: number | null;
  days: number | null;
}
export interface PositionExit {
  price_usd: number;
  paper_usd: number;
  sells: SellOutcome[];
  curve: CurvePoint[];
  max_sell: MaxSell[];
  confidence: Confidence;
  confidence_reasons: string[];
  pools: PoolView[];
  exit_liquidity_usd: number;
  plan?: ExitPlan | null;
  plans?: ExitPlan[];
  jupiter_adjusted?: boolean;
  liquidity_pull?: LiquidityPull | null;
}
export interface Holding {
  mint: string;
  symbol: string;
  name: string;
  balance: number;
  price_usd: number | null;
  paper_usd: number;
  price_source: "onchain" | "coingecko";
  status: "analysed" | "jupiter_only" | "not_tradable" | "cash" | "no_route" | "error";
  status_detail: string | null;
  receive_usd: number;
  receive_low_usd: number;
  receive_high_usd: number;
  loss_usd: number;
  loss_pct: number;
  exit: PositionExit | null;
  jupiter: JupiterCheck | null;
  flags: Flag[];
  checks: Record<string, CheckStatus>;
  solscan_url: string;
  likely_spam: boolean;
  spam_reason: string | null;
}
export type SourceRole = "market" | "risk" | "balances" | "quote" | "trades" | "other";
/** One upstream response a report was built from (the evidence trail). */
export interface Source {
  provider: "coingecko" | "jupiter" | "solana_rpc";
  endpoint: string;
  label: string;
  role: SourceRole;
  url: string | null;
  check_url: string | null;
  fetched_at: string | null;
  cached: boolean;
  addresses: string[];
  count: number;
}
export interface ReportMeta {
  generated_at: string;
  duration_ms: number;
  coingecko_calls: number;
  coingecko_cache_hits: number;
  jupiter_calls: number;
  data_source: string;
  sources: Source[];
}
export interface PortfolioReport {
  wallet: string;
  paper_usd: number;
  receive_usd: number;
  receive_low_usd: number;
  receive_high_usd: number;
  loss_usd: number;
  loss_pct: number;
  holding_you: string[];
  holdings: Holding[];
  skipped_count: number;
  skipped_usd: number;
  spam_count: number;
  spam_usd: number;
  meta: ReportMeta;
}
export interface RoundTripPoint {
  usd: number;
  entry_loss_pct: number;
  exit_loss_pct: number;
  round_trip_pct: number;
}
export interface TradeCheck {
  usd: number;
  tokens: number;
  value_usd: number;
  entry_loss_pct: number;
  sell_back_usd: number;
  sell_back_low_usd: number;
  sell_back_high_usd: number;
  exit_loss_pct: number;
  round_trip_pct: number;
  confidence: Confidence;
  confidence_reasons: string[];
  max_buy: MaxSell[];
  max_position: MaxSell[];
  max_safe: MaxSell[];
  jupiter_adjusted?: boolean;
  liquidity_pull?: LiquidityPull | null;
  curve: RoundTripPoint[];
}
export interface JupiterRoundTrip {
  buy_tokens: number | null;
  sell_usd: number | null;
  round_trip_pct: number | null;
  model_round_trip_pct: number;
  model_sell_usd?: number | null;
  diff_pct: number | null;
  flagged: boolean;
  vs_range: RangePosition | null;
}
export interface TokenSummary {
  mint: string;
  symbol: string;
  name: string;
  decimals: number;
  price_usd: number | null;
  price_source: "onchain" | "coingecko";
  exit_liquidity_usd: number;
  volume_24h_usd: number | null;
  solscan_url: string;
  geckoterminal_url: string;
}
export interface TradeCheckReport {
  token: TokenSummary;
  check: TradeCheck | null;
  jupiter: JupiterRoundTrip | null;
  jupiter_only?: { on_bonding_curve: boolean; usd: number; buy_tokens: number | null; sell_usd: number | null; round_trip_pct: number | null } | null;
  pools: PoolView[];
  flags: Flag[];
  checks: Record<string, CheckStatus>;
  meta: ReportMeta;
  exitable?: ExitableCap | null;
}
export interface VerifyRow {
  size_usd: number;
  tokens: number;
  model_usd: number;
  low_usd: number;
  high_usd: number;
  confidence: Confidence;
  jupiter_usd: number | null;
  jupiter_route: string[];
  error_pct: number | null;
  in_range: boolean | null;
}
export interface Verification {
  mint: string;
  symbol: string;
  price_usd: number;
  checked_at: string;
  rows: VerifyRow[];
  meta: ReportMeta;
}
export interface SellQuote {
  mint: string;
  amount: number;
  paper_usd: number;
  receive_usd: number;
  receive_low_usd: number;
  receive_high_usd: number;
  loss_pct: number;
  confidence: Confidence;
  jupiter: JupiterCheck | null;
  meta: ReportMeta;
}
export interface Resolved {
  address: string;
  kind: "token" | "wallet" | "program";
  pool?: string | null;
  symbol: string | null;
}

export interface SearchHit {
  mint: string;
  symbol: string;
  name: string;
  liquidity_usd: number;
  volume_24h_usd: number;
  pools: number;
  liquidity_suspect?: boolean;
}
export interface SearchResults {
  query: string;
  hits: SearchHit[];
}

/** Our raw pool model vs Jupiter quotes taken while serving real requests. */
export interface LiveAccuracySummary {
  checks: number;
  in_range_pct: number | null; // null until there are min_checks
  median_abs_err_pct: number | null;
  p90_abs_err_pct: number | null;
}
export interface LiveAccuracy extends LiveAccuracySummary {
  window: "24h" | "7d" | "all";
  started_at: number | null; // unix seconds of the first check ever
  tokens: number;
  min_checks: number;
  by_kind: { sell: LiveAccuracySummary; round_trip: LiveAccuracySummary };
}
export interface UsageStats {
  wallets: number;
  checks: number;
  paper_usd: number;
  lost_usd: number;
  since: number | null;
  largest_gap_usd?: number;
}

export interface Example {
  wallet: string;
  scenario: "stuck" | "blocked" | "liquid" | null;
  title: string | null;
  paper_usd: number | null;
  receive_usd: number | null;
  loss_pct: number | null;
}
export interface Examples {
  generated_at: string | null;
  examples: Example[];
}

/** A bonding-curve or dead token, run through the wallet-row code with a $1,000 position. */
export interface AccuracyEdge {
  group: "bonding" | "dead";
  mint: string;
  symbol: string;
  status: string;
  likely_spam: boolean;
  confidence: "high" | "medium" | "low" | null;
  shown_usd: number;
  jupiter_usd: number | null;
  outcome: "ok" | "zero" | "unconfirmed" | "overstated";
}

export interface RoundTripStats {
  n: number;
  in_range_pct?: number;
  median_abs_gap_pp?: number;
  p90_abs_gap_pp?: number;
  median_jupiter_round_trip_pct?: number;
}

export interface AccuracyRoundTrips {
  created: string;
  overall: RoundTripStats;
  by_size: (RoundTripStats & { size_usd: number })[];
  rows: {
    mint: string;
    symbol: string;
    size_usd: number;
    model_round_trip_pct: number;
    jupiter_round_trip_pct: number;
    gap_pp: number;
    in_range: boolean;
    vs_range: "inside" | "below" | "above" | null;
  }[];
}

export interface AccuracyStats {
  n: number;
  median_pct?: number;
  median_abs_pct?: number;
  p10_pct?: number;
  p90_pct?: number;
  in_range_pct?: number;
  median_range_width_pct?: number | null;
}
export interface AccuracyRow {
  mint: string;
  symbol: string;
  size_usd: number;
  pool_class: string;
  confidence: string;
  model_usd: number;
  low_usd: number;
  high_usd: number;
  jupiter_usd: number | null;
  error_pct: number | null;
  in_range: boolean | null;
}
export interface AccuracyMajor {
  mint: string;
  symbol: string;
  size_usd: number;
  confidence: string;
  liquidity_usd?: number;
  model_usd: number;
  low_usd: number;
  high_usd: number;
  jupiter_usd: number | null;
  error_pct: number | null;
  in_range: boolean;
}
export interface Accuracy {
  created: string;
  method: { sizes_usd: number[]; tuning?: string };
  counts: { tokens: number; sells: number; quoted: number; scored: number; unsellable_both: number; no_jupiter_quote: number };
  overall: AccuracyStats | null;
  by_size: (AccuracyStats & { size_usd: number })[];
  by_class: (AccuracyStats & { pool_class: string })[];
  by_confidence: (AccuracyStats & { confidence: string })[];
  by_liquidity?: (AccuracyStats & { liquidity: string; tokens: number })[];
  histogram: { lo: number | null; hi: number | null; n: number }[];
  rows: AccuracyRow[];
  majors?: AccuracyMajor[];
  edge_cases?: AccuracyEdge[];
  edge_cases_created?: string;
  round_trips?: AccuracyRoundTrips | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

const RETRY_STATUS = new Set([0, 502, 503, 504]);
const RETRY_DELAY_MS = 800;

/** GET with one automatic retry on a gateway error or dropped connection: GETs are idempotent. */
async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  try {
    return await getOnce<T>(path, signal);
  } catch (e) {
    if (!(e instanceof ApiError) || !RETRY_STATUS.has(e.status) || signal?.aborted) throw e;
    await new Promise((ok) => setTimeout(ok, RETRY_DELAY_MS));
    return getOnce<T>(path, signal);
  }
}

async function getOnce<T>(path: string, signal?: AbortSignal): Promise<T> {
  let r: Response;
  try {
    r = await fetch(path, { signal });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "Can't reach the TrueExit API. Check your connection and try again.");
  }
  if (!r.ok) {
    let detail = `Request failed (${r.status}).`;
    try {
      const body = await r.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(r.status, detail);
  }
  return r.json() as Promise<T>;
}

export interface ReceiptLeg {
  pool: string;
  dex: string | null;
  side: "buy" | "sell";
  token_symbol: string;
  fill_price: number;
  ref_price: number | null;
  price_unit: string;
  volume_usd: number;
  cost_usd: number | null;
  ref_age_s: number | null;
  two_sided: boolean | null;
  confidence: Confidence | null;
}

export interface ReceiptSwap {
  tx: string;
  time: string;
  paid_symbol: string;
  paid_mint: string;
  got_symbol: string;
  got_mint: string;
  volume_usd: number;
  cost_usd: number | null;
  cost_pct: number | null;
  confidence: Confidence | null;
  ref_age_s: number | null;
  legs: ReceiptLeg[];
}

export interface ReceiptReport {
  wallet: string;
  days: number;
  swaps_found: number;
  volume_found_usd: number;
  swaps_checked: number;
  volume_checked_usd: number;
  counted_swaps: number;
  counted_volume_usd: number;
  overpaid_usd: number;
  overpaid_pct: number | null;
  low_swaps: number;
  low_overpaid_usd: number;
  unscored_swaps: number;
  swaps: ReceiptSwap[];
  meta: ReportMeta;
}

export const api = {
  accuracy: (signal?: AbortSignal) => get<Accuracy>("/api/accuracy", signal),
  stats: () => get<UsageStats>("/api/stats"),
  accuracyLive: (window: "24h" | "7d" | "all", signal?: AbortSignal) =>
    get<LiveAccuracy>(`/api/accuracy/live?window=${window}`, signal),
  examples: () => get<Examples>("/api/examples"),
  resolve: (address: string) => get<Resolved>(`/api/resolve/${encodeURIComponent(address)}`),
  search: (q: string) => get<SearchResults>(`/api/search?q=${encodeURIComponent(q)}`),
  portfolio: (wallet: string) => get<PortfolioReport>(`/api/portfolio/${encodeURIComponent(wallet)}`),
  receipt: (wallet: string) => get<ReceiptReport>(`/api/receipt/${encodeURIComponent(wallet)}`),
  check: (mint: string, usd: number, signal?: AbortSignal) =>
    get<TradeCheckReport>(`/api/token/${encodeURIComponent(mint)}/check?usd=${usd}`, signal),
  verify: (mint: string, signal?: AbortSignal) =>
    get<Verification>(`/api/token/${encodeURIComponent(mint)}/verify`, signal),
  sell: (mint: string, amount: number, signal?: AbortSignal) =>
    get<SellQuote>(`/api/token/${encodeURIComponent(mint)}/sell?amount=${amount}`, signal),
};

export const SOLANA_ADDRESS = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;

/**
 * The address in a pasted link (Solscan, Birdeye, DexScreener, GeckoTerminal, pump.fun, Jupiter...):
 * the token being bought on a swap link, else the first standalone 32–44 character base58 run.
 * Longer runs (transaction signatures) are skipped. Null when the text isn't a link or holds none.
 */
export function addressFromLink(text: string): string | null {
  if (!/[/.]/.test(text) || /\s/.test(text)) return null;
  const run = /(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])/g;
  const buy = text.match(/[?&](?:buy|outputMint|outputCurrency)=([1-9A-HJ-NP-Za-km-z]{32,44})(?![1-9A-HJ-NP-Za-km-z])/);
  return buy ? buy[1] : (text.match(run)?.[0] ?? null);
}
