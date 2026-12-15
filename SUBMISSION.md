# Superteam Earn submission — TrueExit

Texts for the form, kept in sync with README. Fields marked TODO are filled on 15 Dec.

## Link to your submission *
https://trueexit.bucovskij.xyz

## Tweet link
https://x.com/spilbros/status/2132856601476288632

Thread draft (numbers from the live page on 15 Dec, wallet 46pEMb…; each post under 280 characters, links count as 23). Attach the 34 s clip to the first post:

1/
> This Solana wallet shows $72,941.
> Sell everything today and you get $58,578.
>
> The price on screen isn't what you get. TrueExit: paste a wallet, see what every position would really pay out.
>
> https://trueexit.bucovskij.xyz
>
> Built for the @coingecko x @SuperteamEarn hackathon

2/
> Per token: what 25/50/100% would pay out, the most you can sell for under 3% loss, and an exit plan in chunks.
>
> Before you buy: the round-trip cost and the largest size you can still get out of. Works as a Solana blink too.

3/
> Every number is checked against a live Jupiter quote, and the accuracy is public: 98% of sells inside our range, median error 0.03%.
>
> How it works: https://trueexit.bucovskij.xyz/methodology
> Demo (2.5 min): https://youtu.be/t6fnhmEAlfA
> Code: https://github.com/spilbros/true-exit

## Public GitHub repository *
https://github.com/spilbros/true-exit

## Demo video (≤3 min) *
https://youtu.be/t6fnhmEAlfA

## Project name and one-line pitch *
**TrueExit** — the price on screen isn't what you get: TrueExit shows what a Solana wallet or position would actually pay out if you sold it today, the largest size you can get in and out of for under 3%, and which tokens you can't exit at all, with every number checked against a live Jupiter quote.

## What role does CoinGecko API play? *
CoinGecko's onchain (GeckoTerminal) data is the input to the exit model; without it there is nothing to compute. For a wallet we read its holdings, then for each token every pool it trades in, the balances on both sides of each pool, its fee and 24h volume, and the prices of the tokens those pools pair with. From that we simulate a sell split across all pools the way a router would. Token info and top holders drive the risk flags (mint/freeze authority, honeypot, developer share, holder concentration), liquidity events catch liquidity pulled this week, and pool search powers symbol lookup with copycats ranked down. The slippage receipt looks back: the wallet's own swaps of the last 30 days, each priced against the same pool's trades in the blocks just before it. The accuracy check samples its tokens from CoinGecko's top, trending, pump.fun and megafilter listings.

Endpoints (all `/api/v3/onchain/...` unless noted):
- `wallets/{wallet}/balances?networks=solana` — wallet holdings
- `networks/solana/tokens/{mint}` — price, 24h volume, liquidity
- `networks/solana/tokens/{mint}/pools` — every pool of a token
- `networks/solana/pools/multi/{pools}?include=dex&include_composition=true` — pool balances (model input)
- `/api/v3/simple/token_price/solana` — prices of SOL, USDC and other pair tokens
- `networks/solana/tokens/{mint}/info` — authorities, honeypot, developer holdings
- `networks/solana/tokens/{mint}/top_holders` — holder concentration
- `networks/solana/pools/{pool}/liquidity_events` — liquidity removed (PumpSwap)
- `networks/solana/wallets/{wallet}/trades` — the wallet's swaps (slippage receipt)
- `networks/solana/pools/{pool}/trades/range` — pool trades just before each swap (the receipt's reference price)
- `networks/solana/tokens/multi/{mints}` — pair-token liquidity, symbols
- `search/pools` — symbol search
- `networks/solana/trending_pools`, `networks/solana/pools`, `networks/solana/dexes/pump-fun/pools`, `pools/megafilter` — accuracy sample and example wallets

One async client with a SQLite TTL cache and a per-request call counter; every report shows how many CoinGecko responses it was built from.

## How does your project use Solana? *
- Reads live pool accounts over Solana RPC (`getMultipleAccounts`): Raydium AMM v4, Raydium CPMM and PumpSwap vault reserves and fees; Orca Whirlpool and Raydium CLMM tick arrays and Meteora DLMM bin arrays around the price (PDA-derived), with Whirlpool's adaptive fee from its Oracle account and DLMM's volatility fee per bin. A sell is walked through each pool level by level, the way the program fills it: single pools match Jupiter's quote within 0.01% at every size tested (MAX: 43.4437 SOL, same as Jupiter to the last digit). Any token page has a *Verify against Jupiter* button that runs this check live.
- Reads Token-2022 mint accounts for transfer fees and folds them into every sell.
- Solana Actions / Blink: a "check before you buy" card (buy-size buttons, inline result), then a `transaction` action that returns an unsigned Jupiter swap with the true cost on the button, withheld when the token has freeze authority, is a honeypot or has no route back out. A sell blink sells the largest size within a 3% loss into USDC. Confirmation is polled with `getSignatureStatuses` and linked on Solscan. The user always signs; we never see a key.
- Jupiter quotes are the yardstick for every estimate; Solscan links for every wallet, token and transaction.

## Team members' X handles *
@spilbros (https://x.com/spilbros)

## Feedback on building with CoinGecko API
What worked well:
- `wallets/{address}/balances` on the Analyst plan made the wallet report a single call; `pools/multi` with `include_composition=true` gives both pool balances for many pools at once.
- `top_holders` with labels (LP, exchanges) is exactly what a concentration check needs; `tokens/{mint}/info` with authorities and honeypot saved us a lot of on-chain work.
- The Docs MCP server answered parameter and field questions faster than reading the reference; megafilter's filters made a "dead token" sample a single call.

What we missed:
- `tokens/{mint}/pools` has no balances, so every token costs three calls (token, pools, pools/multi).
- The pool type (constant-product vs concentrated) isn't exposed, and `pool_fee_percentage` is almost always null; we decode pool accounts on-chain to get both.
- Pool snapshots lag the market: we saw SOL valued up to 3.7% high in pool data and token prices in `wallets/.../balances` a few percent behind `tokens/{mint}`. A snapshot timestamp per pool would help.
- `liquidity_events` on Solana covers PumpSwap only.
- `info.holders.distribution_percentage` counts LP accounts as holders, which makes it unusable for concentration.
- Megafilter sorted by reserve returns raydium-clmm pools reporting billions in reserve (e.g. "USDC / USDC" at $4B); a sanity cap or flag would help.

## Anything else
- Methodology and accuracy (formulas, sources, limits, every scored sell): https://trueexit.bucovskij.xyz/methodology — 98% of sells inside our range, median error 0.03% vs Jupiter on a run nothing was tuned on (82 fresh tokens, 13 Dec); pre-trade round trips 90% inside; majors and edge cases measured separately.
- Blink: https://trueexit.bucovskij.xyz/blink/NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump
- Example wallet: https://trueexit.bucovskij.xyz/wallet/46pEMbcvhaDhGfCrffh8aCxgHpFvfbR3QTH8CickEC9q
- Not financial advice. TrueExit never holds keys or trades on anyone's behalf; blink buys and sells are signed in the user's own wallet.
