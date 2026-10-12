"""
Prix actuels des tokens suivis, pour savoir quand un call atteint x2, x5, x10, x20.

DexScreener d'abord : 30 tokens par requête, sans clé, réponses rafraîchies toutes les
30 secondes. Jupiter en secours pour les tokens que DexScreener ne connaît pas. Aucune de
ces requêtes ne touche pump.fun, dont le débit est réservé à la détection des calls.

Une source peut donner un prix faux : le 4 octobre 2026, un seul relevé a donné 1 697 $ pour un
token qui en valait 0,0008 (alerte ×20 partie à tort). D'où quotes() : le prix d'un token selon
chaque source, pour que le bot les compare avant d'annoncer un palier ([alerts] confirm_ratio).
"""

from __future__ import annotations

import asyncio
import logging
from typing import NamedTuple

import aiohttp

log = logging.getLogger("prices")

DEXSCREENER = "https://api.dexscreener.com/tokens/v1/solana/"
DEXSCREENER_BATCH = 30
JUPITER = "https://lite-api.jup.ag/price/v3"
JUPITER_BATCH = 50
TIMEOUT_S = 8.0


class Quote(NamedTuple):
    """Le prix d'un token selon une source."""

    source: str  # « DexScreener » ou « Jupiter » : écrit dans le journal quand les deux ne sont pas d'accord
    usd: float


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def prices_from_pairs(pairs: list) -> dict[str, float]:
    """Prix par token, pris sur sa paire la plus liquide."""
    best: dict[str, tuple[float, float]] = {}
    for pair in pairs or []:
        if not isinstance(pair, dict):
            continue
        mint = (pair.get("baseToken") or {}).get("address")
        price = _num(pair.get("priceUsd"))
        if not mint or price is None:
            continue
        liquidity = _num((pair.get("liquidity") or {}).get("usd")) or 0.0
        if mint not in best or liquidity > best[mint][0]:
            best[mint] = (liquidity, price)
    return {mint: price for mint, (_, price) in best.items()}


class Prices:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    async def _get_json(self, url: str, params: dict | None = None):
        try:
            async with self.session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as resp:
                if resp.status != 200:
                    return None
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def _dexscreener(self, mints: list[str]) -> dict[str, float]:
        prices: dict[str, float] = {}
        for i in range(0, len(mints), DEXSCREENER_BATCH):
            data = await self._get_json(DEXSCREENER + ",".join(mints[i:i + DEXSCREENER_BATCH]))
            if isinstance(data, list):
                prices.update(prices_from_pairs(data))
        return prices

    async def _jupiter(self, mints: list[str]) -> dict[str, float]:
        prices: dict[str, float] = {}
        for i in range(0, len(mints), JUPITER_BATCH):
            data = await self._get_json(JUPITER, {"ids": ",".join(mints[i:i + JUPITER_BATCH])})
            for mint, info in (data or {}).items() if isinstance(data, dict) else []:
                price = _num((info or {}).get("usdPrice")) if isinstance(info, dict) else None
                if price is not None:
                    prices[mint] = price
        return prices

    async def usd(self, mints: list[str]) -> dict[str, float]:
        """Prix en dollars par token. Un token absent n'a pas de prix connu : ne lève jamais d'erreur."""
        mints = list(dict.fromkeys(mints))
        prices = await self._dexscreener(mints)
        missing = [m for m in mints if m not in prices]
        if missing:
            prices.update(await self._jupiter(missing))
        return prices

    async def quotes(self, mint: str) -> list[Quote]:
        """
        Le prix d'UN token selon chaque source, demandé aux deux en même temps : DexScreener (la source
        habituelle) en premier, puis Jupiter. Une source qui ne connaît pas le token ou ne répond pas est
        absente de la liste : ne lève jamais d'erreur. Sert de second avis avant d'annoncer un palier.
        """
        dexscreener, jupiter = await asyncio.gather(self._dexscreener([mint]), self._jupiter([mint]))
        found = (("DexScreener", dexscreener), ("Jupiter", jupiter))
        return [Quote(source, prices[mint]) for source, prices in found if mint in prices]
