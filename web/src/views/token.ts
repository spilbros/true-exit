import { ApiError, api, type TradeCheckReport } from "../api";
import { SizeChart } from "../chart";
import { esc, pct, price, short, signedPct, tokens, usd } from "../format";
import type { Cleanup } from "../main";
import { checkGrid, confidenceChip, errorBox, flagList, jupiterSwapUrl, poolTable, rangeText, skeleton } from "../ui";

const PRESETS = [100, 500, 1_000, 5_000];
const DEFAULT_USD = 500;
const DEBOUNCE_MS = 450;

export function renderToken(view: HTMLElement, mint: string): Cleanup {
  let chart: SizeChart | null = null;
  let ctl: AbortController | null = null;
  let timer = 0;
  const initial = Number(new URLSearchParams(location.search).get("usd")) || DEFAULT_USD;

  view.innerHTML = `
    <div data-head><p class="label">Token ${esc(short(mint))}</p><div class="mt-4 space-y-3">${skeleton(["h-10 w-64", "w-80"])}</div></div>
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
        <a class="btn btn-ghost px-3 py-2.5 text-sm" target="_blank" rel="noopener" title="This check as a Solana Blink: post the link on X and it opens as an interactive card"
          href="https://dial.to/?action=${encodeURIComponent(`solana-action:${location.origin}/api/actions/token/${mint}`)}">Blink ↗</a>
        <button type="button" class="btn btn-ghost px-3 py-2.5 text-sm" data-share>Copy link</button>
      </div>
    </form>
    <p data-size-error class="mt-2 hidden text-sm loss" role="alert"></p>
    <div data-body class="mt-10"></div>`;

  const head = view.querySelector<HTMLElement>("[data-head]")!;
  const body = view.querySelector<HTMLElement>("[data-body]")!;
  const input = view.querySelector<HTMLInputElement>("#usd")!;
  const sizeError = view.querySelector<HTMLElement>("[data-size-error]")!;
  const share = view.querySelector<HTMLButtonElement>("[data-share]")!;

  const load = async (amount: number) => {
    ctl?.abort();
    ctl = new AbortController();
    history.replaceState(null, "", `/token/${mint}?usd=${amount}`);
    body.setAttribute("aria-busy", "true");
    body.style.opacity = body.innerHTML ? "0.55" : "1";
    if (!body.innerHTML) body.innerHTML = `<div class="space-y-4">${skeleton(["h-24 w-2/3 max-w-lg", "w-1/2", "w-full", "w-full"])}</div>`;
    try {
      const r = await api.check(mint, amount, ctl.signal);
      head.innerHTML = header(r);
      chart?.destroy();
      chart = null;
      body.innerHTML = result(r);
      if (r.check) {
        chart = new SizeChart(
          body.querySelector("canvas")!,
          [
            { label: "round trip", points: r.check.curve.map((p) => ({ x: p.usd, y: p.round_trip_pct })), color: "loss", fill: true },
            { label: "getting in", points: r.check.curve.map((p) => ({ x: p.usd, y: p.entry_loss_pct })), color: "muted", dashed: true },
          ],
          "buy size",
        );
        chart.setMarker(r.check.usd, r.check.round_trip_pct);
      }
    } catch (e) {
      if ((e as Error).name === "AbortError") return;
      body.innerHTML = errorBox(e instanceof ApiError ? e.message : "Something went wrong checking this token.");
      body.querySelector("[data-retry]")?.addEventListener("click", () => load(amount));
      if (e instanceof ApiError && e.status === 404) head.innerHTML = `<p class="label">Token ${esc(short(mint))}</p>`;
    } finally {
      body.removeAttribute("aria-busy");
      body.style.opacity = "1";
    }
  };

  const submit = () => {
    const v = Number(input.value.replace(/[$,\s]/g, ""));
    if (!Number.isFinite(v) || v <= 0 || v > 10_000_000) {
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

function header(r: TradeCheckReport): string {
  const t = r.token;
  return `<p class="label">Token <a class="link num normal-case" href="${esc(t.solscan_url)}" target="_blank" rel="noopener">${esc(short(t.mint))}</a></p>
    <h1 class="mt-3 text-3xl font-semibold sm:text-4xl">${esc(t.symbol)} <span class="text-xl font-normal text-muted">${esc(t.name)}</span></h1>
    <p class="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted">
      <span>price <span class="num text-ink-2">${price(t.price_usd)}</span></span>
      <span>sellable liquidity <span class="num text-ink-2">${usd(t.exit_liquidity_usd, { compact: true })}</span></span>
      <span>24h volume <span class="num text-ink-2">${t.volume_24h_usd != null ? usd(t.volume_24h_usd, { compact: true }) : "—"}</span></span>
      <a class="link" href="${esc(t.geckoterminal_url)}" target="_blank" rel="noopener">chart on GeckoTerminal</a>
    </p>`;
}

function result(r: TradeCheckReport): string {
  const c = r.check;
  if (!c) {
    return `<div class="panel p-6"><p class="text-ink">No pool on Solana can sell you this token for SOL or stablecoins, so there is no exit to measure.</p></div>
      <div class="mt-8">${flagList(r.flags)}</div>`;
  }
  const j = r.jupiter;
  return `
  <section class="reveal">
    <div class="flex flex-wrap items-end gap-x-8 gap-y-3">
      <p class="num text-figure font-medium loss">${pct(c.round_trip_pct)}</p>
      <h2 class="max-w-md pb-2 text-2xl font-medium sm:text-3xl">of your <span class="num">${usd(c.usd)}</span> is gone between getting in and getting out.</h2>
    </div>
    <p class="mt-4 max-w-2xl text-sm text-muted">At today's liquidity, before the price moves at all. Buying ${usd(c.usd)} gets you
      <span class="num text-ink-2">${tokens(c.tokens)} ${esc(r.token.symbol)}</span>; selling them straight back returns
      <span class="num text-ink-2">${usd(c.sell_back_usd)}</span> (${rangeText(c.sell_back_low_usd, c.sell_back_high_usd)}). ${confidenceChip(c.confidence, c.confidence_reasons)}</p>

    <dl class="mt-8 grid border-y border-rule sm:grid-cols-3">
      <div class="py-4 sm:border-r sm:border-rule sm:pr-6">
        <dt class="label">Getting in</dt>
        <dd class="num mt-1 text-xl loss">−${pct(c.entry_loss_pct)}</dd>
        <dd class="mt-1 text-sm text-muted">You pay <span class="num">${usd(c.usd)}</span> for <span class="num">${usd(c.value_usd)}</span> of tokens.</dd>
      </div>
      <div class="border-t border-rule py-4 sm:border-t-0 sm:border-r sm:px-6">
        <dt class="label">Getting out</dt>
        <dd class="num mt-1 text-xl loss">−${pct(c.exit_loss_pct)}</dd>
        <dd class="mt-1 text-sm text-muted">Those tokens sell for <span class="num">${usd(c.sell_back_usd)}</span>.</dd>
      </div>
      <div class="border-t border-rule py-4 sm:border-t-0 sm:pl-6">
        <dt class="label" title="Jupiter's live quotes: buy with USDC, then sell those tokens back to USDC.">Jupiter, same round trip</dt>
        <dd class="num mt-1 text-xl text-ink">${j?.round_trip_pct != null ? `−${pct(j.round_trip_pct)}` : `<span class="chip chip-loss">no route on Jupiter</span>`}</dd>
        ${j?.sell_usd != null ? `<dd class="mt-1 text-sm text-muted">Sells back for <span class="num">${usd(j.sell_usd)}</span>; we're <span class="num ${j.flagged ? "loss" : ""}">${signedPct(j.diff_pct)}</span> off.</dd>` : ""}
      </div>
    </dl>

    <div class="mt-8 flex flex-wrap items-center gap-3">
      <a class="btn btn-primary px-4 py-2 text-sm" href="${jupiterSwapUrl("buy", r.token.mint)}" target="_blank" rel="noopener">Buy on Jupiter ↗</a>
      <span class="text-xs text-muted">Opens jup.ag with USDC → ${esc(r.token.symbol)}. Enter ${usd(c.usd)} there; you sign the swap yourself.</span>
    </div>
  </section>

  <section class="mt-14 grid gap-10 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
    <div class="min-w-0">
      <h2 class="text-xl font-medium">Cost by size</h2>
      <p class="mt-1 text-sm text-muted">Round trip and entry cost for buys from $10 up. The dot is your size.</p>
      <div class="mt-4 h-64 sm:h-72"><canvas role="img" aria-label="Round-trip cost by buy size"></canvas></div>
    </div>
    <div class="min-w-0 space-y-8">
      ${limits("Largest buy that costs at most", c.max_buy, "to get in")}
      ${limits("Largest position you can sell for at most", c.max_position, "to get out")}
    </div>
  </section>

  <section class="mt-14 grid gap-10 lg:grid-cols-2">
    <div class="min-w-0"><h2 class="label mb-3">Risk flags</h2>${flagList(r.flags)}
      <details class="mt-6"><summary class="label cursor-pointer select-none hover:text-ink">Checks run (${Object.keys(r.checks).length})</summary><div class="mt-2">${checkGrid(r.checks)}</div></details>
    </div>
    <div class="min-w-0"><h2 class="label mb-3">Pools your exit would use</h2>${poolTable(r.pools, "Takes")}</div>
  </section>

  <p class="mt-12 text-xs text-faint">
    Generated ${new Date(r.meta.generated_at).toLocaleString()} · ${r.meta.coingecko_calls} CoinGecko API calls
    (${r.meta.coingecko_cache_hits} from cache) · ${r.meta.jupiter_calls} Jupiter quotes
  </p>`;
}

function limits(title: string, rows: { max_loss_pct: number; sell_usd: number }[], suffix: string): string {
  return `<div><h3 class="label">${esc(title)}</h3>
    <table class="mt-2 w-full text-sm"><tbody>${rows
      .map(
        (m) => `<tr class="border-b border-rule last:border-0">
          <td class="num py-2 text-muted">${pct(m.max_loss_pct, 0)} ${suffix}</td>
          <td class="num py-2 text-right text-ink">${m.sell_usd > 0 ? usd(m.sell_usd) : "fees alone exceed this"}</td></tr>`,
      )
      .join("")}</tbody></table></div>`;
}
