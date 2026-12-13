import { api, type Example, type TradeCheckReport } from "../api";
import { esc, pct, sev, short, usd } from "../format";
import { navigate, searchForm } from "../main";
import { connect, solanaWallets } from "../solwallet";

const EXAMPLE_WALLET = "AFR9z9591CwVVu6A5JBRQSSm8p3HXoXyyMj26VVCD7UY";
const EXAMPLE_TOKEN = "NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump"; // gitleaks:allow (public Solana mint address)

const ROWS: [string, string][] = [
  [
    "Paste a wallet",
    "What each token would really pay if you sold it now, which positions you can't get out of, and how much you can sell before the price slides.",
  ],
  [
    "Paste a token",
    "What a buy costs going in, what it costs coming back out, and the largest position you could still exit cheaply.",
  ],
  [
    "Every estimate",
    "Checked against a live Jupiter quote for the same amount. When we disagree, you see by how much.",
  ],
];

export function renderHome(view: HTMLElement): void {
  view.innerHTML = `
  <section class="grid grid-cols-[minmax(0,1fr)] gap-12 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)] lg:gap-16">
    <div class="reveal">
      <h1 class="text-display font-semibold">The price on screen isn't what you get.</h1>
      <p class="mt-6 max-w-xl text-lg text-ink-2">
        Small Solana tokens trade in thin pools. Sell a real position and the price moves against you
        on the way out. TrueExit reads every pool a token trades in and shows what you'd actually receive,
        before you buy and before you sell.
      </p>
      <p class="mt-3 max-w-xl text-sm text-muted">Not a screener and not trading advice. One question answered: can you actually get out?</p>
      <div class="mt-10 max-w-xl">${searchForm({ large: true })}</div>
      <div class="mt-3 hidden max-w-xl flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted" data-use-wallet>
        <button type="button" class="btn btn-ghost px-3 py-1.5 text-sm" data-use-wallet-btn>Use my wallet</button>
        <span data-use-wallet-note>Fills in your address from your wallet. Nothing is signed.</span>
      </div>
      <div class="mt-4 max-w-xl" data-examples>
        <p class="text-sm text-muted">
          Try an example:
          <a class="link" href="/wallet/${EXAMPLE_WALLET}" data-nav>a small-cap wallet</a> ·
          <a class="link" href="/token/${EXAMPLE_TOKEN}" data-nav>a pump.fun token</a>
        </p>
      </div>
      <p class="mt-8 hidden max-w-xl text-sm text-muted" data-stats></p>
      <p class="mt-3 hidden max-w-xl text-sm text-muted" data-live-accuracy></p>
    </div>
    <div class="reveal flex min-w-0 flex-col gap-10">
    <div data-live>${liveSkeleton()}</div>
    <dl class="border-t border-rule">
      ${ROWS.map(
        ([k, v]) => `<div class="grid gap-1 border-b border-rule py-5 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-6">
          <dt class="label pt-0.5">${k}</dt><dd class="text-sm text-ink-2">${v}</dd></div>`,
      ).join("")}
      <p class="pt-5 text-xs text-muted">No wallet connection needed to check. TrueExit never holds your keys; any buy or sell is signed in your own wallet.</p>
    </dl>
    </div>
  </section>
  ${whyNotJupiter()}`;
  void loadExamples(view);
  void loadLive(view);
  void loadStats(view);
  void loadLiveAccuracy(view);
  bindUseWallet(view);
}

/** "Use my wallet": read the address from an installed Solana wallet and open its report.
 *  Connect only (no signature); shown once a wallet has announced itself. */
function bindUseWallet(view: HTMLElement): void {
  const box = view.querySelector<HTMLElement>("[data-use-wallet]");
  const btn = view.querySelector<HTMLButtonElement>("[data-use-wallet-btn]");
  const note = view.querySelector<HTMLElement>("[data-use-wallet-note]");
  if (!box || !btn || !note) return;
  const show = () => {
    const ws = solanaWallets();
    if (!ws.length) return false;
    btn.textContent = ws.length === 1 ? `Use my wallet (${ws[0].name})` : "Use my wallet";
    box.classList.replace("hidden", "flex");
    return true;
  };
  // Wallet extensions register a moment after the page loads, some later than others.
  if (!show()) for (const ms of [300, 1000, 2500]) setTimeout(() => box.classList.contains("hidden") && show(), ms);
  btn.addEventListener("click", async () => {
    const [wallet] = solanaWallets();
    if (!wallet) return;
    btn.disabled = true;
    try {
      const c = await connect(wallet);
      navigate(`/wallet/${c.account.address}`);
    } catch (e) {
      note.textContent = e instanceof Error && e.message ? `${wallet.name}: ${e.message}` : "The wallet didn't share an address.";
      note.classList.add("loss");
    } finally {
      btn.disabled = false;
    }
  });
}

const LIVE_USD = 5_000;
const LIVE_BUDGET = 3;

function liveSkeleton(): string {
  return `<div class="panel p-5" aria-busy="true"><p class="label">Live check</p>
    <div class="mt-4 space-y-3"><div class="skeleton h-10 w-40"></div><div class="skeleton h-4 w-64"></div><div class="skeleton h-4 w-52"></div></div></div>`;
}

/** One real token, checked now: what the token page answers, in a card. */
function liveCard(r: TradeCheckReport): string {
  const c = r.check!;
  const safe = c.max_safe.find((m) => m.max_loss_pct === LIVE_BUDGET)?.sell_usd ?? 0;
  const j = r.jupiter?.round_trip_pct;
  return `<a href="/token/${esc(r.token.mint)}?usd=${LIVE_USD}" data-nav class="panel row block p-5">
    <p class="label flex justify-between gap-4"><span>Live check · ${esc(r.token.symbol)}</span><span class="num normal-case text-faint">${new Date(r.meta.generated_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}</span></p>
    <p class="mt-3 text-sm text-muted">Max safe size, in and out for under ${LIVE_BUDGET}%</p>
    <p class="num text-4xl font-medium text-ink">${safe >= 10 ? usd(safe) : "—"}</p>
    <dl class="mt-4 grid grid-cols-2 gap-4 border-t border-rule pt-4 text-sm">
      <div><dt class="text-muted">Buy ${usd(LIVE_USD, { compact: true })} and sell it back</dt>
        <dd class="num mt-1 text-lg ${sev(c.round_trip_pct)}">−${pct(Math.max(c.round_trip_pct, 0), 2)}</dd></div>
      <div><dt class="text-muted">Jupiter, same round trip</dt>
        <dd class="num mt-1 text-lg text-ink-2">${j != null ? `−${pct(Math.max(j, 0), 2)}` : "no route"}</dd></div>
    </dl>
    <p class="mt-4 text-sm text-accent">Open the full check →</p>
  </a>`;
}

async function loadLive(view: HTMLElement): Promise<void> {
  const box = view.querySelector<HTMLElement>("[data-live]");
  try {
    const r = await api.check(EXAMPLE_TOKEN, LIVE_USD);
    if (!box?.isConnected) return;
    box.innerHTML = r.check ? liveCard(r) : "";
  } catch {
    if (box) box.innerHTML = ""; // the card is optional
  }
}

const STATS_MIN_WALLETS = 10; // below this the counter says more about us than about the market

async function loadStats(view: HTMLElement): Promise<void> {
  const el = view.querySelector<HTMLElement>("[data-stats]");
  try {
    const s = await api.stats();
    if (!el || s.wallets < STATS_MIN_WALLETS) return;
    el.innerHTML = `<span class="num text-ink-2">${s.wallets.toLocaleString("en-US")}</span> wallets checked so far, holding
      <span class="num text-ink-2">${usd(s.paper_usd, { compact: true })}</span> on paper.
      <span class="num loss">${usd(s.lost_usd, { compact: true })}</span> of it would not come back out if sold today.${s.largest_gap_usd && s.largest_gap_usd >= 100 ? ` The largest gap in one wallet: <span class="num loss">${usd(s.largest_gap_usd, { compact: true })}</span>.` : ""}`;
    el.classList.remove("hidden");
  } catch {
    /* the counter is optional */
  }
}

const LIVE_WINDOW_TEXT = { "24h": "in the last 24 hours", "7d": "in the last 7 days", all: "so far" } as const;

/** "Live: N checks against Jupiter in the last 24 hours · X% inside our range · median error Y%",
 *  from the shortest window with enough checks; hidden until there are enough. */
async function loadLiveAccuracy(view: HTMLElement): Promise<void> {
  const el = view.querySelector<HTMLElement>("[data-live-accuracy]");
  if (!el) return;
  try {
    for (const w of ["24h", "7d", "all"] as const) {
      const a = await api.accuracyLive(w);
      if (a.in_range_pct == null || a.median_abs_err_pct == null) continue;
      el.innerHTML = `<span class="text-ink-2">Live:</span> <span class="num text-ink-2">${a.checks.toLocaleString("en-US")}</span> checks against Jupiter ${LIVE_WINDOW_TEXT[w]}, on ${a.tokens} ${a.tokens === 1 ? "token" : "tokens"} ·
        <span class="num text-ink-2">${pct(a.in_range_pct, 0)}</span> inside our range · median error <span class="num text-ink-2">${pct(a.median_abs_err_pct, 2)}</span>.
        <a class="link" href="/methodology#live" data-nav>How it's counted</a>`;
      el.classList.remove("hidden");
      return;
    }
  } catch {
    /* the line is optional */
  }
}

const VS_JUPITER: [string, string, string][] = [
  [
    "Your whole wallet",
    "One token, one amount per quote.",
    "Every position at once, and the total you could actually take out.",
  ],
  [
    "How big is too big",
    "What this one size gets you.",
    "The cost at every size, and the largest sell that loses at most 1%, 3% or 5%.",
  ],
  [
    "Before you buy",
    "The price of getting in.",
    "What it costs to get in and back out at today's liquidity, so you know the exit before the entry.",
  ],
  [
    "What can trap you",
    "Whether a route exists right now.",
    "Mint and freeze authority, holder concentration, liquidity pulled this week, tokens Jupiter won't route.",
  ],
];

/** Jupiter is the router you trade on; this says what TrueExit answers that a quote doesn't. */
function whyNotJupiter(): string {
  return `
  <section class="reveal mt-20 border-t border-rule pt-10" aria-labelledby="vs-jupiter">
    <div class="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] lg:gap-16">
      <div class="min-w-0">
        <h2 id="vs-jupiter" class="font-display text-2xl font-semibold">Why not just ask Jupiter?</h2>
        <p class="mt-3 text-ink-2">Jupiter is the swap router you'd trade on. Ask it about one amount and it quotes one number, once you've already decided what to trade. TrueExit answers the questions before that.</p>
        <p class="mt-4 text-sm text-muted">We also use Jupiter as our yardstick: every estimate sits next to its live quote, and <a class="link" href="/methodology" data-nav>how often we match it</a> is published.</p>
      </div>
      <div class="min-w-0">
        <div class="hidden grid-cols-[10rem_minmax(0,1fr)_minmax(0,1.4fr)] gap-6 border-b border-rule pb-2 md:grid">
          <span></span><span class="label">A Jupiter quote</span><span class="label">TrueExit</span>
        </div>
        <dl>
          ${VS_JUPITER.map(
            ([q, jup, us]) => `<div class="grid gap-1 border-b border-rule py-4 md:grid-cols-[10rem_minmax(0,1fr)_minmax(0,1.4fr)] md:gap-6">
              <dt class="text-sm font-medium text-ink">${q}</dt>
              <dd class="text-sm text-muted"><span class="label mr-2 md:hidden">Jupiter</span>${jup}</dd>
              <dd class="text-sm text-ink-2"><span class="label mr-2 md:hidden">TrueExit</span>${us}</dd>
            </div>`,
          ).join("")}
        </dl>
      </div>
    </div>
  </section>`;
}

function exampleRow(e: Example): string {
  const figures =
    // Only the share lost: dollar figures drift with prices between refreshes, the share much less.
    e.loss_pct != null
      ? `<span class="whitespace-nowrap text-sm text-muted sm:text-right">${e.loss_pct >= 1 ? `loses <span class="num ${sev(e.loss_pct)}">${pct(e.loss_pct, 0)}</span> selling everything` : "sells close to its paper value"}</span>`
      : "";
  return `<li class="border-b border-rule">
    <a href="/wallet/${esc(e.wallet)}" data-nav class="row grid grid-cols-[minmax(0,1fr)] items-baseline gap-x-4 gap-y-1 px-1 py-3 sm:grid-cols-[minmax(0,1fr)_auto]">
      <span class="min-w-0"><span class="block truncate text-ink">${esc(e.title)}</span>
        <span class="num text-xs text-faint">${esc(short(e.wallet))}</span></span>
      ${figures}
    </a></li>`;
}

/** Real public wallets per scenario, refreshed by the API; the static links stay if this fails. */
async function loadExamples(view: HTMLElement): Promise<void> {
  const box = view.querySelector<HTMLElement>("[data-examples]");
  let data;
  try {
    data = await api.examples();
  } catch {
    return;
  }
  const featured = data.examples.filter((e) => e.scenario && e.title);
  if (!box || !box.isConnected || !featured.length) return;
  const asOf = data.generated_at
    ? ` · figures as of ${new Date(data.generated_at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}`
    : "";
  box.innerHTML = `
    <p class="label">Real wallets to try${esc(asOf)}</p>
    <ul class="mt-2 border-t border-rule">${featured.map(exampleRow).join("")}</ul>
    <p class="mt-2 text-xs text-muted">Opening a wallet runs a fresh report, so the share will have moved a little since.</p>
    <p class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted">
      <button type="button" class="btn btn-ghost px-3 py-2 text-sm" data-random>Random wallet</button>
      <span>or a token: <a class="link" href="/token/${EXAMPLE_TOKEN}" data-nav>a pump.fun coin</a></span>
    </p>`;
  box.querySelector("[data-random]")?.addEventListener("click", () => {
    const pool = data.examples;
    navigate(`/wallet/${pool[Math.floor(Math.random() * pool.length)].wallet}`);
  });
}
