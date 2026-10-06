"""
Ce qu'il faut pour dessiner l'image d'un call : le nom du token, son logo et ses bougies
depuis le call.

Tout vient de GeckoTerminal (sans clé, bougies depuis la création du pool), le logo de
DexScreener en secours. GeckoTerminal bloque au-delà de 6 requêtes environ en 10 secondes :
les requêtes sont donc espacées. Rien ici ne touche pump.fun.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import NamedTuple

import aiohttp

log = logging.getLogger("market")

GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"
DEXSCREENER = "https://api.dexscreener.com/tokens/v1/solana/"
TIMEOUT_S = 8.0
PAUSE_S = 2.5  # écart entre deux requêtes à GeckoTerminal
MAX_LOGO_BYTES = 5_000_000
MAX_CANDLES = 80
# Part du graphique laissée à ce qui précède le call
BEFORE_CALL = 0.3
# Durée d'une bougie en secondes -> période et regroupement chez GeckoTerminal
FRAMES = [
    (60, "minute", 1), (300, "minute", 5), (900, "minute", 15),
    (3600, "hour", 1), (14400, "hour", 4), (86400, "day", 1),
]


class Candle(NamedTuple):
    ts: float
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Pool:
    address: str
    created_ts: float
    reserve_usd: float


@dataclass
class Market:
    name: str = ""
    symbol: str = ""
    logo: bytes | None = None
    candles: list[Candle] = field(default_factory=list)  # de la plus ancienne à la plus récente, en dollars
    candle_s: int = 60


def pick_frame(span_s: float) -> tuple[int, str, int]:
    """La bougie la plus fine qui couvre span_s sans dépasser MAX_CANDLES bougies."""
    for frame in FRAMES:
        if span_s / frame[0] <= MAX_CANDLES:
            return frame
    return FRAMES[-1]


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _iso_ts(value) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def parse_candles(data) -> list[Candle]:
    """Bougies d'une réponse GeckoTerminal, remises dans l'ordre du temps."""
    rows = (((data or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") if isinstance(data, dict) else None
    candles = []
    for row in rows or []:
        if not isinstance(row, list) or len(row) < 5:
            continue
        values = [_num(v) for v in row[:5]]
        if any(v is None or v <= 0 for v in values):
            continue
        candles.append(Candle(*values))
    return sorted(candles)


def parse_token(data) -> tuple[str, str, str, list[Pool]]:
    """Nom, symbole, adresse du logo et pools (du plus liquide au moins liquide) d'une fiche GeckoTerminal."""
    if not isinstance(data, dict):
        return "", "", "", []
    attributes = (data.get("data") or {}).get("attributes") or {}
    image = str(attributes.get("image_url") or "")
    if not image.startswith("https://") or "missing" in image:
        image = ""
    pools = []
    for item in data.get("included") or []:
        if not isinstance(item, dict) or item.get("type") != "pool":
            continue
        pool = item.get("attributes") or {}
        if pool.get("address"):
            pools.append(
                Pool(str(pool["address"]), _iso_ts(pool.get("pool_created_at")), _num(pool.get("reserve_in_usd")) or 0.0)
            )
    pools.sort(key=lambda p: p.reserve_usd, reverse=True)
    return str(attributes.get("name") or ""), str(attributes.get("symbol") or ""), image, pools


class MarketData:
    def __init__(self, session: aiohttp.ClientSession, pause_s: float = PAUSE_S):
        self.session = session
        self.pause_s = pause_s
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def _get(self, url: str, params: dict | None = None, raw: bool = False):
        """None si la source ne répond pas : l'image se passera de ce qui manque."""
        try:
            async with self.session.get(
                url, params=params, headers={"Accept": "*/*" if raw else "application/json"},
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_S),
            ) as resp:
                if resp.status != 200:
                    log.info("%s : HTTP %d", url.split("?")[0], resp.status)
                    return None
                if raw:
                    body = b""
                    async for chunk in resp.content.iter_chunked(65536):
                        body += chunk
                        if len(body) > MAX_LOGO_BYTES:
                            return None
                    return body
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def _gecko(self, path: str, params: dict | None = None):
        async with self._lock:
            wait = self._last + self.pause_s - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await self._get(GECKO + path, params)
            finally:
                self._last = time.monotonic()

    async def _candles(self, pool: Pool, mint: str, frame: tuple[int, str, int], before: float, limit: int):
        _, period, aggregate = frame
        data = await self._gecko(
            f"/pools/{pool.address}/ohlcv/{period}",
            {"aggregate": aggregate, "limit": limit, "before_timestamp": int(before), "currency": "usd", "token": mint},
        )
        return parse_candles(data)

    async def _logo(self, image: str, mint: str) -> bytes | None:
        if not image:
            pairs = await self._get(DEXSCREENER + mint)
            for pair in pairs if isinstance(pairs, list) else []:
                image = str(((pair or {}).get("info") or {}).get("imageUrl") or "")
                if image.startswith("https://"):
                    break
            else:
                return None
        if not image.startswith("https://"):
            return None  # une adresse fournie par une source externe : jamais autre chose que du https
        return await self._get(image, raw=True)

    async def fetch(self, mint: str, call_ts: float, now: float) -> Market:
        """Ne lève jamais d'erreur : ce qui n'a pas pu être lu reste vide."""
        market = Market()
        name, symbol, image, pools = parse_token(await self._gecko(f"/tokens/{mint}", {"include": "top_pools"}))
        market.name, market.symbol = name, symbol
        market.logo = await self._logo(image, mint)
        if not pools:
            return market

        span = max(now - call_ts, 60.0) / (1 - BEFORE_CALL)
        frame = pick_frame(span)
        market.candle_s = frame[0]
        start = now - span
        limit = min(int(span / frame[0]) + 2, MAX_CANDLES + 2)
        candles = await self._candles(pools[0], mint, frame, now, limit)
        first = candles[0].ts if candles else now
        # Token migré depuis le call : le début de l'histoire est dans le pool d'avant
        older = [p for p in pools[1:] if p.created_ts and p.created_ts < pools[0].created_ts]
        if older and first > max(start, call_ts) + frame[0]:
            earlier = await self._candles(min(older, key=lambda p: p.created_ts), mint, frame, first, limit)
            candles = [c for c in earlier if c.ts < first] + candles
        market.candles = [c for c in candles if c.ts >= start - frame[0]][-(MAX_CANDLES + 2):]
        return market
