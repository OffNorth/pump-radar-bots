"""
Ce que le bot lit sur pump.fun : le flux des nouveaux calls (« callouts ») de tout le site,
le classement des callers les mieux récompensés, et les statistiques d'un caller.

L'API est celle qu'utilise le site : publique, sans clé, non documentée. Elle est protégée
par Cloudflare : trop de requêtes rapprochées valent un blocage de plusieurs minutes
(HTTP 429, « Retry-After: 600 »). Toutes les requêtes passent donc par un seul point, qui
impose un écart minimal entre deux d'entre elles.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime

import aiohttp

BASE = "https://frontend-api-v3.pump.fun"
HEADERS = {"accept": "application/json", "origin": "https://pump.fun"}
FEED_PAGE_SIZE = 50  # maximum accepté par l'API


class ApiError(Exception):
    """Réponse inutilisable : panne, format inattendu, réseau coupé."""


class RateLimited(ApiError):
    def __init__(self, retry_after: float):
        super().__init__(f"too many requests, retry possible in {retry_after:.0f} s")
        self.retry_after = retry_after


@dataclass(frozen=True)
class Callout:
    id: str
    wallet: str  # wallet de l'auteur
    mint: str
    created_ts: float  # secondes depuis 1970
    thesis: str
    mcap_usd: float | None  # market cap au moment du call
    price_usd: float | None  # prix au moment du call
    media_url: str | None
    user_id: str = ""  # identifiant pump.fun de l'auteur
    user_name: str = ""
    symbol: str = ""
    coin_name: str = ""
    position_usd: float | None = None  # ce que l'auteur a mis sur le token


@dataclass(frozen=True)
class Caller:
    """Une ligne du classement des callers (récompenses de calls versées par pump.fun)."""

    user_id: str
    name: str
    wallet: str
    rank: int
    paid_usd: float
    wallets: tuple[str, ...] = ()


@dataclass(frozen=True)
class CallerStats:
    """Réussite des calls d'un caller sur une période, calculée par pump.fun sur le plus haut atteint."""

    calls: int  # calls dont le multiple est mesuré
    x2_pct: float  # part de ces calls montés à x2 ou plus
    median_multiple: float
    average_multiple: float


def _positive(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _iso_ts(value) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_feed_item(raw: dict) -> Callout | None:
    """Une carte du flux des nouveaux calls. None s'il manque l'essentiel."""
    if not isinstance(raw, dict):
        return None
    position = raw.get("position") or {}
    callout = position.get("callout") or {}
    callout_id, mint = callout.get("calloutId"), raw.get("coinMint")
    created = _iso_ts(callout.get("calloutTimestamp"))
    if not callout_id or not mint or created is None:
        return None
    return Callout(
        id=str(callout_id),
        wallet=str(position.get("walletAddress") or ""),
        mint=str(mint),
        created_ts=created,
        thesis=str(callout.get("thesis") or "").strip(),
        mcap_usd=_positive(callout.get("calledOutAtMcap")),
        price_usd=_positive(callout.get("calloutPrice")),
        media_url=callout.get("mediaUrl") or None,
        user_id=str(position.get("userId") or ""),
        user_name=str(position.get("userName") or ""),
        symbol=str(raw.get("symbol") or ""),
        coin_name=str(raw.get("coinName") or ""),
        position_usd=_positive(position.get("costBasisUsd")),
    )


def parse_caller(raw: dict) -> Caller | None:
    if not isinstance(raw, dict):
        return None
    wallet = raw.get("walletAddress") or ""
    user_id = raw.get("userId") or wallet
    if not wallet or not user_id:
        return None  # compte sans wallet Solana : rien à suivre
    return Caller(
        user_id=str(user_id),
        name=str(raw.get("username") or "").strip() or wallet[:4] + "…" + wallet[-4:],
        wallet=str(wallet),
        rank=int(_number(raw.get("rank"))),
        paid_usd=_number(raw.get("totalPaidUsdc")),
        wallets=tuple(str(w) for w in raw.get("wallets") or [] if w),
    )


def parse_stats(raw: dict, window: str) -> CallerStats | None:
    """Les statistiques d'une période (daily, weekly, monthly). None si pump.fun ne les fournit pas."""
    data = (raw or {}).get(window) if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        return None
    return CallerStats(
        calls=int(_number(data.get("calloutsWithMultiple"))),
        x2_pct=_number(data.get("twoXPercent")),
        median_multiple=_number(data.get("medianMultiple")),
        average_multiple=_number(data.get("averageMultiple")),
    )


class PumpFun:
    def __init__(self, session: aiohttp.ClientSession, min_gap_s: float):
        self.session = session
        self.min_gap_s = min_gap_s
        self.requests = 0
        # Heure de pump.fun moins heure de ce PC, en secondes : les calls sont datés par le site,
        # et une horloge de PC en retard de quelques secondes fausserait leur âge
        self.clock_offset = 0.0
        # Sujet du canal direct (live.py), tel que le flux le donne à chaque relevé. Vide avant le premier relevé.
        self.live_subject = ""
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    def note_server_time(self, date_header: str, local_now: float):
        """Recale l'écart d'horloge sur l'en-tête Date d'une réponse du site."""
        try:
            server = parsedate_to_datetime(date_header).timestamp()
        except (TypeError, ValueError):
            return
        # L'en-tête est tronqué à la seconde : l'heure réelle est en moyenne une demi-seconde plus tard
        self.clock_offset = server + 0.5 - local_now

    async def _get(self, path: str, params: dict | None = None):
        async with self._lock:
            wait = self._next_at - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_at = time.monotonic() + self.min_gap_s
            self.requests += 1
            try:
                async with self.session.get(
                    BASE + path, params=params, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=12)
                ) as resp:
                    status = resp.status
                    retry_after = resp.headers.get("Retry-After", "")
                    self.note_server_time(resp.headers.get("Date", ""), time.time())
                    text = await resp.text()
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise ApiError(f"pump.fun unreachable ({type(e).__name__})") from None

        if status == 429:
            try:
                delay = float(retry_after)
            except ValueError:
                delay = 600.0
            raise RateLimited(delay)
        if status != 200:
            raise ApiError(f"pump.fun answered HTTP {status} on {path.split('/')[1]}")
        try:
            return json.loads(text)
        except ValueError:
            raise ApiError("unreadable pump.fun response (the format may have changed)") from None

    async def feed_new(self, page_token: str = "", min_position_usd: float = 0.0) -> tuple[list[Callout], str]:
        """
        Une page du flux des nouveaux calls Solana de tout le site, du plus récent au plus
        ancien. Renvoie les calls et le jeton de la page suivante (vide : plus rien).
        """
        params = {"pageSize": str(FEED_PAGE_SIZE), "chain": "solana"}
        if page_token:
            params["pageToken"] = page_token
        if min_position_usd > 0:
            params["minCostBasisUsd"] = f"{min_position_usd:g}"
        data = await self._get("/home-feed/new", params)
        items = data.get("coins") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ApiError("unreadable call feed (the format may have changed)")
        if not page_token:
            self.live_subject = str(data.get("liveSubject") or "")
        callouts = [c for c in (parse_feed_item(item) for item in items) if c]
        return callouts, str(data.get("nextPageToken") or "")

    async def top_callers(self, limit: int) -> list[Caller]:
        """Les callers les mieux récompensés par pump.fun sur 7 jours, du premier au dernier."""
        data = await self._get("/payouts/leaderboard", {"period": "1w", "pageSize": str(limit)})
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ApiError("unreadable caller ranking (the format may have changed)")
        return [c for c in (parse_caller(entry) for entry in entries) if c][:limit]

    async def caller_stats(self, wallet: str, window: str) -> CallerStats | None:
        return parse_stats(await self._get(f"/users/{wallet}/callout-stats"), window)

    async def caller_stats_windows(self, wallet: str, windows: tuple[str, ...]) -> dict[str, CallerStats | None]:
        """Les statistiques de plusieurs périodes d'un caller en UNE requête (pump.fun les renvoie toutes ensemble)."""
        raw = await self._get(f"/users/{wallet}/callout-stats")
        return {window: parse_stats(raw, window) for window in windows}
