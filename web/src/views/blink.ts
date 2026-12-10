import { esc } from "../format";

/** Minimal Solana Actions types: the subset our blink uses (spec v2, solana-actions/packages/actions-spec). */
interface LinkedAction {
  type: "post" | "external-link" | "transaction" | "message";
  label: string;
  href: string;
  parameters?: { name: string; label?: string; type?: string; min?: number; required?: boolean }[];
}
interface Action {
  icon: string;
  title: string;
  description: string;
  label: string;
  links?: { actions: LinkedAction[] };
}

// Our actions never build a transaction, so no wallet is involved; the spec still requires an account.
const READ_ONLY_ACCOUNT = "11111111111111111111111111111111";

/**
 * Renders TrueExit's own blink from its Action API, the way a blink client would.
 * Only same-origin action URLs are fetched.
 */
export function renderBlink(view: HTMLElement, mint: string): () => void {
  const ctrl = new AbortController();
  const actionPath = `/api/actions/token/${mint}`;
  const actionUrl = `${location.origin}${actionPath}`;
  view.innerHTML = `
  <div class="grid grid-cols-[minmax(0,1fr)] gap-12 lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)] lg:gap-16">
    <div data-card class="panel overflow-hidden"><div class="skeleton aspect-square rounded-none"></div><div class="space-y-3 p-5"><div class="skeleton h-6 w-3/4"></div><div class="skeleton h-16"></div></div></div>
    <div class="min-w-0 max-w-xl">
      <p class="label">Solana Blink</p>
      <h1 class="mt-3 font-display text-3xl font-semibold">Check before you buy, anywhere a link goes</h1>
      <p class="mt-4 text-ink-2">
        A <em>blink</em> is a link that Solana wallets and apps open as a card with buttons. This one runs the pre-trade check
        in place: pick a size, see what you'd get back. No wallet connection and no transaction: it only reads.
      </p>
      <p class="mt-4 text-ink-2">The card on this page is drawn from the same Action API a wallet would call.</p>
      <dl class="mt-8 space-y-4 text-sm">
        <div><dt class="label">Action URL</dt>
          <dd class="mt-1 flex gap-2"><code class="num min-w-0 flex-1 truncate rounded-[var(--radius-ctl)] border border-rule bg-paper-2 px-3 py-2 text-ink-2">${esc(actionUrl)}</code>
          <button type="button" class="btn btn-ghost px-3 py-2 text-sm" data-copy="${esc(`solana-action:${actionUrl}`)}">Copy</button></dd></div>
        <div><dt class="label">Or share the token page</dt>
          <dd class="mt-1 text-ink-2"><span class="num [overflow-wrap:anywhere]">/token/${esc(mint)}</span> maps to this action through <a class="link" href="/actions.json" target="_blank" rel="noopener">actions.json</a>, so clients that read it unfurl the page link into the card.</dd></div>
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
      const body = await r.json();
      if (!r.ok) throw new Error(body.message ?? "This blink isn't available.");
      draw(card, body as Action, ctrl.signal);
    })
    .catch((e) => {
      if (!ctrl.signal.aborted) card.innerHTML = `<p class="p-5 text-sm loss">${esc(e.message)}</p>`;
    });
  return () => ctrl.abort();
}

function draw(card: HTMLElement, a: Action, signal: AbortSignal): void {
  const actions = a.links?.actions ?? [{ type: "post", label: a.label, href: "" }];
  const buttons = actions.filter((x) => !x.parameters?.length);
  const inputs = actions.filter((x) => x.parameters?.length);
  card.innerHTML = `
    <img src="${esc(a.icon)}" alt="" class="aspect-square w-full border-b border-rule object-cover" />
    <div class="p-5">
      <p class="text-xs text-muted">${esc(location.host)}</p>
      <h2 class="mt-1 font-semibold text-ink">${esc(a.title)}</h2>
      <p class="mt-2 text-sm text-ink-2">${esc(a.description)}</p>
      <div class="mt-4 flex flex-wrap gap-2">${buttons
        .map((x, i) => `<button type="button" class="btn ${x.type === "external-link" ? "btn-primary" : "btn-ghost num"} flex-1 px-3 py-2 text-sm" data-i="${i}">${esc(x.label)}${x.type === "external-link" ? " ↗" : ""}</button>`)
        .join("")}</div>
      ${inputs
        .map(
          (x, i) => `<form class="mt-2 flex gap-2" data-f="${i}">
          <input class="input num min-w-0 flex-1 px-3 py-2 text-sm" name="${esc(x.parameters![0].name)}" inputmode="decimal"
            placeholder="${esc(x.parameters![0].label ?? "")}" ${x.parameters![0].required ? "required" : ""} />
          <button class="btn btn-ghost px-3 py-2 text-sm">${esc(x.label)}</button></form>`,
        )
        .join("")}
      <p class="mt-3 hidden text-sm loss" data-err role="alert"></p>
    </div>`;

  const err = card.querySelector<HTMLElement>("[data-err]")!;
  const run = async (x: LinkedAction, values: Record<string, string> = {}, el?: HTMLButtonElement) => {
    const href = x.href.replace(/\{(\w+)\}/g, (_, k) => encodeURIComponent(values[k] ?? ""));
    if (!href.startsWith("/")) return; // same-origin actions only
    err.classList.add("hidden");
    el?.setAttribute("aria-busy", "true");
    try {
      const r = await fetch(href, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ account: READ_ONLY_ACCOUNT, type: x.type }),
        signal,
      });
      const body = await r.json();
      if (!r.ok) throw new Error(body.message ?? "Something went wrong.");
      if (body.type === "external-link" && body.externalLink?.startsWith(location.origin)) {
        window.open(body.externalLink, "_blank", "noopener");
      } else if (body.links?.next?.type === "inline") {
        draw(card, body.links.next.action as Action, signal);
      }
    } catch (e) {
      if (signal.aborted) return;
      err.textContent = e instanceof Error ? e.message : "Something went wrong.";
      err.classList.remove("hidden");
    } finally {
      el?.removeAttribute("aria-busy");
    }
  };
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
