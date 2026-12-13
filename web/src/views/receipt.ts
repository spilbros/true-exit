import { api, ApiError, type ReceiptLeg, type ReceiptReport, type ReceiptSwap } from "../api";
import { esc, pct, sev, short, usd } from "../format";
import { confidenceChip, errorBox, retryable, skeleton, sourcesLine } from "../ui";

type Cleanup = () => void;

const SYMBOL_MAX = 12;

/** Slippage receipt: what a wallet's own swaps paid over the pool price just before each one. */
export function renderReceipt(view: HTMLElement, wallet: string): Cleanup {
  let alive = true;
  const load = async () => {
    view.innerHTML = loadingState(wallet);
    try {
      const r = await api.receipt(wallet);
      if (!alive) return;
      view.innerHTML = r.swaps_found ? receiptView(r) : emptyView(r);
    } catch (e) {
      if (!alive) return;
      view.innerHTML = errorBox(e instanceof ApiError ? e.message : "Something went wrong loading this wallet's swaps.", retryable(e) ? "Try again" : null);
      view.querySelector("[data-retry]")?.addEventListener("click", load);
    }
  };
  load();
  return () => {
    alive = false;
  };
}

function header(wallet: string): string {
  return `<p class="label">Slippage receipt · wallet <a class="link num normal-case" href="https://solscan.io/account/${esc(wallet)}" target="_blank" rel="noopener">${esc(short(wallet))}</a>
    · <a class="link normal-case" href="/wallet/${esc(wallet)}" data-nav>exit report</a></p>`;
}

function loadingState(wallet: string): string {
  return `<div aria-busy="true">
    ${header(wallet)}
    <div class="mt-6 space-y-4">${skeleton(["h-24 w-2/3 max-w-lg", "w-1/2 max-w-sm"])}</div>
    <p class="mt-8 text-sm text-muted">Reading this wallet's swaps of the last 30 days, then each pool's trades just before every swap. The first look takes up to 15 seconds.</p>
    <div class="mt-10 space-y-3">${skeleton(["w-full", "w-full", "w-full"])}</div>
  </div>`;
}

function emptyView(r: ReceiptReport): string {
  return `<section class="reveal">${header(r.wallet)}
    <h1 class="mt-4 font-display text-3xl font-semibold">No swaps in the last ${r.days} days.</h1>
    <p class="mt-3 max-w-2xl text-ink-2">CoinGecko has no DEX trades from this wallet in that window, so there is nothing to put on a receipt.</p></section>`;
}

const sym = (s: string) => esc(s.length > SYMBOL_MAX ? s.slice(0, SYMBOL_MAX - 1) + "…" : s);

function ago(s: number | null): string {
  if (s == null) return "—";
  if (s < 90) return `${Math.round(s)} s`;
  return `${Math.round(s / 60)} min`;
}

function unitPrice(v: number | null, unit: string): string {
  if (v == null) return "—";
  return `${v >= 1 ? v.toFixed(4) : Number(v.toPrecision(4)).toString()} ${esc(unit)}`;
}

function costText(usdV: number | null, pctV: number | null): string {
  if (usdV == null) return `<span class="text-muted">no reference</span>`;
  if (usdV < 0) return `<span class="num gain">+${usd(-usdV)}</span> <span class="text-xs text-muted">better</span>`;
  return `<span class="num ${sev(pctV)}">−${usd(usdV)}</span> <span class="num text-xs text-muted">${pct(pctV)}</span>`;
}

function receiptView(r: ReceiptReport): string {
  const counted = r.swaps.filter((s) => s.confidence === "high" || s.confidence === "medium");
  const worst = counted.filter((s) => (s.cost_usd ?? 0) > 0).slice(0, 3);
  const coverage = r.volume_found_usd ? (r.volume_checked_usd / r.volume_found_usd) * 100 : 0;
  return `
  <section class="reveal">
    ${header(r.wallet)}
    <div class="mt-4 flex flex-wrap items-end gap-x-8 gap-y-3">
      <p class="num text-figure font-medium ${r.overpaid_usd > 0 ? sev(r.overpaid_pct) : "gain"}" data-figure>${r.overpaid_usd >= 0 ? "" : "+"}${usd(Math.abs(r.overpaid_usd))}</p>
      <h1 class="max-w-lg pb-2 text-2xl font-medium sm:text-3xl">is what ${r.counted_swaps} of your largest swaps ${r.overpaid_usd >= 0 ? "paid over" : "beat"} the market price.</h1>
    </div>
    <p class="mt-4 max-w-3xl text-ink-2"><span class="num">${pct(r.overpaid_pct)}</span> of <span class="num">${usd(r.counted_volume_usd)}</span> traded, against each pool's price in the blocks just before your swap. That covers pool fees, your own price impact, and anything that moved the price against you in between.</p>
    ${sourcesLine(r.meta.sources, ["trades"])}
    <dl class="mt-10 grid border-b border-rule sm:grid-cols-2 sm:gap-x-8 lg:grid-cols-4">
      <div class="border-t border-rule py-4">
        <dt class="label">Swaps in ${r.days} days</dt>
        <dd class="num mt-1 text-xl text-ink">${r.swaps_found} <span class="text-base text-muted">· ${usd(r.volume_found_usd)}</span></dd>
      </div>
      <div class="border-t border-rule py-4">
        <dt class="label" title="Each leg of a swap costs one CoinGecko call for the pool's earlier trades, so we check the largest swaps.">Checked: the largest ${r.swaps_checked}</dt>
        <dd class="num mt-1 text-xl text-ink">${usd(r.volume_checked_usd)} <span class="text-base text-muted">· ${pct(coverage, 0)} of volume</span></dd>
      </div>
      <div class="border-t border-rule py-4">
        <dt class="label" title="The pool traded both ways within 5 minutes before the swap, so its price just before is known.">Counted, fresh reference</dt>
        <dd class="num mt-1 text-xl text-ink">${r.counted_swaps} swaps</dd>
      </div>
      <div class="border-t border-rule py-4">
        <dt class="label" title="Low: the pool's last trades were one-sided or older than 5 minutes, so the price before is a guess. No reference: the pool didn't trade in the 15 minutes before.">Left out of the total</dt>
        <dd class="num mt-1 text-xl text-ink">${r.low_swaps + r.unscored_swaps} <span class="text-base text-muted">· ${r.low_swaps} low, ${r.unscored_swaps} no reference</span></dd>
      </div>
    </dl>
    ${
      worst.length
        ? `<p class="mt-6 text-ink-2">Most expensive: ${worst
            .map((s) => `<span class="whitespace-nowrap">${sym(s.paid_symbol)} → ${sym(s.got_symbol)} <span class="num loss">−${usd(s.cost_usd!)}</span></span>`)
            .join(" · ")}</p>`
        : ""
    }
  </section>

  <section class="mt-14">
    <h2 class="text-xl font-medium">Your largest swaps, most overpaid first</h2>
    <p class="mt-1 text-sm text-muted">Open a swap to see each pool it went through: the price you got and the pool's price just before.</p>
    <div class="mt-5 border-t border-rule">
      <div class="label hidden grid-cols-[7rem_minmax(0,1.6fr)_repeat(2,minmax(0,1fr))_7rem] gap-4 border-b border-rule px-3 py-2 md:grid">
        <span>When</span><span>Swap</span><span class="text-right">Size</span><span class="text-right">Overpaid</span><span class="text-right">Confidence</span>
      </div>
      ${r.swaps.map(swapRow).join("")}
    </div>
    <p class="mt-6 max-w-3xl text-sm text-muted">Each swap is priced pool by pool: the price it filled at against the average of the pool's last buy and last sell in earlier blocks (a buy fills above the mid, a sell below it). Prices are in the pool's own quote token, so a move in SOL's dollar price doesn't count. Platform fees taken outside the pool (trading bots, wallet swap fees) are not in these numbers. <a class="link" href="/methodology#receipt" data-nav>How the receipt works</a></p>
  </section>`;
}

function swapRow(s: ReceiptSwap): string {
  const when = s.time.slice(5, 16).replace("T", " ");
  const muted = s.confidence === "high" || s.confidence === "medium" ? "" : " opacity-70";
  return `<details class="group border-b border-rule${muted}">
    <summary class="row grid cursor-pointer grid-cols-[minmax(0,1.5fr)_repeat(2,minmax(0,1fr))] items-center gap-3 px-3 py-3 md:grid-cols-[7rem_minmax(0,1.6fr)_repeat(2,minmax(0,1fr))_7rem] md:gap-4">
      <span class="num hidden text-sm text-muted md:block">${esc(when)}</span>
      <span class="min-w-0 truncate"><span class="text-ink">${sym(s.paid_symbol)} → ${sym(s.got_symbol)}</span> <span class="num block text-xs text-muted md:hidden">${esc(when)} UTC</span></span>
      <span class="num text-right text-sm sm:text-base">${usd(s.volume_usd)}</span>
      <span class="text-right text-sm sm:text-base">${costText(s.cost_usd, s.cost_pct)}</span>
      <span class="hidden text-right md:block">${s.confidence ? confidenceChip(s.confidence, [], true) : ""}</span>
    </summary>
    <div class="px-3 pb-4">
      <table class="w-full text-sm">
        <thead><tr class="text-left text-xs text-muted"><th class="pb-1 font-normal">Pool</th><th class="pb-1 text-right font-normal">You got</th><th class="pb-1 text-right font-normal">Just before</th><th class="hidden pb-1 text-right font-normal sm:table-cell">Before by</th><th class="pb-1 text-right font-normal">Cost</th></tr></thead>
        <tbody>${s.legs.map(legRow).join("")}</tbody>
      </table>
      <p class="mt-2 text-xs text-muted"><a class="link" href="https://solscan.io/tx/${esc(s.tx)}" target="_blank" rel="noopener">Transaction on Solscan ↗</a>${s.confidence ? ` · ${confidenceChip(s.confidence, [], true)}` : ""}</p>
    </div>
  </details>`;
}

function legRow(l: ReceiptLeg): string {
  const pool = `<a class="link" href="https://www.geckoterminal.com/solana/pools/${esc(l.pool)}" target="_blank" rel="noopener">${esc(l.dex ?? "pool")}</a>`;
  const side = l.side === "buy" ? "bought" : "sold";
  return `<tr class="border-t border-rule align-top">
    <td class="py-1.5">${pool} <span class="block text-xs text-muted">${side} ${sym(l.token_symbol)} · ${usd(l.volume_usd)}${l.two_sided === false ? " · one-sided reference" : ""}</span></td>
    <td class="num py-1.5 text-right">${unitPrice(l.fill_price, l.price_unit)}</td>
    <td class="num py-1.5 text-right text-muted">${unitPrice(l.ref_price, l.price_unit)}</td>
    <td class="num hidden py-1.5 text-right text-muted sm:table-cell">${ago(l.ref_age_s)}</td>
    <td class="py-1.5 text-right">${costText(l.cost_usd, l.cost_usd != null ? (l.cost_usd / l.volume_usd) * 100 : null)}</td>
  </tr>`;
}
