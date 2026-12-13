"""Blink sell: an unsigned Jupiter swap from a token the signer holds into USDC. The
"safe" size is the largest sell our model says loses at most blink.SAFE_BUDGET_PCT;
the signer's wallet signs, TrueExit never holds keys."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.actions import blink
from app.clients.coingecko import CoinGeckoClient
from app.core.risk import ISSUER_STABLECOINS
from app.clients.jupiter import USDC, USDC_DECIMALS, JupiterClient, settle_mint
from app.clients.solana_rpc import SolanaRPC
from app.core.exit_model import loss_pct, max_amount_within_loss
from app.services.buy import BuyError as ActionError  # same contract: message shown to the user
from app.services.liquidity import load_token_liquidity
from app.services.token import _f, token_attrs

log = logging.getLogger(__name__)

SELL_SLIPPAGE_BPS = 100
MIN_FEE_LAMPORTS = 3_000_000  # network + priority fee, and rent if the USDC account is new (~0.002 SOL)


@dataclass
class SellSetup:
    symbol: str
    decimals: int
    price_usd: float | None  # the model's reference price
    liquidity_usd: float
    safe_usd: float | None  # largest sell within the loss budget, in USD at the reference price
    safe_tokens: float


async def sell_setup(
    cg: CoinGeckoClient, _jup: JupiterClient | None, mint: str, budget: float = blink.SAFE_BUDGET_PCT, rpc: SolanaRPC | None = None
) -> SellSetup:
    t = await token_attrs(cg, mint)
    liq = await load_token_liquidity(cg, mint, _f(t.get("price_usd")), rpc)
    symbol = t.get("symbol") or "token"
    if not liq.pools:
        return SellSetup(symbol, int(t.get("decimals") or 0), _f(t.get("price_usd")), 0.0, None, 0.0)
    price = liq.pools[0].spot_price_usd
    tokens = max_amount_within_loss([b.pool for b in liq.pools], price, budget)
    safe = tokens * price
    return SellSetup(
        symbol, int(t.get("decimals") or 0), price, sum(b.pool.liquidity_usd for b in liq.pools),
        safe if safe >= 1 else None, tokens,
    )


def sell_amount(part: str, held_raw: int, decimals: int, safe_tokens: float) -> int:
    """Raw token amount for a button: a share of the balance, or the safe size capped at it."""
    if part == "safe":
        return min(held_raw, int(safe_tokens * 10**decimals))
    return held_raw * int(part) // 100


def _amount(tokens: float) -> str:
    return f"{tokens:,.0f}" if tokens >= 1000 else f"{tokens:,.6g}"


async def build_sell(
    cg: CoinGeckoClient, jup: JupiterClient, mint: str, part: str, account: str,
    budget: float = blink.SAFE_BUDGET_PCT, rpc: SolanaRPC | None = None,
) -> dict:
    if mint == blink.SOL_MINT:
        raise ActionError("Sell SOL from your wallet directly; this blink sells tokens for USDC.")
    if mint in ISSUER_STABLECOINS:
        raise ActionError("This is a dollar stablecoin, already cash: swap it directly in your wallet.")
    if rpc is None:
        raise ActionError("Can't read the wallet's balance right now. Try again in a minute.")
    s = await sell_setup(cg, jup, mint, budget, rpc)
    held = await rpc.token_balance(account, mint)
    if held is None:
        raise ActionError("Can't read the wallet's balance right now. Try again in a minute.")
    held_raw, decimals = held
    if held_raw <= 0:
        raise ActionError(f"This wallet holds no {s.symbol}.")
    decimals = decimals or s.decimals
    if part == "safe" and not s.safe_usd:
        raise ActionError(f"No sell of {s.symbol} stays within {budget:g}% right now.")
    raw = sell_amount(part, held_raw, decimals, s.safe_tokens)
    if raw <= 0:
        raise ActionError("That's less than one unit of the token; nothing to sell.")
    lamports = await rpc.balance(account)
    if lamports is not None and lamports < MIN_FEE_LAMPORTS:
        raise ActionError(f"This wallet needs about {MIN_FEE_LAMPORTS / 1e9:.3f} SOL for the network fee; it holds {lamports / 1e9:.4f}.")

    out_mint = settle_mint(mint)
    quote, err = await jup.quote(mint, out_mint, raw, slippage_bps=SELL_SLIPPAGE_BPS)
    if not quote:
        if err == "TOKEN_NOT_TRADABLE":
            raise ActionError(f"Jupiter won't route {s.symbol} at all, so there's no way to sell it here.")
        raise ActionError(f"Jupiter has no route to sell {s.symbol} right now ({err}).")
    tx = await jup.swap_transaction(quote, account)
    if not tx:
        raise ActionError("Jupiter couldn't build the swap. Try again in a minute.")

    tokens = raw / 10**decimals
    got = int(quote["outAmount"]) / 10**USDC_DECIMALS
    stable = "USDC" if out_mint == USDC else "USDT"
    if s.price_usd:
        paper = tokens * s.price_usd
        cost = f" Worth {paper:,.2f} USD on screen, so you'd lose about {loss_pct(tokens, s.price_usd, got):.1f}% on the way out."
    else:
        cost = ""
    message = (
        f"Sell {_amount(tokens)} {s.symbol} for ~{got:,.2f} {stable} via Jupiter, max {SELL_SLIPPAGE_BPS / 100:g}% slippage.{cost}"
    )
    log.info("blink sell %s %s by %s: %d raw", mint, part, account, raw)
    symbol = "".join(ch for ch in s.symbol if ch.isalnum())[:12] or "token"
    return blink.transaction_response(tx, message, f"/api/actions/sold/{mint}?sym={symbol}")
