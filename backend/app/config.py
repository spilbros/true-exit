"""Runtime configuration from environment variables (with .env fallback for local scripts)."""

from __future__ import annotations

import os
from pathlib import Path

_REPO_ENV = Path(__file__).resolve().parents[2] / ".env"


def _from_dotenv(name: str) -> str | None:
    if not _REPO_ENV.exists():
        return None
    for line in _REPO_ENV.read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].strip() or None
    return None


def coingecko_api_key() -> str:
    key = os.environ.get("COINGECKO_API_KEY") or _from_dotenv("COINGECKO_API_KEY")
    if not key:
        raise RuntimeError("COINGECKO_API_KEY is not set (environment or .env)")
    return key


def solana_rpc_url() -> str:
    """$SOLANA_RPC_URL, or the public mainnet endpoint (rate limited, fine for our call volume)."""
    return os.environ.get("SOLANA_RPC_URL") or _from_dotenv("SOLANA_RPC_URL") or "https://api.mainnet-beta.solana.com"


def examples_refresh_hours() -> float:
    """How often the API re-discovers example wallets; 0 (default) keeps the built-in list.
    A refresh costs about 1,100 CoinGecko calls, so it is opt-in."""
    try:
        return float(os.environ.get("EXAMPLES_REFRESH_HOURS") or 0)
    except ValueError:
        return 0.0


def data_dir() -> Path:
    """Where the SQLite cache lives: $DATA_DIR (set in the Docker image) or ./data in the repo."""
    return Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parents[2] / "data")


def public_base_url() -> str | None:
    """https://$PUBLIC_DOMAIN when deployed behind the gateway; None locally (use the request's host)."""
    domain = os.environ.get("PUBLIC_DOMAIN") or _from_dotenv("PUBLIC_DOMAIN")
    return f"https://{domain}" if domain else None
