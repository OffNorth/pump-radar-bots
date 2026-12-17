"""
Boîte de réception locale : ce que l'extension Chrome lit dans le navigateur de
l'utilisateur (page J7Tracker) arrive ici.

- /tweet  : un message du fil. Il est relayé sur Telegram si son auteur fait partie des
            comptes choisis (les grandes personnalités de [extension] authors).
- /signal : une adresse de token vue sur la page. Relayée seulement si relay_tokens est
            activé, et si Jupiter ou DexScreener la connaissent comme un token.

Le serveur n'écoute que sur cet ordinateur (127.0.0.1). Une page web ouverte dans un
navigateur ne peut pas s'en servir pour faire publier n'importe quoi : seules l'extension
et les programmes de ce PC sont acceptés.
"""

from __future__ import annotations

import hashlib
import logging
import math
import time
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web

from .config import Config
from .message import fmt_age, format_signal, format_tweet
from .store import SENT, SHOWN, Store
from .telegram import SendError

log = logging.getLogger("inbox")

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
# Jamais le token d'un call : SOL, USDC, USDT
NOT_CALLS = {
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}
# Une adresse inconnue de Jupiter et de DexScreener n'est pas redemandée avant ce délai
UNKNOWN_TTL_S = 600.0
LOOPBACK = {"127.0.0.1", "::1"}
# Noms sous lesquels l'extension appelle le bot : tout autre en-tête Host est refusé (voir guard)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
# Sites dont un lien de message est accepté tel quel dans un message Telegram
MESSAGE_HOSTS = {"x.com", "twitter.com", "truthsocial.com"}
X_HOSTS = {"x.com", "twitter.com"}
# X range l'heure de création dans l'identifiant de chaque tweet, à partir de cette date (en ms)
X_EPOCH_MS = 1288834974657

RELAYED = "relaye"
DISPLAYED = "affiche"
IGNORED = "ignore"


def is_solana_address(text: str) -> bool:
    """Une adresse Solana est une clé de 32 octets écrite en base58."""
    if not isinstance(text, str) or not 32 <= len(text) <= 44:
        return False
    value = 0
    for char in text:
        digit = ALPHABET.find(char)
        if digit < 0:
            return False
        value = value * 58 + digit
    leading = len(text) - len(text.lstrip("1"))
    return (value.bit_length() + 7) // 8 + leading == 32


def handle_of(author) -> str:
    """Nom de compte sans @, en minuscules : la forme de la liste [extension] authors."""
    return str(author or "").strip().lstrip("@").lower()


def message_url(url) -> str:
    """Le lien d'un message s'il mène bien à X ou Truth Social, sinon rien."""
    url = str(url or "")
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    return url if parsed.scheme == "https" and host in MESSAGE_HOSTS else ""


def to_count(value) -> int | None:
    """Un nombre d'abonnés lu dans la requête de l'extension. None si ce n'est pas un nombre fini (NaN, infini)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value)


def tweet_kind(verb) -> str:
    """Nature d'un message d'après le libellé affiché par J7Tracker (posted, quoted, replied to, retweeted)."""
    verb = str(verb or "").lower()
    if "retweet" in verb or "repost" in verb or "retruth" in verb:
        return "retweet"
    if "repl" in verb:
        return "reply"
    if "quot" in verb:
        return "quote"
    return "post"


def tweet_created_ts(tweet_id: str, url: str) -> float | None:
    """Heure de publication d'un tweet, lue dans son identifiant. None pour un autre réseau que X."""
    host = urlparse(url).netloc.lower().removeprefix("www.")
    if host not in X_HOSTS or not tweet_id.isdigit():
        return None
    return ((int(tweet_id) >> 22) + X_EPOCH_MS) / 1000


class Inbox:
    def __init__(self, cfg: Config, tokens, sender, store: Store, dry: bool = False, clock=time.time, agent=None):
        self.cfg = cfg
        # File des questions pour l'agent IA (agent.AgentDesk) : l'extension whatsapp-agent/ les prend et rend les
        # réponses par /agent/next, /agent/reply, /agent/fail. None : option [agent] éteinte
        self.agent = agent
        self.tokens = tokens
        self.sender = sender
        self.store = store
        self.dry = dry
        self.clock = clock
        self.received = 0
        self._busy: set[str] = set()
        self._unknown: dict[str, float] = {}

    @staticmethod
    def _ignore(reason: str) -> dict:
        return {"ok": True, "result": IGNORED, "reason": reason}

    def _done(self) -> dict:
        return {"ok": True, "result": DISPLAYED if self.dry else RELAYED}

    async def _token(self, mint: str, now: float):
        """Fiche d'un token, ou None si l'adresse n'en est pas un (réponse gardée dix minutes)."""
        if now - self._unknown.get(mint, 0.0) < UNKNOWN_TTL_S:
            return None
        token = await self.tokens.lookup(mint)
        if token is None:
            self._unknown[mint] = now
            if len(self._unknown) > 5000:
                self._unknown = {m: ts for m, ts in self._unknown.items() if now - ts < UNKNOWN_TTL_S}
        return token

    # --- messages des comptes suivis -------------------------------------------------------

    async def handle_tweet(self, payload: dict) -> dict:
        """Un message lu sur le fil : le relaie s'il vient d'un compte suivi. Dit ce qui a été fait."""
        rule = self.cfg.extension
        self.received += 1
        author = handle_of(payload.get("author"))
        if not author or author not in rule.authors:
            return self._ignore("account not in the list")
        kind = tweet_kind(payload.get("kind"))
        if kind == "reply" and not rule.replies:
            return self._ignore("reply, not relayed")
        if kind == "retweet" and not rule.retweets:
            return self._ignore("repost, not relayed")

        url = message_url(payload.get("tweet"))
        text = str(payload.get("text") or "").strip()
        tweet_id = str(payload.get("id") or "").strip() or (url.rstrip("/").rsplit("/", 1)[-1] if url else "")
        if not text and not url:
            return self._ignore("empty message")
        key = tweet_id or author + ":" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
        now = self.clock()
        if key in self._busy or self.store.tweet_seen(key):
            return self._ignore("already relayed")
        created = tweet_created_ts(tweet_id, url)
        if created is not None and now - created > rule.max_age_min * 60:
            return self._ignore(f"old message ({fmt_age(now - created)})")
        if self.store.count_tweets(now - 3600) >= rule.max_per_hour:
            return self._ignore(f"limit of {rule.max_per_hour} per hour reached")

        self._busy.add(key)
        try:
            # Si le message cite un token, sa fiche est jointe
            mint, token = "", None
            mints = payload.get("mints") if isinstance(payload.get("mints"), list) else []
            for candidate in mints[:2]:
                if is_solana_address(candidate) and candidate not in NOT_CALLS:
                    token = await self._token(candidate, now)
                    if token is not None:
                        mint = candidate
                        break
            followers = payload.get("followers")
            followers = to_count(followers)
            message = format_tweet(
                author, str(payload.get("name") or ""), followers, kind, text, url, mint, token, self.cfg.links, now
            )
            try:
                message_id = await self.sender.send(message)
            except SendError as e:
                log.warning("Message from @%s not sent: %s", author, e)
                return {"ok": False, "result": IGNORED, "reason": f"send failed: {e}"}
            self.store.record_tweet(key, author, now, SHOWN if self.dry else SENT, message_id, text[:1200])
            log.info("@%s: message relayed (%s)", author, kind)
            return self._done()
        finally:
            self._busy.discard(key)

    # --- adresses de tokens ----------------------------------------------------------------

    async def handle(self, payload: dict) -> dict:
        """Un token repéré par l'extension : le relaie s'il est nouveau et réel. Dit ce qui a été fait."""
        rule = self.cfg.extension
        mint = str(payload.get("mint") or "")
        self.received += 1
        if not rule.relay_tokens:
            return self._ignore("token relay disabled")
        if not is_solana_address(mint) or mint in NOT_CALLS:
            return self._ignore("invalid address")
        author = str(payload.get("author") or "").strip()[:60]
        followers = payload.get("followers")
        followers = to_count(followers)
        # Un auteur dont le nombre d'abonnés n'est pas connu (autre page que J7Tracker) n'est pas écarté
        if followers is not None and followers < rule.min_followers:
            return self._ignore(f"author with few followers ({followers})")
        now = self.clock()
        if mint in self._busy:
            return self._ignore("already being processed")
        last = self.store.last_signal_ts(mint)
        if last is not None and now - last < rule.cooldown_min * 60:
            return self._ignore(f"already relayed {fmt_age(now - last)} ago")
        if self.store.count_signals(now - 3600) >= rule.max_per_hour:
            return self._ignore(f"limit of {rule.max_per_hour} per hour reached")

        self._busy.add(mint)
        try:
            token = await self._token(mint, now)
            if token is None:
                return self._ignore("not a known token")
            if rule.min_mcap_usd and (token.mcap_usd or 0.0) < rule.min_mcap_usd:
                return self._ignore("market cap too small")
            host = str(payload.get("host") or "")
            text = format_signal(
                host, mint, token, str(payload.get("text") or ""), message_url(payload.get("tweet")),
                self.cfg.links, now, author, followers,
            )
            try:
                message_id = await self.sender.send(text)
            except SendError as e:
                log.warning("Token %s spotted on %s not sent: %s", mint, host or "?", e)
                return {"ok": False, "result": IGNORED, "reason": f"send failed: {e}"}
            self.store.record_signal(
                mint, host, now, SHOWN if self.dry else SENT, message_id, token.symbol,
                str(payload.get("text") or "")[:1200], author,
            )
            log.info("%s: token %s (%s) relayed, seen at %s", host or "extension", token.symbol or "?", mint, author or "?")
            return {**self._done(), "symbol": f"${token.symbol}" if token.symbol else mint[:6]}
        finally:
            self._busy.discard(mint)

    def save_snapshot(self, payload: dict) -> str:
        """Enregistre l'aperçu d'une page envoyé depuis l'extension. Renvoie le chemin du fichier."""
        target = Path(self.cfg.db_path).parent / "extension-apercu.html"
        target.parent.mkdir(parents=True, exist_ok=True)
        header = f"<!-- {payload.get('url', '')} | {payload.get('title', '')} -->\n"
        target.write_text(header + str(payload.get("html") or ""), encoding="utf-8")
        return str(target)


def _cors(request: web.Request) -> dict:
    origin = request.headers.get("Origin", "")
    if not origin.startswith("chrome-extension://"):
        return {}
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Allow-Methods": "GET, POST",
        "Access-Control-Allow-Private-Network": "true",
    }


def _json(request: web.Request, data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers=_cors(request))


def create_app(inbox: Inbox) -> web.Application:
    @web.middleware
    async def guard(request: web.Request, handler):
        origin = request.headers.get("Origin", "")
        # Une page web a une origine http(s) : seule l'extension (ou un programme local, sans origine) passe
        if origin and not origin.startswith("chrome-extension://"):
            return _json(request, {"ok": False, "error": "origin refused"}, 403)
        if request.remote not in LOOPBACK:
            return _json(request, {"ok": False, "error": "restricted to this computer"}, 403)
        # Contre le « DNS rebinding » : une page web dont le nom pointerait vers 127.0.0.1 enverrait un autre Host
        if request.url.host not in LOCAL_HOSTS:
            return _json(request, {"ok": False, "error": "host refused"}, 403)
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=_cors(request))
        if request.method == "POST" and request.content_type != "application/json":
            return _json(request, {"ok": False, "error": "Content-Type application/json required"}, 415)
        return await handler(request)

    async def body(request: web.Request) -> dict:
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest(text="invalid JSON") from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="JSON object expected")
        return data

    async def status(request: web.Request):
        rule = inbox.cfg.extension
        return _json(request, {
            "ok": True, "app": "calls-bot", "telegram": not inbox.dry, "received": inbox.received,
            # L'extension ne transmet que les messages de ces comptes
            "authors": rule.authors, "relay_tokens": rule.relay_tokens, "agent": inbox.agent is not None,
        })

    async def tweet(request: web.Request):
        return _json(request, await inbox.handle_tweet(await body(request)))

    async def signal(request: web.Request):
        return _json(request, await inbox.handle(await body(request)))

    async def snapshot(request: web.Request):
        return _json(request, {"ok": True, "file": inbox.save_snapshot(await body(request))})

    # --- agent IA sur WhatsApp (option [agent]) : l'extension whatsapp-agent/ prend les questions, rend les réponses
    async def agent_next(request: web.Request):
        if inbox.agent is None:
            return _json(request, {"ok": True, "enabled": False, "job": None})
        job = inbox.agent.take()
        return _json(request, {
            "ok": True, "enabled": True, "telegram": not inbox.dry, **inbox.agent.status(),
            "job": {"id": job.id, "text": job.prompt, "mint": job.mint, "symbol": job.symbol} if job else None,
        })

    async def agent_reply(request: web.Request):
        if inbox.agent is None:
            return _json(request, {"ok": False, "error": "[agent] is disabled in config.toml"}, 409)
        data = await body(request)
        return _json(request, await inbox.agent.answer(data.get("id"), data.get("reply")))

    async def agent_test(request: web.Request):
        """Faux call d'essai sur un token (mint), posé à l'agent en premier ; sa réponse va au journal, jamais au channel."""
        if inbox.agent is None:
            return _json(request, {"ok": False, "error": "[agent] is disabled in config.toml"}, 409)
        mint = str((await body(request)).get("mint") or "")
        if not is_solana_address(mint):
            return _json(request, {"ok": False, "error": "invalid token address"}, 400)
        token = await inbox._token(mint, inbox.clock())
        job = inbox.agent.offer_test(mint, token)
        return _json(request, {"ok": True, "id": job.id, "text": job.prompt})

    async def agent_fail(request: web.Request):
        if inbox.agent is None:
            return _json(request, {"ok": False, "error": "[agent] is disabled in config.toml"}, 409)
        data = await body(request)
        return _json(request, inbox.agent.fail(data.get("id"), data.get("error")))

    app = web.Application(middlewares=[guard], client_max_size=2 * 1024 * 1024)
    app.router.add_get("/status", status)
    app.router.add_post("/tweet", tweet)
    app.router.add_post("/signal", signal)
    app.router.add_post("/snapshot", snapshot)
    app.router.add_get("/agent/next", agent_next)
    app.router.add_post("/agent/reply", agent_reply)
    app.router.add_post("/agent/fail", agent_fail)
    app.router.add_post("/agent/test", agent_test)
    app.router.add_route("OPTIONS", "/{tail:.*}", status)
    return app


async def start_inbox(inbox: Inbox) -> web.AppRunner | None:
    """Ouvre la boîte de réception. None si le port est pris : le bot tourne alors sans l'extension."""
    port = inbox.cfg.extension.port
    runner = web.AppRunner(create_app(inbox), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
    except OSError as e:
        await runner.cleanup()
        log.warning("Chrome extension: port %s unavailable (%s), messages from the extension will not be received", port, e)
        return None
    log.info("Chrome extension: listening on 127.0.0.1:%s, %d accounts followed", port, len(inbox.cfg.extension.authors))
    return runner
