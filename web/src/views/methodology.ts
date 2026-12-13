import { ApiError, api, type Accuracy, type AccuracyEdge, type AccuracyMajor, type AccuracyRow, type AccuracyStats, type LiveAccuracy } from "../api";
import { esc, signedPct, pct, usd } from "../format";

const sizeLabel = (v: number) => (v >= 1e6 ? `$${v / 1e6}M` : v >= 1000 ? `$${v / 1000}K` : `$${v}`);

const SOLSCAN_TOKEN = "https://solscan.io/token/";

const CLASS_NAMES: Record<string, [string, string]> = {
  "constant-product": ["Classic pools", "Raydium AMM and PumpSwap: x · y = k, priced exactly from balances."],
  mixed: ["Mixed", "Classic pools carry most of the sell, concentrated pools the rest."],
  concentrated: ["Concentrated liquidity", "Orca, Raydium CLMM, Meteora: we read the liquidity active at the current price; further out it sits in ranges we don't see, so large sells are approximate."],
  "two-hop": ["Routed via another token", "The best exit sells into another token first (e.g. PUMP, JUP), then into SOL or USDC."],
};

const SOURCES: [string, string, string][] = [
  ["CoinGecko", "/onchain/networks/solana/tokens/{mint}", "Market price, 24h volume and total liquidity of the token"],
  ["CoinGecko", "/onchain/networks/solana/tokens/{mint}/pools", "Every pool the token trades in, with DEX and 24h volume"],
  ["CoinGecko", "/onchain/networks/solana/pools/multi/{pools}", "Token balances on both sides of each pool; the exit model's input for every pool we can't read on-chain"],
  ["CoinGecko", "/simple/token_price/solana", "Current price of SOL, USDC and the other tokens pools pair with, so pool balances convert to dollars at today's rate"],
  ["CoinGecko", "/onchain/networks/solana/tokens/{mint}/info", "Mint and freeze authority, honeypot check, developer holdings"],
  ["CoinGecko", "/onchain/networks/solana/tokens/{mint}/top_holders", "Top-40 holders for concentration, excluding labelled pools"],
  ["CoinGecko", "/onchain/networks/solana/pools/{pool}/liquidity_events", "Liquidity pulled from PumpSwap pools in the last 7 days"],
  ["CoinGecko", "/onchain/wallets/{wallet}/balances", "What a wallet holds"],
  ["CoinGecko", "/onchain/networks/solana/wallets/{wallet}/trades", "Slippage receipt: the wallet's swaps of the last 30 days, each leg with its pool, block and fill price"],
  ["CoinGecko", "/onchain/networks/solana/pools/{pool}/trades/range", "Slippage receipt: the pool's trades in the 15 minutes before each swap, for the price just before it"],
  ["CoinGecko", "/onchain/networks/solana/tokens/multi/{mints}", "Liquidity of paired tokens; symbols on the receipt"],
  ["CoinGecko", "/onchain/pools/megafilter, /onchain/networks/solana/dexes/pump-fun/pools", "Accuracy check only: dead tokens (pool balances but no trades in 24h) and tokens still on the bonding curve"],
  ["CoinGecko", "/onchain/search/pools", "Symbol search: every matching token, ranked by 24h volume so copycats sink"],
  ["Jupiter", "lite-api /swap/v1/quote", "A live quote for the same sell: the reference every estimate is checked against"],
  ["Solana RPC", "getMultipleAccounts (pool + vault accounts)", "Live reserves of Raydium AMM v4, Raydium CPMM and PumpSwap pools, their fees (pool and AmmConfig accounts) and PumpSwap's virtual reserves; fee, active liquidity and price of Orca Whirlpool and Raydium CLMM pools; Meteora DLMM fees. These pools also set the reference price"],
  ["Solana RPC", "getAccountInfo (Token-2022 mint)", "Transfer fees some tokens charge on every move, folded into the exit"],
];

const LIMITS: string[] = [
  "Raydium (AMM v4, CPMM, CLMM), PumpSwap, Orca Whirlpool and Meteora DLMM pools are read from the blockchain at request time. Others (Meteora DAMM v1/v2, DLMM Pro, smaller DEXes) use CoinGecko snapshots with the DEX's default fee; DAMM v2 pools whose fee falls over time can charge more than that default.",
  "Concentrated pools are read only near the price: up to 6 accounts of bins or ticks each way, enough for a 60% price move on most pools (less on the finest bin steps). Past that edge we assume the pool has nothing left, which can only understate a sell.",
  "Jupiter is a quote, not a filled trade. It is the closest thing to what you would get, but it can change in seconds and it doesn't route through every pool. On very large sells ($1M of a major) one quote splits across a few pools while our figure spreads the sell over all of them, so ours is higher: selling in parts gets closer to it. Some of Jupiter's routes go through private market makers we can't see, which pay more than any pool.",
  "The accuracy sample comes from active pools (top volume and trending), drawn in turn from thin, mid and deep pools; thin ones run out first, so the table by liquidity shows how many there were. Tokens with no trades for days are scored less, and are marked low confidence in the product.",
  "The ranges were last tuned on 11 Dec 2026 on one run and checked on a run of different tokens, the one published here. The range for thin intermediate tokens rests on only 9 tokens so far.",
  "Liquidity-removal history is only tracked for PumpSwap pools. Other DEXes show that check as unavailable rather than as passed.",
  "Jupiter keeps its own list of tokens it won't trade. We only learn about it from its answer, and show those positions as blocked.",
];

export function renderMethodology(view: HTMLElement): () => void {
  const ctrl = new AbortController();
  view.innerHTML = `
  <article class="grid grid-cols-[minmax(0,1fr)] gap-x-16 lg:grid-cols-[11rem_minmax(0,1fr)]">
    <nav class="hidden lg:block" aria-label="On this page">
      <ol class="sticky top-8 space-y-2 text-sm text-muted">
        <li><a class="link text-muted" href="#accuracy">Accuracy</a></li>
        <li><a class="link text-muted" href="#live">Live checks</a></li>
        <li><a class="link text-muted" href="#model">How an exit is estimated</a></li>
        <li><a class="link text-muted" href="#receipt">Slippage receipt</a></li>
        <li><a class="link text-muted" href="#risk">Risk checks</a></li>
        <li><a class="link text-muted" href="#sources">Data sources</a></li>
        <li><a class="link text-muted" href="#limits">Limits</a></li>
      </ol>
    </nav>
    <div class="min-w-0 max-w-3xl">
      <header class="reveal">
        <h1 class="text-display font-semibold">How the numbers are made</h1>
        <p class="mt-6 text-lg text-ink-2">
          Every TrueExit estimate is a formula over public data. This page lists the formulas,
          the sources, what we get wrong, and how often: we sell the same amounts through our model and
          ask Jupiter, the main Solana swap router, what it would pay.
        </p>
        <div class="mt-8 border-l-2 border-accent pl-4">
          <p class="font-medium text-ink">Why not just ask Jupiter?</p>
          <p class="mt-2 text-ink-2">Jupiter answers one question: what do I get for this exact amount, right now? TrueExit answers the ones a single quote can't: how much of your whole wallet is actually sellable, the largest size you can sell or buy for under 3% loss, and which positions you can't get out of at all. We check every number against Jupiter so you can trust the rest.</p>
        </div>
      </header>
      <section id="accuracy" class="mt-14 scroll-mt-8" data-accuracy>
        <div class="skeleton h-40"></div>
      </section>
      <section id="live" class="mt-16 scroll-mt-8" data-live-accuracy>
        <div class="skeleton h-32"></div>
      </section>
      ${modelSection()}
      ${receiptSection()}
      ${riskSection()}
      ${sourcesSection()}
      <section id="limits" class="mt-16 scroll-mt-8">
        <h2 class="font-display text-2xl font-semibold">Limits</h2>
        <ul class="mt-5 space-y-3 text-ink-2">${LIMITS.map((l) => `<li class="border-l-2 border-rule-2 pl-4">${l}</li>`).join("")}</ul>
        <p class="mt-8 text-sm text-muted">Estimates, not financial advice. TrueExit never holds your keys or trades for you; any buy or sell from a blink is signed in your own wallet.</p>
      </section>
    </div>
  </article>`;

  // The accuracy blocks load after the page and push the sections below them down:
  // keep a link to a lower section (#receipt) on its target once they're in.
  const keepAnchor = () => {
    const id = decodeURIComponent(location.hash.slice(1));
    if (!ctrl.signal.aborted && id && id !== "accuracy") document.getElementById(id)?.scrollIntoView();
  };
  api
    .accuracy(ctrl.signal)
    .then((a) => renderAccuracy(view.querySelector("[data-accuracy]")!, a))
    .finally(keepAnchor)
    .catch((e) => {
      if (ctrl.signal.aborted) return;
      view.querySelector("[data-accuracy]")!.innerHTML = `<p class="text-muted">${esc(
        e instanceof ApiError ? e.message : "Couldn't load the accuracy run.",
      )}</p>`;
    });
  Promise.all([api.accuracyLive("24h", ctrl.signal), api.accuracyLive("all", ctrl.signal)])
    .then(([day, all]) => renderLive(view.querySelector("[data-live-accuracy]")!, day, all))
    .catch(() => {
      if (!ctrl.signal.aborted) view.querySelector("[data-live-accuracy]")!.innerHTML = "";
    })
    .finally(keepAnchor);
  return () => ctrl.abort();
}

function liveTiles(a: LiveAccuracy, when: string): string {
  if (a.in_range_pct == null || a.median_abs_err_pct == null || a.p90_abs_err_pct == null)
    return `<p class="mt-4 text-sm text-muted">${when}: ${a.checks} ${a.checks === 1 ? "check" : "checks"} so far. We show percentages from ${a.min_checks} checks on.</p>`;
  return `<p class="label mt-8">${when}</p>
    <dl class="mt-3 grid grid-cols-2 gap-px overflow-hidden rounded-[var(--radius-panel)] border border-rule bg-rule lg:grid-cols-4">
      ${stat("Jupiter inside our range", pct(a.in_range_pct, 0), `of ${a.checks.toLocaleString("en-US")} checks`)}
      ${stat("Typical error", pct(a.median_abs_err_pct, 2), "median distance from Jupiter")}
      ${stat("90% of checks within", pct(a.p90_abs_err_pct, 1), "of Jupiter, either way")}
      ${stat("Tokens", a.tokens.toLocaleString("en-US"), "different tokens checked")}
    </dl>`;
}

function renderLive(box: HTMLElement, day: LiveAccuracy, all: LiveAccuracy): void {
  const start = all.started_at
    ? new Date(all.started_at * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })
    : null;
  box.innerHTML = `
    <h2 class="font-display text-2xl font-semibold">Live checks</h2>
    <p class="mt-3 text-ink-2">The run above is a one-off. This one never stops: every time someone opens a wallet or token, moves the sell slider or presses <em>Verify against Jupiter</em>, we already compare our pool model with Jupiter's live quote for the same amount. Each comparison is kept here, scored the same way as the run above (the model before we swap in Jupiter's figure), whether it went well or not. One check per token, size band and hour, so a popular token can't drown out the rest. Wallet sells and token-page round trips (buy, then sell back) are counted together.</p>
    ${!start ? `<p class="mt-4 text-sm text-muted">Live checks start with the next report anyone opens.</p>`
      : all.checks === day.checks ? liveTiles(all, `Since ${start}`)
      : `${liveTiles(day, "Last 24 hours")}${liveTiles(all, `Since ${start}`)}`}`;
}

function renderAccuracy(box: HTMLElement, a: Accuracy): void {
  const o = a.overall!;
  const date = new Date(a.created).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
  box.innerHTML = `
    <h2 class="font-display text-2xl font-semibold">Accuracy</h2>
    <p class="mt-3 text-ink-2">
      ${a.counts.tokens} Solana tokens from CoinGecko's top-volume and trending pools, taken in turn from pools under $50K, $50K–500K and over $500K of liquidity, each sold at
      ${a.method.sizes_usd.map(sizeLabel).join(", ")}: ${a.counts.sells} sells.
      For each one we compare what our model says you'd get with Jupiter's live quote for the same amount, taken seconds later.
      The same test runs live on any token: open a token and press <em>Verify against Jupiter</em>.
    </p>
    <dl class="mt-8 grid grid-cols-2 gap-px overflow-hidden rounded-[var(--radius-panel)] border border-rule bg-rule lg:grid-cols-4">
      ${stat("Jupiter inside our range", pct(o.in_range_pct!, 0), o.median_range_width_pct != null ? `of sells; median range ${pct(o.median_range_width_pct, 1)} wide` : "of sells")}
      ${stat("Typical error", pct(o.median_abs_pct!, 2), "median distance from Jupiter")}
      ${o.p10_pct != null && o.p90_pct != null ? stat("80% of sells within", `${signedPct(o.p10_pct, 1)} … ${signedPct(o.p90_pct, 1)}`, "10th to 90th percentile of the error") : ""}
      ${stat("Run", date, `${a.counts.scored} of ${a.counts.sells} sells scored`)}
    </dl>
    <p class="mt-3 text-sm text-ink-2">${esc(a.method.tuning ?? "")}</p>
    ${histogram(a)}
    ${a.by_liquidity ? `<h3 class="mt-12 font-semibold">By how thin the token is</h3>
    ${table("Pool liquidity", a.by_liquidity.map((r) => [`${esc(r.liquidity)} <span class="text-xs text-muted">${r.tokens} ${r.tokens === 1 ? "token" : "tokens"}</span>`, r]))}
    <p class="mt-2 text-sm text-muted">Total liquidity across the pools a token can be sold into. Thin tokens are what TrueExit is for; the misses grow there, and so do the ranges.</p>` : ""}
    <h3 class="mt-10 font-semibold">By sell size</h3>
    ${table("Sell size", a.by_size.map((r) => [sizeLabel(r.size_usd), r]))}
    <p class="mt-2 text-sm text-muted">Bigger sells move the price more, and the model's misses grow with them; so does the range we show.</p>
    <h3 class="mt-10 font-semibold">By type of pool</h3>
    ${table(
      "Pools used",
      a.by_class.map((r) => {
        const [name, hint] = CLASS_NAMES[r.pool_class] ?? [r.pool_class, ""];
        return [`<span class="block">${esc(name)}</span><span class="block text-xs text-muted">${esc(hint)}</span>`, r];
      }),
    )}
    <h3 class="mt-10 font-semibold">By the confidence we showed</h3>
    ${table("Confidence", a.by_confidence.map((r) => [r.confidence, r]))}
    <p class="mt-2 text-sm text-muted">High confidence means the sell goes almost entirely through classic pools we read on-chain, where the formula is exact. Medium means concentrated pools or a second swap through another token, where we approximate. Low confidence means missing inputs (no recent trades, or a sell larger than the reported liquidity). Its range is ±25% or wider, so it rarely misses, but the point estimate is weak.</p>
    ${missDirection(a)}
    ${misses(a)}
    ${majors(a)}
    ${roundTrips(a)}
    ${edgeCases(a)}
    <p class="mt-6 text-sm text-muted">
      Every scored sell is in <a class="link" href="/api/accuracy" target="_blank" rel="noopener">the raw data (JSON)</a>.
      Error = model ÷ Jupiter − 1: positive means we promised more than Jupiter pays.
      ${a.counts.unsellable_both ? `${a.counts.unsellable_both} sells where both sides return under 10% of the paper value are counted but not scored.` : ""}
      ${a.counts.no_jupiter_quote ? `${a.counts.no_jupiter_quote} sells had no Jupiter quote.` : ""}
      Produced by <span class="num text-ink-2">scripts/accuracy.py</span> in the repository; anyone with a CoinGecko key can rerun it.
    </p>`;
  bindHistogram(box);
}

function stat(label: string, value: string, note: string): string {
  return `<div class="bg-paper-2 px-4 py-4 sm:px-5">
    <dt class="label">${label}</dt>
    <dd class="num mt-2 text-2xl text-ink sm:text-3xl">${esc(value)}</dd>
    <dd class="mt-1 text-xs text-muted">${note}</dd></div>`;
}

function binLabel(lo: number | null, hi: number | null): string {
  if (lo == null) return `below ${signedPct(hi, 0)}`;
  if (hi == null) return `above ${signedPct(lo, 0)}`;
  const f = (v: number) => signedPct(v, Number.isInteger(v) ? 0 : 1);
  return `${f(lo)} to ${f(hi)}`;
}

/** Bin edges labelled under the histogram; the rest are in the hover readout. */
const TICKS = [-10, -5, -2, 0, 2, 5, 10];

function histogram(a: Accuracy): string {
  const max = Math.max(...a.histogram.map((b) => b.n));
  const total = a.histogram.reduce((s, b) => s + b.n, 0);
  const bars = a.histogram
    .map((b) => {
      const h = b.n ? Math.max(2, (b.n / max) * 100) : 0;
      const text = `${binLabel(b.lo, b.hi)}: ${b.n} sells (${pct((b.n / total) * 100, 0)})`;
      return `<button type="button" class="hist-bar group relative flex h-full min-w-0 flex-1 items-end" data-tip="${esc(text)}" aria-label="${esc(text)}">
        <span class="block w-full rounded-t bg-accent transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100 opacity-80" style="height:${h}%"></span></button>`;
    })
    .join("");
  const zero = a.histogram.findIndex((b) => b.lo === 0);
  return `
    <figure class="mt-10">
      <figcaption class="font-semibold">Model vs Jupiter, every sell</figcaption>
      <p class="mt-1 text-sm text-muted">Number of sells by error. Bins are narrow near zero and wide at the ends.</p>
      <div class="relative mt-6 flex h-44 items-end gap-0.5 border-b border-rule-2" role="group" aria-label="Histogram of errors">
        ${bars}
        <span class="pointer-events-none absolute inset-y-0 w-px bg-ink-2/50" style="left:calc(${(zero / a.histogram.length) * 100}% - 1px)" aria-hidden="true"></span>
      </div>
      <div class="relative mt-1 h-4 text-xs text-muted" aria-hidden="true">${a.histogram
        .map((b, i) => (b.lo != null && TICKS.includes(b.lo) ? `<span class="num absolute -translate-x-1/2" style="left:${(i / a.histogram.length) * 100}%">${b.lo === 0 ? "0" : signedPct(b.lo, 0)}</span>` : ""))
        .join("")}</div>
      <div class="mt-2 flex justify-between gap-4 text-xs text-muted">
        <span>← we said less (safe side)</span><span>we said more →</span>
      </div>
      <p class="num mt-3 min-h-5 text-sm text-ink-2" data-hist-readout aria-live="polite">Hover or tab through the bars for counts.</p>
    </figure>`;
}

function bindHistogram(box: HTMLElement): void {
  const out = box.querySelector<HTMLElement>("[data-hist-readout]")!;
  const initial = out.textContent;
  box.querySelectorAll<HTMLElement>(".hist-bar").forEach((bar) => {
    const show = () => (out.textContent = bar.dataset.tip!);
    const hide = () => (out.textContent = initial);
    bar.addEventListener("mouseenter", show);
    bar.addEventListener("focus", show);
    bar.addEventListener("mouseleave", hide);
    bar.addEventListener("blur", hide);
  });
}

function table(first: string, rows: [string, AccuracyStats][]): string {
  const body = rows
    .filter(([, r]) => r.n > 0)
    .map(
      ([label, r]) => `<tr class="border-b border-rule align-top">
        <th scope="row" class="py-3 pr-4 text-left font-normal text-ink">${label}</th>
        <td class="num py-3 pr-4 text-right text-ink-2">${r.n}</td>
        <td class="num py-3 pr-4 text-right text-ink">${pct(r.in_range_pct!, 0)}</td>
        <td class="num py-3 pr-4 text-right text-ink-2">${pct(r.median_abs_pct!, 2)}</td>
        <td class="num whitespace-nowrap py-3 pr-4 text-right text-ink-2">${signedPct(r.p10_pct!, 1)} … ${signedPct(r.p90_pct!, 1)}</td>
        <td class="num py-3 text-right text-ink-2">${r.median_range_width_pct != null ? pct(r.median_range_width_pct, 1) : "—"}</td>
      </tr>`,
    )
    .join("");
  return `<div class="mt-3 overflow-x-auto"><table class="w-full min-w-[40rem] text-sm">
    <thead><tr class="border-b border-rule-2 text-left">
      <th scope="col" class="label py-2 pr-4 font-normal">${first}</th>
      <th scope="col" class="label py-2 pr-4 text-right font-normal">Sells</th>
      <th scope="col" class="label py-2 pr-4 text-right font-normal">In range</th>
      <th scope="col" class="label py-2 pr-4 text-right font-normal">Typical error</th>
      <th scope="col" class="label py-2 pr-4 text-right font-normal">80% of sells</th>
      <th scope="col" class="label py-2 text-right font-normal" title="Median width of the range we showed, as a share of our estimate">Range width</th>
    </tr></thead><tbody>${body}</tbody></table></div>`;
}

/** Which way the misses went, per confidence level: an over-promise is the costly direction. */
function missDirection(a: Accuracy): string {
  const out = a.rows.filter((r) => r.in_range === false && r.jupiter_usd != null);
  if (!out.length) return "";
  const over = out.filter((r) => r.model_usd > r.jupiter_usd!);
  const levels = ["high", "medium", "low"]
    .map((c) => {
      const n = out.filter((r) => r.confidence === c);
      const o = n.filter((r) => r.model_usd > r.jupiter_usd!).length;
      return n.length ? `${c} ${o} of ${n.length}` : "";
    })
    .filter(Boolean)
    .join(", ");
  const lead =
    over.length === out.length
      ? `Every miss (${out.length} of ${a.rows.filter((r) => r.in_range != null).length} sells) promised more than Jupiter paid.`
      : `${over.length} of ${out.length} misses promised more than Jupiter paid (${levels}).`;
  return `<p class="mt-2 text-sm text-muted">${lead} That is the costly direction, so the product never shows our number alone: every estimate is checked against a live Jupiter quote, and when Jupiter pays less than our range, the headline switches to Jupiter's figure and confidence drops.</p>`;
}

function misses(a: Accuracy): string {
  // One row per token: its worst sell.
  const byToken = new Map<string, AccuracyRow>();
  for (const r of a.rows) {
    if (r.error_pct == null) continue;
    const prev = byToken.get(r.mint);
    if (!prev || Math.abs(r.error_pct) > Math.abs(prev.error_pct!)) byToken.set(r.mint, r);
  }
  const worst = [...byToken.values()].sort((x, y) => Math.abs(y.error_pct!) - Math.abs(x.error_pct!)).slice(0, 8);
  if (!worst.length) return "";
  return `
    <h3 class="mt-10 font-semibold">Largest misses</h3>
    <p class="mt-1 text-sm text-muted">The eight tokens where we were furthest from Jupiter (each token's worst sell), with the range we showed.</p>
    <div class="mt-3 overflow-x-auto"><table class="w-full min-w-[36rem] text-sm">
      <thead><tr class="border-b border-rule-2 text-left">
        <th scope="col" class="label py-2 pr-4 font-normal">Token</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Sell</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">We said</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Our range</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Jupiter</th>
        <th scope="col" class="label py-2 text-right font-normal">Error</th>
      </tr></thead>
      <tbody>${worst
        .map(
          (r) => `<tr class="border-b border-rule">
          <th scope="row" class="py-2.5 pr-4 text-left font-normal"><a class="link" href="${SOLSCAN_TOKEN}${esc(r.mint)}" target="_blank" rel="noopener">${esc(r.symbol)}</a>
            <span class="text-xs text-muted">${esc(CLASS_NAMES[r.pool_class]?.[0] ?? r.pool_class)}</span></th>
          <td class="num py-2.5 pr-4 text-right text-ink-2">${sizeLabel(r.size_usd)}</td>
          <td class="num py-2.5 pr-4 text-right text-ink">${usd(r.model_usd)}</td>
          <td class="num whitespace-nowrap py-2.5 pr-4 text-right text-muted">${usd(r.low_usd)}–${usd(r.high_usd)}</td>
          <td class="num py-2.5 pr-4 text-right text-ink">${usd(r.jupiter_usd!)}</td>
          <td class="num whitespace-nowrap py-2.5 text-right ${r.in_range ? "text-ink-2" : "loss"}">${r.error_pct! > 999 ? "Jupiter ≈ $0" : Math.abs(r.error_pct!) > 100 ? (r.error_pct! > 0 ? "over +100%" : "under −100%") : signedPct(r.error_pct, 1)}${r.in_range ? "" : " ✕"}</td>
        </tr>`,
        )
        .join("")}</tbody></table></div>
    <p class="mt-2 text-xs text-muted">✕ Jupiter was outside the range we showed. "Jupiter ≈ $0": Jupiter found no route that pays for the token while its pools show real liquidity; in the product this shows up as a flagged Jupiter check.</p>`;
}

function majors(a: Accuracy): string {
  const rows = a.majors ?? [];
  if (!rows.length) return "";
  const sizes = [...new Set(rows.map((r) => r.size_usd))].sort((x, y) => x - y);
  const tokens = [...new Map(rows.map((r) => [r.mint, r])).values()];
  const scored = rows.filter((r) => r.error_pct != null);
  const inRange = scored.filter((r) => r.in_range).length;
  const cell = (r: AccuracyMajor | undefined) => {
    if (!r) return `<td class="num py-2.5 pr-4 text-right text-muted">—</td>`;
    if (r.error_pct == null) return `<td class="num py-2.5 pr-4 text-right text-muted" title="No Jupiter quote">n/a</td>`;
    const tip = `We said ${usd(r.model_usd)} (${usd(r.low_usd)}–${usd(r.high_usd)}, ${r.confidence} confidence), Jupiter paid ${usd(r.jupiter_usd!)}`;
    return `<td class="num whitespace-nowrap py-2.5 pr-4 text-right ${r.in_range ? "text-ink-2" : "loss"}" title="${esc(tip)}">${signedPct(r.error_pct, 2)}${r.in_range ? "" : " ✕"}</td>`;
  };
  return `
    <h3 class="mt-10 font-semibold">Majors and stablecoins</h3>
    <p class="mt-1 text-sm text-muted">Measured in the same run at much larger sizes and kept out of every number above, so deep tokens can't flatter the sample.
      Jupiter was inside our range on <span class="num text-ink-2">${inRange} of ${scored.length}</span> sells. Hover a cell for the dollar figures.</p>
    <div class="mt-3 overflow-x-auto"><table class="w-full min-w-[32rem] text-sm">
      <thead><tr class="border-b border-rule-2 text-left">
        <th scope="col" class="label py-2 pr-4 font-normal">Token</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Liquidity</th>
        ${sizes.map((s) => `<th scope="col" class="label py-2 pr-4 text-right font-normal">Sell ${sizeLabel(s)}</th>`).join("")}
      </tr></thead>
      <tbody>${tokens
        .map(
          (t) => `<tr class="border-b border-rule">
          <th scope="row" class="py-2.5 pr-4 text-left font-normal"><a class="link" href="${SOLSCAN_TOKEN}${esc(t.mint)}" target="_blank" rel="noopener">${esc(t.symbol)}</a></th>
          <td class="num py-2.5 pr-4 text-right text-muted">${t.liquidity_usd != null ? usd(t.liquidity_usd, { compact: true }) : "—"}</td>
          ${sizes.map((s) => cell(rows.find((r) => r.mint === t.mint && r.size_usd === s))).join("")}
        </tr>`,
        )
        .join("")}</tbody></table></div>
    <p class="mt-2 text-xs text-muted">Error = model ÷ Jupiter − 1. ✕ Jupiter was outside the range we showed. n/a: Jupiter returned no quote. USDC is quoted into USDT.
      Liquidity is the total across the pools we can see. Every miss is a $1M sell. For BONK and PYTH that is larger than all their pools combined: we mark it low confidence, but the model still finds more depth than Jupiter pays for. RAY at $1M lands just past our range.
      In the product, a live Jupiter quote outside our range widens the range to include it, so these gaps would not be shown as they are here.</p>`;
}

/** The pre-trade check's round trip (buy, then sell straight back) against Jupiter's two quotes. */
function roundTrips(a: Accuracy): string {
  const rt = a.round_trips;
  if (!rt || !rt.overall.n) return "";
  const o = rt.overall;
  const date = new Date(rt.created).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  const misses = rt.rows.filter((r) => !r.in_range).sort((x, y) => Math.abs(y.gap_pp) - Math.abs(x.gap_pp));
  const below = misses.filter((r) => r.vs_range === "below");
  const pp = (v: number) => `${v.toFixed(2)} pp`;
  return `
    <h3 class="mt-10 font-semibold">Round trips: buy, then sell into the same pools right after</h3>
    <p class="mt-1 text-sm text-muted">The pre-trade check's number, measured on its own (${date}, ${new Set(rt.rows.map((r) => r.mint)).size} tokens not used for tuning).
      We buy $500 and $5,000 with USDC in the model and sell the tokens back; Jupiter quotes the same buy and then sells the tokens it would have given.
      Gap = our round-trip loss minus Jupiter's, in percentage points.</p>
    <div class="mt-3 overflow-x-auto"><table class="w-full min-w-[28rem] text-sm">
      <thead><tr class="border-b border-rule-2 text-left">
        <th scope="col" class="label py-2 pr-4 font-normal">Buy size</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Round trips</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Jupiter inside our range</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Median gap</th>
        <th scope="col" class="label py-2 text-right font-normal">Typical round trip</th>
      </tr></thead>
      <tbody>${[...rt.by_size.map((r) => [sizeLabel(r.size_usd), r] as const), ["All", o] as const]
        .filter(([, r]) => r.n)
        .map(
          ([label, r]) => `<tr class="border-b border-rule">
          <th scope="row" class="py-2.5 pr-4 text-left font-normal text-ink">${label}</th>
          <td class="num py-2.5 pr-4 text-right text-ink-2">${r.n}</td>
          <td class="num py-2.5 pr-4 text-right text-ink">${pct(r.in_range_pct!, 0)}</td>
          <td class="num py-2.5 pr-4 text-right text-ink-2">${pp(r.median_abs_gap_pp!)}</td>
          <td class="num py-2.5 text-right text-muted">${pct(r.median_jupiter_round_trip_pct!, 1)}</td></tr>`,
        )
        .join("")}</tbody></table></div>
    <p class="mt-2 text-xs text-muted">${misses.length ? `Outside our range: ${misses.length}. ` : ""}${below.length ? `Where Jupiter costs more than our range (${below.map((r) => `${esc(r.symbol)} ${sizeLabel(r.size_usd)} ${pp(r.gap_pp)}`).join(", ")}), the check shows Jupiter's figure instead of ours; the rest are on the safe side.` : ""}
      Two fixes came out of earlier round-trip runs on other tokens the same day: the range of a cheap round trip had shrunk to a point (now at least ±0.25% of the trade), and tokens paired with another token (ADAM / WBTC, which Jupiter reaches via USDC → cbBTC → WBTC) pay that token's spread both ways, which the range now keeps.</p>`;
}

const EDGE_GROUPS: Record<AccuracyEdge["group"], [string, string]> = {
  bonding: ["Still on the pump.fun bonding curve", "Most traded first. These have no pool yet, only pump.fun's own curve, which we don't model."],
  dead: ["Dead tokens", "Pools with $5K–500K in balances, no trades in 24 hours, older than 30 days (CoinGecko megafilter)."],
};

function edgeShown(e: AccuracyEdge): string {
  if (e.likely_spam) return `<span class="text-muted">likely spam, left out</span>`;
  if (e.status === "not_tradable") return `<span class="text-muted">blocked by Jupiter · $0</span>`;
  if (e.status === "no_route") return `<span class="text-muted">no route at any size · $0</span>`;
  if (e.status === "jupiter_only") return `${usd(e.shown_usd)} <span class="text-muted">Jupiter's quote</span>`;
  return `${usd(e.shown_usd)} <span class="text-muted">${e.confidence ?? ""}</span>`;
}

function edgeCases(a: Accuracy): string {
  const rows = a.edge_cases ?? [];
  if (!rows.length) return "";
  const over = rows.filter((e) => e.outcome === "overstated").length;
  const date = a.edge_cases_created ? new Date(a.edge_cases_created).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "";
  const table = (group: AccuracyEdge["group"]) => {
    const rs = rows.filter((e) => e.group === group);
    if (!rs.length) return "";
    const [title, hint] = EDGE_GROUPS[group];
    return `<div class="min-w-0"><h4 class="font-medium text-ink">${title}</h4><p class="mt-1 text-xs text-muted">${hint}</p>
      <div class="mt-2 overflow-x-auto"><table class="w-full text-sm">
      <thead><tr class="border-b border-rule-2 text-left"><th scope="col" class="label py-2 pr-4 font-normal">Token</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">We show</th><th scope="col" class="label py-2 text-right font-normal">Jupiter</th></tr></thead>
      <tbody>${rs
        .map(
          (e) => `<tr class="border-b border-rule">
          <th scope="row" class="py-2 pr-4 text-left font-normal"><a class="link" href="${SOLSCAN_TOKEN}${esc(e.mint)}" target="_blank" rel="noopener">${esc(e.symbol)}</a></th>
          <td class="num whitespace-nowrap py-2 pr-4 text-right ${e.outcome === "overstated" ? "loss" : "text-ink-2"}">${edgeShown(e)}</td>
          <td class="num whitespace-nowrap py-2 text-right ${e.jupiter_usd == null ? "text-faint" : "text-ink-2"}"${e.outcome === "unconfirmed" ? ` title="Jupiter has no route for the whole $1,000, only for smaller amounts; the page shows our figure at low confidence and says so."` : ""}>${e.jupiter_usd == null ? (e.outcome === "unconfirmed" ? "only smaller sizes" : "no route") : usd(e.jupiter_usd)}</td>
        </tr>`,
        )
        .join("")}</tbody></table></div></div>`;
  };
  return `
    <h3 class="mt-10 font-semibold">Tokens the model can't price well</h3>
    <p class="mt-1 text-sm text-muted">A $1,000 position in each, run through the same code as a wallet row${date ? ` (${date})` : ""}, so this is what the page would show, after every Jupiter check.
      The question here isn't how close the model is but whether the page ever promises money that isn't there:
      it shows more than Jupiter pays (by over 5%) on <span class="num text-ink-2">${over} of ${rows.length}</span>.</p>
    <div class="mt-4 grid gap-8 lg:grid-cols-2">${table("bonding")}${table("dead")}</div>
    <p class="mt-3 text-xs text-muted">The first run of this check found one: a copycat "USDC" whose pool reports $400K, which Jupiter won't route even for $1. We showed $854 for it.
      Now, when Jupiter has no route for a whole position, we ask about a $10 piece; if that fails too, the position counts as $0.
      "Only smaller sizes": the position is bigger than everything in the token's pools, Jupiter can't fill it, and the page marks our figure low confidence.</p>`;
}

function step(n: number, title: string, body: string): string {
  return `<li class="grid grid-cols-[2rem_minmax(0,1fr)] gap-x-3 border-t border-rule py-5">
    <span class="num pt-0.5 text-sm text-faint">${n}</span>
    <div class="min-w-0"><h3 class="font-semibold text-ink">${title}</h3><div class="mt-2 space-y-3 text-ink-2">${body}</div></div></li>`;
}

function formula(text: string): string {
  return `<p class="num overflow-x-auto rounded-[var(--radius-ctl)] border border-rule bg-paper-2 px-4 py-3 text-sm text-ink">${text}</p>`;
}

function modelSection(): string {
  return `
  <section id="model" class="mt-16 scroll-mt-8">
    <h2 class="font-display text-2xl font-semibold">How an exit is estimated</h2>
    <p class="mt-3 text-ink-2">
      The price on screen is the price of the last small trade. Selling a real amount pushes the price down as you go,
      because each pool has a limited stock of SOL or USDC to pay you with. The gap is the <em>price impact</em>.
    </p>
    <ol class="mt-6 border-b border-rule">
      ${step(1, "Find every pool", `<p>We list every pool the token trades in on CoinGecko, against SOL, USDC, or any other token. Pump.fun bonding curves (tokens that haven't graduated yet) are skipped: they aren't pools.</p>`)}
      ${step(2, "Read the balances and fees", `<p>For each pool: how many tokens and how much SOL/USDC it holds right now, and the swap fee. Classic pools (Raydium AMM v4 and CPMM, PumpSwap) are read straight from their accounts on the Solana blockchain: the two vault balances minus fees waiting to be collected, Raydium's fee, and PumpSwap's virtual SOL reserve, which pump.fun requires quotes to include. Concentrated pools are read level by level: for Orca Whirlpool and Raydium CLMM, the liquidity at the current price plus every tick around it where liquidity starts or stops; for Meteora DLMM, every price bin around the active one and what it holds. Their fees are read too, including the part that rises as a swap moves the price (DLMM's volatility fee, Whirlpool's adaptive fee), recomputed for each bin or tick group the way the pool program does. Balances of other pools come from CoinGecko. A pool paired with an unchecked token worth 20× or more of the side you sell is skipped: it prices that token off itself (on 11 Dec 2026, IOTA / SOL held $13.9M of IOTA against 301 SOL). Fees come from the pool or its config account, PumpSwap's published fee table (1.25% down to 0.30% as the coin's market cap grows; a pool with a coin creator set is a pump.fun graduate), the pool's name, or the DEX default. Tokens that charge a transfer fee (Token-2022) have it added on top, read directly from the Solana blockchain. A pool paired with another token (PUMP, WBTC, …) also pays the second swap, from that token into SOL or USDC: 0.3%, measured from Jupiter's own prices on such tokens (half the gap between buying and selling $20 was 0.62%, against 0.30% of first-pool fees).</p>`)}
      ${step(3, "Drop dead pools, line up the rest", `<p>A pool whose price is more than 1.5× away from the market price can't absorb a sell (its liquidity has moved out of range), so it's dropped. The rest are re-centred on one reference price: the live price of the pools read on-chain that trade against SOL, USDC or USDT, each weighted by the SOL/USDC it could pay a seller (a concentrated pool whose price left its range holds only the token and gets no say), or CoinGecko's market price when there are none. SOL and USDC are converted at CoinGecko's current aggregated price. Both matter: on 10 Dec 2026 CoinGecko's pool data valued SOL 3.7% above the market, and the model inherited that gap until we stopped using it.</p>`)}
      ${step(4, "Price the sell in each pool", `<p>For a classic pool holding <span class="num">x</span> tokens and <span class="num">y</span> SOL/USDC, with fee <span class="num">f</span>, selling <span class="num">a</span> tokens returns:</p>
        ${formula("out = y · a(1 − f) / (x + a(1 − f))")}
        <p>A concentrated pool between two ticks behaves like a classic pool with <span class="num">x = L / √P</span> and <span class="num">y = L · √P</span>; at each tick the liquidity <span class="num">L</span> changes by what that tick adds or removes. We walk that curve away from the price in small steps (0.01% near the price, up to 1% further out), and a DLMM pool bin by bin at each bin's fixed price, each step with its own fee. A sell fills the steps in order, as the pool would. Checked on 13 Dec 2026 against Jupiter quotes restricted to the same single pool: RBLX's Whirlpool matched within 0.01% from $100 to $20,000, where the active-liquidity stand-in we used before was 7.7% too high; a PYTH Raydium CLMM pool matched to 0.0001% on 4.5M tokens. Other concentrated pools use the formula on their balances as a stand-in. Pools paired with another token are priced in two steps, through that token. When that token is thin and unchecked, the pool can pay out at most half of the token's liquidity outside the pool, and is dropped if there is almost none: otherwise a pool could "pay" in a token nobody can sell.</p>`)}
      ${step(5, "Split the sell like a router", `<p>A swap router sends each part of your sell to whichever pool pays most for it. We do the same: the sell is split so that every pool used ends at the same marginal price, which is the best total any split can get with these curves. This is the <em>you'd get</em> figure.</p>
        ${formula("loss = 1 − you'd get / (amount × price on screen)")}
        <p>The same split, run in reverse with a bisection search, gives the largest sell that stays within a 1%, 3% or 5% loss. <em>Max safe size</em> on a token page is the same search over a round trip: the largest buy whose entry plus a later exit, both at today's price and liquidity, loses at most that much in total.</p>
        <p><em>Exit plan</em>: when a position is too big to sell within 3% at once, we split it into sells of that 3% size and add up what each returns. That assumes traders refill the pools between your sells, which they usually do on active tokens and nothing guarantees. The pace caps each day at 10% of the token's 24h trading volume, so you're never most of the market. The card also shows the other end: if nobody trades between your sells, each piece sells into what the last one left, and on these pools (constant-product curves and tick/bin books move only with trades) the pieces add up to exactly one big sell, so splitting saves nothing. The truth sits between the two. The first piece can be sold from the card through a blink, and checked against Jupiter's live quote for that size first.</p>`)}
      ${step(6, "Put a range on it", `<p>Each pool adds its own error band, weighted by how much of the sell it takes:</p>
        <ul class="list-disc space-y-1 pl-5 text-sm">
          <li>every pool: −2% / +1.5% for price error between data sources; classic pools read on-chain, whose reserves and price are exact: −1.25% / +0.75%;</li>
          <li>classic pools: widened by 8% down and 5% up per unit of sell size ÷ pool liquidity;</li>
          <li>concentrated pools: upside widened by 2.5× sell size ÷ liquidity (hidden ranges usually pay more, not less);</li>
          <li>routed via a liquid token: −5% / +12%; via a thin one (under $1M of its own liquidity): −25% / +3%.</li>
        </ul>
        <p>The top of the range never goes above the paper value plus 1.5%. Confidence is <em>high</em> when 90% or more of the money comes from classic pools, <em>medium</em> otherwise, and <em>low</em> when inputs are missing: no trades in 24 hours, or a sell bigger than all the liquidity CoinGecko sees (range at least ±25%).</p>`)}
      ${step(7, "Check it against Jupiter", `<p>For every full-position estimate, round trip and sell quote we also ask Jupiter for a live quote and show both. We never show a headline above what Jupiter pays, or a range that leaves out its quote: whenever Jupiter pays less than our estimate (by 0.1% or more), the headline is Jupiter's figure; when it falls outside our range, the range is also widened to cover it and confidence drops (to low when they differ by more than 3%). The accuracy figures above score the pool model alone, before this step. A gap over 20% is flagged. If Jupiter refuses to trade the token, the position is shown as blocked and counted as $0. If Jupiter has no route for the whole position, we ask about $10 of it: no route there either counts as $0; a route for the small piece means the position is bigger than the pools can fill, and our figure is shown at low confidence. If we find no pools but Jupiter has a route, we show Jupiter's number.</p>`)}
    </ol>
  </section>`;
}

function receiptSection(): string {
  return `
  <section id="receipt" class="mt-16 scroll-mt-8">
    <h2 class="font-display text-2xl font-semibold">Slippage receipt</h2>
    <p class="mt-3 text-ink-2">The exit report looks forward; the receipt looks back: what a wallet's own swaps of the last 30 days paid over the market price at the moment they were made.</p>
    <ol class="mt-6 border-b border-rule">
      ${step(1, "Read the wallet's swaps", `<p>CoinGecko lists every DEX trade the wallet made in the window, one record per pool: a swap routed SOL → USDC → token is one transaction with two legs. We group legs by transaction and check the largest 40 swaps (each leg costs one more call); the page says what share of the wallet's volume that covers.</p>`)}
      ${step(2, "Find the price just before", `<p>A swap's own fill is moved by the swap itself, so the reference has to come from before it. For each leg we read the same pool's trades in the 15 minutes before and keep only those in <em>earlier blocks</em>: anything in the same block, the swap itself or a sandwich around it, never sets the reference. A buy fills above the pool's mid price and a sell below it, so the reference is the average of the pool's last buy and last sell:</p>
        ${formula("mid = (last buy price + last sell price) / 2")}
        <p>Prices are in the pool's own quote token (SOL, USDC…), as CoinGecko reports them, so a move in SOL's dollar price between the two trades doesn't count as slippage.</p>`)}
      ${step(3, "Price the gap", `<p>For a leg of <span class="num">V</span> dollars filled at price <span class="num">p</span>:</p>
        ${formula("buy: overpaid = V · (1 − mid / p)    sell: overpaid = V · (mid / p − 1)")}
        <p>A swap's cost is the sum over its legs, as a share of its largest leg. It includes the pool fee, the swap's own price impact, and anything that moved the price against it in between, including a sandwich. It doesn't include fees taken outside the pool, such as a trading bot's or a wallet's swap fee. A negative figure means the swap did better than the price before it.</p>`)}
      ${step(4, "Count only what we can stand behind", `<p><em>High</em>: the pool traded both ways within a minute before the swap. <em>Medium</em>: within 5 minutes. <em>Low</em>: the last trades were one-sided or older, so the price may simply have drifted in a thin pool; these swaps are listed, greyed, and left out of the total. A swap with no pool trade in the 15 minutes before has no reference at all and is left out too.</p>`)}
    </ol>
  </section>`;
}

function riskSection(): string {
  const checks: [string, string][] = [
    ["Mint authority", "Someone can still create new tokens and dilute holders."],
    ["Freeze authority", "Someone can freeze your token account so you can't sell."],
    ["Transfer fee", "A Token-2022 fee taken on every transfer, flagged from 1%, and whether the issuer can raise it."],
    ["Honeypot", "CoinGecko's check for tokens that can be bought but not sold."],
    ["Top-10 holders", "Share of supply in the ten largest wallets, not counting labelled pools or your own wallet. Medium from 25%, high from 50%."],
    ["You're a top holder", "Your position is large enough that your own sell is the market."],
    ["Thin liquidity", "All pools together hold under $50K (medium) or under $10K (high)."],
    ["Exit cost", "What your size loses getting out (whole position, or the pre-trade round trip): medium from 10%, high from 30%."],
    ["Developer share", "Share of supply the creator still holds: flagged from 5%."],
    ["Liquidity pulled", "Liquidity removed from PumpSwap pools in the last 7 days, as a share of what was there: medium from 10%, high from 30%."],
  ];
  return `
  <section id="risk" class="mt-16 scroll-mt-8">
    <h2 class="font-display text-2xl font-semibold">Risk checks</h2>
    <p class="mt-3 text-ink-2">Facts about the token that can make an exit worse than the numbers suggest. Each check is <em>passed</em>, <em>flagged</em>, or <em>unavailable</em> when the data isn't there. We never count missing data as a pass.</p>
    <dl class="mt-5 border-t border-rule">${checks
      .map(
        ([k, v]) => `<div class="grid gap-1 border-b border-rule py-3 sm:grid-cols-[11rem_minmax(0,1fr)] sm:gap-6">
        <dt class="text-ink">${k}</dt><dd class="text-sm text-ink-2">${v}</dd></div>`,
      )
      .join("")}</dl>
    <h3 class="mt-10 font-semibold">Market cap vs what the pools can pay</h3>
    <p class="mt-2 text-sm text-ink-2">Token pages put CoinGecko's market cap (<code class="num">market_cap_usd</code>; when CoinGecko has no verified figure, <code class="num">fdv_usd</code>, labelled FDV) next to the largest single sell our curve says loses at most 5%, across every pool we model: <code class="num">share = largest sell within 5% / market cap</code>. Both come from the same <code class="num">tokens/{mint}</code> and pool data as the rest of the page. Venues CoinGecko doesn't list (some order books and private market makers Jupiter routes to) aren't in it, so on large tokens the real figure can be higher.</p>
    <h3 class="mt-10 font-semibold">If the biggest pool were pulled</h3>
    <p class="mt-2 text-sm text-ink-2">A stress scenario, not a forecast. We take the pool holding the most liquidity among those the sell can use, remove it, and run the same sell (your whole position, or the tokens a pre-trade buy would get you) through the pool model on what's left: <code class="num">drop = 1 − sell without it / sell with every pool</code>. Both sides are the pool model, before any Jupiter adjustment, so the headline can differ slightly. With a single pool the answer is that there is no way out. Next to it we show how much of that pool's LP is locked or burned, from CoinGecko's <code class="num">locked_liquidity_percentage</code> (updated daily): near 100% makes the scenario unlikely for that pool, and when CoinGecko has no figure we say the status is unknown rather than guess. Concentrated pools (Orca, Raydium CLMM, Meteora) hold liquidity as positions, not LP tokens, so they read as unlocked.</p>
    <h3 class="mt-10 font-semibold">What a wallet total counts</h3>
    <p class="mt-2 text-sm text-ink-2">USDC and USDT count at face value. SOL is a position like any other: it has an exit cost, small as it is.
      Holdings CoinGecko flags as honeypots, or whose pools hold under $1,000 in total, are left out of both "on paper" and "you'd get" and listed apart as likely spam: airdropped tokens often carry a price with nothing behind it.
      A token Jupiter refuses to route but that has real pools stays in, as a 100% loss. Holdings under $1 are dust and skipped.</p>
  </section>`;
}

function sourcesSection(): string {
  return `
  <section id="sources" class="mt-16 scroll-mt-8">
    <h2 class="font-display text-2xl font-semibold">Data sources</h2>
    <p class="mt-3 text-ink-2">Market and pool data come from the <a class="link" href="https://www.coingecko.com/en/api" target="_blank" rel="noopener">CoinGecko API</a> (onchain endpoints), cached for about a minute. Nothing is estimated where data is missing: the product says <em>insufficient data</em> instead.</p>
    <p class="mt-3 text-ink-2"><strong class="font-medium text-ink">Every number is checkable.</strong> Each report lists the calls it was built from under its headline figures (<em>Sources</em>): provider, endpoint, when the answer arrived (for a cached answer, when it was first fetched) and a public page with the same data: GeckoTerminal for CoinGecko data, Solscan for on-chain accounts, and the Jupiter quote URL itself, which opens as-is. The same list is in every API response as <code class="num">meta.sources</code>. API keys never appear in it: CoinGecko's travels in a header, and our RPC provider's URL is left out.</p>
    <div class="mt-5 overflow-x-auto"><table class="w-full min-w-[36rem] text-sm">
      <thead><tr class="border-b border-rule-2 text-left">
        <th scope="col" class="label py-2 pr-4 font-normal">Source</th>
        <th scope="col" class="label py-2 pr-4 font-normal">Endpoint</th>
        <th scope="col" class="label py-2 font-normal">Used for</th>
      </tr></thead>
      <tbody>${SOURCES.map(
        ([s, e, u]) => `<tr class="border-b border-rule align-top">
        <td class="py-2.5 pr-4 text-ink">${s}</td>
        <td class="num py-2.5 pr-4 text-xs text-ink-2 [overflow-wrap:anywhere]">${esc(e)}</td>
        <td class="py-2.5 text-ink-2">${u}</td></tr>`,
      ).join("")}</tbody></table></div>
  </section>`;
}
