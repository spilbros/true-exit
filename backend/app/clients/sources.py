"""Evidence trail: one record per upstream call a report was built from.

Each API client keeps a SourceLog. A record names the provider, the endpoint as a
template, the request URL (never a credential: the CoinGecko key travels in a
header, and the RPC URL, which can carry a key, is never recorded), when the
provider answered (for a cached answer, when it was first fetched), and a public
page where the same data can be checked by hand.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

GECKOTERMINAL = "https://www.geckoterminal.com/solana"
SOLSCAN_ACCOUNT = "https://solscan.io/account/"

# CoinGecko endpoint template (path under /api/v3) -> (what it gives us, role).
# Roles group sources by the numbers they feed: market (price, pools, depth),
# risk (flags), balances (what a wallet holds), quote (Jupiter), other.
_CG_KINDS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"/onchain/networks/solana/tokens/\{address\}$"), "Token price and market data", "market"),
    (re.compile(r"/onchain/networks/solana/tokens/\{address\}/pools$"), "The token's pools and 24h volume", "market"),
    (re.compile(r"/onchain/networks/solana/pools/multi/"), "Pool balances and DEX", "market"),
    (re.compile(r"/onchain/networks/solana/tokens/multi/"), "Token data (liquidity, symbol) for several tokens", "market"),
    (re.compile(r"/simple/token_price/solana$"), "Prices of paired tokens (SOL, USDC…)", "market"),
    (re.compile(r"/tokens/\{address\}/info$"), "Mint/freeze authority, honeypot, developer share", "risk"),
    (re.compile(r"/tokens/\{address\}/top_holders$"), "Top 40 holders", "risk"),
    (re.compile(r"/pools/\{address\}/liquidity_events$"), "Liquidity added and removed", "risk"),
    (re.compile(r"/wallets/\{address\}/balances$"), "Wallet balances", "balances"),
    (re.compile(r"/wallets/\{address\}/trades$"), "The wallet's swaps", "trades"),
    (re.compile(r"/pools/\{address\}/trades/range$"), "Pool trades just before each swap (the reference price)", "trades"),
    (re.compile(r"/search/pools$"), "Pool search", "other"),
    (re.compile(r"/trending_pools$"), "Trending pools", "other"),
]

_RPC_KINDS: dict[str, tuple[str, str]] = {
    "getMultipleAccounts": ("Pool and vault accounts: reserves, fees, ticks and bins", "market"),
    "getAccountInfo": ("Mint account: Token-2022 transfer fee", "risk"),
    "getEpochInfo": ("Current epoch (which transfer fee applies)", "risk"),
    "getBalance": ("SOL balance", "balances"),
    "getTokenAccountsByOwner": ("Token balance", "balances"),
    "getSignatureStatuses": ("Transaction status", "other"),
}
_RPC_CACHE_METHOD = {"rpc:reserves": "getMultipleAccounts", "rpc:mint": "getAccountInfo",
                     "rpc:exec": "getAccountInfo", "rpc:epoch": "getEpochInfo"}


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def template_path(path: str) -> tuple[str, list[str]]:
    """'/…/tokens/<mint>/pools' -> ('/…/tokens/{address}/pools', [mint]). A segment of
    comma-separated addresses becomes {addresses}."""
    out, found = [], []
    for seg in path.split("/"):
        parts = seg.split(",")
        if seg and all(ADDRESS.match(p) for p in parts):
            found.extend(parts)
            out.append("{address}" if len(parts) == 1 else "{addresses}")
        else:
            out.append(seg)
    return "/".join(out), found


class SourceLog:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def _add(self, key: str, record: dict[str, Any]) -> None:
        if key not in self._seen:
            self._seen.add(key)
            self.items.append(record)

    def coingecko(self, base_url: str, path: str, params: dict | None, *, fetched_at: float | None, cached: bool) -> None:
        url = path if path.startswith("http") else base_url.rstrip("/") + path
        api_path = url.split("pro-api.coingecko.com", 1)[-1]  # /api/v3/...
        endpoint, addresses = template_path(api_path.removeprefix("/api/v3"))
        label, role = next(((lab, r) for rx, lab, r in _CG_KINDS if rx.search(endpoint)), ("CoinGecko data", "other"))
        if params:
            addresses += [a for v in params.values() for a in str(v).split(",") if ADDRESS.match(a)]
            url += "?" + urlencode(params)
        self._add("cg " + url, {
            "provider": "coingecko", "endpoint": "GET /api/v3" + endpoint, "label": label, "role": role,
            "url": url, "check_url": _cg_check_url(endpoint, addresses),
            "fetched_at": iso(fetched_at), "cached": cached, "addresses": addresses, "count": len(addresses),
        })

    def jupiter(self, base_url: str, params: dict, *, fetched_at: float) -> None:
        url = base_url + "?" + urlencode(params)
        self._add("jup " + url, {
            "provider": "jupiter", "endpoint": "GET /swap/v1/quote", "label": _jupiter_label(params), "role": "quote",
            "url": url, "check_url": url, "fetched_at": iso(fetched_at), "cached": False,
            "addresses": [params.get("inputMint", ""), params.get("outputMint", "")], "count": 2,
        })

    def rpc(self, method: str, accounts: list[str], *, fetched_at: float | None, cached: bool, key: str | None = None) -> None:
        label, role = _RPC_KINDS.get(method, ("Solana account data", "other"))
        self._add(key or "rpc " + method + json.dumps(accounts), {
            "provider": "solana_rpc", "endpoint": method, "label": label, "role": role,
            # The RPC URL can carry a provider key: never recorded. Accounts are public.
            "url": None, "check_url": SOLSCAN_ACCOUNT + accounts[0] if len(accounts) == 1 else None,
            # Pool, vault and tick accounts can run to hundreds: keep the first few.
            "fetched_at": iso(fetched_at), "cached": cached, "addresses": accounts[:5], "count": len(accounts),
        })

    def rpc_cached(self, cache_key: str, *, fetched_at: float | None) -> None:
        method = next((m for p, m in _RPC_CACHE_METHOD.items() if cache_key.startswith(p)), "getAccountInfo")
        accounts = [a for a in cache_key.replace(":", ",").split(",") if ADDRESS.match(a)]
        self.rpc(method, accounts, fetched_at=fetched_at, cached=True, key="rpc-cache " + cache_key)


DOLLARS = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}


def _jupiter_label(params: dict) -> str:
    if params.get("outputMint") in DOLLARS:
        return f"Live quote: sell into {DOLLARS[params['outputMint']]}"
    if params.get("inputMint") in DOLLARS:
        return f"Live quote: buy with {DOLLARS[params['inputMint']]}"
    return "Live swap quote"


def _cg_check_url(endpoint: str, addresses: list[str]) -> str | None:
    """A public page showing the same data, no API key needed."""
    if not addresses:
        return None
    a = addresses[0]
    if "/wallets/" in endpoint:
        return SOLSCAN_ACCOUNT + a
    if "/pools/{address}" in endpoint:
        return f"{GECKOTERMINAL}/pools/{a}"
    if "/tokens/{address}" in endpoint:
        return f"{GECKOTERMINAL}/tokens/{a}"
    return None
