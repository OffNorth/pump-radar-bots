"""
L'image envoyée quand un call atteint un gros palier : le token, la market cap au call, le
graphique depuis le call et le gain, sur fond d'espace.

Tout est dessiné avec Pillow et les polices de Windows, deux fois plus grand que l'image
finale puis réduit, pour des bords lisses. Le texte de l'image est en anglais, comme les
visuels de calls dont elle reprend le style.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import random
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .config import ROOT
from .market import Candle, Market, MarketData
from .store import TrackedCall
from .tokens import is_solana_mint

log = logging.getLogger("card")

SIZE = 1200
S = 2
W = SIZE * S

GREEN = (38, 240, 122)
RED = (255, 77, 94)
WHITE = (255, 255, 255)
SOFT = (205, 210, 230)
MUTED = (146, 150, 214)
GREY = (140, 147, 170)
PANEL = (15, 18, 32, 232)
INNER = (9, 11, 21, 235)
EDGE = (255, 255, 255, 30)
GRID = (30, 35, 54)

# Offre totale d'un token pump.fun : sert à chiffrer la market cap si le call n'en donnait pas
PUMPFUN_SUPPLY = 1e9
# En dessous, pas assez de bougies pour un graphique : une simple courbe du call à maintenant
MIN_CANDLES = 3
BUILD_TIMEOUT_S = 25.0
# Image facultative posée en bas à droite à la place du logo (fond transparent conseillé)
MASCOT = ROOT / "assets" / "mascotte.png"

FONTS = {
    "black": ("seguibl.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"),
    "bold": ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"),
    "regular": ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"),
    "marker": ("segoeprb.ttf", "Inkfree.ttf", "comicbd.ttf", "DejaVuSans-Bold.ttf"),
    "mono": ("consola.ttf", "cour.ttf", "DejaVuSansMono.ttf"),
    "emoji": ("seguiemj.ttf",),
    "cjk": ("msyhbd.ttc", "msyh.ttc", "malgunbd.ttf"),
}


@dataclass
class CardData:
    symbol: str
    name: str
    mint: str
    caller: str
    call_mcap: float
    multiple: float  # prix actuel rapporté au prix du call
    milestone: float
    age_s: float  # temps écoulé depuis le call
    call_ts: float = 0.0
    candles: list[Candle] = field(default_factory=list)  # en multiples du prix du call
    logo: bytes | None = None


# --- nombres ---------------------------------------------------------------------------


def fmt_mcap(value: float) -> str:
    """45 600 -> 45.6K, 494 000 -> 494K, 1 234 000 -> 1.23M."""
    for threshold, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= threshold:
            scaled = value / threshold
            text = f"{scaled:.2f}" if scaled < 10 else f"{scaled:.1f}" if scaled < 100 else f"{scaled:.0f}"
            return (text.rstrip("0").rstrip(".") if "." in text else text) + suffix
    return f"{value:.0f}"


def fmt_gain(multiple: float) -> str:
    return f"+{(multiple - 1) * 100:.0f}%"


def fmt_x(value: float) -> str:
    return f"x{value:g}" if float(value).is_integer() else f"x{value:.2f}"


def fmt_span(seconds: float) -> str:
    minutes = max(1, int(seconds // 60))
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def nice_ticks(low: float, high: float, count: int = 4) -> list[float]:
    """Graduations rondes (100K, 200K…) entre low et high."""
    if high <= low:
        return []
    raw = (high - low) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)
    first = math.ceil(low / step)
    return [i * step for i in range(first, int(high / step) + 1)]


# --- outils de dessin ------------------------------------------------------------------


@lru_cache(maxsize=None)
def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for name in FONTS[kind]:
        try:
            return ImageFont.truetype(name, size * S)
        except OSError:
            continue
    return ImageFont.load_default(size * S)


def face(kind: str, size: int, text: str) -> ImageFont.FreeTypeFont:
    """La police demandée, ou une police asiatique si le texte en a besoin."""
    if any(0x2E80 <= ord(ch) <= 0xFFEF for ch in text):
        return font("cjk", size)
    return font(kind, size)


def printable(text: str) -> str:
    """Sans les émojis et caractères de contrôle, que les polices de texte ne savent pas dessiner."""
    return "".join(ch for ch in text if ch.isprintable() and ord(ch) < 0x10000).strip()


def shorten(text: str, kind: str, size: int, max_w: float) -> str:
    if face(kind, size, text).getlength(text) <= max_w * S:
        return text
    while len(text) > 1 and face(kind, size, text).getlength(text + "…") > max_w * S:
        text = text[:-1]
    return text.rstrip() + "…"


def fit(kind: str, size: int, text: str, max_w: float, min_size: int = 12) -> int:
    """La plus grande taille, jusqu'à size, à laquelle text tient dans max_w."""
    while size > min_size and face(kind, size, text).getlength(text) > max_w * S:
        size -= 2
    return size


def stamp(base: Image.Image, layer: Image.Image, x: float, y: float):
    """Pose un calque sur l'image, même s'il déborde."""
    x, y = round(x), round(y)
    box = (max(0, -x), max(0, -y), min(layer.width, base.width - x), min(layer.height, base.height - y))
    if box[0] < box[2] and box[1] < box[3]:
        base.alpha_composite(layer.crop(box), (max(x, 0), max(y, 0)))


def halo(layer: Image.Image, radius: float) -> Image.Image:
    """Le calque, posé sur son propre reflet flou : effet néon."""
    blurred = layer.filter(ImageFilter.GaussianBlur(radius * S))
    blurred = Image.alpha_composite(blurred, blurred)
    blurred.alpha_composite(layer)
    return blurred


def text_layer(
    text: str, fnt, fill, glow: float = 0.0, underline: float = 0.0, angle: float = 0.0, thick: int = 0
) -> Image.Image:
    """Un texte sur calque transparent, avec halo, trait de soulignement et inclinaison au choix."""
    pad = round((glow * 3 + 8 + thick) * S)
    left, top, right, bottom = fnt.getbbox(text)
    w, h = right - left, bottom - top
    line = round(underline * S)
    layer = Image.new("RGBA", (w + 2 * pad, h + 3 * line + 2 * pad), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text((pad - left, pad - top), text, font=fnt, fill=fill, stroke_width=thick * S, stroke_fill=fill)
    if line:
        y = pad + h + 1.6 * line
        d.line([(pad, y), (pad + w, y)], fill=fill, width=line)
        for x in (pad, pad + w):
            d.ellipse((x - line / 2, y - line / 2, x + line / 2, y + line / 2), fill=fill)
    if glow:
        layer = halo(layer, glow)
    if angle:
        layer = layer.rotate(angle, resample=Image.BICUBIC, expand=True)
    return layer


class Canvas:
    """L'image en cours, avec des coordonnées en pixels de l'image finale."""

    def __init__(self, img: Image.Image):
        self.img = img
        self.d = ImageDraw.Draw(img)

    def text(self, x, y, text, kind, size, fill, anchor="ls") -> float:
        """Écrit et renvoie l'abscisse de fin du texte."""
        fnt = face(kind, size, text)
        self.d.text((x * S, y * S), text, font=fnt, fill=fill, anchor=anchor)
        return x + fnt.getlength(text) / S

    def layer(self, layer: Image.Image, x: float, y: float):
        stamp(self.img, layer, x * S, y * S)
        self.d = ImageDraw.Draw(self.img)

    def panel(self, box, radius, fill, outline=None):
        """Rectangle arrondi translucide."""
        x0, y0, x1, y1 = (round(v * S) for v in box)
        layer = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(
            (0, 0, x1 - x0 - 1, y1 - y0 - 1), radius * S, fill=fill, outline=outline, width=S
        )
        stamp(self.img, layer, x0, y0)

    def emoji(self, x, y, char, size):
        """Un émoji en couleurs, si la police de Windows est là."""
        try:
            fnt = ImageFont.truetype(FONTS["emoji"][0], size * S)
            self.d.text((x * S, y * S), char, font=fnt, embedded_color=True, anchor="lm")
        except (OSError, ValueError):
            pass

    def dashed(self, x0, x1, y, fill, dash=7, gap=6):
        x = x0
        while x < x1:
            self.d.line([(x * S, y * S), (min(x + dash, x1) * S, y * S)], fill=fill, width=S)
            x += dash + gap


def background(seed: str) -> Image.Image:
    """Ciel étoilé, nébuleuses et horizon d'une planète en bas à gauche."""
    gradient = Image.linear_gradient("L").resize((W, W))
    img = ImageOps.colorize(gradient, black=(4, 5, 12), white=(9, 12, 28)).convert("RGBA")

    # Les flous se font en petit puis sont agrandis : même rendu, bien plus rapide
    q = W // 4
    f = q / SIZE
    planet = (330, 1985, 900)  # centre et rayon

    def circle(cx, cy, r, scale):
        return ((cx - r) * scale, (cy - r) * scale, (cx + r) * scale, (cy + r) * scale)

    nebula = Image.new("RGBA", (q, q), (0, 0, 0, 0))
    d = ImageDraw.Draw(nebula)
    d.ellipse(circle(980, 80, 330, f), fill=(84, 60, 190, 60))
    d.ellipse(circle(60, 520, 300, f), fill=(20, 110, 140, 38))
    d.ellipse(circle(900, 1000, 320, f), fill=(30, 200, 120, 30))
    img.alpha_composite(nebula.filter(ImageFilter.GaussianBlur(q * 0.12)).resize((W, W), Image.BILINEAR))

    rng = random.Random(seed)
    stars = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(stars)
    for _ in range(260):
        x, y = rng.uniform(0, SIZE), rng.uniform(0, SIZE)
        if math.hypot(x - planet[0], y - planet[1]) < planet[2] + 12:
            continue
        r = rng.choice((0.6, 0.6, 0.8, 0.8, 1.0, 1.4, 1.9))
        d.ellipse(circle(x, y, r, S), fill=(255, 255, 255, rng.randint(60, 230)))
    img.alpha_composite(stars.filter(ImageFilter.GaussianBlur(3 * S)))
    img.alpha_composite(stars)

    air = Image.new("RGBA", (q, q), (0, 0, 0, 0))
    ImageDraw.Draw(air).ellipse(circle(planet[0], planet[1], planet[2] + 10, f), fill=(60, 140, 255, 170))
    img.alpha_composite(air.filter(ImageFilter.GaussianBlur(q * 0.022)).resize((W, W), Image.BILINEAR))

    h = W // 2
    body = Image.new("RGBA", (h, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(body)
    d.ellipse(circle(*planet, h / SIZE), fill=(56, 120, 215, 255))
    lit = body.filter(ImageFilter.GaussianBlur(1))
    shade = Image.new("RGBA", (h, h), (0, 0, 0, 0))
    ImageDraw.Draw(shade).ellipse(circle(planet[0] + 30, planet[1] + 26, planet[2], h / SIZE), fill=(5, 9, 24, 255))
    lit.alpha_composite(shade.filter(ImageFilter.GaussianBlur(9)))
    img.alpha_composite(lit.resize((W, W), Image.BILINEAR))
    return img


def logo_image(raw: bytes | None, size: int, letter: str) -> Image.Image:
    """Le logo du token en disque de size pixels ; sans logo lisible, l'initiale du token."""
    px = size * S
    picture = None
    if raw:
        try:
            picture = Image.open(io.BytesIO(raw))
            picture.seek(0)
            picture = ImageOps.fit(picture.convert("RGBA"), (px, px), Image.LANCZOS)
        except Exception:  # image tronquée, format inconnu, trop grande…
            picture = None
    disc = Image.new("RGBA", (px, px), (24, 28, 48, 255))
    if picture is not None:
        disc.alpha_composite(picture)
    else:
        ImageDraw.Draw(disc).text(
            (px / 2, px / 2), (letter or "?")[:1].upper(), font=face("black", size // 2, letter), fill=WHITE, anchor="mm"
        )
    mask = Image.new("L", (px, px), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, px - 1, px - 1), fill=255)
    disc.putalpha(mask)
    return disc


# --- les blocs de l'image --------------------------------------------------------------


def draw_chart(c: Canvas, data: CardData, box: tuple[float, float, float, float]):
    """Le graphique en market cap : bougies depuis le call, niveau du call et niveau actuel."""
    x0, y0, x1, y1 = box
    candles = list(data.candles)
    if len(candles) >= MIN_CANDLES:
        # La dernière bougie s'arrête là où en est le prix au moment de l'alerte
        last = candles[-1]
        candles[-1] = Candle(
            last.ts, last.open, max(last.high, data.multiple), min(last.low, data.multiple), data.multiple
        )
        low = min(min(k.low for k in candles), 1.0)
        high = max(max(k.high for k in candles), 1.0)
    else:
        candles = []
        low, high = min(1.0, data.multiple), max(1.0, data.multiple)
    span = (high - low) or 1.0
    low, high = low - span * 0.07, high + span * 0.09

    def y_of(multiple: float) -> float:
        return y1 - (multiple - low) / (high - low) * (y1 - y0)

    y_call, y_now = y_of(1.0), y_of(data.multiple)
    for tick in nice_ticks(max(low, 0) * data.call_mcap, high * data.call_mcap):
        y = y_of(tick / data.call_mcap)
        c.d.line([(x0 * S, y * S), (x1 * S, y * S)], fill=GRID, width=S)
        if min(abs(y - y_call), abs(y - y_now)) > 26:
            c.text(x1 + 14, y, fmt_mcap(tick), "regular", 22, GREY, "lm")
    c.dashed(x0, x1 + 8, y_call, (116, 124, 160))
    c.dashed(x0, x1 + 8, y_now, GREEN)

    if candles:
        slot = (x1 - x0) / len(candles)
        body = max(min(slot * 0.64, 16), 1.5)
        for i, k in enumerate(candles):
            x = x0 + (i + 0.5) * slot
            color = GREEN if k.close >= k.open else RED
            c.d.line([(x * S, y_of(k.high) * S), (x * S, y_of(k.low) * S)], fill=color, width=max(S, round(body * S / 6)))
            top, bottom = y_of(max(k.open, k.close)), y_of(min(k.open, k.close))
            c.d.rectangle(((x - body / 2) * S, top * S, (x + body / 2) * S, max(bottom, top + 1) * S), fill=color)
        index = max((i for i, k in enumerate(candles) if k.ts <= data.call_ts), default=0)
        x_call = x0 + (index + 0.5) * slot
    else:
        points = [
            ((x0 + (x1 - x0) * t / 40) * S, y_of(1 + (data.multiple - 1) * (t / 40) ** 2.4) * S) for t in range(41)
        ]
        c.d.line(points, fill=GREEN, width=4 * S, joint="curve")
        x_call = x0
    c.d.ellipse(((x_call - 7) * S, (y_call - 7) * S, (x_call + 7) * S, (y_call + 7) * S), fill=(12, 14, 26), outline=WHITE, width=2 * S)

    # Étiquettes des deux niveaux, écartées si elles se chevauchent
    if abs(y_now - y_call) < 34:
        y_call = y_now + 34 if y_call >= y_now else y_now - 34
    for y, value, fill, ink in (
        (y_call, data.call_mcap, (58, 66, 102), WHITE),
        (y_now, data.call_mcap * data.multiple, GREEN, (5, 24, 13)),
    ):
        label = fmt_mcap(value)
        w = face("bold", 22, label).getlength(label) / S + 20
        c.d.rounded_rectangle(((x1 + 8) * S, (y - 16) * S, (x1 + 8 + w) * S, (y + 16) * S), 6 * S, fill=fill)
        c.text(x1 + 8 + w / 2, y, label, "bold", 22, ink, "mm")


def render(data: CardData, mascot: Path | None = None) -> bytes:
    """L'image du call, en PNG."""
    symbol = printable(data.symbol) or data.mint[:6]
    name = printable(data.name)
    if name.lower() == symbol.lower():
        name = ""
    ticker = "$" + symbol
    caller = printable(data.caller) or "?"
    called = fmt_mcap(data.call_mcap)
    current = fmt_mcap(data.call_mcap * data.multiple)

    c = Canvas(background(data.mint))

    # En-tête : logo, token
    c.layer(logo_image(data.logo, 128, symbol), 56, 56)
    c.text(212, 150, symbol, "black", fit("black", 104, symbol, 368, 40), WHITE)
    c.text(214, 200, shorten(name or ticker, "regular", 38, 368), "regular", 38, MUTED)

    # « CALLED AT 45.6K MC »
    c.layer(text_layer("CALLED AT", font("marker", 62), WHITE, glow=3, angle=5), 34, 216)
    size = fit("black", 168, called, 370, 80)
    layer = text_layer(called, font("black", size), GREEN, glow=9)
    c.layer(layer, 26, 322 + (168 - size) * 0.5)
    c.layer(text_layer("MC", font("marker", 58), WHITE, glow=3, angle=5), 34 + layer.width / S - 30, 400)

    # Graphique
    c.panel((600, 56, 1168, 600), 22, PANEL, EDGE)
    c.layer(logo_image(data.logo, 44, symbol), 622, 78)
    c.text(1104, 100, current, "black", 44, GREEN, "rm")
    c.text(1112, 104, "MC", "bold", 24, GREY, "lm")
    room = 1104 - face("black", 44, current).getlength(current) / S - 20
    end = c.text(680, 100, shorten(symbol, "bold", 28, room - 680), "bold", 28, WHITE, "lm")
    if name and room - end > 60:
        c.text(end + 10, 101, shorten(name, "regular", 26, room - end - 10), "regular", 26, MUTED, "lm")
    draw_chart(c, data, (622, 150, 1058, 572))

    # Fiche du call
    c.panel((40, 560, 580, 904), 22, PANEL, EDGE)
    c.layer(logo_image(data.logo, 54, symbol), 62, 582)
    end = c.text(130, 598, shorten(symbol, "bold", 30, 180), "bold", 30, WHITE, "lm")
    if name:
        c.text(end + 10, 599, shorten(name, "regular", 27, 556 - end - 10), "regular", 27, MUTED, "lm")
    c.text(130, 630, shorten(f"{fmt_span(data.age_s)} since call  ·  by {caller}", "regular", 22, 426), "regular", 22, GREY, "lm")
    c.panel((60, 660, 560, 884), 16, INNER, (255, 255, 255, 18))
    c.emoji(80, 702, "\U0001F680", 32)
    end = c.text(134, 702, "CALL :", "bold", 30, SOFT, "lm")
    c.text(end + 12, 702, shorten(ticker, "bold", 30, 540 - end - 12), "bold", 30, GREEN, "lm")
    end = c.text(82, 752, "MC :", "regular", 30, SOFT, "lm")
    c.text(end + 12, 752, called, "bold", 30, GREEN, "lm")
    end = c.text(82, 798, "CA :", "regular", 30, SOFT, "lm")
    c.text(end + 12, 799, data.mint, "mono", fit("mono", 22, data.mint, 540 - end - 12), MUTED, "lm")
    end = c.text(82, 846, "Now :", "regular", 30, SOFT, "lm")
    end = c.text(end + 12, 846, current, "bold", 30, WHITE, "lm")
    c.text(end + 14, 846, f"{fmt_x(round(data.multiple, 2))}  ↑", "bold", 30, GREEN, "lm")

    # Le gain, façon feutre
    gain = fmt_gain(data.multiple)
    size = fit("marker", 132, gain, 400, 60)
    layer = text_layer(gain, font("marker", size), GREEN, glow=8, underline=9, angle=7, thick=2)
    c.layer(layer, 592, 590 + (132 - size) * 0.6)
    arrow = Image.new("RGBA", (190 * S, 220 * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(arrow)
    d.line([(50 * S, 180 * S), (126 * S, 66 * S)], fill=GREEN, width=11 * S)
    d.polygon([(150 * S, 30 * S), (146 * S, 96 * S), (96 * S, 62 * S)], fill=GREEN)
    c.layer(halo(arrow, 7), 1000, 606)

    # En bas à gauche : qui a fait le call, et en combien de temps
    by = f"CALLED BY {caller.upper()}."
    c.layer(text_layer(by, face("marker", fit("marker", 50, by, 520, 24), by), WHITE, glow=3, angle=6), 34, 940)
    done = f"{fmt_x(data.milestone).upper()} IN {fmt_span(data.age_s).upper()}."
    c.layer(text_layer(done, font("marker", 56), WHITE, glow=3, underline=5, angle=6), 46, 1030)

    # En bas à droite : la mascotte si un fichier est fourni, sinon le logo en grand
    picture = None
    if mascot and mascot.exists():
        try:
            picture = Image.open(mascot).convert("RGBA")
            picture.thumbnail((560 * S, 400 * S), Image.LANCZOS)
        except Exception:
            log.warning("Mascotte illisible : %s", mascot.name)
            picture = None
    if picture is not None:
        stamp(c.img, picture, W - picture.width, W - picture.height)
    else:
        ring = Image.new("RGBA", (330 * S, 330 * S), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((48 * S, 48 * S, 282 * S, 282 * S), outline=GREEN, width=5 * S)
        c.layer(halo(ring, 10), 790, 770)
        c.layer(logo_image(data.logo, 216, symbol), 847, 827)
        moon = shorten(ticker.upper(), "marker", 40, 300)
        c.layer(text_layer(moon, face("marker", 40, moon), WHITE, glow=3, angle=-6), 770, 1056)
        c.layer(text_layer("TO THE MOON", font("marker", 36), WHITE, glow=3, angle=-6), 800, 1110)
        c.emoji(1096, 1128, "\U0001F680", 38)

    out = io.BytesIO()
    c.img.resize((SIZE, SIZE), Image.LANCZOS).convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


# --- du call à l'image -----------------------------------------------------------------


def card_data(call: TrackedCall, milestone: float, multiple: float, now: float, market) -> CardData:
    """Réunit ce que le bot sait du call et ce que le marché en dit."""
    return CardData(
        symbol=call.symbol or market.symbol,
        name=market.name,
        mint=call.mint,
        caller=call.caller,
        call_mcap=call.mcap_usd or call.price_usd * PUMPFUN_SUPPLY,
        multiple=multiple,
        milestone=milestone,
        age_s=now - call.created_ts,
        call_ts=call.created_ts,
        candles=[Candle(k.ts, *(v / call.price_usd for v in k[1:])) for k in market.candles],
        logo=market.logo,
    )


class CardMaker:
    def __init__(self, market: MarketData, mascot: Path | None = MASCOT):
        self.market = market
        self.mascot = mascot

    async def _build(self, call: TrackedCall, milestone: float, multiple: float, now: float) -> bytes:
        # Pas de graphique hors Solana : l'image garde une simple courbe du call à maintenant
        market = await self.market.fetch(call.mint, call.created_ts, now) if is_solana_mint(call.mint) else Market()
        data = card_data(call, milestone, multiple, now, market)
        return await asyncio.to_thread(render, data, self.mascot)

    async def build(self, call: TrackedCall, milestone: float, multiple: float, now: float) -> bytes | None:
        """Ne lève jamais d'erreur : None si l'image n'a pas pu être faite, l'alerte part alors en texte."""
        try:
            return await asyncio.wait_for(self._build(call, milestone, multiple, now), BUILD_TIMEOUT_S)
        except asyncio.TimeoutError:
            log.warning("Image du call sur %s : trop long, alerte envoyée sans image", call.mint)
        except Exception:
            log.exception("Image du call sur %s impossible, alerte envoyée sans image", call.mint)
        return None
