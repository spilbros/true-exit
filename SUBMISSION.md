# Superteam Earn submission — TrueExit

Submitted on 15 Dec 2026. Below is exactly what went into the form. The longer write-ups of the CoinGecko and Solana parts are in README.

## Link to your submission *
https://trueexit.bucovskij.xyz

## Tweet link
https://x.com/spilbros/status/2132856601476288632

## Public GitHub repository *
https://github.com/spilbros/true-exit

## Demo video (≤3 min) *
https://youtu.be/t6fnhmEAlfA

## Project name and one-line pitch *
TrueExit: see what your Solana tokens would actually pay out if you sold today, not just what they're worth on screen.

## What role does CoinGecko API play? *
It's the core input. From CoinGecko's onchain API we get wallet holdings, every pool of each token with balances, fees and volume, and pair prices; the exit model simulates a sell across those pools. Token info and top holders power the risk flags, liquidity events catch pulled liquidity, and wallet/pool trades power the 30-day slippage receipt.

Main endpoints: wallets/{w}/balances, tokens/{mint}, tokens/{mint}/pools, pools/multi (include_composition), simple/token_price, tokens/{mint}/info, top_holders, liquidity_events, wallets/{w}/trades, pools/{p}/trades/range, search/pools, megafilter.

## How does your project use Solana? *
We read pool accounts on-chain (Raydium, PumpSwap, Orca, Meteora) and simulate each sell level by level; single pools match Jupiter quotes within 0.01%. We also read Token-2022 transfer fees. A Solana Blink lets you check a token before buying, then buy or sell a safe size in your own wallet. Every estimate is checked against Jupiter, with Solscan links.

## Team members' X handles *
@spilbros

## Feedback on building with CoinGecko API
Good: wallet balances in one call, pools/multi with both pool balances, top_holders with labels, and the Docs MCP.
Missing: balances in tokens/{mint}/pools (now 3 calls per token), pool type and fee (fee is usually null), snapshot timestamps (pool prices lag up to a few %), liquidity_events beyond PumpSwap, and holder distribution that excludes LP accounts. Megafilter also returns fake CLMM pools with billions in reserve.

## Anything else
Methodology and accuracy (98% of sells inside our range, median error 0.03% vs Jupiter): https://trueexit.bucovskij.xyz/methodology
Blink: https://trueexit.bucovskij.xyz/blink/NV2RYH954cTJ3ckFUpvfqaQXU4ARqqDH3562nFSpump
Not financial advice; we never hold keys.
