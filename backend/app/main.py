"""TrueExit API."""

from __future__ import annotations

import logging
import os
import re
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Path

from app.clients.cache import TTLCache
from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.config import coingecko_api_key, data_dir
from app.schemas import PortfolioReport
from app.services.portfolio import build_report

log = logging.getLogger("trueexit")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")  # base58
state: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    state["cache"] = TTLCache(data_dir() / "cache.sqlite")
    yield
    state["cache"].close()


app = FastAPI(title="TrueExit API", version="0.1.0", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "coingecko_key_configured": bool(os.environ.get("COINGECKO_API_KEY")),
    }


@app.get("/api/portfolio/{wallet}", response_model=PortfolioReport)
async def portfolio(wallet: str = Path(description="Solana wallet address")) -> PortfolioReport:
    if not SOLANA_ADDRESS.match(wallet):
        raise HTTPException(422, "Not a valid Solana wallet address.")
    try:
        async with CoinGeckoClient(coingecko_api_key(), cache=state["cache"]) as cg, JupiterClient() as jup:
            report = await build_report(cg, jup, wallet)
    except httpx.HTTPStatusError as e:
        log.warning("portfolio %s: upstream %s", wallet, e.response.status_code)
        if e.response.status_code == 404:
            raise HTTPException(404, "CoinGecko has no data for this wallet.") from e
        raise HTTPException(502, "CoinGecko request failed, try again in a minute.") from e
    m = report.meta
    log.info(
        "portfolio %s: %d holdings, coingecko %d calls + %d cached, jupiter %d, %d ms",
        wallet, len(report.holdings), m.coingecko_calls, m.coingecko_cache_hits, m.jupiter_calls, m.duration_ms,
    )
    return report
