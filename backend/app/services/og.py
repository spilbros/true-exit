"""Share images (Open Graph cards, 1200x630 PNG) for token and wallet pages.

Drawn with Pillow from the same reports the pages show, in the site's dark theme. The
font is DejaVu Sans from the Debian package installed in the API image; without it
(e.g. in tests) Pillow's built-in font is used.
"""

from __future__ import annotations

import io
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.schemas import PortfolioReport, TradeCheckReport

W, H = 1200, 630
PAD = 72
CACHE_S = 300  # an image per URL is re-rendered at most every 5 minutes

# The site's theme (web/src/tokens.css, oklch converted to sRGB).
PAPER = "#0f1318"
PAPER_2 = "#161a20"
RULE = "#2a2f37"
INK = "#eef0f4"
INK_2 = "#c3c8d0"
MUTED = "#8a919b"
ACCENT = "#3fa4f0"
LOSS = "#ec6a5e"
WARN = "#e8b84a"

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
SITE = "trueexit.bucovskij.xyz"


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    path = FONT_DIR / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return ImageFont.load_default(size)


def usd(v: float) -> str:
    if v >= 1e9:
        return f"${v / 1e9:.1f}B"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    if v >= 100_000:
        return f"${v / 1e3:.0f}K"
    if v >= 100:
        return f"${v:,.0f}"
    return f"${v:,.2f}"


def sev(loss_pct: float) -> str:
    return INK_2 if loss_pct < 1 else WARN if loss_pct <= 5 else LOSS


def _canvas(label: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 8], fill=ACCENT)
    d.text((PAD, PAD - 8), "TrueExit", font=_font(34, bold=True), fill=INK)
    d.text((PAD + 190, PAD - 2), label.upper(), font=_font(22), fill=MUTED)
    d.line([PAD, H - 96, W - PAD, H - 96], fill=RULE, width=2)
    d.text((PAD, H - 72), f"{SITE}  ·  data via CoinGecko  ·  checked against Jupiter", font=_font(24), fill=MUTED)
    return img, d


def _wrap(d: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if d.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return [*lines, line] if line else lines


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def token_card(r: TradeCheckReport, budget_pct: float = 3.0) -> bytes:
    img, d = _canvas("Check before you buy")
    sym = r.token.symbol[:16]
    c = r.check
    if c is None:
        d.text((PAD, 200), sym, font=_font(88, bold=True), fill=INK)
        d.text((PAD, 320), "No pool can sell you this token for SOL or stablecoins.", font=_font(36), fill=INK_2)
        return _png(img)
    size = next((m.sell_usd for m in c.max_safe if m.max_loss_pct == budget_pct), 0.0)
    big = usd(size) if size >= 10 else "—"
    f_big = _font(150, bold=True)
    d.text((PAD, 150), big, font=f_big, fill=INK)
    x = PAD + d.textlength(big, font=f_big) + 40
    text = (f"is the most {sym} you can buy and still get back out for under {budget_pct:g}%"
            if size >= 10 else f"Not even $10 of {sym} gets in and out for under {budget_pct:g}%")
    f_text = _font(36)
    for i, line in enumerate(_wrap(d, text, f_text, W - PAD - int(x))[:4]):
        d.text((x, 175 + i * 48), line, font=f_text, fill=INK_2)
    y = 400
    d.text((PAD, y), f"Buy {usd(c.usd)}, sell it back:", font=_font(32), fill=MUTED)
    rt = f"−{max(c.round_trip_pct, 0):.1f}%"
    x2 = PAD + d.textlength(f"Buy {usd(c.usd)}, sell it back:", font=_font(32)) + 16
    d.text((x2, y - 4), rt, font=_font(40, bold=True), fill=sev(c.round_trip_pct))
    j = r.jupiter
    if j and j.round_trip_pct is not None:
        x3 = x2 + d.textlength(rt, font=_font(40, bold=True)) + 36
        d.text((x3, y), f"Jupiter, same trip: −{max(j.round_trip_pct, 0):.1f}%", font=_font(32), fill=MUTED)
    if r.exitable:
        e = r.exitable
        d.text((PAD, y + 64), f"{'FDV' if e.cap_kind == 'FDV' else 'Market cap'} {usd(e.cap_usd)} · the pools could pay out "
                              f"{usd(e.exitable_usd)} of it at ≤{e.max_loss_pct:g}% loss", font=_font(28), fill=MUTED)
    return _png(img)


def wallet_card(r: PortfolioReport) -> bytes:
    img, d = _canvas("Wallet exit report")
    big = usd(r.receive_usd)
    f_big = _font(150, bold=True)
    d.text((PAD, 150), big, font=f_big, fill=INK)
    x = PAD + d.textlength(big, font=f_big) + 40
    f_text = _font(36)
    text = f"is what this wallet would actually get for {usd(r.paper_usd)} on paper"
    for i, line in enumerate(_wrap(d, text, f_text, W - PAD - int(x))[:4]):
        d.text((x, 175 + i * 48), line, font=f_text, fill=INK_2)
    d.text((PAD, 400), "Selling everything today loses", font=_font(32), fill=MUTED)
    lost = f"{usd(r.loss_usd)} ({r.loss_pct:.0f}%)"
    d.text((PAD + d.textlength("Selling everything today loses", font=_font(32)) + 16, 396), lost,
           font=_font(40, bold=True), fill=sev(r.loss_pct))
    worst = [h for h in r.holdings if h.mint in r.holding_you and h.loss_usd >= 50][:3]
    if worst:
        line = "Hardest to get out of: " + "   ".join(f"{h.symbol[:10]} −{usd(h.loss_usd)}" for h in worst)
        d.text((PAD, 464), line, font=_font(28), fill=MUTED)
    return _png(img)


class ImageCache:
    """PNG bytes per key for CACHE_S seconds; crawlers fetch the same card many times."""

    def __init__(self, ttl: float = CACHE_S, max_items: int = 500) -> None:
        self.ttl, self.max_items = ttl, max_items
        self._items: dict[str, tuple[float, bytes]] = {}

    def get(self, key: str, now: float | None = None) -> bytes | None:
        hit = self._items.get(key)
        return hit[1] if hit and (time.monotonic() if now is None else now) < hit[0] else None

    def set(self, key: str, png: bytes, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if len(self._items) >= self.max_items:
            self._items = {k: v for k, v in self._items.items() if v[0] > now}
            if len(self._items) >= self.max_items:
                self._items.clear()
        self._items[key] = (now + self.ttl, png)
