import { ApiError, api, type PoolView, type TradeCheckReport, type Verification } from "../api";
import { SizeChart, interpolate } from "../chart";
import { cents, esc, lossText, parseAmount, pct, price, sev, short, signedPct, validAmount, tokens, usd } from "../format";
import type { Cleanup } from "../main";
import { checkGrid, confidenceChip, errorBox, retryable, flagList, gapText, jupiterSwapUrl, metaLine, pullLine, sourcesLine, poolTable, priceSource, rangeChip, rangeText, safePref, skeleton, type SafeBudget, budgetToggle, exitFeePct, feeDominated, limitValue, STABLECOINS, USDC } from "../ui";

const PRESETS = [500, 5_000, 25_000, 50_000];
const DEFAULT_USD = 5_000;
const DEBOUNCE_MS = 450;

export function renderToken(view: HTMLElement, mint: string): Cleanup {
  let chart: SizeChart | null = null;
  let ctl: AbortController | null = null;
  let timer = 0;
  const fromUrl = parseAmount(new URLSearchParams(location.search).get("usd") ?? "");
  const initial = validAmount(fromUrl) ? fromUrl : DEFAULT_USD;

  view.innerHTML = `
    <div data-head><p class="label">Token ${esc(short(mint))}</p><div class="mt-4 space-y-3">${skeleton(["h-10 w-64", "w-80"])}</div></div>
    <div data-safe></div>
    <form class="mt-10 flex flex-wrap items-end gap-3" data-size novalidate>
      <div>
        <label class="label" for="usd">If you buy</label>
        <div class="mt-2 flex items-center">
          <span class="num rounded-l-[var(--radius-ctl)] border border-r-0 border-rule-2 bg-paper-3 px-3 py-2.5 text-muted">$</span>
          <input id="usd" name="usd" inputmode="decimal" class="input num w-36 rounded-l-none px-3 py-2.5 text-lg" value="${initial}" />
        </div>
      </div>
      <div class="flex flex-wrap gap-2" role="group" aria-label="Preset sizes">
        ${PRESETS.map((p) => `<button type="button" class="btn btn-ghost num px-3 py-2.5 text-sm" data-preset="${p}">${usd(p, { compact: true })}</button>`).join("")}
      </div>
      <div class="ml-auto flex gap-2">
        <a class="btn btn-ghost px-3 py-2.5 text-sm" href="/blink/${mint}" data-nav title="This check as a Solana Blink: a link wallets open as a card with buttons">Blink</a>
        <button type="button" class="btn btn-ghost px-3 py-2.5 text-sm" data-share>Copy link</button>
      </div>
    </form>
    <p data-size-error class="mt-2 hidden text-sm loss" role="alert"></p>
    <div data-body class="mt-10"></div>`;

  const head = view.querySelector<HTMLElement>("[data-head]")!;
  const safeBox = view.querySelector<HTMLElement>("[data-safe]")!;
  const body = view.querySelector<HTMLElement>("[data-body]")!;
  const input = view.querySelector<HTMLInputElement>("#usd")!;
  const sizeError = view.querySelector<HTMLElement>("[data-size-error]")!;
  const share = view.querySelector<HTMLButtonElement>("[data-share]")!;

  const load = async (amount: number) => {
    ctl?.abort();
    ctl = new AbortController();
    history.replaceState(null, "", `/token/${mint}?usd=${amount}`);
    // The preset matching the size shows as selected, whether it came from a click or the URL.
    view.querySelectorAll<HTMLButtonElement>("[data-preset]").forEach((b) =>
      b.setAttribute("aria-pressed", String(Number(b.dataset.preset) === amount)),
    );
    body.setAttribute("aria-busy", "true");
    body.style.opacity = body.innerHTML ? "0.55" : "1";
    if (!body.innerHTML)
      body.innerHTML = `<div class="space-y-4" aria-busy="true">${skeleton(["h-24 w-2/3 max-w-lg", "w-1/2"])}
        <p class="text-sm text-muted">Reading every pool this token trades in, its holders and authorities, and asking Jupiter for the same round trip. A few seconds the first time.</p>
        ${skeleton(["w-full", "w-full"])}</div>`;
    try {
      const r = await api.check(mint, amount, ctl.signal);
      head.innerHTML = header(r);
      renderSafe(safeBox, r, (size) => {
        input.value = String(Math.floor(size));
        submit();
      });
      chart?.destroy();
      chart = null;
      body.innerHTML = result(r);
      if (r.check) {
        const roundTrip = r.check.curve.map((p) => ({ x: p.usd, y: p.round_trip_pct }));
        chart = new SizeChart(
          body.querySelector("canvas")!,
          [
            { label: "round trip", points: roundTrip, color: "loss", fill: true },
            { label: "getting in", points: r.check.curve.map((p) => ({ x: p.usd, y: p.entry_loss_pct })), color: "muted", dashed: true },
          ],
          "buy size",
        );
        // The curve is the pool model; the headline may be Jupiter's, so the dot sits on the curve.
        chart.setMarker(r.check.usd, interpolate(roundTrip, r.check.usd));
      }
      const verifyBtn = body.querySelector<HTMLButtonElement>("[data-verify-run]");
      const verifyOut = body.querySelector<HTMLElement>("[data-verify-out]");
      verifyBtn?.addEventListener("click", async () => {
        verifyBtn.setAttribute("aria-busy", "true");
        verifyBtn.disabled = true;
        verifyBtn.textContent = "Asking Jupiter…";
        try {
          verifyOut!.innerHTML = verifyTable(await api.verify(mint));
          verifyBtn.textContent = "Run again";
        } catch (e) {
          verifyOut!.innerHTML = `<p class="text-sm loss" role="alert">${esc(e instanceof ApiError ? e.message : "The check didn't finish. Try again.")}</p>`;
          verifyBtn.textContent = "Verify against Jupiter";
        } finally {
          verifyBtn.removeAttribute("aria-busy");
          verifyBtn.disabled = false;
        }
      });
    } catch (e) {
      if ((e as Error).name === "AbortError") return;
      body.innerHTML = errorBox(e instanceof ApiError ? e.message : "Something went wrong checking this token.", retryable(e) ? "Try again" : null);
      body.querySelector("[data-retry]")?.addEventListener("click", () => load(amount));
      if (e instanceof ApiError && e.status === 404) head.innerHTML = `<p class="label">Token ${esc(short(mint))}</p>`;
    } finally {
      body.removeAttribute("aria-busy");
      body.style.opacity = "1";
    }
  };

  const submit = () => {
    const v = parseAmount(input.value);
    if (!validAmount(v)) {
      sizeError.textContent = "Enter an amount between $1 and $10,000,000.";
      sizeError.classList.remove("hidden");
      input.setAttribute("aria-invalid", "true");
      return;
    }
    sizeError.classList.add("hidden");
    input.removeAttribute("aria-invalid");
    load(v);
  };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = window.setTimeout(submit, DEBOUNCE_MS);
  });
  view.querySelector("form")!.addEventListener("submit", (e) => {
    e.preventDefault();
    clearTimeout(timer);
    submit();
  });
  view.querySelectorAll<HTMLButtonElement>("[data-preset]").forEach((b) =>
    b.addEventListener("click", () => {
      input.value = b.dataset.preset!;
      submit();
    }),
  );
  share.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(location.href);
      share.textContent = "Link copied";
    } catch {
      share.textContent = "Copy failed";
    }
    setTimeout(() => (share.textContent = "Copy link"), 1600);
  });

  load(initial);
  return () => {
    ctl?.abort();
    clearTimeout(timer);
    chart?.destroy();
  };
}

/** The headline answer: the largest buy you can get back out of within the loss budget. */
function renderSafe(box: HTMLElement, r: TradeCheckReport, use: (size: number) => void): void {
  const c = r.check;
  if (STABLECOINS.has(r.token.mint)) {
    box.innerHTML = `<section class="mt-10"><p class="label">Max safe size</p>
      <p class="mt-2 max-w-2xl text-ink-2">${esc(r.token.symbol)} is a dollar stablecoin: cash, not a position you need an exit plan for. Swapping it to another stablecoin or SOL goes through some of Solana's deepest pools; the round trip below shows what that costs at this size.</p></section>`;
    return;
  }
  if (!c || !c.max_safe.length) {
    box.innerHTML = "";
    return;
  }
  const draw = () => {
    const budget = safePref.get();
    const size = c.max_safe.find((m) => m.max_loss_pct === budget)?.sell_usd ?? 0;
    const cheapest = c.curve.length ? c.curve[0].round_trip_pct : null;
    const oneWay = c.max_buy.find((m) => m.max_loss_pct === budget)?.sell_usd ?? 0;
    const reachable = size >= 10; // the curve starts at $10; below that the answer is "fees eat the budget"
    box.innerHTML = `
    <section class="mt-10" aria-labelledby="safe-title">
      <p id="safe-title" class="label">Max safe size</p>
      <div class="mt-2 flex flex-wrap items-end gap-x-8 gap-y-3">
        <p class="num text-figure font-medium text-ink">${reachable ? usd(size) : "—"}</p>
        <p class="max-w-md pb-2 text-2xl font-medium sm:text-3xl">${
          reachable
            ? `is the most you can buy and still get back out for under <span class="num">${budget}%</span> in total.`
            : `Not even a $10 buy gets in and out for under <span class="num">${budget}%</span>${cheapest != null ? `: the cheapest round trip here costs <span class="num">${pct(cheapest)}</span>, ${cheapest <= 3 * exitFeePct(r.pools) ? "mostly pool fees" : "mostly price impact: the pools are thin"}` : ""}.`
        }</p>
      </div>
      <div class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted">
        <span class="flex items-center gap-2">Loss budget, in and out ${budgetToggle(budget, "Loss budget for max safe size")}</span>
        ${reachable ? `<button type="button" class="link" data-safe-use>Check ${usd(size)} below</button>` : ""}
      </div>
      <p class="mt-2 max-w-2xl text-xs text-faint">Round trip: getting in and getting out together, at today's liquidity and price. Buying moves the price up, selling later moves it back down, and both legs pay pool fees. Price changes in between aren't included.${oneWay >= 10 ? ` One way only (just the buy): up to <span class="num">${usd(oneWay)}</span> at ${budget}%.` : ""}</p>
    </section>`;
    box.querySelectorAll<HTMLButtonElement>("[data-budget]").forEach((b) =>
      b.addEventListener("click", () => {
        safePref.set(Number(b.dataset.budget) as SafeBudget);
        draw();
        box.querySelector<HTMLButtonElement>(`[data-budget="${b.dataset.budget}"]`)?.focus();
      }),
    );
    box.querySelector("[data-safe-use]")?.addEventListener("click", () => use(size));
  };
  draw();
}

function header(r: TradeCheckReport): string {
  const t = r.token;
  return `<p class="label">Token <a class="link num normal-case" href="${esc(t.solscan_url)}" target="_blank" rel="noopener">${esc(short(t.mint))}</a></p>
    <h1 class="mt-3 text-3xl font-semibold sm:text-4xl">${esc(t.symbol)}${t.name && t.name.toLowerCase() !== t.symbol.toLowerCase() ? ` <span class="text-xl font-normal text-muted">${esc(t.name)}</span>` : ""}</h1>
    <p class="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted">
      ${t.price_usd != null ? `<span>price <span class="num text-ink-2">${price(t.price_usd)}</span> ${priceSource(t.price_source)}</span>` : `<span>No market price yet</span>`}
      ${t.exit_liquidity_usd > 0 ? `<span>sellable liquidity <span class="num text-ink-2">${usd(t.exit_liquidity_usd, { compact: true })}</span></span>` : `<span>No liquidity to sell into</span>`}
      <span>24h volume <span class="num text-ink-2">${t.volume_24h_usd != null ? usd(t.volume_24h_usd, { compact: true }) : "—"}</span></span>
      <a class="link" href="${esc(t.geckoterminal_url)}" target="_blank" rel="noopener">chart on GeckoTerminal</a>
      <span class="text-faint" title="Pool list, balances, 24h volume, holders and token info come from the CoinGecko API; classic pools are also read live on Solana">data via CoinGecko</span>
    </p>
    ${exitableLine(r)}`;
}

/** "Market cap $12.4M · the pools could pay out about $380K of it (3%) at ≤5% loss". */
function exitableLine(r: TradeCheckReport): string {
  const e = r.exitable;
  if (!e || STABLECOINS.has(r.token.mint)) return "";
  const share = e.share * 100;
  return `<p class="mt-3 max-w-3xl text-ink-2" title="Screens show ${e.cap_kind === "FDV" ? "FDV (fully diluted value: every token at today's price)" : "market cap"}. This is how much of it the pools can actually pay out today: the largest single sell that loses at most ${e.max_loss_pct}%, from the same curve as the rest of this page.">
    ${e.cap_kind === "FDV" ? "FDV" : "Market cap"} <span class="num text-ink">${usd(e.cap_usd, { compact: true })}</span> <span class="text-xs text-faint">(CoinGecko)</span> ·
    the pools could pay out about <span class="num text-ink">${usd(e.exitable_usd, { compact: true })}</span> of it
    (<span class="num ${share < 1 ? "loss" : share < 5 ? "warn" : "text-ink-2"}">${share < 0.1 ? "under 0.1%" : pct(share, share < 10 ? 1 : 0)}</span>) at ≤${e.max_loss_pct}% loss.</p>`;
}

/** No pool we model: say why in plain words, and what Jupiter quotes instead. */
function noPool(r: TradeCheckReport): string {
  const o = r.jupiter_only;
  const usdIn = o?.usd ?? 0;
  const why = o?.on_bonding_curve
    ? `${esc(r.token.symbol)} is still on its pump.fun bonding curve, so it hasn't moved to a trading pool yet. We model pools, not launchpad curves.`
    : `No pool on Solana that we can read sells ${esc(r.token.symbol)} for SOL or stablecoins, so there is no exit for us to measure.`;
  const quote = o?.sell_usd != null && o.round_trip_pct != null
    ? `<p class="mt-3 text-ink-2">Jupiter's live quote${usdIn ? ` for <span class="num">${usd(usdIn)}</span>` : ""}: buying and selling straight back returns <span class="num">${usd(o.sell_usd)}</span>, a <span class="num ${sev(o.round_trip_pct)}">${pct(Math.max(o.round_trip_pct, 0))}</span> round trip. That is Jupiter's number alone; we can't check it.</p>`
    : `<p class="mt-3 text-ink-2">Jupiter can't route a round trip in this token right now. If you bought, you might have no way back out.</p>`;
  return `<div class="panel max-w-2xl p-6"><p class="text-ink">${why}</p>${quote}</div>
      <div class="mt-8">${flagList(r.flags)}</div>`;
}

/** A buy bigger than every pool put together: the percentages above stop meaning much, say so plainly. */
function oversize(r: TradeCheckReport): string {
  const c = r.check;
  const liq = r.token.exit_liquidity_usd;
  if (!c || !liq || c.usd <= liq) return "";
  const safe = c.max_safe.find((m) => m.max_loss_pct === 5)?.sell_usd;
  return `<div class="panel mt-5 max-w-2xl border-l-2 border-l-loss p-4 text-sm text-ink-2" data-oversize>
      <p><span class="num">${usd(c.usd)}</span> is more than all the liquidity we can see for ${esc(r.token.symbol)}
      (<span class="num">${usd(liq, { compact: true })}</span> across its pools${safe && safe >= 10 ? `; the most you can buy and sell back within 5% in total is about <span class="num">${usd(safe)}</span>` : ""}).
      On-chain pools can't absorb a trade this size: it would empty them. Trades like this are split across days or done over the counter (OTC).</p>
    </div>`;
}

function result(r: TradeCheckReport): string {
  const c = r.check;
  if (!c) return noPool(r);
  const j = r.jupiter;
  return `
  <section class="reveal">
    <div class="flex flex-wrap items-end gap-x-8 gap-y-3">
      <p class="num text-5xl font-medium ${sev(c.round_trip_pct)} sm:text-6xl">${pct(Math.max(c.round_trip_pct, 0), c.round_trip_pct < 10 ? 2 : 1)}</p>
      <h2 class="max-w-md pb-1 text-xl font-medium sm:text-2xl">of your <span class="num">${usd(c.usd)}</span> is gone between getting in and getting out.</h2>
    </div>
    <p class="mt-4 max-w-2xl text-sm text-muted">At today's liquidity, before the price moves at all. Buying ${usd(c.usd)} gets you
      <span class="num text-ink-2">${tokens(c.tokens)} ${esc(r.token.symbol)}</span>; selling them into the same pools returns
      <span class="num text-ink-2">${usd(c.sell_back_usd)}</span> (${rangeText(c.sell_back_low_usd, c.sell_back_high_usd, c.sell_back_usd)}). ${confidenceChip(c.confidence, c.confidence_reasons)}</p>
    ${sourcesLine(r.meta.sources, ["market", "quote"])}
    ${oversize(r)}

    <dl class="mt-8 grid border-y border-rule sm:grid-cols-3">
      <div class="py-4 sm:border-r sm:border-rule sm:pr-6">
        <dt class="label">Getting in</dt>
        <dd class="num mt-1 text-xl ${sev(c.entry_loss_pct)}">${lossText(c.entry_loss_pct, true)}</dd>
        <dd class="mt-1 text-sm text-muted">You pay <span class="num">${usd(c.usd)}</span> for <span class="num">${usd(c.value_usd)}</span> of tokens.</dd>
      </div>
      <div class="border-t border-rule py-4 sm:border-t-0 sm:border-r sm:px-6">
        <dt class="label">Getting out</dt>
        <dd class="num mt-1 text-xl ${sev(c.exit_loss_pct)}">${lossText(c.exit_loss_pct, true)}</dd>
        <dd class="mt-1 text-sm text-muted">Those tokens sell for <span class="num">${usd(c.sell_back_usd)}</span>.</dd>
      </div>
      <div class="border-t border-rule py-4 sm:border-t-0 sm:pl-6">
        <dt class="label" title="Jupiter's live quotes: buy with USDC, then sell those tokens back to USDC.">Jupiter, same round trip</dt>
        <dd class="num mt-1 text-xl ${j?.round_trip_pct != null ? sev(j.round_trip_pct) : "text-ink"}">${j?.round_trip_pct != null ? lossText(j.round_trip_pct, true) : `<span class="chip chip-loss">no route on Jupiter</span>`}</dd>
        ${j?.sell_usd != null ? `<dd class="mt-1 text-sm text-muted">Sells back for <span class="num">${cents(j.sell_usd)}</span> vs our model's <span class="num">${cents(j.model_sell_usd ?? c.sell_back_usd)}</span>: <span class="num ${j.flagged ? "loss" : ""}">${gapText(j.diff_pct)}</span>. ${rangeChip(j.vs_range)}</dd>` : ""}
        ${c.jupiter_adjusted ? `<dd class="mt-1 text-xs text-muted">The headline above uses Jupiter's figure, the more cautious of the two.</dd>` : ""}
      </div>
    </dl>

    ${j?.sell_usd != null ? `<div class="mt-8 flex flex-wrap items-center gap-3">
      <a class="btn btn-ghost px-4 py-2 text-sm" href="${jupiterSwapUrl("buy", r.token.mint)}" target="_blank" rel="noopener">Buy on Jupiter ↗</a>
      <span class="text-xs text-muted">Opens jup.ag with ${r.token.mint === USDC ? "USDT" : "USDC"} → ${esc(r.token.symbol)}. Enter ${usd(c.usd)} there; you sign the swap yourself.</span>
    </div>` : `<p class="mt-8 max-w-2xl text-sm text-ink-2">Jupiter can't route this token back to USDC right now. If you bought, you'd have no way back out through it.</p>`}
  </section>

  <section class="mt-14 grid gap-10 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
    <div class="min-w-0">
      <h2 class="text-xl font-medium">Cost by size</h2>
      <p class="mt-1 text-sm text-muted">Round trip and entry cost for buys from $10 up. The dot is your size.</p>
      <p class="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted" aria-hidden="true">
        <span class="inline-flex items-center gap-2"><span class="inline-block h-0.5 w-5 bg-loss"></span>round trip (in and out)</span>
        <span class="inline-flex items-center gap-2"><span class="inline-block w-5 border-t-2 border-dashed border-muted"></span>getting in only</span>
      </p>
      <div class="mt-4 h-64 sm:h-72"><canvas role="img" aria-label="Round-trip cost by buy size"></canvas></div>
    </div>
    <div class="min-w-0 space-y-8">
      ${STABLECOINS.has(r.token.mint) ? "" : limitTables(c.max_buy, c.max_position, r.pools)}
      ${c.jupiter_adjusted ? `<p class="text-xs text-muted">These limits and the chart come from our pool model only. At your size Jupiter's quote differed from it, so the headline uses Jupiter's figure.</p>` : ""}
    </div>
  </section>

  <section class="mt-14 grid gap-10 lg:grid-cols-2">
    <div class="min-w-0"><h2 class="label mb-3">Risk flags</h2>${flagList(r.flags)}
      ${c.liquidity_pull ? `<div class="mt-6">${pullLine(c.liquidity_pull, "selling those tokens back")}</div>` : ""}
      ${sourcesLine(r.meta.sources, ["risk"], undefined, "mt-4")}
      <details class="mt-6"><summary class="label cursor-pointer select-none hover:text-ink">Checks run (${Object.keys(r.checks).length})</summary><div class="mt-2">${checkGrid(r.checks)}</div></details>
    </div>
    <div class="min-w-0"><h2 class="label mb-3">Pools your exit would use</h2>${poolTable(r.pools, "Takes")}</div>
  </section>

  <section class="mt-14" aria-labelledby="verify-title" data-verify>
    <h2 id="verify-title" class="label">Is this accurate?</h2>
    <p class="mt-2 max-w-2xl text-sm text-muted">Check it yourself, right now: we sell $100, $1K, $5K and $20K of ${esc(r.token.symbol)} through our pool model and ask Jupiter for a live quote on the same number of tokens. This is the test behind our <a class="link" href="/methodology" data-nav>published accuracy</a>, run on this token.</p>
    <button type="button" class="btn btn-ghost mt-4 px-4 py-2 text-sm" data-verify-run>Verify against Jupiter</button>
    <div class="mt-4" data-verify-out aria-live="polite"></div>
  </section>

  <p class="mt-12 text-xs text-faint">
    Generated ${new Date(r.meta.generated_at).toLocaleString()} · ${metaLine(r.meta)}
  </p>`;
}

/** The accuracy check for one token, live: our model next to Jupiter at four sizes. */
function verifyTable(v: Verification): string {
  const scored = v.rows.filter((x) => x.in_range != null);
  const inside = scored.filter((x) => x.in_range).length;
  const worst = scored.reduce((m, x) => Math.max(m, Math.abs(x.error_pct ?? 0)), 0);
  const rows = v.rows
    .map((x) => `<tr class="border-b border-rule">
      <th scope="row" class="num py-2.5 pr-4 text-left font-normal text-ink-2">${usd(x.size_usd, { compact: true })}</th>
      <td class="num py-2.5 pr-4 text-right text-ink">${cents(x.model_usd)}</td>
      <td class="num whitespace-nowrap py-2.5 pr-4 text-right text-muted">${cents(x.low_usd)}–${cents(x.high_usd)}</td>
      <td class="num py-2.5 pr-4 text-right text-ink">${x.jupiter_usd != null ? cents(x.jupiter_usd) : `<span class="text-faint">no route</span>`}</td>
      <td class="num whitespace-nowrap py-2.5 pr-4 text-right ${x.in_range === false ? "loss" : "text-ink-2"}">${x.error_pct == null ? "—" : Math.abs(x.error_pct) < 0.005 ? "0.00%" : signedPct(x.error_pct, 2)}${x.in_range === false ? " ✕" : x.in_range ? " ✓" : ""}</td>
      <td class="hidden py-2.5 text-xs text-faint md:table-cell">${esc(x.jupiter_route.join(", "))}</td>
    </tr>`)
    .join("");
  return `<p class="text-ink">${scored.length ? `Jupiter's quote fell inside our range on <span class="num">${inside} of ${scored.length}</span> sizes; the largest gap was <span class="num">${pct(worst, 2)}</span>.` : "Jupiter returned no quote for these sizes."}</p>
    <div class="mt-3 overflow-x-auto"><table class="w-full min-w-[34rem] text-sm">
      <thead><tr class="border-b border-rule-2 text-left">
        <th scope="col" class="label py-2 pr-4 font-normal">Sell</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Our model</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Our range</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal">Jupiter</th>
        <th scope="col" class="label py-2 pr-4 text-right font-normal" title="Our model / Jupiter − 1. Positive: we said more than Jupiter pays.">Gap</th>
        <th scope="col" class="label hidden py-2 font-normal md:table-cell">Jupiter's route</th>
      </tr></thead><tbody>${rows}</tbody></table></div>
    <p class="mt-2 text-xs text-faint">Checked ${new Date(v.checked_at).toLocaleTimeString()} at ${price(v.price_usd)} per ${esc(v.symbol)}. "Our model" is the pool model alone, before the product swaps in Jupiter's figure when it is lower. ✓ Jupiter inside our range, ✕ outside. ${metaLine(v.meta)}</p>`;
}

type Limit = { max_loss_pct: number; sell_usd: number };

/** Buy and sell limits are the same on constant-product pools; show one table then, not two identical ones. */
function limitTables(buy: Limit[], sell: Limit[], pools: PoolView[]): string {
  const same =
    buy.length === sell.length &&
    buy.every((b, i) => Math.abs(b.sell_usd - sell[i].sell_usd) <= 0.02 * Math.max(b.sell_usd, sell[i].sell_usd, 1));
  const fee = exitFeePct(pools);
  const feeNote = fee
    ? `<p class="mt-2 text-xs text-muted">Every limit includes pool fees: the pools here charge about ${pct(fee, 2)} each way, so a budget close to that buys very little (greyed).</p>`
    : "";
  if (same) {
    return `${limits("One way: largest single buy or sell that costs at most", buy, "one way", fee)}${feeNote}`;
  }
  return `${limits("One way: largest single buy that costs at most", buy, "to get in", fee)}
    ${limits("One way: largest position you can sell for at most", sell, "to get out", fee)}${feeNote}`;
}

function limits(title: string, rows: Limit[], suffix: string, fee: number): string {
  return `<div><h3 class="label">${esc(title)}</h3>
    <table class="mt-2 w-full text-sm"><tbody>${rows
      .map(
        (m) => `<tr class="border-b border-rule last:border-0">
          <td class="num py-2 ${feeDominated(m.max_loss_pct, fee) || m.sell_usd < 10 ? "text-faint" : "text-muted"}">${pct(m.max_loss_pct, 0)} ${suffix}</td>
          <td class="num py-2 text-right">${limitValue(m.sell_usd, m.max_loss_pct, fee)}</td></tr>`,
      )
      .join("")}</tbody></table></div>`;
}
