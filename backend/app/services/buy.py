"""Blink buy: an unsigned Jupiter swap from SOL into a token, built only after the
pre-trade check passes. TrueExit never signs or holds keys: the user's wallet does."""

from __future__ import annotations

import asyncio
import logging

from app.actions import blink
from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import USDC, JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.services import token as token_service

log = logging.getLogger(__name__)

SOL = blink.SOL_MINT
LAMPORTS_PER_SOL = 1_000_000_000
BUY_SLIPPAGE_BPS = 100  # price may move this much between quote and landing before the swap reverts
FEE_RESERVE_LAMPORTS = 5_000_000  # network fee, priority fee and a new token account's rent (~0.002 SOL)


class BuyError(Exception):
    """A buy the blink won't build; the message is shown to the user."""


async def build_buy(
    cg: CoinGeckoClient, jup: JupiterClient, mint: str, usd: float, account: str, rpc: SolanaRPC | None = None
) -> dict:
    """ActionPostResponse with the swap transaction for a `usd` buy of `mint`, paid in SOL by `account`."""
    report = await token_service.trade_check(cg, jup, mint, usd, rpc=rpc)
    reason = blink.buy_block_reason(report)
    if reason:
        raise BuyError(reason)
    c, t = report.check, report.token

    sol_quote, err = await jup.quote(USDC, SOL, int(usd * 1e6))
    if not sol_quote:
        raise BuyError(f"Couldn't price SOL on Jupiter right now ({err}). Try again in a minute.")
    lamports = int(sol_quote["outAmount"])

    if rpc is not None:
        have = await rpc.balance(account)
        if have is not None and have < lamports + FEE_RESERVE_LAMPORTS:
            raise BuyError(
                f"This wallet holds {have / LAMPORTS_PER_SOL:.4f} SOL; a {usd:,.0f} USD buy needs about "
                f"{(lamports + FEE_RESERVE_LAMPORTS) / LAMPORTS_PER_SOL:.4f} SOL including fees."
            )

    quote, err = await jup.quote(SOL, mint, lamports, slippage_bps=BUY_SLIPPAGE_BPS)
    if not quote:
        raise BuyError(f"Jupiter has no route to buy {t.symbol} right now ({err}).")
    tx = await jup.swap_transaction(quote, account)
    if not tx:
        raise BuyError("Jupiter couldn't build the swap. Try again in a minute.")

    tokens = int(quote["outAmount"]) / 10**t.decimals
    message = (
        f"Swap {lamports / LAMPORTS_PER_SOL:.4f} SOL (about {usd:,.0f} USD) for ~{tokens:,.4g} {t.symbol} via Jupiter, "
        f"max {BUY_SLIPPAGE_BPS / 100:g}% slippage. At today's liquidity, selling it back into the same pools returns about "
        f"{c.sell_back_usd:,.2f} USD (round trip -{c.round_trip_pct:.1f}%)."
    )
    log.info("blink buy %s $%.0f by %s: %d lamports", mint, usd, account, lamports)
    symbol = "".join(ch for ch in t.symbol if ch.isalnum())[:12] or "token"
    return blink.transaction_response(tx, message, f"/api/actions/bought/{mint}?sym={symbol}")


CONFIRM_TIMEOUT_S = 30.0


async def confirm(rpc: SolanaRPC, signature: str, timeout: float = CONFIRM_TIMEOUT_S, poll: float = 2.0) -> str:
    """"confirmed", "failed" or "pending" (not seen as confirmed within `timeout`)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        st = await rpc.signature_status(signature)
        if st and st.get("err") is not None:
            return "failed"
        if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
            return "confirmed"
        if loop.time() >= deadline:
            return "pending"
        await asyncio.sleep(poll)
