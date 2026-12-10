"""TrueExit API."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path as FilePath

import httpx
from fastapi import FastAPI, HTTPException, Path, Query

from app.clients.cache import TTLCache
from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.config import coingecko_api_key, data_dir, examples_refresh_hours, solana_rpc_url
from app.schemas import Examples, PortfolioReport, Resolved, SellQuote, TradeCheckReport
from app.services import demo_finder
from app.services import token as token_service
from app.services.portfolio import build_report

log = logging.getLogger("trueexit")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")  # base58
state: dict = {}


EXAMPLES_FILE = "examples.json"
EXAMPLES_DEFAULT = FilePath(__file__).with_name("examples_default.json")
EXAMPLES_FIRST_DELAY_S = 60  # let the API settle before the first (expensive) refresh


async def refresh_examples_forever(hours: float) -> None:
    """Re-discover example wallets every `hours`; failures keep the previous file."""
    await asyncio.sleep(EXAMPLES_FIRST_DELAY_S)
    while True:
        try:
            async with (
                CoinGeckoClient(coingecko_api_key(), cache=state["cache"]) as cg,
                JupiterClient() as jup,
                SolanaRPC(solana_rpc_url(), cache=state["cache"]) as rpc,
            ):
                examples = demo_finder.pick_examples(await demo_finder.find_candidates(cg, jup, rpc))
                if examples:
                    demo_finder.write_examples(data_dir() / EXAMPLES_FILE, examples)
                log.info("examples refreshed: %d wallets, %d CoinGecko calls", len(examples), cg.calls)
        except Exception:
            log.exception("examples refresh failed")
        await asyncio.sleep(hours * 3600)


@asynccontextmanager
async def lifespan(_: FastAPI):
    state["cache"] = TTLCache(data_dir() / "cache.sqlite")
    hours = examples_refresh_hours()
    task = asyncio.create_task(refresh_examples_forever(hours)) if hours > 0 else None
    yield
    if task:
        task.cancel()
    state["cache"].close()


app = FastAPI(title="TrueExit API", version="0.1.0", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "coingecko_key_configured": bool(os.environ.get("COINGECKO_API_KEY")),
    }


def _check_address(address: str) -> None:
    if not SOLANA_ADDRESS.match(address):
        raise HTTPException(422, "Not a valid Solana address.")


async def _run(label: str, fn, *args):
    """Run a service call with per-request API clients, mapping upstream errors to HTTP."""
    try:
        async with (
            CoinGeckoClient(coingecko_api_key(), cache=state["cache"]) as cg,
            JupiterClient() as jup,
            SolanaRPC(solana_rpc_url(), cache=state["cache"]) as rpc,
        ):
            return await fn(cg, jup, *args, rpc=rpc)
    except token_service.TokenNotFound as e:
        raise HTTPException(404, "CoinGecko does not know this token on Solana.") from e
    except httpx.HTTPStatusError as e:
        log.warning("%s: upstream %s", label, e.response.status_code)
        if e.response.status_code == 404:
            raise HTTPException(404, "CoinGecko has no data for this address.") from e
        raise HTTPException(502, "CoinGecko request failed, try again in a minute.") from e


@app.get("/api/resolve/{address}", response_model=Resolved)
async def resolve(address: str = Path(description="Solana wallet or token mint address")) -> Resolved:
    """Tell a token mint from a wallet, so one input box can take either."""
    _check_address(address)
    return await _run(f"resolve {address}", lambda cg, _jup, **_: token_service.resolve(cg, address))


@app.get("/api/token/{mint}/check", response_model=TradeCheckReport)
async def token_check(
    mint: str = Path(description="Token mint address"),
    usd: float = Query(500.0, gt=0, le=10_000_000, description="Size of the buy in USD"),
) -> TradeCheckReport:
    """Pre-trade check: entry cost, exit cost and round trip for a buy of `usd`."""
    _check_address(mint)
    report = await _run(f"check {mint}", token_service.trade_check, mint, usd)
    m = report.meta
    log.info("check %s $%.0f: coingecko %d calls + %d cached, jupiter %d, %d ms",
             mint, usd, m.coingecko_calls, m.coingecko_cache_hits, m.jupiter_calls, m.duration_ms)
    return report


@app.get("/api/token/{mint}/sell", response_model=SellQuote)
async def token_sell(
    mint: str = Path(description="Token mint address"),
    amount: float = Query(gt=0, description="Tokens to sell"),
) -> SellQuote:
    """Model estimate and live Jupiter quote for selling `amount` tokens."""
    _check_address(mint)
    quote = await _run(f"sell {mint}", token_service.sell_quote, mint, amount)
    if quote is None:
        raise HTTPException(404, "No pool can buy this token for SOL or stablecoins.")
    return quote


@app.get("/api/portfolio/{wallet}", response_model=PortfolioReport)
async def portfolio(wallet: str = Path(description="Solana wallet address")) -> PortfolioReport:
    _check_address(wallet)
    report = await _run(f"portfolio {wallet}", build_report, wallet)
    m = report.meta
    log.info(
        "portfolio %s: %d holdings, coingecko %d calls + %d cached, jupiter %d, %d ms",
        wallet, len(report.holdings), m.coingecko_calls, m.coingecko_cache_hits, m.jupiter_calls, m.duration_ms,
    )
    return report


@app.get("/api/examples", response_model=Examples)
def examples() -> Examples:
    """Public wallets worth trying, refreshed in the background when enabled."""
    for path in (data_dir() / EXAMPLES_FILE, EXAMPLES_DEFAULT):
        try:
            return Examples.model_validate(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return Examples(generated_at=None, examples=[])


ACCURACY_FILE = FilePath(__file__).with_name("accuracy") / "latest.json"


@app.get("/api/accuracy")
def accuracy() -> dict:
    """The latest published accuracy run (scripts/accuracy.py --publish): model vs Jupiter."""
    try:
        return json.loads(ACCURACY_FILE.read_text())
    except (OSError, ValueError) as e:
        raise HTTPException(404, "No accuracy run has been published yet.") from e
