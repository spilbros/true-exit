"""Probe: compare TrueExit's exit model against a live Jupiter quote for one token.

Usage:
    python scripts/probe.py <token_mint> [usd_size ...]

Reads COINGECKO_API_KEY from the environment or from .env in the repo root.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.exit_model import Pool, anchored_pool, loss_pct, optimal_split  # noqa: E402

CG_BASE = "https://pro-api.coingecko.com/api/v3/onchain/networks/solana"
JUP_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
QUOTE_MINTS = {SOL, USDC, USDT}
USDC_DECIMALS = 6

# Default swap fees when CoinGecko does not report pool_fee_percentage.
# A fee written in the pool name (e.g. "WIF / SOL 1%") takes precedence.
DEFAULT_FEES = {
    "raydium": 0.0025,  # Raydium AMM v4
    "raydium-clmm": 0.0025,
    "orca": 0.003,
    "meteora": 0.0025,
    "pumpswap": 0.0025,
}
FALLBACK_FEE = 0.003
# Only DEXes known to be constant-product get the exact formula; anything else
# (CLMM, DLMM, unknown) is treated as an approximation with lower confidence.
CONSTANT_PRODUCT_DEXES = {"raydium", "pumpswap"}
# Bonding curves (pre-migration launchpads) are not pools the model can price.
EXCLUDED_DEXES = {"pump-fun"}


def load_api_key() -> str:
    key = os.environ.get("COINGECKO_API_KEY")
    env_file = ROOT / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("COINGECKO_API_KEY="):
                key = line.split("=", 1)[1].strip()
    if not key:
        sys.exit("COINGECKO_API_KEY is not set (env or .env)")
    return key


def pool_fee(attrs: dict, dex: str) -> tuple[float, str]:
    if attrs.get("pool_fee_percentage") is not None:
        return float(attrs["pool_fee_percentage"]) / 100, "coingecko"
    m = re.search(r"(\d+(?:\.\d+)?)%", attrs.get("name", ""))
    if m:
        return float(m.group(1)) / 100, "pool name"
    if dex in DEFAULT_FEES:
        return DEFAULT_FEES[dex], "dex default"
    return FALLBACK_FEE, "fallback"


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    mint = sys.argv[1]
    sizes = [float(s) for s in sys.argv[2:]] or [100, 1_000, 10_000, 50_000]
    calls = 0

    with httpx.Client(timeout=20, headers={"x-cg-pro-api-key": load_api_key()}) as cg:
        token = cg.get(f"{CG_BASE}/tokens/{mint}").raise_for_status().json()["data"]["attributes"]
        calls += 1
        price = float(token["price_usd"])
        decimals = int(token["decimals"])

        listing = cg.get(f"{CG_BASE}/tokens/{mint}/pools").raise_for_status().json()["data"]
        calls += 1

        def other_side(p: dict) -> str | None:
            base = p["relationships"]["base_token"]["data"]["id"].removeprefix("solana_")
            quote = p["relationships"]["quote_token"]["data"]["id"].removeprefix("solana_")
            if base == mint and quote in QUOTE_MINTS:
                return quote
            if quote == mint and base in QUOTE_MINTS:
                return base
            return None

        candidates = [p["attributes"]["address"] for p in listing if other_side(p)][:30]
        if not candidates:
            sys.exit("No SOL/USDC/USDT pools found for this token")

        detail = cg.get(
            f"{CG_BASE}/pools/multi/{','.join(candidates)}",
            params={"include": "dex", "include_composition": "true"},
        ).raise_for_status().json()["data"]
        calls += 1

    pools: list[Pool] = []
    print(f"\n{token['symbol']}  price ${price:.6g}  decimals {decimals}  CoinGecko calls: {calls}\n")
    print(f"{'pool':46} {'dex':14} {'liq $':>12} {'fee':>6} {'fee src':12} model")
    for p in detail:
        a = p["attributes"]
        dex = p["relationships"]["dex"]["data"]["id"]
        base_is_token = p["relationships"]["base_token"]["data"]["id"] == f"solana_{mint}"
        if a.get("base_token_balance") is None or dex in EXCLUDED_DEXES:
            continue
        tok_bal = float(a["base_token_balance"] if base_is_token else a["quote_token_balance"])
        q_bal = float(a["quote_token_balance"] if base_is_token else a["base_token_balance"])
        q_price = float(a["quote_token_price_usd"] if base_is_token else a["base_token_price_usd"])
        tok_in_quote = float(
            a["base_token_price_quote_token"] if base_is_token else a["quote_token_price_base_token"]
        )
        fee, fee_src = pool_fee(a, dex)
        pool = anchored_pool(
            a["address"], dex, tok_bal, q_bal, tok_in_quote, q_price, fee, dex not in CONSTANT_PRODUCT_DEXES
        )
        pools.append(pool)
        print(
            f"{a['address']:46} {dex:14} {pool.liquidity_usd:12,.0f} {fee*100:5.2f}% {fee_src:12} "
            f"{'CLMM~approx' if pool.concentrated else 'constant-product'}"
        )

    print(f"\n{'sell $':>10} {'model $':>12} {'model loss':>11} {'jupiter $':>12} {'jup loss':>9} {'diff':>8}")
    with httpx.Client(timeout=20) as jup:
        for usd in sizes:
            amount = usd / price
            model = optimal_split(pools, amount).output_usd
            raw_amount = int(amount * 10**decimals)
            r = jup.get(
                JUP_QUOTE,
                params={"inputMint": mint, "outputMint": USDC, "amount": raw_amount, "slippageBps": 50},
            )
            if r.status_code != 200:
                print(f"{usd:10,.0f} {model:12,.2f} {loss_pct(amount, price, model):10.2f}%   jupiter error {r.status_code}")
                continue
            jup_usd = int(r.json()["outAmount"]) / 10**USDC_DECIMALS
            diff = (model / jup_usd - 1) * 100 if jup_usd else float("nan")
            print(
                f"{usd:10,.0f} {model:12,.2f} {loss_pct(amount, price, model):10.2f}% "
                f"{jup_usd:12,.2f} {loss_pct(amount, price, jup_usd):8.2f}% {diff:7.2f}%"
            )
    print("\nloss = 1 - received / (amount * CoinGecko price). diff = model / jupiter - 1.")


if __name__ == "__main__":
    main()
