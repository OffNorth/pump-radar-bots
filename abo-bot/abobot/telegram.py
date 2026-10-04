"""
Dialogue avec Telegram par l'API des bots.

Le token fait partie de l'adresse appelée : il ne doit jamais apparaître dans un journal.
Les erreurs sont donc décrites par leur nature, jamais par l'adresse ni l'exception brute.
"""

from __future__ import annotations

import asyncio
import logging
import time
from email.utils import parsedate_to_datetime

import aiohttp

log = logging.getLogger("telegram")

API = "https://api.telegram.org"
MAX_RATE_LIMIT_WAIT_S = 60.0
POLL_S = 25
UPDATES = ["message", "callback_query", "chat_member", "my_chat_member", "chat_join_request"]


class TelegramError(Exception):
    def __init__(self, message: str, status: int = 0, description: str = ""):
        super().__init__(message)
        self.status = status
        self.description = description.lower()

    @property
    def unreachable_user(self) -> bool:
        """La personne n'a jamais ouvert le bot en privé, ou l'a bloqué."""
        return self.status == 403 or "chat not found" in self.description

    @property
    def bad_token(self) -> bool:
        return self.status in (401, 404)

    @property
    def conflict(self) -> bool:
        """Un autre programme lit les messages du même bot."""
        return self.status == 409


class Telegram:
    def __init__(self, session: aiohttp.ClientSession, token: str):
        self.session = session
        self.token = token
        self.clock_offset = 0.0

    def now(self) -> float:
        """L'heure de Telegram : l'horloge de ce PC a déjà été vue en retard de 2 heures."""
        return time.time() + self.clock_offset

    def _sync_clock(self, date_header: str | None):
        if not date_header:
            return
        try:
            self.clock_offset = parsedate_to_datetime(date_header).timestamp() - time.time()
        except (TypeError, ValueError):
            pass

    async def call(self, method: str, payload: dict | None = None, timeout: float = 15):
        url = f"{API}/bot{self.token}/{method}"
        for attempt in range(3):
            try:
                async with self.session.post(url, json=payload or {}, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    status = resp.status
                    self._sync_clock(resp.headers.get("Date"))
                    data = await resp.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                raise TelegramError(f"Telegram injoignable ({type(e).__name__})") from None
            except ValueError:
                raise TelegramError("réponse de Telegram illisible") from None

            if status == 200 and isinstance(data, dict) and data.get("ok"):
                return data.get("result")
            description = str(data.get("description") or "") if isinstance(data, dict) else ""
            if status == 429:
                wait = float(((data or {}).get("parameters") or {}).get("retry_after") or 5)
                if attempt < 2 and wait <= MAX_RATE_LIMIT_WAIT_S:
                    log.warning("Telegram demande d'attendre %.0f s", wait)
                    await asyncio.sleep(wait + 0.5)
                    continue
            raise TelegramError(f"{method} refusé (HTTP {status} : {description})", status, description)
        raise TelegramError("Telegram limite les envois", 429)

    async def updates(self, offset: int) -> list[dict]:
        payload = {"offset": offset, "timeout": POLL_S, "allowed_updates": UPDATES}
        return await self.call("getUpdates", payload, timeout=POLL_S + 15) or []

    async def send(self, chat_id: int, text: str, buttons: list[list[dict]] | None = None) -> None:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        await self.call("sendMessage", payload)
