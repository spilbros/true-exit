# TrueExit

**The price on screen isn't what you get.**

Small Solana tokens trade in thin pools. Your wallet shows what your tokens are worth on paper, but selling a real position pushes the price down on the way out. TrueExit reads every pool a token trades in and shows what you would actually receive, before you sell and before you buy. Every estimate is checked against a live Jupiter quote, and our accuracy is published.

**Live: https://trueexit.bucovskij.xyz** · [Demo video (2:33)](https://youtu.be/t6fnhmEAlfA) · [Methodology & accuracy](https://trueexit.bucovskij.xyz/methodology) · [Blink](https://trueexit.bucovskij.xyz/blink/NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump)

Built for the [CoinGecko x Superteam hackathon](https://superteam.fun/earn/listing/long-tail-trading-and-financial-markets-with-coingecko-data), Long Tail: Trading & Financial Markets track.

![Wallet exit report](docs/screenshots/wallet.png)

## What it does

**Wallet exit report.** Paste a wallet, or press *Use my wallet* to fill in your address from Phantom, Solflare or Backpack (connect only, nothing is signed). For every token: what it's worth on paper, what you'd get selling all of it today, and how much you'd lose. Open a row for a sell-size slider, the loss curve, the largest sell that stays within a 1%, 3% or 5% loss, the pools behind the estimate, and risk flags. The headline answers one question: *on paper $42k, you'd actually walk away with $31k*, and which positions are holding you in. A second figure shows how much of the wallet you could sell right now losing at most 1%, 3% or 5%, with the same figure per position. Positions too big to sell in one go get an **exit plan**: how many sells of the 3% size it takes, about how many days at no more than 10% of the token's daily volume, and what that saves against selling everything now if the pools refill between sells, next to the no-refill case (the pieces add up to one big sell, so no saving). Piece 1 can be checked against Jupiter and sold from the card through a blink.

**Pre-trade check.** Paste a token address, or type its symbol and pick from the matches (most traded first, since anyone can mint a copycat). The headline is the **max safe size**: the largest buy you could still get back out of for under 3% in total (1% and 5% one click away). Then pick a size and see what the buy costs going in, what you'd get back selling straight away (the round trip), and the largest buy and position you could still exit cheaply at each budget. Shareable link, and a button to the same trade on Jupiter, which you sign yourself.

**Solana Blink: check, then buy.** The pre-trade check as a blink: a link that wallets open as a card with buttons. Pick a size and the result appears in the card; only then does it offer the buy, with the cost on the button ("Buy $500 · −3.4% round trip", or "Buy max safe $2,378"). The buy is a Jupiter swap from SOL that your own wallet signs. It is withheld, with the reason shown, when the token has freeze authority, is flagged as a honeypot, or has no route back out. A second blink sells: from any wallet position (or `/blink/sell/{mint}`), **Sell max safe** sells the largest size that loses at most 3% right now, capped at what you hold, or 25%, 50% or all of it; proceeds arrive as USDC and the wallet prompt states the amount and the expected loss.

**Slippage receipt.** The look back: what the wallet's own swaps of the last 30 days paid over the market price at the moment they were made. Each of the 40 largest swaps is priced pool by pool against the same pool's last buy and sell in *earlier blocks*, so the swap's own price impact (or a sandwich in its block) never sets the reference. The total counts only swaps whose pool traded both ways within 5 minutes before; the rest are listed, greyed out, as low confidence. Every swap links to Solscan and every pool to GeckoTerminal. `/wallet/{address}/receipt`.

**Methodology & accuracy.** A public page with the formulas, data sources and limits, and the results of selling the same amounts through our model and through Jupiter.

| | |
|---|---|
| ![Position detail](docs/screenshots/wallet-token.png) | ![Pre-trade check](docs/screenshots/pretrade.png) |
| ![Accuracy](docs/screenshots/accuracy.png) | ![Blink](docs/screenshots/blink.png) |
| ![Slippage receipt](docs/screenshots/receipt.png) | ![Receipt: each swap, pool by pool](docs/screenshots/receipt-swaps.png) |

## How accurate is it

`scripts/accuracy.py` samples tokens from CoinGecko's top-volume and trending Solana pools, sells $20, $100, $1k, $5k and $20k of each through the model, and asks Jupiter for a live quote on the same amount seconds later. The latest published run (13 Dec 2026, 82 tokens, 391 scored sells) was not used to tune anything: the error bands were set on 11 Dec, and the model changes of 13 Dec came from the misses of a separate 98-token run that shares 1 token with this one. The sample is drawn in turn from thin (under $50K), mid and deep pools:

| | Jupiter inside our range | Median error |
|---|---|---|
| All sells | 98% | 0.03% |
| $20 – $5k sells | 100% | 0.02–0.05% |
| $20k sells | 92% | 0.13% |
| Tokens under $50K liquidity | 100% | 0.12% |
| Tokens over $500K liquidity | 99% | 0.02% |
| Constant-product pools (read on-chain) | 100% | 0.03% |
| Concentrated pools (read tick by tick / bin by bin) | 99% | 0.01% |
| Pools paired with another token | 82% | 0.91% |

Same 98 tokens, the 12 Dec and 13 Dec models measured at the same moment: 97% -> 99% inside the range, median error 0.16% -> 0.11%, concentrated pools 94% -> 99%. Misses that remain are mostly $20k sells through pools paired with another token, and sells where one Jupiter quote spreads across fewer pools than our split.

Majors and stablecoins (SOL, USDC, USDT, JUP, RAY, WIF, BONK, PYTH, JTO) are measured separately at $1k, $20k, $100k and $1M and kept out of the numbers above: Jupiter was inside our range on 32 of 36 sells, SOL within 0.5% even at $1M. All four misses are $1M sells (JUP, RAY, BONK, PYTH) where our figure is higher: each pool alone matches Jupiter, but one Jupiter quote splits a $1M sell across a few pools while we spread it over all of them.

Round trips (the pre-trade check: buy with USDC, sell the tokens straight back) are scored separately against Jupiter doing the same two quotes (`--round-trips`). On a fresh sample (13 Dec 2026, 40 round trips each at $500 and $5,000): Jupiter inside our range on 90%, median gap 0.02 percentage points. Two earlier runs on other tokens that day found two range bugs, both fixed before this one: a cheap round trip's range had shrunk to a point (now at least ±0.25% of the trade), and tokens paired with another token pay that token's spread both ways, which the range had cancelled out.

Edge cases are run through the product's own wallet-row code with a $1,000 position: 15 tokens still on the pump.fun bonding curve (most traded) and 15 dead tokens (pools with $5K–500K in balances, no trades in 24h, over 30 days old, from CoinGecko's megafilter). On 13 Dec 2026 the page showed more than Jupiter pays (by over 5%) on 0 of 30. The first run of this check found one, a copycat "USDC" Jupiter won't route even for $1, which we priced at $854; wallet rows now probe Jupiter with $10 when a whole position has no route and count it as $0 if that fails too (`python scripts/accuracy.py --edges-only`).

Median range width is 3.5%. Earlier on 13 Dec the median error dropped from 0.30% to 0.07% after charging pools paired with another token (PUMP, WBTC, …) for the second swap into SOL/USDC: Jupiter's own buy/sell spread on those tokens was 0.62% against 0.30% of first-pool fees. On 10 Dec, before on-chain reads, it was 0.52%: CoinGecko's pool snapshots valued SOL up to 3.7% too high, and concentrated pools were guessed from their balances with default fees. Reading Raydium (AMM v4, CPMM) and PumpSwap vaults fixed the first; reading Orca Whirlpool and Raydium CLMM active liquidity and fees fixed the second (concentrated pools: 0.84% -> 0.24%). For MAX, x·y=k on the Raydium vaults gives 43.4437 SOL, the same as Jupiter's quote to the last digit.

The same check runs live on any token page (*Verify against Jupiter*, `GET /api/token/{mint}/verify`): $100, $1K, $5K and $20K through the model next to Jupiter's quote for the same tokens, with Jupiter's route. Breakdown by pool type and confidence, the largest misses, and every row: [methodology page](https://trueexit.bucovskij.xyz/methodology), raw data in [`backend/app/accuracy/latest.json`](backend/app/accuracy/latest.json).

**Market cap vs what the pools can pay.** Token pages show CoinGecko's market cap (or FDV, labelled, when there's no verified cap) next to the largest single sell within a 5% loss from our curve: *FDV $1.3M · the pools could pay out about $2.1K of it (0.2%)*. No extra API calls: both come from `tokens/{mint}` and the pool data already loaded.

**If the biggest pool were pulled.** Every position and pre-trade check also runs a stress scenario: the same sell through the pool model without the pool holding the most liquidity (`core/stress.py`), shown with that pool's LP lock status from CoinGecko's `locked_liquidity_percentage` (daily; "unknown" when missing). A single pool reads "no way out".

**Live checks.** The run above is fixed in time; the product also keeps score continuously. Every model-vs-Jupiter comparison a real request already makes (wallet positions, the sell slider, token round trips, the *Verify against Jupiter* button) is stored in SQLite, one per token, size band and hour, and scored the same way: the raw model before any Jupiter adjustment. `GET /api/accuracy/live?window=24h|7d|all` returns the share inside our range and the median / p90 absolute error; the homepage and the "Live checks" section of `/methodology` show it, with no percentage until there are 10 checks ([`backend/app/services/live_accuracy.py`](backend/app/services/live_accuracy.py)).

**Share cards.** Token and wallet links unfurl with their numbers: nginx adds Open Graph / Twitter tags to `/token/{mint}` and `/wallet/{address}` pointing at `/api/og/token/{mint}.png?usd=` and `/api/og/wallet/{address}.png`, 1200×630 PNGs the API draws with Pillow from the same report (cached 5 minutes). Only the base58 address and a numeric size from the URL reach the tags.

## Use TrueExit from your own app

One public endpoint answers the question the site is built around: how big a buy can you still get back out of?

```bash
curl "https://trueexit.bucovskij.xyz/api/v1/maxsafe/6d9fD5SxvN4DAG4SHQD8pebm8TM6XeSbYezPDjdapump?budget=3"
```

```json
{"mint": "6d9f…pump", "symbol": "PINO", "budget_pct": 3.0, "max_safe_usd": 517.48,
 "round_trip_pct": 3.98, "jupiter_round_trip_pct": 3.98, "jupiter_vs_range": "below",
 "within_budget": false, "confidence": "low",
 "report_url": "https://trueexit.bucovskij.xyz/token/6d9f…pump?usd=517", "meta": {"sources": [ … ]}}
```

`budget` is the loss allowed for buying and selling back, in percent: 1, 3 or 5. `max_safe_usd` comes from our pool curve; the same size is then re-checked against Jupiter's live round trip, and `round_trip_pct` takes Jupiter's figure when it is more cautious, so `within_budget` says whether it still fits. `max_safe_usd` is null with a `reason` when there are no pools or even $10 costs more than the budget. Any origin may call it (CORS `*`); 30 requests a minute per client. Every answer carries its evidence trail in `meta.sources`.

## How CoinGecko API is used

CoinGecko's onchain (GeckoTerminal) data is the input to the exit model: without pool balances there is nothing to compute. All calls go through one async client ([`backend/app/clients/coingecko.py`](backend/app/clients/coingecko.py)) with a SQLite TTL cache and a per-request call counter, reported in every API response's `meta`.

| Endpoint (`/api/v3/onchain/...`) | What it drives | Cache |
|---|---|---|
| `wallets/{wallet}/balances?networks=solana` | The holdings in a wallet report | 60 s |
| `networks/solana/tokens/{mint}` | Market price, 24h volume, total liquidity of a token and of pair tokens in two-step exits; `market_cap_usd` / `fdv_usd` for market cap vs exitable | 60 s |
| `networks/solana/tokens/{mint}/pools` | Every pool a token trades in, its DEX, fee in the name, 24h volume | 60 s |
| `networks/solana/pools/multi/{pools}?include=dex&include_composition=true` | Token balances on both sides of each pool: the reserves for every pool we don't read on-chain; `locked_liquidity_percentage` for the biggest-pool-pulled scenario | 60 s |
| `search/pools?query=…&network=solana&include=base_token,quote_token` | Symbol search: every token matching the name, summed over its pools and ranked by 24h volume so copycats sink | 10 min |
| `/api/v3/simple/token_price/solana?contract_addresses=…` | Current price of SOL, USDC, USDT, PUMP, JUP, JitoSOL, USD1: converts pool reserves to dollars | 30 s |
| `networks/solana/tokens/{mint}/info` | Mint/freeze authority, honeypot check, developer holdings | 6 h |
| `networks/solana/tokens/{mint}/top_holders?holders=40` | Holder concentration (labelled pools excluded) and "you're a top holder" | 30 min |
| `networks/solana/pools/{pool}/liquidity_events` | Liquidity pulled from PumpSwap pools in the last 7 days | 10 min |
| `networks/solana/wallets/{wallet}/trades?from=&to=` | Slippage receipt: every swap leg of the last 30 days, with pool, block and fill price | 60 s |
| `networks/solana/pools/{pool}/trades/range?from=&to=` | Slippage receipt: the pool's trades in the 15 minutes before each swap, for the price just before it | 7 days (a past window doesn't change) |
| `networks/solana/tokens/multi/{mints}` | Liquidity of unchecked pair tokens; symbols on the receipt | 60 s |
| `networks/solana/trending_pools`, `networks/solana/pools?sort=h24_volume_usd_desc` | The accuracy sample and the example wallets on the home page | — |
| `networks/solana/dexes/pump-fun/pools`, `pools/megafilter` (Analyst plan) | Accuracy edge cases: bonding-curve tokens, and dead tokens (real pool balances, no trades in 24h, over 30 days old) | — |

CoinGecko is credited on every page that shows its data.

**Every number is checkable.** Each report carries its evidence trail in `meta.sources`: one entry per upstream response (CoinGecko, Solana RPC, Jupiter) with the endpoint, the request URL, when it was answered (for a cached answer, when it was first fetched) and a public page with the same data: GeckoTerminal for CoinGecko, Solscan for on-chain accounts, the Jupiter quote URL as-is. The token and wallet pages show it under each headline figure ("Sources"). Credentials never appear: the CoinGecko key is a header, and the RPC URL (which can hold a key) is not recorded ([`backend/app/clients/sources.py`](backend/app/clients/sources.py), tested in `tests/test_sources.py`).

## How Solana is used

- **Onchain liquidity.** Every estimate is a constant-product calculation over the live reserves of Solana DEX pools (Raydium, PumpSwap, Orca, Meteora and others), split across pools the way a router would.
- **On-chain pool reserves.** For Raydium AMM v4, Raydium CPMM and PumpSwap pools we decode the pool account (`getMultipleAccounts`) and read both vault balances, minus what isn't liquidity: AMM v4's pending PnL, CPMM's protocol/fund/creator fee buckets, plus PumpSwap's `virtual_quote_reserves`. Fees come from the AMM v4 pool account and the CPMM `AmmConfig` account. These live pools also set the reference price, so CoinGecko's snapshot lag never reaches the estimate. Whether a PumpSwap pool is a pump.fun graduate (tiered fees) comes from its `coin_creator` field.
- **On-chain concentrated pools, level by level.** Orca Whirlpool and Raydium CLMM: the pool account (fee, `L`, `sqrt_price`, current tick) plus the tick arrays around the price (PDA-derived; Whirlpool's fixed and dynamic layouts), walked as `x = L/√P`, `y = L·√P` between ticks, `L` changing by each tick's `liquidity_net`. Meteora DLMM: the bin arrays around the active bin, each bin a fixed price. Variable fees are recomputed per bin / tick group as the programs do (DLMM volatility fee from the LbPair, Whirlpool adaptive fee from its Oracle account). Against Jupiter quotes restricted to the same pool: within 0.01% at every size tested (RBLX Whirlpool $100–$20K, PYTH Raydium CLMM up to 4.5M tokens).
- **Solana RPC.** We read Token-2022 mint accounts (`getAccountInfo`, `jsonParsed`) for transfer fees, fold the fee into every sell, and flag tokens whose issuer can raise it.
- **Solana Actions / Blink.** `GET/POST /api/actions/token/{mint}` implement the Actions spec (v2): buy-size buttons, an amount input, an inline result (`post` response) and an `external-link` to the full report. `POST /api/actions/buy/{mint}?usd=` is a `transaction` action: it reruns the check server-side, refuses tokens that can trap a buyer, checks the wallet's SOL balance, and returns an unsigned Jupiter swap (SOL in, 1% max slippage) for the user's account. `links.next` chains to `/api/actions/bought/{mint}`, which waits for the signature to confirm via `getSignatureStatuses` and links it on Solscan. TrueExit never holds or sees a key. `GET/POST /api/actions/sell/{mint}?part=safe|25|50|100` does the same for selling: it reads the signer's balance with `getTokenAccountsByOwner`, sizes the sell, and returns an unsigned token → USDC swap, chained to `/api/actions/sold/{mint}`. `/actions.json` maps TrueExit token pages to their blink. Since dial.to is paused, `/blink/{mint}` renders the card from the same API and signs through any Wallet Standard wallet (Phantom, Solflare, Backpack).
- **Jupiter.** Live quotes from Jupiter, Solana's main swap router, are the reference every estimate is checked against. Tokens Jupiter refuses to trade are shown as blocked.
- **Links you can check.** Wallets and tokens link to Solscan; swaps open on jup.ag, where you sign them yourself.

## Security model

TrueExit reads public chain data and quotes; it never moves money on its own.

- **No keys, no custody.** Nothing in TrueExit asks for or stores a private key or seed phrase. *Use my wallet* only reads the connected address. Buy and sell blinks return an **unsigned** transaction; your wallet shows it, you sign it, your wallet sends it.
- **The server re-checks before it builds a swap.** A buy reruns the pre-trade check at request time and is refused, with the reason, when the token has freeze authority, CoinGecko flags it as a honeypot, no pool can buy it back, or Jupiter finds no route back out. Buys are limited to $10–$100k, and the wallet's SOL balance must cover the buy plus fees.
- **Stale quotes can't fill at a worse price than shown.** Every swap is a fresh Jupiter quote with 1% maximum slippage: if the price moves further before it lands, the swap reverts and only the network fee is spent.
- **Inputs are checked.** Wallet and token addresses must be base58 public keys, signatures base58 signatures; program addresses are rejected; amounts are parsed strictly (no negatives, no absurd sizes).
- **What we trust.** CoinGecko for pool lists and token facts (authorities, honeypot flag, holders), Solana RPC for pool and mint accounts, Jupiter for quotes and swap transactions. A compromised Jupiter API could return a bad transaction; your wallet's simulation and confirmation screen is the last check, so read it.
- **Secrets.** The CoinGecko key and RPC URL live only in `.env` (git-ignored); commits are scanned with gitleaks. The public API (`/api/v1`) is rate-limited per client.
- **Not advice.** Every figure is an estimate of today's pools, not a promise of a fill, and not a recommendation to buy or sell.

## Methodology

1. List every pool of the token (CoinGecko), against SOL, USDC or any other priced token. Pump.fun bonding curves are skipped.
2. Read each pool's balances and fee: Raydium AMM v4, Raydium CPMM and PumpSwap pools from the blockchain, others from CoinGecko. Fees come from the pool account, the pool name, PumpSwap's published fee tiers (1.25% to 0.30% by market cap), or the DEX default; add the Token-2022 transfer fee, and 0.3% for the second swap when the pool is paired with another token.
3. Drop pools priced more than 1.5× away from the market (dead liquidity) and re-centre the rest on one reference price: the live on-chain pools' price, or CoinGecko's market price when no pool was read on-chain.
4. Price a sell of `a` tokens into a pool holding `x` tokens and `y` quote: `out = y·a(1−f) / (x + a(1−f))`. Whirlpool, Raydium CLMM and Meteora DLMM pools are books built from their ticks or bins (each step a fixed price and its own fee), other concentrated pools use the curve on their balances, all capped at what the pool holds; a pool paired with an unchecked token worth 20× the side being sold is skipped; pools paired with another token are priced in two steps. A pool paired with a thin, unchecked token can pay out at most half of that token's liquidity outside the pool, and is dropped when there is none.
5. Split the sell across pools so every pool ends at the same marginal price (bisection), which maximises the total. `loss = 1 − received / (amount × price)`.
6. Attach a range: price error between sources, plus terms that grow with sell size / liquidity, wider for concentrated pools and two-step routes. Confidence is high when ≥90% of the money comes from constant-product pools, low when inputs are missing. Whenever Jupiter's live quote pays less than the model (by 0.1% or more), the product shows Jupiter's figure; when it falls outside the range, it also widens the range to cover it and lowers confidence; the accuracy table scores the model before that step.
7. Check the full-position estimate against Jupiter; flag gaps over 20%.

Limits, stated on the methodology page: balances of pools we can't read on-chain (Meteora DAMM, DLMM Pro, smaller DEXes) are snapshots; concentrated pools are read up to about a 60% price move; Jupiter is a quote, not a fill, and on $1M-size sells one quote uses fewer pools than our split; the accuracy sample favours active tokens; liquidity-removal history exists only for PumpSwap pools.

## Run it

Requires Docker and a CoinGecko Pro API key. Built and tested on the Analyst plan (liquidity events are Analyst and above).

```bash
git clone https://github.com/spilbros/true-exit.git
cd true-exit
cp .env.example .env        # set COINGECKO_API_KEY
docker compose up -d
```

Open http://localhost:8080. One port is published; the web container proxies `/api` to the API container.

| Variable | |
|---|---|
| `COINGECKO_API_KEY` | Required. |
| `SOLANA_RPC_URL` | Optional, defaults to the public mainnet RPC. |
| `WEB_PORT` | Optional, default 8080. |
| `EXAMPLES_REFRESH_HOURS` | Optional. Re-discovers example wallets in the background (about 1,100 CoinGecko calls per run). Off by default. |
| `PUBLIC_DOMAIN` | Production only, used by `docker-compose.prod.yml`. |

### Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cd backend && ../.venv/bin/uvicorn app.main:app --reload    # API on :8000
cd web && npm install && npm run dev                         # UI on :5173, proxies /api
cd backend && ../.venv/bin/pytest                            # tests
git config core.hooksPath .githooks                          # gitleaks pre-commit hook
```

Scripts: `scripts/accuracy.py` (model vs Jupiter; `--publish RUN` updates the methodology page data), `scripts/find_demo_wallet.py` (finds example wallets; `--write` saves them), `scripts/probe.py` (one token, model vs Jupiter).

### Layout

```
backend/app/
  clients/     CoinGecko (cached, counted), Jupiter, Solana RPC
  core/        pure functions: exit model, pools and fees, confidence, risk, positions, trades
  services/    portfolio report, token check, example-wallet finder
  actions/     Solana Actions (Blink) payloads
  accuracy/    latest published accuracy run
web/src/       Vite + TypeScript + Tailwind, no framework; Chart.js for curves
scripts/       accuracy harness, demo-wallet finder, probe
```

---

Market data by [CoinGecko](https://www.coingecko.com/en/api). Quotes by [Jupiter](https://jup.ag).
Estimates, not financial advice. TrueExit never asks for keys; any blink buy or sell is signed in your own wallet.

License: [MIT](LICENSE).
