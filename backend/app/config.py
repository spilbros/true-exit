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
