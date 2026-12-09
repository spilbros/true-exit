import "./style.css";

const app = document.querySelector<HTMLElement>("#app")!;

app.innerHTML = `
  <h1 class="text-3xl font-semibold">TrueExit</h1>
  <p class="mt-2 text-neutral-400">The price on screen is not what you get. See what you'd actually receive.</p>
  <p id="status" class="mt-8 text-sm text-neutral-500">Checking API...</p>
  <p class="mt-16 text-xs text-neutral-600">Data by CoinGecko. Not financial advice.</p>
`;

const status = document.querySelector<HTMLElement>("#status")!;

fetch("/api/health")
  .then((r) => r.json())
  .then((h: { status: string; coingecko_key_configured: boolean }) => {
    status.textContent = `API: ${h.status}${h.coingecko_key_configured ? "" : " (COINGECKO_API_KEY missing)"}`;
  })
  .catch(() => {
    status.textContent = "API unreachable";
  });
