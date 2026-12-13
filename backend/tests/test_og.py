"""Share images: right size and format, cached per key."""

import io

from PIL import Image

from app.schemas import (ExitableCap, Holding, JupiterRoundTrip, MaxSell, PortfolioReport, TokenSummary,
                         TradeCheck, TradeCheckReport)
from app.services.og import H, W, ImageCache, token_card, usd, wallet_card

MINT = "6d9fD5SxvN4DAG4SHQD8pebm8TM6XeSbYezPDjdapump"


def _size(png: bytes) -> tuple[int, int]:
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    return Image.open(io.BytesIO(png)).size


def test_token_card():
    r = TradeCheckReport.model_construct(
        token=TokenSummary.model_construct(symbol="PINO"),
        check=TradeCheck.model_construct(usd=5000.0, round_trip_pct=16.1,
                                         max_safe=[MaxSell(max_loss_pct=3.0, sell_usd=454.0, share_of_position=None)]),
        jupiter=JupiterRoundTrip.model_construct(round_trip_pct=16.1),
        exitable=ExitableCap(cap_usd=1.3e6, cap_kind="FDV", max_loss_pct=5.0, exitable_usd=2126.0, share=0.0016),
    )
    assert _size(token_card(r)) == (W, H)


def test_token_card_without_pools():
    r = TradeCheckReport.model_construct(token=TokenSummary.model_construct(symbol="X"), check=None, jupiter=None, exitable=None)
    assert _size(token_card(r)) == (W, H)


def test_wallet_card():
    h = Holding.model_construct(mint=MINT, symbol="PINO", loss_usd=8174.0)
    r = PortfolioReport.model_construct(receive_usd=25426.0, paper_usd=33548.0, loss_usd=8122.0, loss_pct=24.2,
                                        holdings=[h], holding_you=[MINT])
    assert _size(wallet_card(r)) == (W, H)


def test_usd_format():
    assert usd(454) == "$454" and usd(25426) == "$25,426" and usd(380_000) == "$380K" and usd(1.3e6) == "$1.3M"


def test_cache_expires():
    c = ImageCache(ttl=10)
    c.set("k", b"png", now=0.0)
    assert c.get("k", now=5.0) == b"png" and c.get("k", now=11.0) is None
