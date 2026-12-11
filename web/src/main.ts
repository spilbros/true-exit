import "./style.css";
import { ApiError, SOLANA_ADDRESS, api } from "./api";
import { esc } from "./format";
import { renderBlink } from "./views/blink";
import { renderHome } from "./views/home";
import { renderMethodology } from "./views/methodology";
import { renderToken } from "./views/token";
import { renderWallet } from "./views/wallet";

export type Cleanup = () => void;

const root = document.querySelector<HTMLElement>("#app")!;
let cleanup: Cleanup | null = null;

export function navigate(path: string, replace = false): void {
  if (replace) history.replaceState(null, "", path);
  else history.pushState(null, "", path);
  render();
}

/** One input for both jobs: a wallet opens the exit report, a token opens the pre-trade check. */
export function searchForm(opts: { large?: boolean; value?: string } = {}): string {
  const size = opts.large ? "px-4 py-3.5 text-base" : "px-3 py-2 text-sm";
  return `<form data-search class="flex w-full gap-2" novalidate>
    <label class="sr-only" for="q">Solana wallet or token address</label>
    <input id="q" name="q" class="input min-w-0 flex-1 ${size}" autocomplete="off" spellcheck="false"
      placeholder="Wallet or token address" value="${esc(opts.value ?? "")}" />
    <button class="btn btn-primary ${opts.large ? "px-6 text-base" : "px-4 text-sm"}" type="submit">Check</button>
  </form>
  <p data-search-error class="mt-2 hidden text-sm loss" role="alert"></p>`;
}

function bindSearch(scope: HTMLElement): void {
  scope.querySelectorAll<HTMLFormElement>("form[data-search]").forEach((form) => {
    const input = form.querySelector<HTMLInputElement>("input")!;
    const button = form.querySelector<HTMLButtonElement>("button")!;
    const error = form.parentElement!.querySelector<HTMLElement>("[data-search-error]")!;
    const fail = (msg: string) => {
      error.textContent = msg;
      error.classList.remove("hidden");
      input.setAttribute("aria-invalid", "true");
    };
    input.addEventListener("input", () => {
      error.classList.add("hidden");
      input.removeAttribute("aria-invalid");
    });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const q = input.value.trim();
      if (!q) return fail("Paste a Solana wallet or token address.");
      if (/^0x[0-9a-fA-F]+$/.test(q)) return fail("That's an Ethereum/EVM address. TrueExit works with Solana addresses only.");
      if (!SOLANA_ADDRESS.test(q))
        return fail(
          /^[A-Za-z0-9$]{1,12}$/.test(q)
            ? "Paste the token's mint address (from Solscan or Jupiter). Symbols aren't unique on Solana, so we don't search by them."
            : "That isn't a Solana address. It should be 32–44 letters and digits.",
        );
      button.setAttribute("aria-busy", "true");
      button.textContent = "Checking…";
      try {
        const r = await api.resolve(q);
        if (r.kind === "program") throw new ApiError(422, "This is a Solana program address, not a personal wallet. Paste a wallet or a token mint.");
        navigate(r.kind === "token" ? `/token/${q}` : `/wallet/${q}`);
      } catch (err) {
        fail(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
        button.removeAttribute("aria-busy");
        button.textContent = "Check";
      }
    });
  });
}

function shell(content: string, withSearch: boolean): string {
  return `<div class="flex min-h-screen flex-col">
    <header class="border-b border-rule">
      <div class="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-x-6 gap-y-3 px-5 py-4 sm:px-8">
        <div class="flex items-baseline gap-6">
          <a href="/" data-nav class="font-display text-lg font-semibold tracking-tight text-ink">TrueExit</a>
          <a href="/methodology" data-nav class="link whitespace-nowrap text-sm text-ink-2">How it works</a>
        </div>
        ${withSearch ? `<div class="w-full sm:w-auto sm:min-w-[26rem]">${searchForm()}</div>` : ""}
      </div>
    </header>
    <main class="mx-auto w-full max-w-6xl flex-1 px-5 py-10 sm:px-8 sm:py-14">${content}</main>
    <footer class="border-t border-rule">
      <div class="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-5 py-5 text-xs text-muted sm:px-8">
        <span>Market data by <a class="link" href="https://www.coingecko.com/en/api" target="_blank" rel="noopener">CoinGecko</a> · live quotes by <a class="link" href="https://jup.ag" target="_blank" rel="noopener">Jupiter</a></span>
        <span><a class="link" href="/methodology" data-nav>Methodology &amp; accuracy</a> · Estimates, not financial advice. We never touch your keys or trade for you.</span>
      </div>
    </footer>
  </div>`;
}

function render(): void {
  renderedPath = location.pathname;
  cleanup?.();
  cleanup = null;
  const path = location.pathname;
  const wallet = path.match(/^\/wallet\/([1-9A-HJ-NP-Za-km-z]{32,44})\/?$/);
  const token = path.match(/^\/token\/([1-9A-HJ-NP-Za-km-z]{32,44})\/?$/);
  const blink = path.match(/^\/blink\/([1-9A-HJ-NP-Za-km-z]{32,44})\/?$/);

  if (wallet || token) {
    root.innerHTML = shell(`<div data-view></div>`, true);
    const view = root.querySelector<HTMLElement>("[data-view]")!;
    cleanup = wallet ? renderWallet(view, wallet[1]) : renderToken(view, token![1]);
    document.title = wallet ? "Wallet exit report · TrueExit" : "Pre-trade check · TrueExit";
  } else if (blink) {
    root.innerHTML = shell(`<div data-view></div>`, true);
    cleanup = renderBlink(root.querySelector<HTMLElement>("[data-view]")!, blink[1]);
    document.title = "Blink · TrueExit";
  } else if (/^\/methodology\/?$/.test(path)) {
    root.innerHTML = shell(`<div data-view></div>`, true);
    cleanup = renderMethodology(root.querySelector<HTMLElement>("[data-view]")!);
    document.title = "Methodology & accuracy · TrueExit";
  } else if (/^\/(index\.html)?$/.test(path)) {
    root.innerHTML = shell(`<div data-view></div>`, false);
    renderHome(root.querySelector<HTMLElement>("[data-view]")!);
    document.title = "TrueExit · What you'd actually get";
    if (path !== "/") history.replaceState(null, "", "/");
  } else {
    const what = /^\/(wallet|token|blink)\//.test(path)
      ? "That isn't a valid Solana address. Addresses are 32–44 letters and digits, without 0, O, I or l."
      : "There's no page at this address.";
    root.innerHTML = shell(
      `<div class="py-16"><p class="label">Not found</p><h1 class="mt-3 font-display text-3xl font-semibold">${what}</h1>
        <p class="mt-4 text-ink-2">Paste a wallet or token address above, or <a class="link" href="/" data-nav>start from the examples</a>.</p></div>`,
      true,
    );
    document.title = "Not found · TrueExit";
  }
  bindSearch(root);
  window.scrollTo(0, 0);
}

// Internal links navigate without a page load.
document.addEventListener("click", (e) => {
  const a = (e.target as HTMLElement).closest<HTMLAnchorElement>("a[data-nav]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
  e.preventDefault();
  navigate(a.getAttribute("href")!);
});
// In-page anchors (#accuracy) also fire popstate; only a new path re-renders.
let renderedPath = location.pathname;
window.addEventListener("popstate", () => {
  if (location.pathname !== renderedPath) render();
});
render();
