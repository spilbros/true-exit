import { esc } from "../format";
import { type Connected, connect, signAndSend, solanaWallets } from "../solwallet";

/** Minimal Solana Actions types: the subset our blink uses (spec v2, solana-actions/packages/actions-spec). */
interface LinkedAction {
  type: "post" | "external-link" | "transaction" | "message";
  label: string;
  href: string;
  parameters?: { name: string; label?: string; type?: string; min?: number; required?: boolean }[];
}
interface Action {
  type?: "action" | "completed";
  icon: string;
  title: string;
  description: string;
  label: string;
  links?: { actions: LinkedAction[] };
  error?: { message: string };
}

// Check buttons only read; the spec still requires an account, so use the connected one or a placeholder.
const READ_ONLY_ACCOUNT = "11111111111111111111111111111111";
let connected: Connected | null = null;

/** Escape, then turn bare https URLs from our own action descriptions into links. */
function linkify(text: string): string {
  return esc(text).replace(/https:\/\/[^\s<]+[^\s<.,)]/g, (u) => `<a class="link [overflow-wrap:anywhere]" href="${u}" target="_blank" rel="noopener">${u}</a>`);
}

/** Parse a JSON body; a proxy error page (HTML) becomes a readable error instead of a JSON SyntaxError. */
async function readJson(r: Response): Promise<{ message?: string } & Record<string, unknown>> {
  try {
    return await r.json();
  } catch {
    throw new Error(r.ok ? "The server sent an unreadable answer. Try again." : `The server is busy (${r.status}). Try again in a moment.`);
  }
}

/**
 * Renders TrueExit's own blink from its Action API, the way a blink client would.
 * Only same-origin action URLs are fetched.
 */
const COPY = {
  buy: {
    title: "Check before you buy, anywhere a link goes",
    body: `<p class="mt-4 text-ink-2">
        A <em>blink</em> is a link that Solana wallets and apps open as a card with buttons. This one runs the pre-trade check
        in place: pick a size, see what you'd get back. Only then does it offer the buy, with the round-trip cost on the button.
      </p>
      <p class="mt-4 text-ink-2">
        The buy is a Jupiter swap from SOL that your own wallet (Phantom, Solflare, Backpack) shows and signs; TrueExit never sees a key.
        It is withheld when the token can trap you: freeze authority, a honeypot flag, or no route back out. Dollar stablecoins (USDC, USDT, PYUSD) are not offered: their issuers hold freeze authority by law, and they are cash, not a position to check.
      </p>`,
  },
  sell: {
    title: "Sell without overpaying the pool",
    body: `<p class="mt-4 text-ink-2">
        A <em>blink</em> is a link that Solana wallets and apps open as a card with buttons. This one sells a position you hold,
        starting with the largest size that loses at most 3% to price impact and fees right now. Sell that, wait for traders to
        refill the pools, sell again: that's the exit plan from your wallet report, one signature at a time.
      </p>
      <p class="mt-4 text-ink-2">
        Each sell is a Jupiter swap into USDC that your own wallet (Phantom, Solflare, Backpack) shows and signs, with the amount and
        what you'd get in the prompt; TrueExit never sees a key.
      </p>`,
  },
};

export function renderBlink(view: HTMLElement, mint: string, kind: "buy" | "sell" = "buy"): () => void {
  const ctrl = new AbortController();
  const budget = new URLSearchParams(location.search).get("budget");
  const actionPath =
    kind === "sell"
      ? `/api/actions/sell/${mint}${budget && /^[135]$/.test(budget) ? `?budget=${budget}` : ""}`
      : `/api/actions/token/${mint}`;
  const actionUrl = `${location.origin}${actionPath}`;
  view.innerHTML = `
  <div class="grid grid-cols-[minmax(0,1fr)] gap-12 lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)] lg:gap-16">
    <div data-card class="panel overflow-hidden"><div class="skeleton aspect-square rounded-none"></div><div class="space-y-3 p-5"><div class="skeleton h-6 w-3/4"></div><div class="skeleton h-16"></div></div></div>
    <div class="min-w-0 max-w-xl">
      <p class="label">Solana Blink</p>
      <h1 class="mt-3 font-display text-3xl font-semibold">${COPY[kind].title}</h1>
      ${COPY[kind].body}
      <p class="mt-4 text-ink-2">The card on this page is drawn from the same Action API a wallet would call.</p>
      <dl class="mt-8 space-y-4 text-sm">
        <div><dt class="label">Action URL</dt>
          <dd class="mt-1 flex gap-2"><code class="num min-w-0 flex-1 truncate rounded-[var(--radius-ctl)] border border-rule bg-paper-2 px-3 py-2 text-ink-2">${esc(actionUrl)}</code>
          <button type="button" class="btn btn-ghost px-3 py-2 text-sm" data-copy="${esc(`solana-action:${actionUrl}`)}">Copy</button></dd></div>
        ${kind === "buy" ? `<div><dt class="label">Or share the token page</dt>
          <dd class="mt-1 text-ink-2"><span class="num [overflow-wrap:anywhere]">/token/${esc(mint)}</span> maps to this action through <a class="link" href="/actions.json" target="_blank" rel="noopener">actions.json</a>, so clients that read it unfurl the page link into the card.</dd></div>` : ""}
      </dl>
      <p class="mt-8 text-xs text-muted">Estimates, not financial advice.</p>
    </div>
  </div>`;

  view.querySelector<HTMLButtonElement>("[data-copy]")!.addEventListener("click", async (e) => {
    const b = e.currentTarget as HTMLButtonElement;
    try {
      await navigator.clipboard.writeText(b.dataset.copy!);
      b.textContent = "Copied";
    } catch {
      b.textContent = "Copy failed";
    }
    setTimeout(() => (b.textContent = "Copy"), 1600);
  });

  const card = view.querySelector<HTMLElement>("[data-card]")!;
  fetch(actionPath, { signal: ctrl.signal })
    .then(async (r) => {
      const body = await readJson(r);
      if (!r.ok) throw new Error(body.message ?? "This blink isn't available.");
      draw(card, body as unknown as Action, ctrl.signal);
    })
    .catch((e) => {
      if (!ctrl.signal.aborted) card.innerHTML = `<p class="p-5 text-sm loss">${esc(e.message)}</p>`;
    });
  return () => ctrl.abort();
}

function draw(card: HTMLElement, a: Action, signal: AbortSignal): void {
  const actions = a.type === "completed" ? [] : (a.links?.actions ?? [{ type: "post", label: a.label, href: "" }]);
  const buttons = actions.filter((x) => !x.parameters?.length);
  const firstTx = buttons.findIndex((x) => x.type === "transaction");
  const inputs = actions.filter((x) => x.parameters?.length);
  card.innerHTML = `
    <img src="${esc(a.icon)}" alt="" class="aspect-square w-full border-b border-rule object-cover" />
    <div class="p-5">
      <p class="text-xs text-muted">${esc(location.host)}</p>
      <h2 class="mt-1 font-semibold text-ink">${esc(a.title)}</h2>
      <p class="mt-2 text-sm text-ink-2">${linkify(a.description)}</p>
      ${a.error ? `<p class="mt-3 rounded-[var(--radius-ctl)] border border-rule bg-paper-2 px-3 py-2 text-sm loss" role="note">${esc(a.error.message)}</p>` : ""}
      <div class="mt-4 flex flex-wrap gap-2">${buttons
        .map(
          (x, i) =>
            `<button type="button" class="btn ${i === firstTx ? "btn-primary basis-full" : "btn-ghost num"} flex-1 px-3 py-2 text-sm" data-i="${i}">${esc(x.label)}${x.type === "external-link" ? " ↗" : ""}</button>`,
        )
        .join("")}</div>
      ${inputs
        .map(
          (x, i) => `<form class="mt-2 flex gap-2" data-f="${i}">
          <input class="input num min-w-0 flex-1 px-3 py-2 text-sm" name="${esc(x.parameters![0].name)}" inputmode="decimal"
            placeholder="${esc(x.parameters![0].label ?? "")}" ${x.parameters![0].required ? "required" : ""} />
          <button class="btn btn-ghost px-3 py-2 text-sm">${esc(x.label)}</button></form>`,
        )
        .join("")}
      <p class="mt-3 hidden text-sm text-ink-2" data-status aria-live="polite"></p>
      <p class="mt-3 hidden text-sm loss" data-err role="alert"></p>
      ${a.type === "completed" ? "" : connected
        ? `<p class="mt-3 text-xs text-muted">Wallet ${esc(connected.wallet.name)} · ${esc(connected.account.address.slice(0, 4))}…${esc(connected.account.address.slice(-4))}</p>`
        : `<div class="mt-3 flex flex-wrap items-center gap-3 text-xs text-muted"><button type="button" class="btn btn-ghost px-3 py-1.5 text-xs" data-connect>Connect wallet</button><span>Checks need no wallet. Buying or selling asks your wallet to sign.</span></div>`}
    </div>`;

  const err = card.querySelector<HTMLElement>("[data-err]")!;
  const status = card.querySelector<HTMLElement>("[data-status]")!;
  const say = (text: string) => {
    status.textContent = text;
    status.classList.toggle("hidden", !text);
  };
  const post = async (href: string, body: object) => {
    const r = await fetch(href, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
    const json = await readJson(r);
    if (!r.ok) throw new Error(json.message ?? "Something went wrong.");
    return json as any; // eslint-disable-line @typescript-eslint/no-explicit-any
  };
  const buy = async (href: string) => {
    if (!connected) {
      const wallet = solanaWallets()[0];
      if (!wallet) throw new Error("No Solana wallet found in this browser. Install Phantom, Solflare or Backpack to sign.");
      say(`Connecting ${wallet.name}…`);
      connected = await connect(wallet);
    }
    say("Building the swap…");
    const res = await post(href, { account: connected.account.address, type: "transaction" });
    say(`Confirm in ${connected.wallet.name}: ${res.message ?? "swap"}`);
    const signature = await signAndSend(connected, res.transaction);
    const next = res.links?.next;
    if (next?.type === "post" && typeof next.href === "string" && next.href.startsWith("/")) {
      say("Sent. Waiting for Solana to confirm…");
      draw(card, (await post(next.href, { account: connected.account.address, signature })) as Action, signal);
    } else {
      draw(card, { type: "completed", icon: a.icon, title: "Swap sent", label: "Done", description: `https://solscan.io/tx/${signature}` }, signal);
    }
  };
  const run = async (x: LinkedAction, values: Record<string, string> = {}, el?: HTMLButtonElement) => {
    const href = x.href.replace(/\{(\w+)\}/g, (_, k) => encodeURIComponent(values[k] ?? ""));
    if (!href.startsWith("/")) return; // same-origin actions only
    err.classList.add("hidden");
    el?.setAttribute("aria-busy", "true");
    try {
      if (x.type === "transaction") return await buy(href);
      const body = await post(href, { account: connected?.account.address ?? READ_ONLY_ACCOUNT, type: x.type });
      if (body.type === "external-link" && body.externalLink?.startsWith(location.origin)) {
        window.open(body.externalLink, "_blank", "noopener");
      } else if (body.links?.next?.type === "inline") {
        draw(card, body.links.next.action as Action, signal);
      }
    } catch (e) {
      if (signal.aborted) return;
      say("");
      err.textContent = e instanceof Error ? e.message : "Something went wrong.";
      err.classList.remove("hidden");
    } finally {
      el?.removeAttribute("aria-busy");
    }
  };
  card.querySelector<HTMLButtonElement>("[data-connect]")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget as HTMLButtonElement;
    err.classList.add("hidden");
    const wallet = solanaWallets()[0];
    if (!wallet) {
      err.textContent = "No Solana wallet found in this browser. Install Phantom, Solflare or Backpack to sign.";
      err.classList.remove("hidden");
      return;
    }
    btn.setAttribute("aria-busy", "true");
    try {
      connected = await connect(wallet);
      draw(card, a, signal);
    } catch (x) {
      err.textContent = x instanceof Error ? x.message : "The wallet didn't connect.";
      err.classList.remove("hidden");
    } finally {
      btn.removeAttribute("aria-busy");
    }
  });
  card.querySelectorAll<HTMLButtonElement>("[data-i]").forEach((b) =>
    b.addEventListener("click", () => run(buttons[Number(b.dataset.i)], {}, b)),
  );
  card.querySelectorAll<HTMLFormElement>("[data-f]").forEach((f) =>
    f.addEventListener("submit", (e) => {
      e.preventDefault();
      const x = inputs[Number(f.dataset.f)];
      run(x, Object.fromEntries(new FormData(f) as unknown as Iterable<[string, string]>), f.querySelector("button")!);
    }),
  );
}
