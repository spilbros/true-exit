import { searchForm } from "../main";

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
  <section class="grid gap-12 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)] lg:gap-16">
    <div class="reveal">
      <h1 class="text-display font-semibold">The price on screen isn't what you get.</h1>
      <p class="mt-6 max-w-xl text-lg text-ink-2">
        Small Solana tokens trade in thin pools. Sell a real position and the price moves against you
        on the way out. TrueExit reads every pool a token trades in and shows what you'd actually receive,
        before you buy and before you sell.
      </p>
      <div class="mt-10 max-w-xl">${searchForm({ large: true })}</div>
      <p class="mt-4 text-sm text-muted">
        Try an example:
        <a class="link" href="/wallet/${EXAMPLE_WALLET}" data-nav>a small-cap wallet</a> ·
        <a class="link" href="/token/${EXAMPLE_TOKEN}" data-nav>a pump.fun token</a>
      </p>
    </div>
    <dl class="reveal self-end border-t border-rule">
      ${ROWS.map(
        ([k, v]) => `<div class="grid gap-1 border-b border-rule py-5 sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-6">
          <dt class="label pt-0.5">${k}</dt><dd class="text-sm text-ink-2">${v}</dd></div>`,
      ).join("")}
      <p class="pt-5 text-xs text-muted">Read-only. No wallet connection needed, no keys, no trades on your behalf.</p>
    </dl>
  </section>`;
}
