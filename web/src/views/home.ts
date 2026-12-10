import { api, type Example } from "../api";
import { esc, pct, short, usd } from "../format";
import { navigate, searchForm } from "../main";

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
      <div class="mt-10 max-w-xl">${searchForm({ large: true })}</div>
      <div class="mt-4 max-w-xl" data-examples>
        <p class="text-sm text-muted">
          Try an example:
          <a class="link" href="/wallet/${EXAMPLE_WALLET}" data-nav>a small-cap wallet</a> ·
          <a class="link" href="/token/${EXAMPLE_TOKEN}" data-nav>a pump.fun token</a>
        </p>
      </div>
    </div>
    <dl class="reveal self-end border-t border-rule">
      ${ROWS.map(
        ([k, v]) => `<div class="grid gap-1 border-b border-rule py-5 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-6">
          <dt class="label pt-0.5">${k}</dt><dd class="text-sm text-ink-2">${v}</dd></div>`,
      ).join("")}
      <p class="pt-5 text-xs text-muted">Read-only. No wallet connection needed, no keys, no trades on your behalf.</p>
    </dl>
  </section>`;
  void loadExamples(view);
}

function exampleRow(e: Example): string {
  const figures =
    e.paper_usd != null && e.receive_usd != null
      ? `<span class="num whitespace-nowrap text-sm text-muted sm:text-right">${usd(e.paper_usd, { compact: true })} → <span class="text-ink">${usd(e.receive_usd, { compact: true })}</span>${e.loss_pct != null && e.loss_pct >= 2 ? ` <span class="loss">−${pct(e.loss_pct, 0)}</span>` : ""}</span>`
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
    <p class="mt-2 text-xs text-muted">Opening a wallet runs a fresh report, so its numbers will have moved since.</p>
    <p class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted">
      <button type="button" class="btn btn-ghost px-3 py-2 text-sm" data-random>Random wallet</button>
      <span>or a token: <a class="link" href="/token/${EXAMPLE_TOKEN}" data-nav>a pump.fun coin</a></span>
    </p>`;
  box.querySelector("[data-random]")?.addEventListener("click", () => {
    const pool = data.examples;
    navigate(`/wallet/${pool[Math.floor(Math.random() * pool.length)].wallet}`);
  });
}
