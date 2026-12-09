# TrueExit

**See what your Solana bags are really worth — before you sell.**

> Don't be someone's exit liquidity.

Your wallet shows the *paper* value of your tokens. TrueExit shows what you'd actually get if you sold — based on real DEX liquidity across every pool — and how much you can sell before the price collapses.

> Status: work in progress, built for the [CoinGecko x Superteam Long Tail hackathon](https://superteam.fun/earn/listing/long-tail-trading-and-financial-markets-with-coingecko-data) (Trading & Financial Markets track).

## Features

- **Portfolio Exit Report** — paper value vs. real exit value for every token in a wallet, exit curve, max sellable amount at 1/3/5% loss, risk flags.
- **Pre-Trade Check** — entry and round-trip cost before you buy, with a shareable link and a Solana Blink.
- **Accuracy page** — our exit estimates checked against live Jupiter quotes, error stats published.

## Quick start

```bash
git clone https://github.com/<your-user>/true-exit.git
cd true-exit
cp .env.example .env        # add your COINGECKO_API_KEY
docker compose up -d
```

Open http://localhost:8080.

## How CoinGecko API is used

_Coming soon._

## How Solana is used

_Coming soon._

## Methodology

_Coming soon._

---

Data provided by [CoinGecko](https://www.coingecko.com/en/api).
Not financial advice.
