"""
Copie d'une partie des calls vers un salon Discord, par un webhook.

Sert de vitrine : un call sur N des callers choisis ([discord] dans config.toml) est recopié
dans un salon du serveur Discord, sous le nom réglé dans config.toml. Le message ne nomme pas
le caller. Rien d'autre ne part sur Discord (ni les alertes de paliers, ni la liste des callers).

L'adresse du webhook contient son secret : elle ne doit jamais apparaître dans un journal.
Les erreurs sont donc décrites par leur nature, jamais par l'adresse ni l'exception brute.
"""

from __future__ import annotations

import asyncio
import logging
import re

import aiohttp

from .config import Discord as DiscordConfig
from .config import Link
from .pumpfun import Callout
from .tokens import TokenInfo

log = logging.getLogger("discord")

# Temps laissé à Discord pour répondre, en secondes. Court exprès : la copie Discord passe après
# l'envoi Telegram du même call, mais avant celui du call suivant ; elle ne doit pas le retarder.
TIMEOUT_S = 4.0
# Discord refuse un message de plus de 2000 caractères
MAX_CHARS = 2000
# Drapeau « sans aperçu de lien » : sans lui, chaque lien du message ajoute une grande vignette
SUPPRESS_EMBEDS = 4
# Caractères que Discord lit comme de la mise en forme (gras, italique, lien…)
MARKDOWN_RE = re.compile(r"([\\*_~`|>\[\]()#])")


class DiscordError(Exception):
    """Message non publié sur Discord. permanent = réessayer ne servira à rien sans corriger un réglage."""

    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


def plain(text: str) -> str:
    """Neutralise la mise en forme Discord dans un texte venu d'ailleurs (nom d'un token)."""
    return MARKDOWN_RE.sub(r"\\\1", text)


def fmt_usd(value: float) -> str:
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}k"
    return f"${value:.0f}"


def format_discord_call(callout: Callout, token: TokenInfo | None, links: list[Link], footer: str = "") -> str:
    """
    Le message Discord d'un call : le token, son adresse, sa market cap au call et les liens.
    Le caller n'est pas nommé, et la thèse du call n'est pas reprise (elle est écrite par lui).
    Peu de mots, pour être lu aussi bien par les francophones que par les anglophones du serveur.
    footer : dernière ligne libre ([discord] footer), par exemple le lien du bot Telegram.
    """
    symbol = (token.symbol if token else "") or callout.symbol
    name = (token.name if token else "") or callout.coin_name
    title = f"**${plain(symbol)}**" if symbol else ""
    if name and name != symbol:
        title = f"{title} ({plain(name)})" if title else f"**{plain(name)}**"
    lines = [f"🚨 {title}" if title else "🚨"]
    lines.append(f"`{callout.mint}`")
    if callout.mcap_usd:
        lines.append(f"🎯 Market cap : **{fmt_usd(callout.mcap_usd)}**")
    # Lien entre chevrons : Discord n'en fait pas d'aperçu
    row = " · ".join(f"[{plain(link.label)}](<{link.url.replace('{mint}', callout.mint)}>)" for link in links)
    if row:
        lines.append(row)
    if footer:
        lines += ["", footer]
    return "\n".join(lines)[:MAX_CHARS]


def explain(status: int) -> str:
    """Traduit une erreur de Discord en quelque chose qu'on peut corriger."""
    if status in (401, 403, 404):
        return "webhook refusé ou supprimé : vérifie DISCORD_WEBHOOK_URL dans .env"
    return f"Discord a refusé le message (HTTP {status})"


class Discord:
    """Publie dans un salon Discord par son webhook, sous le nom et l'image choisis."""

    def __init__(self, session: aiohttp.ClientSession, webhook_url: str, username: str, avatar_url: str = ""):
        self.session = session
        self.webhook_url = webhook_url
        self.username = username
        self.avatar_url = avatar_url

    async def send(self, text: str) -> None:
        payload = {
            "content": text,
            "username": self.username,
            # Aucune mention : un nom de token « @everyone » ne doit prévenir personne
            "allowed_mentions": {"parse": []},
            "flags": SUPPRESS_EMBEDS,
        }
        if self.avatar_url:
            payload["avatar_url"] = self.avatar_url
        try:
            async with self.session.post(
                self.webhook_url, json=payload, timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)
            ) as resp:
                status = resp.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise DiscordError(f"Discord injoignable ({type(e).__name__})") from None
        if status in (200, 204):
            return
        if status == 429:
            raise DiscordError("Discord limite les envois")
        if status >= 500:
            raise DiscordError(f"Discord en panne (HTTP {status})")
        raise DiscordError(explain(status), permanent=True)


class Mirror:
    """
    Décide quels calls relayés sur Telegram sont recopiés sur Discord, et les y publie.

    Un call sur `every` de chaque caller choisi : le 1er, puis le (every + 1)e, etc. Le compte est
    tenu par caller dans la mémoire du bot (table meta), pour qu'un redémarrage ne le remette pas à zéro.
    """

    def __init__(self, cfg: DiscordConfig, sender, store, links: list[Link]):
        self.cfg = cfg
        self.sender = sender
        self.store = store
        self.links = links
        self.wanted = {name.casefold() for name in cfg.callers}
        self.sent = 0

    def follows(self, caller: str, callout: Callout) -> bool:
        """Le caller est-il de ceux qu'on recopie ? Reconnu par son nom pump.fun ou par son wallet."""
        return caller.casefold() in self.wanted or callout.wallet.casefold() in self.wanted

    def turn(self, callout: Callout) -> bool:
        """Compte ce call du caller et dit si c'est son tour d'être recopié."""
        key = f"discord_count:{callout.user_id or callout.wallet}"
        count = int(self.store.get(key) or 0)
        self.store.set(key, count + 1)
        return count % self.cfg.every == 0

    async def offer(self, callout: Callout, caller: str, token: TokenInfo | None) -> bool:
        """
        Propose un call qui vient de partir sur Telegram. Renvoie True s'il a été recopié sur Discord.
        Lève DiscordError si Discord l'a refusé : le call compte quand même, il n'est pas retenté
        (le salon est une vitrine, un call manqué n'est pas rattrapé).
        """
        if not self.follows(caller, callout) or not self.turn(callout):
            return False
        await self.sender.send(format_discord_call(callout, token, self.links, self.cfg.footer))
        self.sent += 1
        log.info("Call sur %s recopié sur Discord (1 call sur %d de %s)", callout.mint, self.cfg.every, caller)
        return True
