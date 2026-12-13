import { ApiError, api, type ExitPlan, type Holding, type PortfolioReport, type SellQuote } from "../api";
import { SizeChart, interpolate } from "../chart";
import { esc, lossText, pct, price, sev, short, signedPct, tokens, usd } from "../format";
import type { Cleanup } from "../main";
import {
  checkGrid,
  confidenceChip,
  errorBox,
  retryable,
  flagList,
  gapText,
  jupiterLine,
  jupiterSwapUrl,
  pullLine,
  sourcesLine,
  metaLine,
  poolTable,
  rangeText,
  skeleton,
  priceSource,
  rangeChip,
  safePref,
  budgetToggle,
  type SafeBudget,
  exitFeePct,
  feeDominated,
  limitValue,
} from "../ui";

const QUOTE_DEBOUNCE_MS = 400;

const CUSTODY_PAPER_USD = 100_000_000; // no trader's wallet; an exchange or custodian

export function renderWallet(view: HTMLElement, wallet: string): Cleanup {
  const charts = new Map<string, SizeChart>();
  const aborts = new Set<AbortController>();
  let alive = true;

  const load = async () => {
    view.innerHTML = loadingState(wallet);
    try {
      const report = await api.portfolio(wallet);
      if (!alive) return;
      view.innerHTML = reportView(report);
      bindRows(view, report);
      bindSafe(view, report);
    } catch (e) {
      if (!alive) return;
      view.innerHTML = errorBox(e instanceof ApiError ? e.message : "Something went wrong loading this wallet.", retryable(e) ? "Try again" : null);
      view.querySelector("[data-retry]")?.addEventListener("click", load);
    }
  };

  function bindRows(scope: HTMLElement, report: PortfolioReport) {
    scope.querySelectorAll<HTMLButtonElement>("[data-row]").forEach((btn) => {
      btn.addEventListener("click", () => toggle(btn.dataset.row!));
    });
    const jump = (mint: string, smooth: boolean) => {
      const row = scope.querySelector<HTMLElement>(`[data-row="${CSS.escape(mint)}"]`);
      if (!row) return;
      if (row.getAttribute("aria-expanded") !== "true") toggle(mint);
      row.scrollIntoView({ behavior: smooth && !matchMedia("(prefers-reduced-motion: reduce)").matches ? "smooth" : "auto", block: "start" });
    };
    scope.querySelectorAll<HTMLAnchorElement>("[data-jump]").forEach((a) => {
      a.addEventListener("click", (e) => {
        e.preventDefault();
        history.replaceState(null, "", `#token-${a.dataset.jump}`);
        jump(a.dataset.jump!, true);
      });
    });
    // A shared link to one position (/wallet/<addr>#token-<mint>) opens that row.
    if (location.hash.startsWith("#token-")) jump(decodeURIComponent(location.hash.slice(7)), false);

    function toggle(mint: string) {
      const btn = scope.querySelector<HTMLButtonElement>(`[data-row="${mint}"]`)!;
      const panel = scope.querySelector<HTMLElement>(`[data-panel="${mint}"]`)!;
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      panel.hidden = !open;
      if (!open) {
        charts.get(mint)?.destroy();
        charts.delete(mint);
        return;
      }
      const h = report.holdings.find((x) => x.mint === mint)!;
      panel.innerHTML = detail(h, report);
      if (h.exit) mountExit(panel, h);
    }
  }

  function mountExit(panel: HTMLElement, h: Holding) {
    const exit = h.exit!;
    // Exit plan: Jupiter's live quote for one piece (the card re-renders on budget changes, so delegate).
    panel.addEventListener("click", async (ev) => {
      const btn = (ev.target as HTMLElement).closest<HTMLButtonElement>("[data-plan-quote]");
      if (!btn) return;
      const out = btn.closest("[data-plan]")?.querySelector<HTMLElement>("[data-plan-quote-out]");
      if (!out) return;
      out.innerHTML = `<span class="text-muted">Asking Jupiter…</span>`;
      try {
        const q = await api.sell(h.mint, Number(btn.dataset.planQuote));
        const j = q.jupiter;
        out.innerHTML = j?.quote_usd == null
          ? `<span class="chip chip-loss">no route on Jupiter</span> for one piece right now.`
          : `Jupiter pays <span class="num text-ink">${usd(j.quote_usd)}</span> for one piece of <span class="num">${usd(q.paper_usd)}</span> (our pool model <span class="num">${usd(j.model_usd)}</span>, ${gapText(j.diff_pct)}).`;
      } catch (e) {
        out.innerHTML = `<span class="text-muted">${esc(e instanceof ApiError ? e.message : "Couldn't reach Jupiter, try again.")}</span>`;
      }
    });
    const curve = exit.curve.map((p) => ({ x: p.sell_usd, y: p.loss_pct }));
    const chart = new SizeChart(
      panel.querySelector("canvas")!,
      [{ label: "you lose", points: curve, color: "loss", fill: true }],
      "sell size (on-screen value)",
    );
    charts.set(h.mint, chart);

    const slider = panel.querySelector<HTMLInputElement>("[data-slider]")!;
    const out = panel.querySelector<HTMLElement>("[data-slider-out]")!;
    const jup = panel.querySelector<HTMLElement>("[data-slider-jup]")!;
    const swap = panel.querySelector<HTMLAnchorElement>("[data-swap-hint]")!;
    let timer = 0;
    let ctl: AbortController | null = null;

    const update = () => {
      const frac = Number(slider.value) / 100;
      const paper = exit.paper_usd * frac;
      const loss = frac >= 1 ? exit.sells[exit.sells.length - 1].loss_pct : interpolate(curve, paper);
      const get = paper * (1 - loss / 100);
      const amount = h.balance * frac;
      out.innerHTML = sliderReadout(frac, amount, h.symbol, paper, get, loss);
      swap.textContent = `Enter ${tokens(amount)} ${h.symbol} on Jupiter`;
      chart.setMarker(paper, interpolate(curve, paper)); // the curve is the pool model; keep the dot on it
      clearTimeout(timer);
      ctl?.abort();
      if (frac >= 1 && h.jupiter) {
        // Same quote as "Full exit" on the right, not a second fetch a moment later.
        jup.innerHTML = quoteLine({ receive_usd: h.receive_usd, jupiter: h.jupiter });
        return;
      }
      jup.innerHTML = `<span class="text-faint">Jupiter quote: updating…</span>`;
      timer = window.setTimeout(() => fetchQuote(amount), QUOTE_DEBOUNCE_MS);
    };

    const fetchQuote = async (amount: number) => {
      ctl?.abort();
      ctl = new AbortController();
      aborts.add(ctl);
      try {
        const q = await api.sell(h.mint, amount, ctl.signal);
        jup.innerHTML = quoteLine(q);
      } catch (e) {
        if ((e as Error).name !== "AbortError") jup.innerHTML = `<span class="text-faint">Jupiter quote unavailable right now.</span>`;
      }
    };

    slider.addEventListener("input", update);
    update();
  }

  load();
  return () => {
    alive = false;
    charts.forEach((c) => c.destroy());
    aborts.forEach((a) => a.abort());
  };
}

function loadingState(wallet: string): string {
  return `<div aria-busy="true">
    <p class="label">Wallet ${esc(short(wallet))}</p>
    <div class="mt-6 space-y-4">${skeleton(["h-24 w-2/3 max-w-lg", "w-1/2 max-w-sm", "w-1/3 max-w-xs"])}</div>
    <p class="mt-8 text-sm text-muted">Reading every pool your tokens trade in and asking Jupiter for live quotes. The first look at a wallet takes a few seconds.</p>
    <div class="mt-10 space-y-3">${skeleton(["w-full", "w-full", "w-full", "w-11/12"])}</div>
  </div>`;
}

function reportView(r: PortfolioReport): string {
  const kept = r.holdings.filter((h) => !h.likely_spam);
  const spam = r.holdings.filter((h) => h.likely_spam);
  if (!kept.length) return emptyView(r, spam);
  const analysed = kept.filter((h) => h.status === "analysed" && h.jupiter?.quote_usd != null);
  const jupTotal = analysed.reduce((s, h) => s + h.jupiter!.quote_usd!, 0);
  const modelTotal = analysed.reduce((s, h) => s + h.jupiter!.model_usd, 0); // the pool model before any Jupiter adjustment
  const jupDiff = jupTotal ? (modelTotal / jupTotal - 1) * 100 : null;
  const holdingYou = r.holding_you.map((m) => kept.find((h) => h.mint === m)!).filter((h) => h && h.loss_usd >= 50);
  const stuck = kept.filter((h) => h.status === "not_tradable" || h.status === "no_route");
  const stuckUsd = stuck.reduce((a, h) => a + h.paper_usd, 0);
  const one = stuck.length === 1;

  return `
  <section class="reveal">
    <p class="label">Wallet <a class="link num normal-case" href="https://solscan.io/account/${esc(r.wallet)}" target="_blank" rel="noopener">${esc(short(r.wallet))}</a>
      · <a class="link normal-case" href="/wallet/${esc(r.wallet)}/receipt" data-nav>slippage receipt</a></p>
    <div class="mt-4 flex flex-wrap items-end gap-x-8 gap-y-3">
      <p class="num text-figure font-medium text-ink" data-figure>${usd(r.receive_usd)}</p>
      <h1 class="max-w-md pb-2 text-2xl font-medium sm:text-3xl">is what you'd actually get for <span class="num">${usd(r.paper_usd)}</span> on paper.</h1>
    </div>
    ${exitGap(r.paper_usd, r.receive_usd, r.loss_usd, r.loss_pct)}
    ${sourcesLine(r.meta.sources, ["balances", "market", "quote"])}
    ${r.paper_usd > CUSTODY_PAPER_USD ? `<p class="panel mt-5 max-w-2xl border-l-2 border-l-loss p-4 text-sm text-ink-2">This looks like an exchange or custody wallet. Its funds leave through the exchange, not through on-chain pools, so the figure above is a stress test (everything sold into Solana pools at once), not a real exit.</p>` : ""}
    <dl class="mt-10 grid border-b border-rule sm:grid-cols-2 sm:gap-x-8 lg:grid-cols-4">
      <div class="border-t border-rule py-4">
        <dt class="label">You'd lose selling everything</dt>
        <dd class="num mt-1 text-xl ${sev(r.loss_pct)}">−${usd(r.loss_usd)} <span class="text-base">(${pct(r.loss_pct)})</span></dd>
      </div>
      <div class="border-t border-rule py-4">
        <dt class="label flex flex-wrap items-center gap-2" title="For each position, the most you can sell right now losing at most this much to price impact and fees, added up. Stablecoins count in full; blocked tokens count as zero; likely spam is left out."><span>Sellable now at ≤<span data-safe-budget>${safePref.get()}</span>% loss</span> ${budgetToggle(safePref.get(), "Loss budget for sellable value")}</dt>
        <dd class="num mt-1 text-xl text-ink" data-safe-total></dd>
      </div>
      <div class="border-t border-rule py-4">
        <dt class="label" title="Our model is exact for constant-product pools and approximate for concentrated-liquidity pools; the range covers the measured error.">Likely range</dt>
        <dd class="num mt-1 text-xl text-ink">${rangeText(r.receive_low_usd, r.receive_high_usd)}</dd>
      </div>
      <div class="border-t border-rule py-4">
        <dt class="label" title="Jupiter's live quote for selling each of these positions in full, summed, next to our pool model for the same positions, before we adjust any figure to Jupiter's. Cash and blocked tokens are left out.">Jupiter, same ${analysed.length} ${analysed.length === 1 ? "token" : "tokens"}</dt>
        <dd class="num mt-1 text-xl text-ink">${jupTotal ? `${usd(jupTotal)} <span class="text-base text-muted">vs our model ${usd(modelTotal)} (${signedPct(jupDiff)})</span>` : "—"}</dd>
        ${analysed.length ? `<dd class="mt-1 text-sm text-muted">${rangeSummary(analysed)}</dd>` : ""}
      </div>
    </dl>
    ${
      holdingYou.length
        ? `<p class="mt-6 text-ink-2">Hardest to get out of:
            ${holdingYou.map((h) => `<span class="whitespace-nowrap"><a class="link" href="#token-${esc(h.mint)}" data-jump="${esc(h.mint)}">${esc(h.symbol)}</a> <span class="num loss">−${usd(h.loss_usd)}</span></span>`).join(" · ")}</p>`
        : ""
    }
    ${
      stuck.length
        ? `<p class="mt-4 max-w-3xl text-sm text-muted"><span class="text-ink-2">${one ? "One position" : `${stuck.length} positions`} worth <span class="num">${usd(stuckUsd)}</span> on paper ${one ? "counts" : "count"} as a 100% loss</span> (${stuck
            .map((h) => `<a class="link" href="#token-${esc(h.mint)}" data-jump="${esc(h.mint)}">${esc(h.symbol)}</a>`)
            .join(", ")}): Jupiter refuses to route ${one ? "it" : "them"}, or no pool will buy ${one ? "it" : "them"}, so there is no known way to sell today. ${one ? "It stays" : "They stay"} in "on paper" and ${one ? "adds" : "add"} $0 to what you'd get.</p>`
        : ""
    }
  </section>

  <section class="mt-14">
    <h2 class="text-xl font-medium">Every position, sold in full today</h2>
    <p class="mt-1 text-sm text-muted">Open a row to pick a smaller size, see the curve and the pools behind it.</p>
    <div class="mt-5 border-t border-rule" role="list">
      <div class="label grid grid-cols-[minmax(0,1.2fr)_repeat(3,minmax(0,1fr))] gap-x-3 border-b border-rule px-3 py-2 sm:gap-x-4 md:hidden">
        <span>Token</span><span class="text-right">Paper</span><span class="text-right">You'd get</span><span class="text-right">Lose</span>
      </div>
      <div class="label hidden grid-cols-[minmax(0,1.4fr)_repeat(4,minmax(0,1fr))_minmax(0,1.1fr)] gap-4 border-b border-rule px-3 py-2 md:grid">
        <span>Token</span><span class="text-right">On paper</span><span class="text-right">You'd get</span><span class="text-right">You'd lose</span><span class="text-right" title="The most of this position you can sell right now within the loss budget">Safe to sell (≤<span data-safe-budget>${safePref.get()}</span>%)</span><span class="text-right">Confidence · flags</span>
      </div>
      ${kept.map(row).join("")}
    </div>
    ${
      spam.length
        ? `<details class="mt-6"><summary class="cursor-pointer select-none text-sm text-ink-2 hover:text-ink">
            <span class="num">${spam.length}</span> ${spam.length === 1 ? "holding" : "holdings"} worth <span class="num">${usd(r.spam_usd)}</span> on paper left out as likely spam</summary>
            <p class="mt-2 max-w-3xl text-sm text-muted">Tokens CoinGecko flags as honeypots, or whose pools hold under $1,000 in total. Airdropped spam often shows a price with nothing behind it, so these are not in "on paper" or in what you'd get.</p>
            <div class="mt-3 border-t border-rule" role="list">${spam.map(row).join("")}</div>
          </details>`
        : ""
    }
    ${r.skipped_count ? `<p class="mt-3 text-xs text-muted">${r.skipped_count} more holdings worth ${usd(r.skipped_usd)} in total are dust or have no price and are left out.</p>` : ""}
  </section>

  <p class="mt-12 text-xs text-faint">
    Generated ${new Date(r.meta.generated_at).toLocaleString()} · ${metaLine(r.meta)}
  </p>`;
}

function emptyView(r: PortfolioReport, spam: Holding[]): string {
  const skipped = r.skipped_count
    ? `CoinGecko lists ${r.skipped_count} ${r.skipped_count === 1 ? "holding" : "holdings"} here worth ${usd(r.skipped_usd)} in total: dust under $1, or tokens with no price.`
    : "";
  const head = spam.length
    ? `<h1 class="mt-4 font-display text-3xl font-semibold">Nothing here we'd count as sellable.</h1>
      <p class="mt-4 max-w-2xl text-ink-2"><span class="num">${spam.length}</span> ${spam.length === 1 ? "holding shows" : "holdings show"} <span class="num">${usd(r.spam_usd)}</span> on paper, but ${spam.length === 1 ? "it looks" : "they look"} like spam: CoinGecko flags ${spam.length === 1 ? "it" : "them"} as a honeypot, or ${spam.length === 1 ? "its pools hold" : "their pools hold"} under $1,000 in total. A price with nothing behind it is not money you can take out. ${skipped}</p>`
    : `<h1 class="mt-4 font-display text-3xl font-semibold">This wallet holds no priced tokens.</h1>
      <p class="mt-4 max-w-2xl text-ink-2">${skipped || "CoinGecko lists no token balances for it on Solana."} Try one of the example wallets, or paste a token address to check it before you buy.</p>`;
  return `<section class="reveal py-6">
    <p class="label">Wallet <a class="link num normal-case" href="https://solscan.io/account/${esc(r.wallet)}" target="_blank" rel="noopener">${esc(short(r.wallet))}</a></p>
    ${head}
    ${spam.length ? `<div class="mt-8 border-t border-rule" role="list">${spam.map(row).join("")}</div>` : ""}
    <p class="mt-6"><a class="btn btn-ghost px-4 py-2 text-sm" href="/" data-nav>Example wallets</a></p>
  </section>`;
}

function row(h: Holding): string {
  const expandable = h.status !== "cash";
  const real = h.flags.filter((f) => f.severity !== "info");
  const flagCount = real.length;
  const notes = h.flags.length - flagCount;
  const right = h.likely_spam
    ? `<span class="chip chip-warn" title="${esc(h.spam_reason ?? "")}">likely spam</span>`
    : h.status === "cash"
      ? `<span class="chip chip-neutral">cash</span>`
      : h.status === "error"
        ? `<span class="chip chip-warn">no data</span>`
        : h.status === "no_route"
          ? `<span class="chip chip-loss">can't sell</span>`
          : h.status === "not_tradable"
            ? `<span class="chip chip-loss" title="Jupiter refuses to trade this token">blocked</span>`
          : h.status === "jupiter_only"
            ? `<span class="chip chip-warn" title="Only Jupiter found a route; the figure is its live quote">Jupiter quote</span>`
          : `${confidenceChip(h.exit!.confidence, [], true)}${flagCount ? ` <span class="chip chip-${real.some((f) => f.severity === "high") ? "high" : "medium"}"${notes ? ` title="Plus ${notes} ${notes === 1 ? "note" : "notes"} that ${notes === 1 ? "isn't a" : "aren't"} risk ${notes === 1 ? "flag" : "flags"}"` : ""}>${flagCount} flag${flagCount > 1 ? "s" : ""}</span>` : ""}`;
  const inner = `
    <span class="flex min-w-0 items-baseline gap-2">
      <span class="shrink-0 whitespace-nowrap font-medium text-ink">${esc(h.symbol)}</span>
      ${h.name && h.name.toLowerCase() !== h.symbol.toLowerCase() ? `<span class="hidden truncate text-sm text-faint sm:inline">${esc(h.name)}</span>` : ""}
    </span>
    <span class="num whitespace-nowrap text-right text-sm sm:text-base">${usd(h.paper_usd)}</span>
    <span class="num whitespace-nowrap text-right text-sm text-ink sm:text-base">${h.status === "error" ? "—" : usd(h.receive_usd)}</span>
    <span class="num whitespace-nowrap text-right text-sm sm:text-base ${h.status === "cash" || h.status === "error" ? "text-muted" : sev(h.loss_pct)}">${h.status === "cash" || h.status === "error" ? "—" : lossText(h.loss_pct)}</span>
    <span class="num hidden text-right text-ink-2 md:block" data-safe-cell="${esc(h.mint)}"></span>
    <span class="col-span-full flex flex-wrap justify-start gap-1.5 md:col-span-1 md:justify-end">${right}</span>`;
  const grid = "grid grid-cols-[minmax(0,1.2fr)_repeat(3,minmax(0,1fr))] items-center gap-x-3 sm:gap-x-4 gap-y-2 px-3 py-3.5 md:grid-cols-[minmax(0,1.4fr)_repeat(4,minmax(0,1fr))_minmax(0,1.1fr)]";
  if (!expandable) return `<div role="listitem" class="${grid} border-b border-rule">${inner}</div>`;
  return `<div role="listitem" class="border-b border-rule" id="token-${esc(h.mint)}">
    <button class="row ${grid} w-full scroll-mt-4 text-left" data-row="${esc(h.mint)}" aria-expanded="false" aria-controls="panel-${esc(h.mint)}">${inner}</button>
    <div id="panel-${esc(h.mint)}" data-panel="${esc(h.mint)}" hidden></div>
  </div>`;
}

function detail(h: Holding, r: PortfolioReport): string {
  const links = `<p class="text-xs text-muted"><a class="link num" href="${esc(h.solscan_url)}" target="_blank" rel="noopener">${esc(short(h.mint))}</a> · ${tokens(h.balance)} ${esc(h.symbol)} · price ${price(h.price_usd)} ${h.status === "analysed" ? priceSource(h.price_source) : ""}</p>`;
  const spamNote = h.likely_spam
    ? `<p class="text-sm text-ink-2">Left out of the wallet totals as likely spam: ${esc(h.spam_reason ?? "")}</p>`
    : "";
  if (!h.exit) {
    return `<div class="space-y-5 px-3 pb-8 pt-2">
      ${links}${spamNote}
      <p class="text-ink">${esc(h.status_detail ?? "No exit data for this token.")}</p>
      ${h.status === "jupiter_only" ? `<p><a class="btn btn-ghost px-4 py-2 text-sm" href="${esc(jupiterSwapUrl("sell", h.mint))}" target="_blank" rel="noopener">Sell on Jupiter ↗</a></p>` : ""}
      ${h.flags.length ? flagList(h.flags) : ""}
    </div>`;
  }
  const e = h.exit;
  return `<div class="reveal grid gap-8 px-3 pb-10 pt-2 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
    <div class="min-w-0 space-y-6">
      ${links}${spamNote}
      <div>
        <label class="label" for="s-${esc(h.mint)}">How much would you sell?</label>
        <input id="s-${esc(h.mint)}" type="range" min="1" max="100" value="100" step="1" class="range mt-4" data-slider />
        <div class="mt-4" data-slider-out aria-live="polite"></div>
        <p class="mt-2 text-sm" data-slider-jup></p>
      </div>
      <div class="h-56 sm:h-64"><canvas aria-label="How much you lose by sell size for ${esc(h.symbol)}" role="img"></canvas></div>
      <div class="flex flex-wrap items-center gap-3">
        <a class="btn btn-ghost px-4 py-2 text-sm" href="${jupiterSwapUrl("sell", h.mint)}" target="_blank" rel="noopener">Sell on Jupiter ↗</a>
        ${h.status === "analysed" ? `<a class="btn btn-ghost px-4 py-2 text-sm" href="/blink/sell/${esc(h.mint)}${safePref.get() === 3 ? "" : `?budget=${safePref.get()}`}" data-nav data-sell-safe title="Sell the largest size within your loss budget right now, signed in your own wallet">Sell max safe</a>` : ""}
        <span class="text-xs text-muted" data-swap-hint></span>
      </div>
      <p class="text-xs text-faint">Sliding shows our estimate instantly; the Jupiter quote for the same size follows a moment later.</p>
    </div>
    <div class="min-w-0 space-y-8">
      <div>
        <h3 class="label">Sell without losing more than</h3>
        <table class="mt-2 w-full text-sm">
          <thead><tr class="label border-b border-rule"><th class="py-2 text-left font-normal">Max loss</th><th class="py-2 text-right font-normal">You can sell</th><th class="py-2 text-right font-normal">Of your position</th></tr></thead>
          <tbody>${e.max_sell
          .map(
            (m) => `<tr class="border-b border-rule last:border-0${m.max_loss_pct === safePref.get() ? " bg-paper-2" : ""}" data-limit-row="${m.max_loss_pct}">
            <td class="num py-2 ${feeDominated(m.max_loss_pct, exitFeePct(e.pools)) ? "text-faint" : "text-muted"}">${pct(m.max_loss_pct, 0)}</td>
            <td class="num py-2 text-right">${limitValue(m.share_of_position != null && m.share_of_position >= 1 ? Math.min(m.sell_usd, h.paper_usd) : m.sell_usd, m.max_loss_pct, exitFeePct(e.pools))}</td>
            <td class="num py-2 text-right text-muted">${m.share_of_position != null ? (m.share_of_position >= 1 ? "whole position" : m.share_of_position < 0.01 ? "under 1%" : `${pct(m.share_of_position * 100, 0)} of it`) : ""}</td></tr>`,
          )
          .join("")}</tbody></table>
        ${e.jupiter_adjusted ? `<p class="mt-2 text-xs text-muted">Jupiter pays less than our pool model for your whole position, so the totals and the exit plan use Jupiter's figure. These limits, the chart and the slider below 100% come from the pool model.</p>` : ""}
      </div>
      ${h.status === "analysed" && !h.likely_spam ? `<div data-plan="${esc(h.mint)}">${planFor(h, safePref.get())}</div>` : ""}
      <div>
        ${fullExit(h)}
      </div>
      <div><h3 class="label mb-3">Risk flags</h3>${flagList(h.flags)}</div>
      ${pullLine(e.liquidity_pull, "selling your whole position")}
      ${sourcesLine(r.meta.sources, ["market", "risk", "quote"], [h.mint, ...e.pools.map((p) => p.address)], "")}
      <details class="group">
        <summary class="label cursor-pointer select-none hover:text-ink">Checks run (${Object.keys(h.checks).length})</summary>
        <div class="mt-2">${checkGrid(h.checks)}</div>
      </details>
      <details class="group">
        <summary class="label cursor-pointer select-none hover:text-ink">Pools behind this exit (${e.pools.length})</summary>
        <div class="mt-2">${poolTable(e.pools, "Takes")}</div>
      </details>
    </div>
  </div>`;
}

/** Exit plan for this holding at the given loss budget, or "" when one sell already fits. */
function planFor(h: Holding, budget: number): string {
  const plans = h.exit?.plans ?? (h.exit?.plan ? [h.exit.plan] : []);
  const p = plans.find((x) => x.budget_pct === budget);
  return p && h.exit ? planCard(p, h.mint, h.exit.price_usd, h.exit.paper_usd) : "";
}

const SLOW_EXIT_DAYS = 7;

function planRow(label: string, note: string, get: number, lost: number, lossClass: string, title = ""): string {
  return `<tr class="border-t border-rule align-top"${title ? ` title="${esc(title)}"` : ""}>
    <td class="py-1.5"><span class="text-ink-2">${label}</span><span class="block text-xs text-muted">${note}</span></td>
    <td class="num whitespace-nowrap py-1.5 text-right text-ink">${usd(get)}</td>
    <td class="num whitespace-nowrap py-1.5 pl-3 text-right ${lossClass}">−${usd(lost)}</td>
  </tr>`;
}

/** Selling in pieces that each stay within the budget, paced by the token's daily volume. */
function planCard(p: ExitPlan, mint: string, price: number, paper: number): string {
  const pace =
    p.days != null && p.daily_usd != null && p.volume_24h_usd != null
      ? ` At most <span class="num">${usd(p.daily_usd)}</span> a day (10% of its <span class="num">${usd(p.volume_24h_usd)}</span> traded in the last 24h): about <span class="num text-ink">${p.days} ${p.days === 1 ? "day" : "days"}</span>.`
      : " Nobody traded it in the last 24 hours, so there's no pace to plan by.";
  const slow =
    p.days != null && p.days > SLOW_EXIT_DAYS
      ? `<p class="mt-2 text-sm warn">Slow exit: the price can move a lot before you finish.</p>`
      : "";
  const budget = p.budget_pct === 3 ? "" : `?budget=${p.budget_pct}`;
  return `<div class="border-l-2 border-accent pl-4">
    <h3 class="label">Exit plan at ≤${pct(p.budget_pct, 0)} per sell</h3>
    <p class="mt-2 text-sm text-ink-2"><span class="num text-ink">${p.sells}</span> sells of about <span class="num">${usd(p.chunk_usd)}</span>.${pace}</p>
    ${slow}
    <table class="mt-3 w-full text-sm">
      <thead><tr class="text-left text-xs text-muted"><th class="pb-1 font-normal">Way out</th><th class="pb-1 text-right font-normal">You'd get</th><th class="pb-1 pl-3 text-right font-normal">Lost</th></tr></thead>
      <tbody>
        ${planRow("Sell it all now", "one swap · today's pools", paper - p.now_loss_usd, p.now_loss_usd, "loss")}
        ${planRow(`In ${p.sells} pieces, no refill`, "nobody trades in between · saves nothing", paper - p.now_loss_usd, p.now_loss_usd, "loss", "Nobody trades between your sells: each piece sells into what the last one left. Pools here move only with trades, so the pieces add up to one big sell.")}
        ${planRow(`In ${p.sells} pieces, pools refill`, `${p.days != null ? `~${p.days} ${p.days === 1 ? "day" : "days"}` : "no pace"} · <span class="warn">assumes</span> pools refill to today's depth`, p.receive_usd, p.loss_usd, sev(paper > 0 ? (p.loss_usd / paper) * 100 : 0), "Traders buy back between your sells and the pools refill to today's depth")}
      </tbody>
    </table>
    <p class="mt-2 text-xs text-muted">Only the first two rows are today's pools. The third is a scenario, not a forecast: splitting helps only as fast as traders refill the pools, and the price can move while you wait.</p>
    <div class="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
      <a class="btn btn-ghost px-3 py-1.5 text-sm" href="/blink/sell/${esc(mint)}${budget}" data-nav title="Builds a swap for one piece, signed in your own wallet">Sell piece 1 (${usd(p.chunk_usd)})</a>
      <button type="button" class="link" data-plan-quote="${p.chunk_usd / price}">Check piece 1 on Jupiter</button>
    </div>
    <p class="mt-2 text-sm" data-plan-quote-out aria-live="polite"></p>
    <p class="mt-2 text-xs text-muted">An estimate, not advice.</p>
  </div>`;
}

/** The exit gap: paper value as a full bar, what you'd get filled in, the loss as the empty red end. */
function exitGap(paper: number, get: number, loss: number, lossPct: number): string {
  if (!(paper > 0) || !(loss > 0)) return "";
  const kept = Math.max(0, Math.min(100, (get / paper) * 100));
  return `
    <div class="mt-6 max-w-3xl" role="img" aria-label="Of ${usd(paper)} on paper you'd get ${usd(get)}; ${usd(loss)} is lost on the way out">
      <div class="flex h-3 overflow-hidden rounded-full bg-paper-3">
        <span class="gap-fill h-full bg-ink-2" style="width:${kept}%"></span>
        <span class="gap-loss h-full flex-1 border-l-2 border-paper bg-loss"></span>
      </div>
      <div class="mt-2 flex flex-wrap justify-between gap-x-6 text-sm">
        <span class="text-muted">You'd get <span class="num text-ink">${usd(get)}</span> · ${pct(kept)} of paper</span>
        <span class="text-muted">Exit gap <span class="num loss">−${usd(loss)}</span> · ${pct(lossPct)} lost on the way out</span>
      </div>
    </div>`;
}

function sliderReadout(frac: number, amount: number, symbol: string, paper: number, get: number, loss: number): string {
  return `<p class="text-sm text-muted"><span class="num text-ink">${pct(frac * 100, 0)}</span> of your position ·
      <span class="num">${tokens(amount)}</span> ${esc(symbol)}</p>
    <p class="mt-2 flex flex-wrap items-baseline gap-x-3 text-lg">
      <span class="text-muted">worth <span class="num">${usd(paper)}</span> on screen,</span>
      <span class="text-ink">you'd get <span class="num font-medium">${usd(get)}</span></span>
      <span class="num ${sev(loss)}">${lossText(loss)}</span>
    </p>`;
}

/** Of this holding, the value sellable now within `budget`% loss; null when we can't tell. */
function safeUsd(h: Holding, budget: number): number | null {
  if (h.status === "cash") return h.paper_usd;
  if (h.status === "jupiter_only" || h.status === "error") return null;
  if (!h.exit) return 0;
  const m = h.exit.max_sell.find((x) => x.max_loss_pct === budget);
  return m ? Math.min(m.sell_usd, h.paper_usd) : null;
}

/** Fill the sellable tile and column for the current budget, and wire the toggle. */
function bindSafe(scope: HTMLElement, r: PortfolioReport): void {
  const draw = () => {
    const b = safePref.get();
    let total = 0;
    for (const h of r.holdings) {
      const v = safeUsd(h, b);
      if (!h.likely_spam) total += v ?? 0;
      const cell = scope.querySelector<HTMLElement>(`[data-safe-cell="${CSS.escape(h.mint)}"]`);
      if (cell)
        cell.innerHTML =
          v == null ? "—"
          : v >= h.paper_usd * 0.999 && v > 0 ? `<span class="text-muted">all</span>`
          : v < 10 ? `<span class="text-faint" title="Even a $10 sell loses more than ${b}% here: pool fees or a thin pool use the budget up">none</span>`
          : usd(v);
    }
    const tile = scope.querySelector<HTMLElement>("[data-safe-total]");
    if (tile) tile.innerHTML = `${usd(total)} <span class="text-base text-muted">of ${usd(r.paper_usd)}</span>`;
    scope.querySelectorAll<HTMLElement>("[data-safe-budget]").forEach((el) => (el.textContent = String(b)));
    scope.querySelectorAll<HTMLElement>("[data-limit-row]").forEach((tr) => tr.classList.toggle("bg-paper-2", Number(tr.dataset.limitRow) === b));
    scope.querySelectorAll<HTMLElement>("[data-plan]").forEach((el) => {
      const h = r.holdings.find((x) => x.mint === el.dataset.plan);
      if (h) el.innerHTML = planFor(h, b);
    });
    scope.querySelectorAll<HTMLAnchorElement>("[data-sell-safe]").forEach((a) => {
      a.setAttribute("href", a.getAttribute("href")!.replace(/\?.*$/, "") + (b === 3 ? "" : `?budget=${b}`));
    });
    scope.querySelectorAll<HTMLButtonElement>("[data-budget]").forEach((btn) => btn.setAttribute("aria-pressed", String(Number(btn.dataset.budget) === b)));
  };
  scope.querySelectorAll<HTMLButtonElement>("[data-budget]").forEach((btn) =>
    btn.addEventListener("click", () => {
      safePref.set(Number(btn.dataset.budget) as SafeBudget);
      draw();
    }),
  );
  draw();
}

/** "Inside our range on 5 of 6", naming the tokens where Jupiter landed outside. */
function rangeSummary(hs: Holding[]): string {
  const inside = hs.filter((h) => h.jupiter?.vs_range === "inside").length;
  const below = hs.filter((h) => h.jupiter?.vs_range === "below");
  const above = hs.filter((h) => h.jupiter?.vs_range === "above");
  const names = (xs: Holding[]) => xs.map((h) => `<a class="link" href="#token-${esc(h.mint)}" data-jump="${esc(h.mint)}">${esc(h.symbol)}</a>`).join(", ");
  let out = `Inside our model's range on <span class="num text-ink-2">${inside} of ${hs.length}</span>.`;
  if (below.length) out += ` <span class="loss">Our model was too high on ${names(below)}</span>: those use Jupiter's lower number.`;
  if (above.length) out += ` Jupiter pays more on ${names(above)}.`;
  // A small aggregate gap can hide large per-token gaps that cancel out; name the largest.
  const gaps = hs.filter((h) => h.jupiter?.diff_pct != null);
  if (gaps.length > 1) {
    const worst = gaps.reduce((a, b) => (Math.abs(b.jupiter!.diff_pct!) > Math.abs(a.jupiter!.diff_pct!) ? b : a));
    const d = worst.jupiter!.diff_pct!;
    if (Math.abs(d) >= 1)
      out += ` Largest single gap: ${names([worst])}, model <span class="num${Math.abs(d) > 20 ? " loss" : ""}">${signedPct(d)}</span> vs Jupiter.`;
  }
  return out;
}

/** The figure shown is Jupiter's own quote: it paid less than our pool model, so it replaced it. */
function showsJupiter(receiveUsd: number, j: Holding["jupiter"]): boolean {
  return j?.quote_usd != null && Math.abs(receiveUsd - j.quote_usd) < 0.005 && Math.abs(j.model_usd - j.quote_usd) >= 0.005;
}

/** "Our model $Y, +X% above Jupiter": the raw pool model next to Jupiter's figure. */
function modelVsJupiter(j: NonNullable<Holding["jupiter"]>): string {
  return `our pool model <span class="num text-ink-2">${usd(j.model_usd)}</span>
    <span class="chip ${j.flagged ? "chip-loss" : "chip-neutral"}" title="Our pool model, before we switch to Jupiter's lower figure, against Jupiter's live quote for the same amount.">${signedPct(j.diff_pct)} vs Jupiter</span>`;
}

function fullExit(h: Holding): string {
  const e = h.exit!;
  const j = h.jupiter;
  const range = `<span class="text-muted">(${rangeText(h.receive_low_usd, h.receive_high_usd, h.receive_usd)})</span> ${confidenceChip(e.confidence, e.confidence_reasons)}`;
  if (j && showsJupiter(h.receive_usd, j)) {
    return `<h3 class="label">Full exit: Jupiter vs our model</h3>
      <p class="mt-2 text-sm"><span class="num text-ink">${usd(h.receive_usd)}</span> ${range}</p>
      <p class="mt-1 text-sm text-muted">Jupiter's live quote. It pays less than ${modelVsJupiter(j)}, so we show Jupiter's figure, the more cautious one.</p>`;
  }
  return `<h3 class="label">Full exit: our estimate vs Jupiter</h3>
    <p class="mt-2 text-sm"><span class="num text-ink">${usd(h.receive_usd)}</span> ${range}</p>
    <p class="mt-1 text-sm">Jupiter: ${jupiterLine(j)}</p>`;
}

function quoteLine(q: Pick<SellQuote, "receive_usd" | "jupiter">): string {
  const j = q.jupiter;
  const model = `Our estimate <span class="num text-ink">${usd(q.receive_usd)}</span>`;
  if (!j || j.quote_usd == null) return `${model} · <span class="chip chip-loss">no route on Jupiter</span>`;
  if (showsJupiter(q.receive_usd, j))
    return `Jupiter quote <span class="num text-ink">${usd(j.quote_usd)}</span>, shown because it pays less than ${modelVsJupiter(j)}`;
  return `${model} · Jupiter quote <span class="num text-ink">${usd(j.quote_usd)}</span>
    <span class="chip ${j.flagged ? "chip-loss" : "chip-neutral"}" title="Our pool model against Jupiter's quote, before any adjustment.">model ${signedPct(j.diff_pct)}</span> ${rangeChip(j.vs_range)}`;
}

