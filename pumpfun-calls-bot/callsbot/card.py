"""
L'image envoyée quand un call atteint un gros palier : le token, la market cap au call, le
graphique depuis le call et le gain, sur fond d'espace.

Tout est dessiné avec Pillow et les polices de Windows, deux fois plus grand que l'image
finale puis réduit, pour des bords lisses. Le texte de l'image est en anglais, comme les
visuels de calls dont elle reprend le style.

La même image sert à la vidéo (video.py) : une Scene sait se dessiner à un instant donné
(Moment), du graphique arrêté au call jusqu'au palier. L'image fixe est le dernier instant.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import random
import threading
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
# Un logo plus grand que cela (en pixels) n'est pas décodé : sa lecture prendrait trop de mémoire
MAX_LOGO_PIXELS = 16_000_000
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
# Temps maximal accordé à la fabrication de la vidéo, en secondes, une fois l'image faite. Mesuré
# sur le PC de zig le 5 octobre 2026 : 5 à 7 s. Passé ce délai l'alerte part avec l'image fixe.
VIDEO_TIMEOUT_S = 30.0
# Vignette de la vidéo : ce que Telegram montre avant la lecture (aperçu, notification). Telegram
# la veut en JPEG, de 320 pixels de côté au plus et de moins de 200 Ko.
THUMBNAIL_SIZE = 320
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


@dataclass(frozen=True)
class Moment:
    """Un instant de la vidéo. Les valeurs par défaut sont celles de l'image fixe : tout est tracé."""

    progress: float = 1.0  # part du graphique tracée après le call : 0 = arrêté au call, 1 = au palier
    arrow: float = 1.0  # arrivée de la flèche du gain : 0 = absente, 1 = en place


FINAL = Moment()


@dataclass
class Card:
    """Ce qui part avec l'alerte d'un gros palier."""

    image: bytes  # l'image fixe, en PNG
    video: bytes | None = None  # la vidéo, en MP4 ; None : pas demandée, ou impossible à faire
    thumbnail: bytes | None = None  # vignette de la vidéo : l'image fixe en petit, en JPEG
    duration_s: float = 0.0  # durée de la vidéo
    size: int = SIZE  # côté de l'image et de la vidéo, en pixels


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
    """+430%, ou -12% : dans la vidéo, le prix peut passer un moment sous celui du call."""
    return f"{round((multiple - 1) * 100):+d}%"


def tint(multiple: float) -> tuple[int, int, int]:
    """Vert au-dessus du prix du call, rouge en dessous."""
    return GREEN if multiple >= 1 else RED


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
    text: str, fnt, fill, glow: float = 0.0, underline: float = 0.0, angle: float = 0.0, thick: int = 0,
    frame: tuple[int, int, int, int] | None = None, quick: bool = False,
) -> Image.Image:
    """
    Un texte sur calque transparent, avec halo, trait de soulignement et inclinaison au choix.
    frame : cadre (celui de fnt.getbbox) à donner au calque à la place de celui du texte. Dans la
    vidéo, un nombre qui défile change de largeur : avec le même cadre, il ne bouge pas de place.
    quick : inclinaison deux fois plus rapide, à peine moins fine, pour les images de passage de la vidéo.
    """
    pad = round((glow * 3 + 8 + thick) * S)
    box = fnt.getbbox(text)
    left, top, right, bottom = frame or box
    w, h = right - left, bottom - top
    line = round(underline * S)
    layer = Image.new("RGBA", (w + 2 * pad, h + 3 * line + 2 * pad), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text((pad - left, pad - top), text, font=fnt, fill=fill, stroke_width=thick * S, stroke_fill=fill)
    if line:
        y = pad + h + 1.6 * line
        w = box[2] - left  # le trait s'arrête au bout du texte, pas au bout du cadre
        d.line([(pad, y), (pad + w, y)], fill=fill, width=line)
        for x in (pad, pad + w):
            d.ellipse((x - line / 2, y - line / 2, x + line / 2, y + line / 2), fill=fill)
    if glow:
        layer = halo(layer, glow)
    if angle:
        layer = layer.rotate(angle, resample=Image.BILINEAR if quick else Image.BICUBIC, expand=True)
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
            if picture.width * picture.height > MAX_LOGO_PIXELS:
                raise ValueError("logo too large")  # un petit fichier peut décompresser en gigaoctets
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

# Sans bougies, le graphique est une simple courbe du call à maintenant : sa forme et son nombre de segments
CURVE_POWER = 2.4
CURVE_STEPS = 40


def chart_candles(data: CardData) -> list[Candle]:
    """Les bougies du graphique, la dernière arrêtée au prix de l'alerte. Aucune s'il y en a trop peu."""
    candles = list(data.candles)
    if len(candles) < MIN_CANDLES:
        return []
    last = candles[-1]
    candles[-1] = Candle(last.ts, last.open, max(last.high, data.multiple), min(last.low, data.multiple), data.multiple)
    return candles


def call_index(candles: list[Candle], call_ts: float) -> int:
    """Le rang de la bougie pendant laquelle le call a été fait."""
    return max((i for i, k in enumerate(candles) if k.ts <= call_ts), default=0)


def trace(data: CardData, candles: list[Candle], progress: float) -> tuple[list[Candle], float]:
    """
    Le graphique quand son tracé en est à progress (0 = arrêté au call, 1 = au palier) : les bougies
    à dessiner, la dernière en train de se former, et le multiple du prix du call à cet instant.
    Ce multiple suit les vraies bougies : il peut redescendre, et passer sous 1, avant le palier.
    Sans bougies (candles vide), il suit la courbe dessinée à leur place.
    """
    progress = min(max(progress, 0.0), 1.0)
    if not candles:
        return [], 1 + (data.multiple - 1) * progress**CURVE_POWER
    if progress >= 1:
        return candles, data.multiple
    first = call_index(candles, data.call_ts)
    done, part = divmod(progress * (len(candles) - first), 1)
    done = int(done)
    shown = candles[: first + done]
    # Le call a été fait pendant sa bougie : le multiple part du prix du call (1), puis de bougie en bougie
    start = candles[first + done - 1].close if done else 1.0
    if not part:
        return shown, start
    k = candles[first + done]
    shown.append(Candle(k.ts, k.open, *(k.open + (v - k.open) * part for v in (k.high, k.low, k.close))))
    return shown, start + (k.close - start) * part


def draw_chart(
    c: Canvas, data: CardData, candles: list[Candle], box: tuple[float, float, float, float], progress: float = 1.0
):
    """
    Le graphique en market cap : bougies depuis le call, niveau du call et niveau actuel.
    candles : celles de chart_candles. progress : part du tracé déjà faite (voir trace).
    L'échelle est celle du graphique complet : dans la vidéo, les bougies montent dans un cadre fixe.
    """
    x0, y0, x1, y1 = box
    if candles:
        low = min(min(k.low for k in candles), 1.0)
        high = max(max(k.high for k in candles), 1.0)
    else:
        low, high = min(1.0, data.multiple), max(1.0, data.multiple)
    span = (high - low) or 1.0
    low, high = low - span * 0.07, high + span * 0.09
    shown, multiple = trace(data, candles, progress)
    color = tint(multiple)

    def y_of(multiple: float) -> float:
        return y1 - (multiple - low) / (high - low) * (y1 - y0)

    y_call, y_now = y_of(1.0), y_of(multiple)
    for tick in nice_ticks(max(low, 0) * data.call_mcap, high * data.call_mcap):
        y = y_of(tick / data.call_mcap)
        c.d.line([(x0 * S, y * S), (x1 * S, y * S)], fill=GRID, width=S)
        if min(abs(y - y_call), abs(y - y_now)) > 26:
            c.text(x1 + 14, y, fmt_mcap(tick), "regular", 22, GREY, "lm")
    c.dashed(x0, x1 + 8, y_call, (116, 124, 160))
    c.dashed(x0, x1 + 8, y_now, color)

    if candles:
        slot = (x1 - x0) / len(candles)
        body = max(min(slot * 0.64, 16), 1.5)
        for i, k in enumerate(shown):
            x = x0 + (i + 0.5) * slot
            ink = GREEN if k.close >= k.open else RED
            c.d.line([(x * S, y_of(k.high) * S), (x * S, y_of(k.low) * S)], fill=ink, width=max(S, round(body * S / 6)))
            top, bottom = y_of(max(k.open, k.close)), y_of(min(k.open, k.close))
            c.d.rectangle(((x - body / 2) * S, top * S, (x + body / 2) * S, max(bottom, top + 1) * S), fill=ink)
        x_call = x0 + (call_index(candles, data.call_ts) + 0.5) * slot
    else:

        def point(t: float) -> tuple[float, float]:
            return (x0 + (x1 - x0) * t) * S, y_of(1 + (data.multiple - 1) * t**CURVE_POWER) * S

        steps = CURVE_STEPS * min(max(progress, 0.0), 1.0)
        points = [point(t / CURVE_STEPS) for t in range(int(steps) + 1)]
        if steps % 1:
            points.append(point(steps / CURVE_STEPS))
        if len(points) > 1:
            c.d.line(points, fill=color, width=4 * S, joint="curve")
        x_call = x0
    c.d.ellipse(((x_call - 7) * S, (y_call - 7) * S, (x_call + 7) * S, (y_call + 7) * S), fill=(12, 14, 26), outline=WHITE, width=2 * S)

    # Étiquettes des deux niveaux, écartées si elles se chevauchent
    if abs(y_now - y_call) < 34:
        y_call = y_now + 34 if y_call >= y_now else y_now - 34
    for y, value, fill, ink in (
        (y_call, data.call_mcap, (58, 66, 102), WHITE),
        (y_now, data.call_mcap * multiple, color, (5, 24, 13) if multiple >= 1 else (40, 6, 10)),
    ):
        label = fmt_mcap(value)
        w = face("bold", 22, label).getlength(label) / S + 20
        c.d.rounded_rectangle(((x1 + 8) * S, (y - 16) * S, (x1 + 8 + w) * S, (y + 16) * S), 6 * S, fill=fill)
        c.text(x1 + 8 + w / 2, y, label, "bold", 22, ink, "mm")


class Scene:
    """
    L'image d'un call, qui sait se dessiner à chaque instant de la vidéo.

    Ce qui ne bouge pas est dessiné une seule fois, en deux couches : le dessous (fond, en-tête,
    fiche du call, cadre du graphique, signature) et le dessus (mascotte ou logo, qui passent
    devant le gain). Entre les deux vient, à chaque instant, ce qui bouge : les bougies, la
    market cap actuelle et le gain.
    moments : les instants qui seront dessinés (un seul pour l'image fixe). Les nombres qui
    défilent sont cadrés sur le plus large d'entre eux, pour que rien ne se bouscule en route.
    """

    def __init__(self, data: CardData, mascot: Path | None = None, moments=(FINAL,)):
        self.data = data
        self.mascot = mascot
        self.symbol = printable(data.symbol) or data.mint[:6]
        name = printable(data.name)
        self.name = "" if name.lower() == self.symbol.lower() else name
        self.ticker = "$" + self.symbol
        self.caller = printable(data.caller) or "?"
        self.called = fmt_mcap(data.call_mcap)
        self.candles = chart_candles(data)
        self._logos: dict[int, Image.Image] = {}

        multiples = {self.multiple(moment) for moment in moments} | {data.multiple}
        mcaps = [fmt_mcap(data.call_mcap * m) for m in multiples]
        self.mcap_w = max(face("black", 44, text).getlength(text) for text in mcaps) / S
        gains = [fmt_gain(m) for m in multiples]
        self.gain_size = min(fit("marker", 132, text, 400, 60) for text in gains)
        boxes = [font("marker", self.gain_size).getbbox(text) for text in gains]
        self.gain_frame = (
            min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)
        )

        arrow = Image.new("RGBA", (190 * S, 220 * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(arrow)
        d.line([(50 * S, 180 * S), (126 * S, 66 * S)], fill=GREEN, width=11 * S)
        d.polygon([(150 * S, 30 * S), (146 * S, 96 * S), (96 * S, 62 * S)], fill=GREEN)
        self.arrow = halo(arrow, 7)

        self.now_x = 0.0  # où s'écrit la market cap actuelle dans la fiche : fixé par _under
        self.rocket = False  # la fusée du coin en bas à droite, dessinée en dernier : fixé par _over
        self.under = self._under()
        # Du dessus, on ne garde que la partie dessinée et sa place : bien plus rapide à poser à chaque image
        over = self._over()
        self.over_box = over.getbbox()
        self.over = over.crop(self.over_box) if self.over_box else None

    def logo(self, size: int) -> Image.Image:
        if size not in self._logos:
            self._logos[size] = logo_image(self.data.logo, size, self.symbol)
        return self._logos[size]

    def multiple(self, moment: Moment) -> float:
        """Le multiple du prix du call affiché à cet instant."""
        return trace(self.data, self.candles, moment.progress)[1]

    def _under(self) -> Image.Image:
        """Le dessous : tout ce qui ne bouge pas et passe sous le gain."""
        data, symbol, name = self.data, self.symbol, self.name
        c = Canvas(background(data.mint))

        # En-tête : logo, token
        c.layer(self.logo(128), 56, 56)
        c.text(212, 150, symbol, "black", fit("black", 104, symbol, 368, 40), WHITE)
        c.text(214, 200, shorten(name or self.ticker, "regular", 38, 368), "regular", 38, MUTED)

        # « CALLED AT 45.6K MC »
        c.layer(text_layer("CALLED AT", font("marker", 62), WHITE, glow=3, angle=5), 34, 216)
        size = fit("black", 168, self.called, 370, 80)
        layer = text_layer(self.called, font("black", size), GREEN, glow=9)
        c.layer(layer, 26, 322 + (168 - size) * 0.5)
        c.layer(text_layer("MC", font("marker", 58), WHITE, glow=3, angle=5), 34 + layer.width / S - 30, 400)

        # Fiche du call
        c.panel((40, 560, 580, 904), 22, PANEL, EDGE)
        c.layer(self.logo(54), 62, 582)
        end = c.text(130, 598, shorten(symbol, "bold", 30, 180), "bold", 30, WHITE, "lm")
        if name:
            c.text(end + 10, 599, shorten(name, "regular", 27, 556 - end - 10), "regular", 27, MUTED, "lm")
        since = f"{fmt_span(data.age_s)} since call  ·  by {self.caller}"
        c.text(130, 630, shorten(since, "regular", 22, 426), "regular", 22, GREY, "lm")
        c.panel((60, 660, 560, 884), 16, INNER, (255, 255, 255, 18))
        c.emoji(80, 702, "\U0001F680", 32)
        end = c.text(134, 702, "CALL :", "bold", 30, SOFT, "lm")
        c.text(end + 12, 702, shorten(self.ticker, "bold", 30, 540 - end - 12), "bold", 30, GREEN, "lm")
        end = c.text(82, 752, "MC :", "regular", 30, SOFT, "lm")
        c.text(end + 12, 752, self.called, "bold", 30, GREEN, "lm")
        end = c.text(82, 798, "CA :", "regular", 30, SOFT, "lm")
        c.text(end + 12, 799, data.mint, "mono", fit("mono", 22, data.mint, 540 - end - 12), MUTED, "lm")
        self.now_x = c.text(82, 846, "Now :", "regular", 30, SOFT, "lm") + 12

        # Cadre du graphique : la place de la market cap actuelle est réservée à sa plus grande largeur
        c.panel((600, 56, 1168, 600), 22, PANEL, EDGE)
        c.layer(self.logo(44), 622, 78)
        c.text(1112, 104, "MC", "bold", 24, GREY, "lm")
        room = 1104 - self.mcap_w - 20
        end = c.text(680, 100, shorten(symbol, "bold", 28, room - 680), "bold", 28, WHITE, "lm")
        if name and room - end > 60:
            c.text(end + 10, 101, shorten(name, "regular", 26, room - end - 10), "regular", 26, MUTED, "lm")

        # En bas à gauche : qui a fait le call, et en combien de temps
        by = f"CALLED BY {self.caller.upper()}."
        c.layer(text_layer(by, face("marker", fit("marker", 50, by, 520, 24), by), WHITE, glow=3, angle=6), 34, 940)
        done = f"{fmt_x(data.milestone).upper()} IN {fmt_span(data.age_s).upper()}."
        c.layer(text_layer(done, font("marker", 56), WHITE, glow=3, underline=5, angle=6), 46, 1030)
        return c.img

    def _over(self) -> Image.Image:
        """Le dessus, sur calque transparent : ce qui ne bouge pas et passe devant le gain."""
        c = Canvas(Image.new("RGBA", (W, W), (0, 0, 0, 0)))

        # En bas à droite : la mascotte si un fichier est fourni, sinon le logo en grand
        picture = None
        if self.mascot and self.mascot.exists():
            try:
                picture = Image.open(self.mascot).convert("RGBA")
                picture.thumbnail((560 * S, 400 * S), Image.LANCZOS)
            except Exception:
                log.warning("Mascotte illisible : %s", self.mascot.name)
                picture = None
        if picture is not None:
            stamp(c.img, picture, W - picture.width, W - picture.height)
        else:
            ring = Image.new("RGBA", (330 * S, 330 * S), (0, 0, 0, 0))
            ImageDraw.Draw(ring).ellipse((48 * S, 48 * S, 282 * S, 282 * S), outline=GREEN, width=5 * S)
            c.layer(halo(ring, 10), 790, 770)
            c.layer(self.logo(216), 847, 827)
            moon = shorten(self.ticker.upper(), "marker", 40, 300)
            c.layer(text_layer(moon, face("marker", 40, moon), WHITE, glow=3, angle=-6), 770, 1056)
            c.layer(text_layer("TO THE MOON", font("marker", 36), WHITE, glow=3, angle=-6), 800, 1110)
            self.rocket = True
        return c.img

    def image(self, moment: Moment = FINAL) -> Image.Image:
        """L'image à cet instant, encore deux fois plus grande que l'image finale."""
        data = self.data
        multiple = self.multiple(moment)
        color = tint(multiple)
        current = fmt_mcap(data.call_mcap * multiple)
        c = Canvas(self.under.copy())

        # Graphique
        c.text(1104, 100, current, "black", 44, color, "rm")
        draw_chart(c, data, self.candles, (622, 150, 1058, 572), moment.progress)

        # Fiche du call : où en est le prix
        end = c.text(self.now_x, 846, current, "bold", 30, WHITE, "lm")
        way = "↑" if multiple >= 1 else "↓"
        c.text(end + 14, 846, f"{fmt_x(round(multiple, 2))}  {way}", "bold", 30, color, "lm")

        # Le gain, façon feutre, et sa flèche
        layer = text_layer(
            fmt_gain(multiple), font("marker", self.gain_size), color, glow=8, underline=9, angle=7, thick=2,
            frame=self.gain_frame, quick=moment != FINAL,
        )
        c.layer(layer, 592, 590 + (132 - self.gain_size) * 0.6)
        if moment.arrow > 0:
            arrow, back = self.arrow, (1 - min(moment.arrow, 1.0)) * 40
            if back:
                # Elle arrive en glissant dans son propre sens, de plus en plus nette
                arrow = arrow.copy()
                arrow.putalpha(arrow.getchannel("A").point(lambda v: round(v * moment.arrow)))
            c.layer(arrow, 1000 - back * 0.55, 606 + back * 0.83)

        if self.over is not None:
            c.layer(self.over, self.over_box[0] / S, self.over_box[1] / S)
        if self.rocket:
            c.emoji(1096, 1128, "\U0001F680", 38)
        return c.img

    def png(self) -> bytes:
        """L'image fixe, en PNG."""
        out = io.BytesIO()
        self.image().resize((SIZE, SIZE), Image.LANCZOS).convert("RGB").save(out, "PNG", optimize=True)
        return out.getvalue()


def render(data: CardData, mascot: Path | None = None) -> bytes:
    """L'image du call, en PNG."""
    return Scene(data, mascot).png()


def thumbnail(png: bytes) -> bytes:
    """
    La vignette d'une vidéo, tirée de son image fixe. Sans elle, Telegram montrerait la première
    image de la vidéo, celle où le graphique est encore arrêté au call.
    """
    picture = Image.open(io.BytesIO(png)).convert("RGB")
    picture.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.LANCZOS)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=85)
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
    """film : ce qui transforme une scène en vidéo (video.Film). None : image seulement."""

    def __init__(self, market: MarketData, mascot: Path | None = MASCOT, film=None):
        self.market = market
        self.mascot = mascot
        self.film = film

    async def _build(self, call: TrackedCall, milestone: float, multiple: float, now: float, video: bool):
        # Pas de graphique hors Solana : l'image garde une simple courbe du call à maintenant
        market = await self.market.fetch(call.mint, call.created_ts, now) if is_solana_mint(call.mint) else Market()
        data = card_data(call, milestone, multiple, now, market)
        scene = await asyncio.to_thread(Scene, data, self.mascot, self.film.moments if video else (FINAL,))
        return scene, Card(await asyncio.to_thread(scene.png))

    async def _shoot(self, scene: Scene, mint: str) -> bytes | None:
        """La vidéo de la scène, ou None : l'alerte part alors avec l'image fixe."""
        stop = threading.Event()
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.film.shoot, scene, stop), VIDEO_TIMEOUT_S)
        except asyncio.TimeoutError:
            log.warning("Video for the call on %s: took too long, alert sent with the still image", mint)
        except Exception as e:
            log.warning("Video for the call on %s failed (%s), alert sent with the still image", mint, e)
        finally:
            stop.set()  # la fabrication tourne à part : elle s'arrête d'elle-même en voyant ce signal
        return None

    async def build(
        self, call: TrackedCall, milestone: float, multiple: float, now: float, video: bool = False
    ) -> Card | None:
        """
        Ne lève jamais d'erreur : None si l'image n'a pas pu être faite, l'alerte part alors en texte.
        video : fabriquer aussi la vidéo. Si elle échoue, l'image fixe reste (Card.video vaut None).
        """
        video = video and self.film is not None
        try:
            scene, card = await asyncio.wait_for(self._build(call, milestone, multiple, now, video), BUILD_TIMEOUT_S)
        except asyncio.TimeoutError:
            log.warning("Image for the call on %s: took too long, alert sent without an image", call.mint)
            return None
        except Exception:
            log.exception("Image for the call on %s failed, alert sent without an image", call.mint)
            return None
        if video:
            card.video = await self._shoot(scene, call.mint)
            if card.video:
                card.thumbnail, card.duration_s = thumbnail(card.image), self.film.duration_s
        return card
