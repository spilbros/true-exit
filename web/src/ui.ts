import type { CheckStatus, Confidence, Flag, JupiterCheck, LiquidityPull, PoolView, RangePosition, Source, SourceRole } from "./api";
import { ApiError } from "./api";
import { esc, pct, sev, short, signedPct, usd } from "./format";

export const USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";
const USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB";
/** Issuer stablecoins: cash, not a position to size an exit for. */
export const STABLECOINS = new Set([USDC, USDT, "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo"]);

/** jup.ag swap page for a pair. The user signs the swap themselves; we never execute. */
export function jupiterSwapUrl(side: "buy" | "sell", mint: string): string {
  // Query form verified on jup.ag (10 Dec 2026); the /swap/<a>-<b> path form falls back to USDC -> SOL.
  const dollar = mint === USDC ? USDT : USDC; // USDC -> USDC is no swap
  const [sell, buy] = side === "sell" ? [mint, dollar] : [dollar, mint];
  return `https://jup.ag/swap?sell=${sell}&buy=${buy}`;
}

const CONFIDENCE_TEXT: Record<Confidence, string> = {
  high: "Exact formula for these pools. The typical gap to Jupiter is about half a percent; the range is wider because it also covers price data that can lag by up to 2%.",
  medium: "Part of the route is approximated (concentrated liquidity or an intermediate token). Shown as a range.",
  low: "Inputs are unreliable (stale price, no trades today, or a sale bigger than the pools we see). Treat as a rough range.",
};

export function confidenceChip(c: Confidence, reasons: string[] = [], compact = false): string {
  const cls = c === "high" ? "chip-fine" : c === "medium" ? "chip-warn" : "chip-loss";
  // The specific reasons when we have them; the generic description only as a fallback.
  const title = [`${c[0].toUpperCase()}${c.slice(1)} confidence.`, ...(reasons.length ? reasons : [CONFIDENCE_TEXT[c]])].join(" ");
  return `<span class="chip ${cls}" title="${esc(title)}">${c}${compact ? "" : " confidence"}</span>`;
}

/** Above this many times the estimate, a range says nothing useful. */
const RANGE_TOO_WIDE = 10;

export function rangeText(low: number, high: number, estimate?: number): string {
  if (estimate != null && high > RANGE_TOO_WIDE * Math.max(estimate, 0.01)) return "too thin to estimate a range: treat it as close to zero";
  return `${usd(low)} – ${usd(high)}`;
}

const RANGE_CHIP: Record<RangePosition, [string, string, string]> = {
  inside: ["chip-fine", "inside our range", "Jupiter's live quote falls inside our pool model's range."],
  below: [
    "chip-loss",
    "below our model",
    "Jupiter pays less than our pool model's range: the model was too optimistic here, so the figure shown is Jupiter's and the range is widened to cover it.",
  ],
  above: [
    "chip-warn",
    "above our model",
    "Jupiter pays more than our pool model's range: it found depth we don't see (usually concentrated pools or private market makers). We keep our more cautious figure and widen the range to cover Jupiter's.",
  ],
};

/** Whether Jupiter's quote landed inside our range, as a chip with the meaning in a tooltip. */
export function rangeChip(v: RangePosition | null | undefined): string {
  if (!v) return "";
  const [cls, text, tip] = RANGE_CHIP[v];
  return `<span class="chip ${cls}" title="${esc(tip)}">${text}</span>`;
}

/** Our raw pool model against Jupiter's quote: "matches Jupiter" or "our model +0.21%". */
export function gapText(diffPct: number | null | undefined): string {
  if (diffPct == null) return "";
  if (Math.abs(diffPct) < 0.005) return "matches Jupiter";
  if (Math.abs(diffPct) > 1000) return `our model ${diffPct > 0 ? "over +1000%" : "under −1000%"}`;
  return `our model ${signedPct(diffPct, Math.abs(diffPct) < 10 ? 2 : 1)}`;
}

export function jupiterLine(j: JupiterCheck | null): string {
  if (!j) return `<span class="text-faint">not checked</span>`;
  if (j.quote_usd == null) return `<span class="chip chip-loss" title="Jupiter found no route to sell this amount for USDC.">no route on Jupiter</span>`;
  const cls = j.flagged ? "chip-loss" : "chip-neutral";
  return `<span class="num text-ink">${usd(j.quote_usd)}</span>
    <span class="chip ${cls}" title="Our pool model, before any adjustment, against Jupiter's live quote for the same amount.">${gapText(j.diff_pct)}</span>
    ${rangeChip(j.vs_range)}`;
}

function lockNote(locked: number | null): string {
  if (locked == null) return "Whether its LP is locked is unknown.";
  if (locked >= 99) return `Its LP is ${pct(locked, 0)} locked or burned (CoinGecko, updated daily), so this is unlikely for that pool.`;
  if (locked < 0.5) return "Its LP isn't locked (CoinGecko, updated daily).";
  return `Only ${pct(locked, 0)} of its LP is locked (CoinGecko, updated daily).`;
}

/** "If the biggest pool were pulled…": how much an exit leans on one liquidity provider. */
export function pullLine(p: LiquidityPull | null | undefined, what: string): string {
  if (!p || p.receive_usd <= 0) return "";
  const pool = `<a class="link" href="https://www.geckoterminal.com/solana/pools/${esc(p.pool_address)}" target="_blank" rel="noopener">${esc(p.dex)}</a>, <span class="num">${usd(p.liquidity_usd, { compact: true })}</span>`;
  const body = p.only_pool
    ? `All the liquidity you'd sell into sits in one pool (${pool}). If it were pulled, there'd be no way out.`
    : `If the biggest pool (${pool}, ${pct(p.share_of_liquidity * 100, 0)} of the liquidity) were pulled, ${what} would get
       <span class="num text-ink">${usd(p.receive_without_usd)}</span> instead of <span class="num">${usd(p.receive_usd)}</span> in our pool model
       (<span class="num ${sev(p.drop_pct)}">−${pct(p.drop_pct, p.drop_pct < 10 ? 1 : 0)}</span>).`;
  return `<div class="border-l-2 ${p.only_pool || p.drop_pct > 20 ? "border-l-loss" : "border-rule-2"} pl-4">
    <p class="label" title="A stress scenario, not a forecast: the same sell through our pool model, with and without the pool that holds the most liquidity.">If the biggest pool were pulled</p>
    <p class="mt-1 text-sm text-ink-2">${body} ${lockNote(p.locked_pct)}</p>
  </div>`;
}

export function flagList(flags: Flag[]): string {
  if (!flags.length) return `<p class="text-sm text-muted">No risk flags from the checks we could run.</p>`;
  return `<ul class="space-y-3">${flags
    .map(
      (f) => `<li class="flex gap-3">
        <span class="chip chip-${f.severity} mt-0.5 shrink-0 self-start">${f.severity === "info" ? "note" : f.severity}</span>
        <div class="min-w-0">
          <p class="text-sm font-medium text-ink">${esc(f.title)}</p>
          <p class="mt-0.5 text-sm text-muted">${esc(f.detail)}</p>
          ${f.links.length ? `<p class="mt-1 text-xs">${f.links.map((l, i) => `<a class="link num" href="${esc(l)}" target="_blank" rel="noopener">tx ${i + 1}</a>`).join(" · ")}</p>` : ""}
        </div>
      </li>`,
    )
    .join("")}</ul>`;
}

/** Each check as the condition that passes, and what flags it (thresholds from backend/app/core/risk.py). */
const CHECK_NAMES: Record<string, [string, string]> = {
  mint_authority: ["No mint authority", "Flagged when someone can still create new tokens and dilute holders."],
  freeze_authority: ["No freeze authority", "Flagged when someone can freeze token accounts, which would stop you selling."],
  honeypot: ["Not a honeypot", "CoinGecko's check for tokens that can be bought but not sold."],
  developer_holding: ["Developer holds under 5%", "Share of supply in the creator's wallet; 5% or more is flagged."],
  holder_concentration: [
    "Top 10 holders under 25%",
    "Share of supply in the ten largest wallets, not counting labelled pools or your own wallet. 25% or more is a medium flag, 50% or more high.",
  ],
  thin_liquidity: ["Pool liquidity over $50K", "All pools together: under $50K is a medium flag, under $10K high."],
  exit_cost: ["Exit cost at this size under 10%", "What this size loses getting out: 10% or more is a medium flag, 30% or more high."],
  recent_trades: ["Traded in the last 24 hours", "No trades or no price in 24 hours makes every estimate low confidence."],
  liquidity_removal: [
    "Under 10% of liquidity pulled (7d)",
    "Liquidity removed from PumpSwap pools in the last 7 days, against what was there: 10% or more is a medium flag, 30% or more high. Other DEXes don't report removals.",
  ],
  transfer_fee: ["Transfer fee under 1%", "A Token-2022 fee kept from every transfer: 1% or more is flagged, and noted when the issuer can change it."],
};

export function checkGrid(checks: Record<string, CheckStatus>): string {
  const rows = Object.entries(checks).map(([k, s]) => {
    const mark =
      s === "ok"
        ? `<span class="text-fine">pass</span>`
        : s === "flagged"
          ? `<span class="loss">flagged</span>`
          : `<span class="text-faint" title="CoinGecko has no data for this check on this token.">no data</span>`;
    return `<div class="flex justify-between gap-4 border-b border-rule py-1.5 text-sm last:border-0">
      <span class="text-muted" title="${esc(CHECK_NAMES[k]?.[1] ?? "")}">${CHECK_NAMES[k]?.[0] ?? esc(k)}</span><span class="label">${mark}</span></div>`;
  });
  return `<div>${rows.join("")}</div>`;
}

const DUST_POOL_USD = 1_000;

export function poolTable(all: PoolView[], shareLabel: string): string {
  // Pools that take the sell first, then by size: a deep pool the sell never reaches
  // (SOL's USDC/USDT pool) shouldn't head the table.
  const pools = all
    .filter((p) => p.share_of_exit >= 0.005 || p.liquidity_usd >= DUST_POOL_USD)
    .sort((a, b) => b.share_of_exit - a.share_of_exit || b.liquidity_usd - a.liquidity_usd);
  const hidden = all.length - pools.length;
  if (!pools.length) return "";
  return `<div class="overflow-x-auto"><table class="w-full text-sm">
    <thead><tr class="label text-left">
      <th class="py-2 pr-4 font-normal">Pool</th>
      <th class="py-2 pr-4 text-right font-normal">Liquidity</th>
      <th class="py-2 pr-4 text-right font-normal">Fee</th>
      <th class="py-2 pr-4 text-right font-normal" title="Share of your sell this pool takes when it is split the way a router would">${esc(shareLabel)}</th>
      <th class="py-2 font-normal">Model</th>
    </tr></thead>
    <tbody>${pools
      .map(
        (p) => `<tr class="border-t border-rule">
        <td class="py-2 pr-4"><a class="link num" href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.dex)}</a></td>
        <td class="num py-2 pr-4 text-right">${usd(p.liquidity_usd, { compact: true })}</td>
        <td class="num py-2 pr-4 text-right" title="Fee source: ${esc(p.fee_source)}">${pct(p.fee_pct, 2)}</td>
        <td class="num py-2 pr-4 text-right">${pct(p.share_of_exit * 100, 0)}</td>
        <td class="py-2 text-muted">${p.model === "constant-product" ? `<span title="A classic x·y=k pool: the swap formula gives the exact payout for its current balances">exact</span>` : `<span title="A concentrated-liquidity pool: read tick by tick or bin by bin where we can, otherwise estimated from its balances">approx.</span>`}${p.two_hop ? ` · <span title="Pays in another token (not SOL or USDC), which then has to be swapped again: two swaps, two fees">two-hop</span>` : ""}</td>
      </tr>`,
      )
      .join("")}</tbody></table><p class="mt-2 text-xs text-faint">Pools, liquidity and fees via CoinGecko (GeckoTerminal); Raydium, PumpSwap, Orca and Meteora DLMM pools re-read live on Solana.</p>${hidden ? `<p class="mt-2 text-xs text-faint">${hidden} ${hidden === 1 ? "pool" : "pools"} under ${usd(DUST_POOL_USD)} that ${hidden === 1 ? "takes" : "take"} no share of the sell ${hidden === 1 ? "is" : "are"} hidden.</p>` : ""}</div>`;
}

export function skeleton(lines: string[]): string {
  return lines.map((w) => `<div class="skeleton h-4 ${w}"></div>`).join("");
}

export function errorBox(message: string, retryLabel: string | null = "Try again"): string {
  return `<div class="panel p-6" role="alert">
    <p class="text-ink">${esc(message)}</p>
    ${retryLabel ? `<button class="btn btn-ghost mt-4 px-4 py-2 text-sm" data-retry>${esc(retryLabel)}</button>` : `<a class="btn btn-ghost mt-4 inline-block px-4 py-2 text-sm" href="/" data-nav>Check another address</a>`}
  </div>`;
}

/** Retrying can't fix a 4xx (wrong kind of address, invalid input): offer a new search instead. */
export function retryable(e: unknown): boolean {
  return !(e instanceof ApiError) || e.status >= 500 || e.status === 429;
}

/** Where the numbers came from: every CoinGecko response used, fresh or from our 60-second cache. */
export function metaLine(m: { coingecko_calls: number; coingecko_cache_hits: number; jupiter_calls: number; duration_ms: number }): string {
  const total = m.coingecko_calls + m.coingecko_cache_hits;
  return `Built from ${total} CoinGecko API responses (pools, balances, holders, token info; ${m.coingecko_cache_hits} from our 60-second cache) and ${m.jupiter_calls} Jupiter quotes · ${(m.duration_ms / 1000).toFixed(1)} s`;
}

const PROVIDER: Record<Source["provider"], string> = { coingecko: "CoinGecko", solana_rpc: "Solana on-chain", jupiter: "Jupiter" };
const PROVIDER_ORDER = ["coingecko", "solana_rpc", "jupiter"] as const;
const hms = (iso: string | null) => (iso ? iso.slice(11, 19) : "time unknown");

function timeSpan(isos: string[]): string {
  if (!isos.length) return "";
  const xs = [...isos].sort();
  const a = hms(xs[0]), b = hms(xs[xs.length - 1]);
  return a === b ? a : `${a}–${b}`;
}

function checkLink(s: Source): string {
  if (!s.check_url) return "";
  const where = s.provider === "jupiter" ? "open this quote" : s.check_url.includes("solscan.io") ? "Solscan" : "GeckoTerminal";
  return `<a class="link" href="${esc(s.check_url)}" target="_blank" rel="noopener">${where} ↗</a>`;
}

/** Evidence trail under a figure: the upstream calls it was built from, when each was
 *  answered, and a public page to check it by hand. `roles` picks the calls that feed the
 *  figure; `about` keeps only calls that mention one of these addresses. */
export function sourcesLine(sources: Source[] | undefined, roles: SourceRole[], about?: string[], cls = "mt-3"): string {
  let xs = (sources ?? []).filter((s) => roles.includes(s.role));
  if (about?.length) {
    const want = new Set(about);
    xs = xs.filter((s) => s.addresses.some((a) => want.has(a)));
  }
  if (!xs.length) return "";
  const counts = PROVIDER_ORDER.map((p) => [p, xs.filter((s) => s.provider === p).length] as const).filter(([, n]) => n);
  const live = xs.filter((s) => !s.cached && s.fetched_at).map((s) => s.fetched_at!);
  const cached = xs.length - xs.filter((s) => !s.cached).length;
  const when = [live.length ? `fetched ${timeSpan(live)} UTC` : "", cached ? `${cached} from cache` : ""].filter(Boolean).join(", ");
  const items = xs
    .map(
      (s) => `<li class="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-0.5 border-b border-rule py-1.5 last:border-0">
        <span><span class="text-muted">${PROVIDER[s.provider]}</span> · <span class="text-ink-2">${esc(s.label)}</span>${s.count === 1 && s.provider !== "jupiter" ? ` <span class="num">${esc(short(s.addresses[0]))}</span>` : ""}</span>
        <span class="num whitespace-nowrap text-right">${s.cached ? `cached · ${hms(s.fetched_at)}` : hms(s.fetched_at)}${checkLink(s) ? ` · ${checkLink(s)}` : ""}</span>
        <span class="num col-span-2 [overflow-wrap:anywhere]" title="${esc(s.url ?? "Read through our RPC provider; its URL holds a key, so it isn't shown")}">${esc(s.endpoint)}${s.count > 1 && s.provider !== "jupiter" ? ` · ${s.count} addresses` : ""}</span>
      </li>`,
    )
    .join("");
  return `<details class="${cls} max-w-3xl text-xs text-faint">
    <summary class="cursor-pointer select-none hover:text-ink-2">Sources: ${counts.map(([p, n]) => `${PROVIDER[p]} (${n})`).join(" · ")}${when ? ` · ${when}` : ""}</summary>
    <ul class="mt-2">${items}</ul>
    <p class="mt-1">Times are UTC; "cached" shows when that answer was first fetched.</p>
    <p class="mt-2">CoinGecko requests need an API key, so each links to the GeckoTerminal page with the same on-chain data. On-chain reads go through our RPC provider (its URL holds a key and isn't shown); the accounts are public on Solscan. Jupiter quotes open as-is. Cached answers are at most 60 seconds old for prices and pools, longer for holder and security data.</p>
  </details>`;
}

/** Where a price came from, as a short suffix with the detail in a tooltip. */
export function priceSource(src: "onchain" | "coingecko"): string {
  return src === "onchain"
    ? `<span class="text-fine" title="Read from the token's Raydium / PumpSwap pool accounts on Solana just now, not from a cached feed">· live on-chain</span>`
    : `<span title="CoinGecko market price; this token has no classic pool we can read on-chain">· CoinGecko</span>`;
}

/** Loss budget for "max safe size", shared by the token and wallet pages and kept across visits. */
export const SAFE_BUDGETS = [1, 3, 5] as const;
export type SafeBudget = (typeof SAFE_BUDGETS)[number];
export const safePref = {
  get(): SafeBudget {
    // Per browsing session: a 1% picked on one token yesterday shouldn't greet the next.
    const v = Number(sessionStorage.getItem("safeBudget"));
    return (SAFE_BUDGETS as readonly number[]).includes(v) ? (v as SafeBudget) : 3;
  },
  set(v: SafeBudget): void {
    sessionStorage.setItem("safeBudget", String(v));
  },
};

/** 1% / 3% / 5% toggle; the pressed button carries aria-pressed. */
export function budgetToggle(current: SafeBudget, label: string): string {
  return `<span class="inline-flex gap-1" role="group" aria-label="${esc(label)}">${SAFE_BUDGETS.map(
    (b) => `<button type="button" class="btn btn-ghost num px-2.5 py-1 text-xs" data-budget="${b}" aria-pressed="${b === current}">${b}%</button>`,
  ).join("")}</span>`;
}

/** Fee paid on an exit, weighted by how much of it each pool takes (percent). */
export function exitFeePct(pools: PoolView[]): number {
  const total = pools.reduce((a, p) => a + p.share_of_exit, 0);
  return total > 0 ? pools.reduce((a, p) => a + p.fee_pct * p.share_of_exit, 0) / total : 0;
}

/**
 * A loss budget barely above the pool fee buys almost nothing: the fee spends it
 * before the price moves. Such rows are shown greyed, with the fee named, instead
 * of a small number that reads like a real limit.
 */
export function feeDominated(budgetPct: number, feePct: number, perLeg = 1): boolean {
  return feePct > 0 && budgetPct <= feePct * perLeg * 1.5;
}

export function limitValue(sellUsd: number, budgetPct: number, feePct: number, perLeg = 1): string {
  if (sellUsd < 10) return `<span class="text-faint">fees alone use this up</span>`;
  if (feeDominated(budgetPct, feePct, perLeg))
    return `<span class="text-faint" title="This pool's fee is ${pct(feePct, 2)}${perLeg > 1 ? " each way" : ""}, so most of this budget goes to fees before the price moves.">${usd(sellUsd)} · mostly fees</span>`;
  return `<span class="text-ink">${usd(sellUsd)}</span>`;
}
