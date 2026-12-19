"""
Fiche du token d'un call : nom, market cap actuelle, liquidité, détenteurs, âge.

Jupiter d'abord (tokens Solana, y compris ceux encore sur la bonding curve), DexScreener
en secours (autres chaînes, ou token que Jupiter ne connaît pas encore). Ces informations
décorent le message : si rien ne répond à temps, le call part quand même, sans elles.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime

import aiohttp

log = logging.getLogger("tokens")

JUPITER_HOSTS = ("https://lite-api.jup.ag", "https://api.jup.ag")
DEXSCREENER = "https://api.dexscreener.com/latest/dex/tokens/"
# Nom DexScreener de la paire d'un token encore sur la bonding curve de pump.fun. Constaté le 17 décembre 2026 :
# un token pas encore migré n'a que cette paire ; une fois migré, il en a au moins une autre (pumpswap, raydium,
# meteora…). Sert à connaître le stade quand Jupiter ne répond pas.
PUMP_CURVE_DEX = "pumpfun"
TIMEOUT_S = 4.0


@dataclass
class TokenInfo:
    name: str = ""
    symbol: str = ""
    mcap_usd: float | None = None
    price_usd: float | None = None
    liquidity_usd: float | None = None
    holders: int | None = None
    created_ts: float | None = None
    launchpad: str = ""
    graduated: bool | None = None  # sorti de la bonding curve (None : inconnu ou sans objet)
    organic_score: float | None = None
    chain: str = "solana"
    url: str = ""  # page DexScreener, seul lien utilisable hors Solana


def is_solana_mint(mint: str) -> bool:
    return not mint.startswith("0x")


def _iso_ts(value) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def from_jupiter(token: dict) -> TokenInfo:
    launchpad = str(token.get("launchpad") or "")
    holders = _num(token.get("holderCount"))
    return TokenInfo(
        name=str(token.get("name") or ""),
        symbol=str(token.get("symbol") or ""),
        mcap_usd=_num(token.get("mcap")) or _num(token.get("fdv")),
        price_usd=_num(token.get("usdPrice")),
        liquidity_usd=_num(token.get("liquidity")),
        holders=int(holders) if holders is not None else None,
        created_ts=_iso_ts((token.get("firstPool") or {}).get("createdAt") or token.get("createdAt")),
        launchpad=launchpad,
        graduated=bool(token.get("graduatedAt") or token.get("graduatedPool")) if launchpad else None,
        organic_score=_num(token.get("organicScore")),
    )


def from_dexscreener(pairs: list[dict]) -> TokenInfo | None:
    pairs = [p for p in pairs or [] if isinstance(p, dict)]
    if not pairs:
        return None
    # La paire la plus liquide fait référence
    pair = max(pairs, key=lambda p: _num((p.get("liquidity") or {}).get("usd")) or 0.0)
    base = pair.get("baseToken") or {}
    # Stade d'un token pump.fun (il a une paire « pumpfun ») : migré s'il a aussi une paire ailleurs. Autre
    # token : inconnu (on ne sait pas lire la bonding curve des autres launchpads ici).
    dexes = {str(p.get("dexId") or "") for p in pairs}
    graduated = bool(dexes - {PUMP_CURVE_DEX}) if PUMP_CURVE_DEX in dexes else None
    created = _num(pair.get("pairCreatedAt"))
    return TokenInfo(
        name=str(base.get("name") or ""),
        symbol=str(base.get("symbol") or ""),
        mcap_usd=_num(pair.get("marketCap")) or _num(pair.get("fdv")),
        price_usd=_num(pair.get("priceUsd")),
        liquidity_usd=_num((pair.get("liquidity") or {}).get("usd")),
        created_ts=created / 1000.0 if created else None,
        chain=str(pair.get("chainId") or ""),
        url=str(pair.get("url") or ""),
        graduated=graduated,
    )


class TokenLookup:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session

    async def _get_json(self, url: str, params: dict | None = None):
        async with self.session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as resp:
            if resp.status != 200:
                return None
            return await resp.json(content_type=None)

    async def _jupiter(self, mint: str) -> TokenInfo | None:
        for host in JUPITER_HOSTS:
            try:
                data = await self._get_json(f"{host}/tokens/v2/search", {"query": mint})
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                continue
            for token in data or []:
                if isinstance(token, dict) and token.get("id") == mint:
                    return from_jupiter(token)
            if data is not None:
                return None  # Jupiter a répondu et ne connaît pas ce token : inutile d'insister
        return None

    async def _dexscreener(self, mint: str) -> TokenInfo | None:
        try:
            data = await self._get_json(DEXSCREENER + mint)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None
        return from_dexscreener((data or {}).get("pairs") or [])

    async def lookup(self, mint: str) -> TokenInfo | None:
        """Ne lève jamais d'erreur : None si aucune source ne connaît le token."""
        info = await self._jupiter(mint) if is_solana_mint(mint) else None
        if info is None:
            info = await self._dexscreener(mint)
        if info is None:
            log.info("No token info found for %s", mint)
        return info
