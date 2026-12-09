"""TrueExit API."""

import os

from fastapi import FastAPI

app = FastAPI(title="TrueExit API", version="0.1.0")


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "coingecko_key_configured": bool(os.environ.get("COINGECKO_API_KEY")),
    }
