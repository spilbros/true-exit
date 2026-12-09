"""Probe: compare TrueExit's exit model against a live Jupiter quote for one token.

Usage:
    python scripts/probe.py <token_mint> [usd_size ...]

Reads COINGECKO_API_KEY from the environment or from .env in the repo root.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.clients.coingecko import CoinGeckoClient  # noqa: E402
from app.config import coingecko_api_key  # noqa: E402
from app.core.exit_model import loss_pct, optimal_split  # noqa: E402
from app.core.pools import USDC  # noqa: E402
from app.services.liquidity import load_exit_pools  # noqa: E402

JUP_QUOTE = "https://lite-api.jup.ag/swap/v1/quote"
USDC_DECIMALS = 6


async def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    mint = sys.argv[1]
    sizes = [float(s) for s in sys.argv[2:]] or [100, 1_000, 10_000, 50_000]

    async with CoinGeckoClient(coingecko_api_key()) as cg:
        token = await cg.token(mint)
        market = float(token["price_usd"]) if token.get("price_usd") else None
        built = await load_exit_pools(cg, mint, market)
        calls = cg.calls
    if not built:
        sys.exit("No SOL/USDC/USDT pools found for this token")

    if market is None:
        print("\nWARNING: CoinGecko has no market price for this token (no recent trades);"
              " using the liquidity-weighted pool price. Low confidence.")
    # Re-centred pools all sit at the reference price.
    price, decimals = built[0].spot_price_usd, int(token["decimals"])
    pools = [b.pool for b in built]
    print(f"\n{token['symbol']}  price ${price:.6g}  decimals {decimals}  CoinGecko calls: {calls}\n")
    print(f"{'pool':46} {'dex':16} {'liq $':>12} {'fee':>6} {'fee src':12} {'drift':>7} model")
    for b in built:
        p = b.pool
        model = "CLMM~approx" if p.concentrated else "constant-product"
        if b.two_hop:
            model += " (two-hop)"
        print(f"{p.address:46} {p.dex:16} {p.liquidity_usd:12,.0f} {p.fee*100:5.2f}% {b.fee_source:12} {b.price_drift*100:6.1f}% {model}")

    print(f"\n{'sell $':>10} {'model $':>12} {'model loss':>11} {'jupiter $':>12} {'jup loss':>9} {'diff':>8}")
    async with httpx.AsyncClient(timeout=20) as jup:
        for usd in sizes:
            amount = usd / price
            model = optimal_split(pools, amount).output_usd
            r = await jup.get(
                JUP_QUOTE,
                params={
                    "inputMint": mint,
                    "outputMint": USDC,
                    "amount": int(amount * 10**decimals),
                    "slippageBps": 50,
                },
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
    asyncio.run(main())
