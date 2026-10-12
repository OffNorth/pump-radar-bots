"""
Le canal direct de pump.fun : le site y POUSSE la tête du flux des nouveaux calls, sans qu'on la demande.

Le flux habituel (pumpfun.py) se relève : une requête, au mieux toutes les 7,5 s (au-delà pump.fun bloque,
CLAUDE.md §6). Ici rien n'est demandé : le bot reste connecté et reçoit les 25 calls les plus récents du site.

LE RYTHME DE CE CANAL N'EST PAS CONSTANT, et c'est pump.fun qui le règle. Mesuré le 10 octobre 2026 :
- vers 22 h 46 UTC, un message toutes les 2 secondes : un call y paraissait 1,1 s après sa publication (médiane
  sur 36 calls, 90 % sous 1,75 s). C'est le régime « rapide », le seul utile ;
- une heure plus tard, un message toutes les 15 secondes exactement, et par moments plus rien pendant des
  minutes. À ce rythme le canal est PLUS LENT que le relevé habituel (un call attend 7,5 s en moyenne).
Le bot ne s'y fie donc que tant qu'il est rapide (`fast()`), et retombe sinon de lui-même sur le relevé habituel.

Ce qu'un message donne pour chaque call : son identifiant, son token, son heure, la mise de l'auteur. Il ne donne
PAS l'auteur : c'est holders.py qui dit si un caller suivi détient le token, et le bot relève alors le flux tout
de suite (bot.py) au lieu d'attendre son tour. Ce canal ne publie donc rien par lui-même : il dit seulement QUAND
relever.

Accès : c'est le canal qu'utilise le site pour ses visiteurs, sans compte. Les réglages de connexion (adresse du
serveur, identifiants communs à tous les visiteurs) sont lus dans la page d'accueil du site à chaque démarrage :
rien n'est écrit dans le dépôt ni dans .env, et ils ne paraissent jamais dans un journal. L'accès n'est pas
officiel : le code du site annonce un passage à un accès par compte. Ce jour-là, ou à la moindre panne, le bot
retombe de lui-même sur le relevé habituel.

Le protocole est NATS, en clair dans un WebSocket : des lignes de texte (INFO, PING, MSG…) finies par CR LF, et
après une ligne MSG le nombre d'octets annoncé.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger("live")

SITE_URL = "https://pump.fun/"
ORIGIN = "https://pump.fun"
# Sujet où le site pousse la tête du flux des calls Solana. Le flux le redonne à chaque relevé (« liveSubject ») :
# s'il change un jour, le bot suit (PumpFun.live_subject) ; cette valeur ne sert qu'avant le premier relevé.
DEFAULT_SUBJECT = "homeFeedNew.head.solana.prod"
# Un sujet est recopié dans une ligne du protocole : rien d'autre que ces caractères n'y est admis
SUBJECT_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")
# Sans rien recevoir pendant ce délai (secondes), la connexion est tenue pour morte et refaite. Le site annonce
# un signe de vie toutes les 30 s ; en pratique le canal reste parfois muet plus longtemps (voir plus haut).
STALE_S = 45.0
# Régime rapide, le seul où le bot se fie au canal. Trois conditions, toutes mesurées sur les messages reçus :
# - le dernier message a moins de QUIET_S secondes (en régime rapide ils se suivent à 2 s ; écart maximal vu : 4,3 s) ;
# - les FAST_MESSAGES derniers messages n'annonçaient que des calls publiés depuis moins de FRESH_S secondes
#   (en régime lent un message annonce d'un coup des calls vieux de 0 à 15 s).
QUIET_S = 6.0
FRESH_S = 5.0
FAST_MESSAGES = 3
# Identifiants de calls gardés en mémoire pour savoir lesquels sont nouveaux d'un message à l'autre
SEEN_MAX = 2000
# Temps accordé à la connexion et à la page du site, en secondes
CONNECT_TIMEOUT_S = 15.0
# La page du site n'est pas relue plus souvent que ça (secondes), même si la connexion échoue en boucle
ACCESS_EVERY_S = 600.0
# Attente avant de se reconnecter : 2 s, puis le double à chaque échec, 5 minutes au plus
RETRY_MIN_S = 2.0
RETRY_MAX_S = 300.0
# Garde-fous de lecture : une ligne ou un message plus gros que ça n'est pas du NATS attendu
MAX_LINE = 16_384
MAX_PAYLOAD = 2_000_000


class LiveError(Exception):
    """Le canal direct est inutilisable pour l'instant. Le message dit pourquoi, sans adresse ni identifiant."""


@dataclass(frozen=True)
class Access:
    """Réglages de connexion lus sur le site. Les identifiants ne s'affichent jamais (repr=False)."""

    server: str
    user: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    token: str = field(default="", repr=False)


@dataclass(frozen=True)
class HeadRow:
    """Un call vu dans la tête du flux. L'auteur n'y est pas."""

    id: str
    mint: str
    created_ts: float  # heure de pump.fun, secondes depuis 1970
    cost_usd: float | None = None  # mise de l'auteur sur le token
    flagged: bool = False  # masqué par la modération du site


def parse_access(html: str) -> Access:
    """
    Les réglages du serveur « CORE » dans la page d'accueil du site. La page les porte dans un bloc de données
    où les guillemets sont précédés d'une barre oblique ; on accepte aussi la forme simple.
    """
    match = re.search(r'(\\?)"CORE\\?"\s*:\s*(\{[^{}]*\})', html)
    if not match:
        raise LiveError("the live channel settings are not on the site's page any more (the site may have changed)")
    text = match.group(2)
    try:
        if match.group(1):
            # Forme de la page : le bloc est lui-même un texte entre guillemets, à déplier d'abord
            text = json.loads(f'"{text}"')
        raw = json.loads(text)
    except ValueError:
        raise LiveError("unreadable live channel settings (the site may have changed)") from None
    server = str(raw.get("servers") or "") if isinstance(raw, dict) else ""
    parts = urlsplit(server)
    # On ne se connecte qu'à pump.fun, quoi que dise la page
    if parts.scheme != "wss" or not (parts.hostname or "").endswith(".pump.fun"):
        raise LiveError("the live channel settings point to an unexpected server (the site may have changed)")
    return Access(
        server=server, user=str(raw.get("user") or ""), password=str(raw.get("pass") or ""),
        token=str(raw.get("token") or ""),
    )


def connect_line(access: Access) -> bytes:
    """La ligne CONNECT, la même que celle du site (à part le nom du programme)."""
    options = {
        "verbose": False, "pedantic": False, "tls_required": False, "name": "", "lang": "python",
        "version": "1", "protocol": 1, "headers": True, "no_responders": True,
    }
    if access.token:
        options["auth_token"] = access.token
    if access.user:
        options["user"] = access.user
    if access.password:
        options["pass"] = access.password
    return b"CONNECT " + json.dumps(options).encode() + b"\r\n"


class Wire:
    """Découpe les octets reçus du serveur en événements : ("info", réglages), ("ping",), ("pong",), ("err", texte), ("msg", sujet, contenu)."""

    def __init__(self):
        self.buffer = bytearray()
        self.awaiting: tuple[str, int, int] | None = None  # message annoncé : (sujet, taille totale, taille des en-têtes)

    def feed(self, data: bytes) -> list[tuple]:
        self.buffer += data
        events: list[tuple] = []
        while True:
            if self.awaiting is not None:
                subject, size, header = self.awaiting
                if len(self.buffer) < size + 2:
                    break
                events.append(("msg", subject, bytes(self.buffer[header:size])))
                del self.buffer[:size + 2]
                self.awaiting = None
                continue
            end = self.buffer.find(b"\r\n")
            if end < 0:
                if len(self.buffer) > MAX_LINE:
                    raise LiveError("unreadable live channel data")
                break
            line = self.buffer[:end].decode("utf-8", "replace")
            del self.buffer[:end + 2]
            event = self._line(line)
            if event:
                events.append(event)
        return events

    def _line(self, line: str) -> tuple | None:
        word, _, rest = line.partition(" ")
        word = word.upper()
        if word in ("MSG", "HMSG"):
            # MSG sujet sid [réponse] taille ; HMSG sujet sid [réponse] taille_en-têtes taille_totale
            parts = rest.split()
            try:
                size = int(parts[-1])
                header = int(parts[-2]) if word == "HMSG" else 0
                subject = parts[0]
            except (IndexError, ValueError):
                raise LiveError("unreadable live channel data") from None
            if not 0 <= header <= size <= MAX_PAYLOAD:
                raise LiveError("unreadable live channel data")
            self.awaiting = (subject, size, header)
            return None
        if word == "PING":
            return ("ping",)
        if word == "PONG":
            return ("pong",)
        if word == "-ERR":
            return ("err", rest.strip().strip("'"))
        if word == "INFO":
            try:
                return ("info", json.loads(rest))
            except ValueError:
                return ("info", {})
        return None  # +OK et le reste : rien à en faire


def parse_head(payload: bytes) -> tuple[float, list[HeadRow]] | None:
    """
    Un message du canal : l'heure du site à l'envoi et les calls de la tête du flux, du plus récent au plus
    ancien. None pour tout autre message (signe de vie, format inconnu).
    """
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("kind") != "head" or not isinstance(data.get("head"), list):
        return None
    rows = []
    for item in data["head"]:
        if not isinstance(item, dict):
            continue
        callout_id, mint = item.get("calloutId"), item.get("coinMint")
        # « token » = heure de création en microsecondes, deux-points, identifiant du call
        stamp = str(item.get("token") or "").partition(":")[0]
        if not callout_id or not mint or not stamp.isdigit():
            continue
        cost = item.get("costBasisUsd")
        rows.append(HeadRow(
            id=str(callout_id), mint=str(mint), created_ts=int(stamp) / 1_000_000,
            cost_usd=float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
            flagged=bool(item.get("flagged")),
        ))
    as_of = data.get("asOf")
    return (as_of / 1000 if isinstance(as_of, (int, float)) and not isinstance(as_of, bool) else 0.0), rows


class LiveFeed:
    """
    Reste connecté au canal direct et remet chaque tête de flux à `on_head(heure_du_site, calls)`.
    Ne lève jamais : une panne est notée dans le journal et la connexion est retentée. `fast()` dit si le
    canal est en régime rapide en ce moment ; le bot ne s'y fie que dans ce cas.
    """

    def __init__(self, session: aiohttp.ClientSession, on_head, subject=lambda: DEFAULT_SUBJECT, steady=time.monotonic):
        self.session = session
        self.on_head = on_head
        self.subject = subject
        self.steady = steady
        self.messages = 0
        self.fast_s = 0.0  # temps passé en régime rapide depuis le lancement, en secondes
        self._last_message: float | None = None
        self._seen: dict[str, None] = {}  # calls déjà annoncés (dans l'ordre d'arrivée)
        self._fresh: deque[bool] = deque(maxlen=FAST_MESSAGES)  # les derniers messages étaient-ils à l'heure ?
        self._access: Access | None = None
        self._access_at: float | None = None
        self._down_reason = ""  # panne en cours déjà signalée (une ligne par panne, pas une par tentative)

    def fast(self) -> bool:
        """Le canal annonce les calls à mesure qu'ils sont publiés (régime rapide), à l'instant où on demande."""
        return (
            self._last_message is not None
            and self.steady() - self._last_message <= QUIET_S
            and len(self._fresh) == FAST_MESSAGES
            and all(self._fresh)
        )

    def _note(self, head: tuple[float, list[HeadRow]] | None):
        """Retient si ce message était à l'heure : aucun call annoncé pour la première fois n'a plus de FRESH_S secondes."""
        if head is None:
            return  # signe de vie : ne dit rien du rythme
        as_of, rows = head
        new = [row for row in rows if row.id not in self._seen]
        first = not self._seen  # premier message d'une connexion : tout y est « nouveau », on ne peut rien en dire
        for row in new:
            self._seen[row.id] = None
        while len(self._seen) > SEEN_MAX:
            del self._seen[next(iter(self._seen))]
        if first:
            return
        self._fresh.append(as_of > 0 and all(as_of - row.created_ts <= FRESH_S for row in new))

    async def access(self) -> Access:
        """Les réglages de connexion, relus sur le site s'ils manquent (au plus une fois toutes les 10 minutes)."""
        if self._access is not None:
            return self._access
        if self._access_at is not None and self.steady() - self._access_at < ACCESS_EVERY_S:
            raise LiveError("the live channel settings could not be read from the site")
        self._access_at = self.steady()
        try:
            async with self.session.get(
                SITE_URL, headers={"accept": "text/html"}, timeout=aiohttp.ClientTimeout(total=CONNECT_TIMEOUT_S)
            ) as resp:
                if resp.status != 200:
                    raise LiveError(f"the site answered HTTP {resp.status} when asked for its page")
                html = await resp.text(errors="replace")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise LiveError(f"the site's page is unreachable ({type(e).__name__})") from None
        self._access = parse_access(html)
        return self._access

    def current_subject(self) -> str:
        subject = str(self.subject() or "")
        return subject if SUBJECT_RE.match(subject) else DEFAULT_SUBJECT

    async def listen(self):
        """Une connexion : dure tant que le canal parle. Finit toujours par une LiveError qui dit pourquoi."""
        access = await self.access()
        subject = self.current_subject()
        wire = Wire()
        self._seen.clear()
        self._fresh.clear()
        try:
            async with self.session.ws_connect(
                access.server, headers={"Origin": ORIGIN}, max_msg_size=MAX_PAYLOAD * 2
            ) as ws:
                subscribed = False
                while True:
                    try:
                        frame = await asyncio.wait_for(ws.receive(), CONNECT_TIMEOUT_S if not subscribed else STALE_S)
                    except asyncio.TimeoutError:
                        raise LiveError("the live channel went silent") from None
                    if frame.type == aiohttp.WSMsgType.BINARY:
                        data = frame.data
                    elif frame.type == aiohttp.WSMsgType.TEXT:
                        data = frame.data.encode()
                    else:
                        raise LiveError("the live channel closed the connection")
                    for event in wire.feed(data):
                        kind = event[0]
                        if kind == "info" and not subscribed:
                            await ws.send_bytes(connect_line(access) + b"PING\r\n")
                        elif kind == "pong" and not subscribed:
                            # Le serveur a accepté la connexion : on s'abonne
                            await ws.send_bytes(f"SUB {subject} 1\r\n".encode())
                            subscribed = True
                        elif kind == "ping":
                            await ws.send_bytes(b"PONG\r\n")
                        elif kind == "err":
                            if "auth" in event[1].lower():
                                self._access = None  # identifiants refusés : la page du site sera relue
                                raise LiveError("the live channel refused the connection (access may have changed)")
                            raise LiveError("the live channel reported an error")
                        elif kind == "msg":
                            await self._message(event[2])
                    if subscribed and self.current_subject() != subject:
                        raise LiveError("the live channel moved to another subject")
        except (aiohttp.ClientError, OSError) as e:
            raise LiveError(f"the live channel is unreachable ({type(e).__name__})") from None

    async def _message(self, payload: bytes):
        now = self.steady()
        if self._last_message is not None and self.fast():
            self.fast_s += now - self._last_message  # le canal est resté rapide jusqu'à ce message
        self.messages += 1
        self._last_message = now
        if self._down_reason or self.messages == 1:
            log.info("Live channel connected (it is only used while it announces calls within seconds)")
            self._down_reason = ""
        head = parse_head(payload)
        self._note(head)
        if head is None:
            return
        try:
            await self.on_head(*head)
        except Exception:
            # Une erreur dans le traitement d'un message ne doit pas couper le canal
            log.exception("Unexpected error while handling a live channel message")

    async def run(self):
        delay = RETRY_MIN_S
        while True:
            before = self.messages
            try:
                await self.listen()
            except LiveError as e:
                reason = str(e)
            except Exception:
                log.exception("Unexpected error on the live channel")
                reason = "unexpected error"
            if reason != self._down_reason:
                log.warning("Live channel down: %s. Regular polling meanwhile, reconnecting on its own", reason)
                self._down_reason = reason
            # Une connexion qui a parlé remet l'attente au minimum
            delay = RETRY_MIN_S if self.messages > before else min(delay * 2, RETRY_MAX_S)
            await asyncio.sleep(delay)
