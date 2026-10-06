"""
Envoi vers Telegram par l'API des bots.

Le token fait partie de l'adresse appelée : il ne doit jamais apparaître dans un journal.
Les erreurs sont donc décrites par leur nature, jamais par l'adresse ni l'exception brute.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from pathlib import Path

import aiohttp

from .config import ROOT

log = logging.getLogger("telegram")

API = "https://api.telegram.org"
CARDS_DIR = ROOT / "data" / "cards"
MAX_RATE_LIMIT_WAIT_S = 60.0
# La liste des administrateurs du channel est relue au plus toutes les 10 minutes
ADMINS_REFRESH_S = 600.0
# Morceaux de la réponse 400 de Telegram qui disent que le message lui-même est refusé (et non un réglage)
BAD_MESSAGE_WORDS = ("parse entities", "message is too long", "caption is too long", "too many entities", "entities")
# Temps laissé à l'envoi d'un message avec fichier (image de 0,4 Mo, vidéo de 0,3 Mo), en secondes
UPLOAD_TIMEOUT_S = 45


class SendError(Exception):
    """Message non envoyé. permanent = réessayer ne servira à rien sans corriger un réglage."""

    def __init__(self, message: str, permanent: bool = False, rejected: bool = False):
        super().__init__(message)
        self.permanent = permanent
        # Telegram refuse CE message (texte invalide, trop long) : le réessayer ne marchera jamais, et pendant ce
        # temps il bloquerait tous les calls suivants. Différent de permanent, qui concerne un réglage (token, channel).
        self.rejected = rejected


def explain(status: int, description: str) -> str:
    """Traduit une erreur de Telegram en quelque chose qu'on peut corriger."""
    low = description.lower()
    if status in (401, 404):
        return "token rejected: check TELEGRAM_BOT_TOKEN in .env"
    if "chat not found" in low:
        return "channel not found: check TELEGRAM_CHAT_ID in .env (@channel_name or -100…)"
    if status == 403 or "not enough rights" in low or "need administrator rights" in low:
        return "the bot is not allowed to post: add it as a channel administrator"
    return f"Telegram rejected the message (HTTP {status}: {description})"


class Telegram:
    def __init__(self, session: aiohttp.ClientSession, token: str, chat_id: str, link_preview: bool = False):
        self.session = session
        self.token = token
        self.chat_id = chat_id
        self.link_preview = link_preview
        self._admins: list[int] = []
        self._admins_at = 0.0

    async def call(self, method: str, payload: dict | None = None, files: dict | None = None):
        """files : fichiers joints, {nom du champ: (nom du fichier, contenu, type)}."""
        url = f"{API}/bot{self.token}/{method}"
        for attempt in range(3):
            if not files:
                body, timeout = {"json": payload or {}}, 15
            else:
                # Un fichier part en formulaire, refait à chaque essai : il ne sert qu'une fois
                form = aiohttp.FormData()
                for key, value in (payload or {}).items():
                    form.add_field(key, value if isinstance(value, str) else json.dumps(value))
                for key, (filename, content, content_type) in files.items():
                    form.add_field(key, content, filename=filename, content_type=content_type)
                body, timeout = {"data": form}, UPLOAD_TIMEOUT_S
            try:
                async with self.session.post(url, timeout=aiohttp.ClientTimeout(total=timeout), **body) as resp:
                    status = resp.status
                    data = await resp.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise SendError(f"Telegram unreachable ({type(e).__name__})") from None
            except ValueError:
                raise SendError(f"unreadable Telegram response (HTTP {status})") from None

            if status == 200 and isinstance(data, dict) and data.get("ok"):
                return data.get("result")
            description = str((data or {}).get("description") or "") if isinstance(data, dict) else ""
            if status == 429:
                wait = float(((data or {}).get("parameters") or {}).get("retry_after") or 5)
                if attempt < 2 and wait <= MAX_RATE_LIMIT_WAIT_S:
                    log.warning("Telegram asks to wait %.0f s", wait)
                    await asyncio.sleep(wait + 0.5)
                    continue
                raise SendError(f"Telegram is rate limiting (wait {wait:.0f} s)")
            if status >= 500:
                raise SendError(f"Telegram is down (HTTP {status})")
            rejected = status == 400 and any(word in description.lower() for word in BAD_MESSAGE_WORDS)
            raise SendError(explain(status, description), permanent=True, rejected=rejected)
        raise SendError("Telegram is rate limiting")

    async def send(self, text: str, reply_to: int | None = None) -> int | None:
        """
        Publie le message et renvoie son identifiant dans le channel.
        reply_to : message auquel répondre (l'alerte d'un palier répond au call d'origine).
        """
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": not self.link_preview},
        }
        if reply_to:
            # Si le message d'origine a été supprimé, l'alerte part quand même
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        result = await self.call("sendMessage", payload)
        return (result or {}).get("message_id")

    async def admins(self) -> list[int]:
        """Identifiants des administrateurs humains du channel."""
        if not self._admins or time.monotonic() - self._admins_at >= ADMINS_REFRESH_S:
            members = await self.call("getChatAdministrators", {"chat_id": self.chat_id})
            self._admins = [m["user"]["id"] for m in members or [] if not m["user"].get("is_bot")]
            self._admins_at = time.monotonic()
        return self._admins

    async def send_admins(self, text: str) -> int:
        """
        Envoie le message en privé à chaque administrateur du channel, pas dans le channel.
        Renvoie le nombre d'administrateurs joints : Telegram interdit à un bot d'écrire à quelqu'un
        qui ne lui a jamais écrit, donc un administrateur qui n'a pas fait /start est sauté.
        """
        reached = 0
        for admin_id in await self.admins():
            payload = {
                "chat_id": admin_id,
                "text": text,
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            }
            try:
                await self.call("sendMessage", payload)
                reached += 1
            except SendError as e:
                if not e.permanent:
                    raise  # panne de Telegram : l'annonce est signalée comme non envoyée
        return reached

    async def send_photo(self, photo: bytes, caption: str, reply_to: int | None = None) -> int | None:
        """Publie une image (PNG) avec son texte en légende, 1024 caractères au plus."""
        payload = {"chat_id": self.chat_id, "caption": caption, "parse_mode": "HTML"}
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        result = await self.call("sendPhoto", payload, files={"photo": ("call.png", photo, "image/png")})
        return (result or {}).get("message_id")

    async def send_video(
        self, video: bytes, caption: str, reply_to: int | None = None, thumbnail: bytes | None = None,
        duration_s: float = 0.0, size: int = 0,
    ) -> int | None:
        """
        Publie une vidéo (MP4 sans son) avec son texte en légende, 1024 caractères au plus.
        Elle part comme « animation » : Telegram la lit seul, en boucle, comme un GIF.
        thumbnail : vignette JPEG montrée avant la lecture. size : côté de la vidéo, en pixels.
        """
        payload = {"chat_id": self.chat_id, "caption": caption, "parse_mode": "HTML"}
        if duration_s:
            payload["duration"] = round(duration_s)
        if size:
            payload["width"] = payload["height"] = size
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        files = {"animation": ("call.mp4", video, "video/mp4")}
        if thumbnail:
            files["thumbnail"] = ("call.jpg", thumbnail, "image/jpeg")
        result = await self.call("sendAnimation", payload, files=files)
        return (result or {}).get("message_id")

    async def me(self) -> str:
        """Nom d'utilisateur du bot : sert à vérifier le token."""
        result = await self.call("getMe")
        return str((result or {}).get("username") or "")

    async def seen_chats(self) -> list[dict]:
        """Channels et groupes où le bot a vu passer un message récemment."""
        updates = await self.call("getUpdates", {"timeout": 0, "allowed_updates": ["message", "channel_post", "my_chat_member"]})
        chats: dict[int, dict] = {}
        for update in updates or []:
            for key in ("channel_post", "message", "my_chat_member"):
                chat = (update.get(key) or {}).get("chat")
                if chat and chat.get("type") != "private":
                    chats[chat["id"]] = chat
        return list(chats.values())


class Console:
    """Remplace Telegram tant qu'il n'est pas configuré : les calls s'affichent dans la console."""

    async def send(self, text: str, reply_to: int | None = None) -> None:
        plain = html.unescape(re.sub(r"<[^>]+>", "", text))
        print("\n" + "-" * 60 + "\n" + plain + "\n" + "-" * 60, flush=True)
        return None

    async def send_admins(self, text: str) -> int:
        await self.send("[to the administrators]\n" + text)
        return 1

    async def send_photo(self, photo: bytes, caption: str, reply_to: int | None = None) -> None:
        """L'image est rangée dans data/cards, faute de pouvoir l'afficher dans la console."""
        path = save_card(photo, time.strftime("%Y%m%d-%H%M%S"))
        await self.send(f"{caption}\n\n[image : {path}]", reply_to)
        return None

    async def send_video(self, video: bytes, caption: str, reply_to: int | None = None, **_) -> None:
        """La vidéo est rangée dans data/cards, comme l'image."""
        path = save_card(video, time.strftime("%Y%m%d-%H%M%S"), ".mp4")
        await self.send(f"{caption}\n\n[video: {path}]", reply_to)
        return None


def save_card(content: bytes, name: str, suffix: str = ".png") -> Path:
    """Range une image (ou une vidéo, avec suffix=".mp4") dans data/cards et renvoie son chemin."""
    CARDS_DIR.mkdir(parents=True, exist_ok=True)
    path = CARDS_DIR / f"{name}{suffix}"
    path.write_bytes(content)
    return path
