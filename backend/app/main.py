"""TrueExit API."""

from __future__ import annotations

import asyncio
import time
from collections import deque
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path as FilePath

import httpx
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.actions import blink
from app.core.risk import ISSUER_STABLECOINS

from app.clients.cache import TTLCache
from app.clients.coingecko import CoinGeckoClient
from app.clients.jupiter import JupiterClient
from app.clients.solana_rpc import SolanaRPC
from app.config import coingecko_api_key, data_dir, examples_refresh_hours, public_base_url, solana_rpc_url
from app.schemas import (
    Examples, MaxSafeAnswer, PortfolioReport, ReceiptReport, ReportMeta, Resolved, SearchResults, SellQuote, Source, TradeCheckReport, Verification,
)
from app.services import demo_finder
from app.services import og, public_api
from app.services.buy import BuyError, build_buy, confirm
from app.services.sell import build_sell, sell_setup
from app.services import search as search_service
from app.services.live_accuracy import WINDOWS as LIVE_WINDOWS, LiveAccuracy
from app.services.stats import Stats
from app.services import token as token_service
from app.services.portfolio import build_report
from app.services.receipt import build_receipt

log = logging.getLogger("trueexit")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx logs full request URLs at INFO, and RPC providers put the API key in the URL.
logging.getLogger("httpx").setLevel(logging.WARNING)

SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")  # base58
SIGNATURE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{64,88}$")  # base58 transaction signature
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
    if not _key_configured():
        log.warning(MISSING_KEY_DETAIL)
    state["cache"] = TTLCache(data_dir() / "cache.sqlite")
    state["stats"] = Stats(data_dir() / "stats.sqlite")
    state["live"] = LiveAccuracy(data_dir() / "stats.sqlite")
    hours = examples_refresh_hours()
    task = asyncio.create_task(refresh_examples_forever(hours)) if hours > 0 else None
    yield
    if task:
        task.cancel()
    state["cache"].close()
    state["stats"].close()
    state["live"].close()


app = FastAPI(title="TrueExit API", version="0.1.0", lifespan=lifespan)

# Routes that answer from local files, so they work before an API key is set.
NO_KEY_ROUTES = ("/api/health", "/api/stats", "/api/examples", "/api/accuracy", "/api/actions.json")
MISSING_KEY_DETAIL = (
    "COINGECKO_API_KEY is not set. Put your key in .env and restart with: docker compose up -d"
)


def _key_configured() -> bool:
    try:
        coingecko_api_key()
    except RuntimeError:
        return False
    return True


@app.middleware("http")
async def require_api_key(request: Request, call_next):
    """A clear 503 instead of a stack trace when the stack was started without a CoinGecko key."""
    path = request.url.path
    if path.startswith("/api/") and not path.startswith(NO_KEY_ROUTES) and not _key_configured():
        return JSONResponse({"detail": MISSING_KEY_DETAIL}, status_code=503)
    return await call_next(request)


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "coingecko_key_configured": _key_configured(),
    }


PROGRAM_ADDRESS = "This is a Solana program address, not a personal wallet. Paste a wallet or a token mint."


def _check_address(address: str) -> None:
    if not SOLANA_ADDRESS.match(address):
        raise HTTPException(422, "Not a valid Solana address.")


def _transient(e: Exception) -> bool:
    """Upstream hiccups worth one more try: timeouts, dropped connections, 429 and 5xx."""
    if isinstance(e, httpx.TransportError):
        return True
    return isinstance(e, httpx.HTTPStatusError) and (e.response.status_code == 429 or e.response.status_code >= 500)


def attach_sources(result: object, *clients: object) -> None:
    """Fill a report's evidence trail from the calls its clients made (CoinGecko, then
    on-chain reads, then Jupiter quotes)."""
    meta = getattr(result, "meta", None)
    if isinstance(meta, ReportMeta):
        order = {"coingecko": 0, "solana_rpc": 1, "jupiter": 2}
        items = [Source(**s) for c in clients for s in getattr(getattr(c, "log", None), "items", ())]
        meta.sources = sorted(items, key=lambda s: order[s.provider])


async def _run(label: str, fn, *args):
    """Run a service call with per-request API clients, mapping upstream errors to HTTP.
    A transient upstream failure is retried once (the second pass mostly hits the cache)."""
    async def once():
        async with (
            CoinGeckoClient(coingecko_api_key(), cache=state["cache"]) as cg,
            JupiterClient() as jup,
            SolanaRPC(solana_rpc_url(), cache=state["cache"]) as rpc,
        ):
            result = await fn(cg, jup, *args, rpc=rpc)
            attach_sources(result, cg, jup, rpc)
            return result

    try:
        try:
            return await once()
        except Exception as e:
            if not _transient(e):
                raise
            log.warning("%s: %s, retrying once", label, type(e).__name__)
            return await once()
    except httpx.TransportError as e:
        log.warning("%s: upstream %s", label, type(e).__name__)
        raise HTTPException(502, "A data source didn't answer in time, try again in a minute.") from e
    except token_service.TokenNotFound as e:
        raise HTTPException(404, "CoinGecko does not know this token on Solana.") from e
    except httpx.HTTPStatusError as e:
        log.warning("%s: upstream %s", label, e.response.status_code)
        if e.response.status_code == 404:
            raise HTTPException(404, "CoinGecko has no data for this address.") from e
        raise HTTPException(502, "CoinGecko request failed, try again in a minute.") from e


def _log_live(report: object) -> None:
    """Keep the report's model-vs-Jupiter checks for the live accuracy numbers; never fails a request."""
    live = state.get("live")
    if live is None or report is None:
        return
    try:
        live.record(report)
    except Exception:
        log.exception("live accuracy record failed")


@app.get("/api/resolve/{address}", response_model=Resolved)
async def resolve(address: str = Path(description="Solana wallet or token mint address")) -> Resolved:
    """Tell a token mint from a wallet, so one input box can take either."""
    _check_address(address)
    return await _run(f"resolve {address}", lambda cg, _jup, rpc=None, **_: token_service.resolve(cg, address, rpc))


@app.get("/api/search", response_model=SearchResults)
async def search(q: str = Query(min_length=2, max_length=40, description="Token symbol or name")) -> SearchResults:
    """Solana tokens matching a symbol or name, most traded first (CoinGecko onchain search)."""
    q = q.strip()
    return await _run(f"search {q}", lambda cg, _jup, **_: search_service.search(cg, q))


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
    _log_live(report)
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
    _log_live(quote)
    return quote


@app.get("/api/token/{mint}/verify", response_model=Verification)
async def token_verify(mint: str = Path(description="Token mint address")) -> Verification:
    """Our pool model against Jupiter's live quote for $100-$20K sells of this token."""
    _check_address(mint)
    v = await _run(f"verify {mint}", token_service.verify, mint)
    if v is None:
        raise HTTPException(404, "No pool can buy this token for SOL or stablecoins, so there is nothing to verify.")
    _log_live(v)
    return v


@app.get("/api/portfolio/{wallet}", response_model=PortfolioReport)
async def portfolio(wallet: str = Path(description="Solana wallet address")) -> PortfolioReport:
    _check_address(wallet)
    if await _run(f"program {wallet}", lambda _cg, _jup, rpc=None, **_: rpc.is_program(wallet)):
        raise HTTPException(422, PROGRAM_ADDRESS)
    report = await _run(f"portfolio {wallet}", build_report, wallet)
    m = report.meta
    log.info(
        "portfolio %s: %d holdings, coingecko %d calls + %d cached, jupiter %d, %d ms",
        wallet, len(report.holdings), m.coingecko_calls, m.coingecko_cache_hits, m.jupiter_calls, m.duration_ms,
    )
    try:
        state["stats"].record(wallet, report.paper_usd, report.receive_usd)
    except Exception:
        log.exception("stats record failed")
    _log_live(report)
    return report


@app.get("/api/receipt/{wallet}", response_model=ReceiptReport)
async def receipt(wallet: str = Path(description="Solana wallet address")) -> ReceiptReport:
    """What the wallet's largest swaps of the last 30 days paid over the pool price just before each."""
    _check_address(wallet)
    report = await _run(f"receipt {wallet}", build_receipt, wallet)
    m = report.meta
    log.info("receipt %s: %d swaps found, %d checked, coingecko %d calls + %d cached, %d ms",
             wallet, report.swaps_found, report.swaps_checked, m.coingecko_calls, m.coingecko_cache_hits, m.duration_ms)
    return report


@app.get("/api/stats")
def stats() -> dict:
    """Distinct wallets checked so far and how much of their paper value wouldn't come back out."""
    return state["stats"].summary()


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


@app.get("/api/accuracy/live")
def accuracy_live(window: str = Query("24h", description="24h, 7d or all")) -> dict:
    """Our pool model against the Jupiter quotes taken while serving real requests: share
    inside our range and |error| median / p90 over the window. Percentages stay null until
    there are enough checks."""
    if window not in LIVE_WINDOWS:
        raise HTTPException(422, "window must be 24h, 7d or all")
    return state["live"].summary(window)


# --- Public API (/api/v1): for other apps, any origin, rate-limited per client ------
PUBLIC_PREFIX = "/api/v1/"
PUBLIC_LIMIT = 30  # requests per client IP per PUBLIC_WINDOW_S
PUBLIC_WINDOW_S = 60.0
_public_hits: dict[str, deque] = {}
PUBLIC_CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, OPTIONS",
               "Access-Control-Allow-Headers": "Content-Type"}


def _client_ip(request: Request) -> str:
    """The caller's IP behind Cloudflare, Caddy and nginx: Cloudflare's CF-Connecting-IP when
    present (X-Forwarded-For would start with a Cloudflare edge), else the first forwarded hop."""
    cf = request.headers.get("cf-connecting-ip", "").strip()
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return cf or fwd or (request.client.host if request.client else "unknown")


def public_rate_ok(ip: str, now: float | None = None) -> tuple[bool, int]:
    """Sliding window per IP: (allowed, seconds until the next slot frees up)."""
    now = time.monotonic() if now is None else now
    hits = _public_hits.setdefault(ip, deque())
    while hits and now - hits[0] >= PUBLIC_WINDOW_S:
        hits.popleft()
    if len(hits) >= PUBLIC_LIMIT:
        return False, max(1, int(PUBLIC_WINDOW_S - (now - hits[0])) + 1)
    hits.append(now)
    if len(_public_hits) > 10_000:  # forget idle clients
        for k in [k for k, v in _public_hits.items() if not v or now - v[-1] >= PUBLIC_WINDOW_S]:
            del _public_hits[k]
    return True, 0


@app.middleware("http")
async def public_api_guard(request: Request, call_next):
    if not request.url.path.startswith(PUBLIC_PREFIX):
        return await call_next(request)
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=PUBLIC_CORS)
    ok, retry = public_rate_ok(_client_ip(request))
    if not ok:
        return JSONResponse({"detail": f"Rate limit: {PUBLIC_LIMIT} requests a minute. Try again in {retry} s."},
                            status_code=429, headers={**PUBLIC_CORS, "Retry-After": str(retry)})
    response = await call_next(request)
    response.headers.update(PUBLIC_CORS)
    return response


@app.get("/api/v1/maxsafe/{mint}", response_model=MaxSafeAnswer)
async def v1_max_safe(
    request: Request,
    mint: str = Path(description="Token mint address"),
    budget: float = Query(3.0, description="Loss budget for buying and selling back, in percent: 1, 3 or 5"),
) -> MaxSafeAnswer:
    """The largest buy you can still get back out of losing at most `budget`% in total (price
    impact and fees, at today's liquidity), checked against Jupiter's live round trip."""
    _check_address(mint)
    if budget not in public_api.BUDGETS_PCT:
        raise HTTPException(422, "budget must be 1, 3 or 5")
    return await _run(f"v1 maxsafe {mint}", public_api.max_safe, mint, budget, _base_url(request))


# --- Share images (Open Graph) for token and wallet pages -------------------------
og_cache = og.ImageCache()
OG_HEADERS = {"Cache-Control": f"public, max-age={og.CACHE_S}"}


@app.get("/api/og/token/{mint}.png", response_class=Response)
async def og_token(
    mint: str = Path(description="Token mint address"),
    usd: float = Query(5000.0, gt=0, le=10_000_000, description="Buy size shown on the card"),
) -> Response:
    """1200x630 card for sharing a token page: max safe size and the round trip at `usd`."""
    _check_address(mint)
    key = f"token:{mint}:{usd:.2f}"
    png = og_cache.get(key)
    if png is None:
        report = await _run(f"og {mint}", token_service.trade_check, mint, usd)
        png = og.token_card(report)
        og_cache.set(key, png)
    return Response(png, media_type="image/png", headers=OG_HEADERS)


@app.get("/api/og/wallet/{wallet}.png", response_class=Response)
async def og_wallet(wallet: str = Path(description="Solana wallet address")) -> Response:
    """1200x630 card for sharing a wallet report: paper value vs what you'd get."""
    _check_address(wallet)
    key = f"wallet:{wallet}"
    png = og_cache.get(key)
    if png is None:
        if await _run(f"program {wallet}", lambda _cg, _jup, rpc=None, **_: rpc.is_program(wallet)):
            raise HTTPException(422, PROGRAM_ADDRESS)
        report = await _run(f"og wallet {wallet}", build_report, wallet)
        png = og.wallet_card(report)
        og_cache.set(key, png)
    return Response(png, media_type="image/png", headers=OG_HEADERS)


# --- Solana Actions (Blink): "Check before you buy" ------------------------------
ACTION_PATHS = ("/api/actions", "/actions.json", "/api/actions.json")
BLINK_DEFAULT_USD = 100.0


@app.middleware("http")
async def actions_cors(request: Request, call_next):
    """Blink clients call from any origin; the spec wants these headers on every action response."""
    if not request.url.path.startswith(ACTION_PATHS):
        return await call_next(request)
    if request.method == "OPTIONS":
        return Response(status_code=200, headers=blink.CORS_HEADERS)
    response = await call_next(request)
    response.headers.update(blink.CORS_HEADERS)
    return response


def _base_url(request: Request) -> str:
    return public_base_url() or f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"


def _action_error(status: int, message: str) -> JSONResponse:
    return JSONResponse(blink.error(message), status_code=status)


async def _blink_check(mint: str, usd: float) -> TradeCheckReport | JSONResponse:
    if not SOLANA_ADDRESS.match(mint):
        return _action_error(422, "Not a valid Solana token address.")
    if not 0 < usd <= 10_000_000:
        return _action_error(422, "Enter a buy size between $1 and $10,000,000.")
    try:
        return await _run(f"blink {mint}", token_service.trade_check, mint, usd)
    except HTTPException as e:
        return _action_error(e.status_code, str(e.detail))


@app.get("/api/actions.json")
def actions_json() -> dict:
    return blink.actions_json()


@app.get("/api/actions/token/{mint}")
async def blink_intro(request: Request, mint: str) -> Response:
    report = await _blink_check(mint, BLINK_DEFAULT_USD)
    if isinstance(report, JSONResponse):
        return report
    return JSONResponse(blink.intro_action(_base_url(request), report))


@app.post("/api/actions/token/{mint}")
async def blink_run(request: Request, mint: str, usd: str = Query(...)) -> Response:
    try:
        amount = float(usd.replace(",", "").replace("$", ""))
    except ValueError:
        return _action_error(422, "Enter the buy size as a number, e.g. 500.")
    report = await _blink_check(mint, amount)
    if isinstance(report, JSONResponse):
        return report
    log.info("blink %s $%.0f", mint, amount)
    return JSONResponse(blink.post_response(blink.result_action(_base_url(request), report, amount)))


async def _account(request: Request) -> str | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    account = body.get("account") if isinstance(body, dict) else None
    return account if isinstance(account, str) and SOLANA_ADDRESS.match(account) else None


@app.post("/api/actions/buy/{mint}")
async def blink_buy(request: Request, mint: str, usd: float = Query(...)) -> Response:
    """Transaction action: an unsigned SOL -> token Jupiter swap for the wallet in `account` to sign."""
    if not SOLANA_ADDRESS.match(mint):
        return _action_error(422, "Not a valid Solana token address.")
    if not blink.MIN_BUY_USD <= usd <= 100_000:
        return _action_error(422, f"Buys from ${blink.MIN_BUY_USD:.0f} to $100,000.")
    account = await _account(request)
    if account is None:
        return _action_error(400, "Connect a wallet: the request needs the buyer's account.")
    try:
        return JSONResponse(await _run(f"buy {mint}", build_buy, mint, usd, account))
    except BuyError as e:
        return _action_error(422, str(e))
    except HTTPException as e:
        return _action_error(e.status_code, str(e.detail))


def _budget(b: int) -> int:
    """Loss budgets the UI offers; anything else falls back to the default 3%."""
    return b if b in (1, 3, 5) else 3


@app.get("/api/actions/sell/{mint}")
async def blink_sell_intro(request: Request, mint: str, budget: int = Query(3, ge=1, le=5)) -> Response:
    """Sell blink: max-safe and share-of-position buttons for whoever opens it."""
    if not SOLANA_ADDRESS.match(mint):
        return _action_error(422, "Not a valid Solana token address.")
    if mint in ISSUER_STABLECOINS:
        return _action_error(422, "This is a dollar stablecoin, already cash: swap it directly in your wallet. This blink sells tokens whose exit can cost you.")
    try:
        s = await _run(f"sell intro {mint}", sell_setup, mint, float(_budget(budget)))
    except HTTPException as e:
        return _action_error(e.status_code, str(e.detail))
    return JSONResponse(blink.sell_intro_action(
        _base_url(request), mint, s.symbol, s.price_usd, s.liquidity_usd, s.safe_usd, float(_budget(budget))
    ))


@app.post("/api/actions/sell/{mint}")
async def blink_sell(
    request: Request, mint: str, part: str = Query(..., pattern="^(safe|25|50|100)$"), budget: int = Query(3, ge=1, le=5)
) -> Response:
    """Transaction action: an unsigned token -> USDC Jupiter swap of the signer's own balance."""
    if not SOLANA_ADDRESS.match(mint):
        return _action_error(422, "Not a valid Solana token address.")
    account = await _account(request)
    if account is None:
        return _action_error(400, "Connect a wallet: the request needs the seller's account.")
    try:
        return JSONResponse(await _run(f"sell {mint}", build_sell, mint, part, account, float(_budget(budget))))
    except BuyError as e:
        return _action_error(422, str(e))
    except HTTPException as e:
        return _action_error(e.status_code, str(e.detail))


@app.post("/api/actions/sold/{mint}")
async def blink_sold(request: Request, mint: str, sym: str = Query("token", max_length=12)) -> Response:
    return await _completed(request, mint, sym, "sell")


@app.post("/api/actions/bought/{mint}")
async def blink_bought(request: Request, mint: str, sym: str = Query("token", max_length=12)) -> Response:
    return await _completed(request, mint, sym, "buy")


async def _completed(request: Request, mint: str, sym: str, side: str) -> Response:
    """Chained after the swap confirms: the client posts {account, signature}."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    sig = body.get("signature") if isinstance(body, dict) else None
    if not SOLANA_ADDRESS.match(mint) or not isinstance(sig, str) or not SIGNATURE.match(sig):
        return _action_error(422, "Missing or invalid transaction signature.")
    async with SolanaRPC(solana_rpc_url()) as rpc:
        status = await confirm(rpc, sig)
    log.info("blink %s %s: %s %s", side, mint, sig, status)
    symbol = "".join(ch for ch in sym if ch.isalnum()) or "token"
    return JSONResponse(blink.completed_action(_base_url(request), mint, symbol, sig, status, side=side))


@app.post("/api/actions/open/{mint}")
def blink_open(request: Request, mint: str, usd: float = Query(BLINK_DEFAULT_USD, gt=0)) -> dict:
    """external-link button: where the full report lives."""
    _check_address(mint)
    return {"type": "external-link", "externalLink": f"{_base_url(request)}/token/{mint}?usd={usd:g}"}


@app.get("/api/actions/open/{mint}")
def blink_open_redirect(request: Request, mint: str, usd: float = Query(BLINK_DEFAULT_USD, gt=0)) -> Response:
    """Same link for clients that open the href directly."""
    _check_address(mint)
    return RedirectResponse(f"{_base_url(request)}/token/{mint}?usd={usd:g}", status_code=302)
