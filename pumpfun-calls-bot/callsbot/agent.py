"""
Analyse des calls par un agent IA sur WhatsApp (option [agent], désactivée par défaut).

Le chemin d'un call :
1. Le bot relaie le call sur Telegram, comme d'habitude. Rien ici ne le retarde.
2. Juste après, une question pour l'agent est mise en file (AgentDesk.offer) : le texte de [agent] template,
   rempli avec le token du call.
3. L'extension Chrome « Pump Radar → WhatsApp » (dossier whatsapp-agent/) vient la chercher sur la boîte de
   réception locale (GET /agent/next), la tape dans la conversation WhatsApp Web de l'agent et attend sa réponse.
4. Elle rend la réponse (POST /agent/reply) : le bot la publie dans le channel, EN RÉPONSE au message du call,
   sous le titre « AI take » et avec la mention qu'elle n'est pas un conseil financier.

Le token Telegram reste dans le bot : l'extension ne parle qu'à la boîte de réception (127.0.0.1).

Règle 5 de CLAUDE.md : ce texte n'est pas écrit par le bot, il vient de l'agent. Le bot ne peut pas le vérifier ;
il le présente donc toujours comme l'avis d'une IA (titre et mention fixes, qu'aucun réglage ne retire) et le coupe
à max_chars caractères.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from dataclasses import dataclass

from .message import esc, fmt_usd
from .telegram import SendError

log = logging.getLogger("agent")

# Questions en attente gardées au plus (les plus anciennes partent d'abord) : l'agent répond en 10 à 90 s,
# un call toutes les 2 à 3 minutes en moyenne ; au-delà la file ne se viderait plus de toute façon
MAX_WAITING = 20
# Une question remise à l'extension et restée sans réponse ni échec pendant ce délai (secondes) est oubliée :
# l'extension attend la réponse 90 s par défaut (réglable jusqu'à 300 s dans sa fenêtre), plus l'envoi
LEASE_S = 420.0
# Mention ajoutée sous chaque réponse : fixe, exprès (règle 5 de CLAUDE.md)
DISCLAIMER = "Automatic AI opinion, not financial advice."

RELAYED = "relaye"
DISPLAYED = "affiche"
IGNORED = "ignore"
TESTED = "essai"  # réponse à un faux call d'essai : journalisée, pas publiée


@dataclass
class Job:
    id: str  # identifiant du call chez pump.fun
    mint: str
    symbol: str
    message_id: int | None  # message du call dans le channel : la réponse s'y accroche
    prompt: str  # texte tapé dans WhatsApp
    queued_ts: float
    given_ts: float | None = None  # remise à l'extension
    # Faux call d'essai (POST /agent/test) : il suit tout le chemin (file, extension, WhatsApp, agent), mais sa
    # réponse n'est JAMAIS publiée dans le channel (un faux call devant les abonnés serait une fausse information)
    test: bool = False


def fill(template: str, values: dict[str, str]) -> str:
    """Remplit {name}, {symbol}… ; une variable inconnue reste telle quelle. Sans retour à la ligne : dans WhatsApp, Entrée envoie."""
    text = re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), template)
    return re.sub(r"\s*\n\s*", " ", text).strip()


def clean_reply(reply, max_chars: int) -> str:
    """Réponse de l'agent prête à publier : espaces superflus retirés, coupée à max_chars caractères."""
    text = str(reply or "").replace("\r\n", "\n").replace("​", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def format_answer(symbol: str, mint: str, reply: str) -> str:
    """Le message publié dans le channel, en réponse au call."""
    name = f"${symbol}" if symbol else mint[:6] + "…"
    return f"🤖 <b>AI take on {esc(name)}</b>\n\n{esc(reply)}\n\n<i>{DISCLAIMER}</i>"


class AgentDesk:
    def __init__(self, rule, sender, dry: bool = False, clock=time.time):
        self.rule = rule  # config.Agent
        self.sender = sender
        self.dry = dry
        self.clock = clock
        self.waiting: deque[Job] = deque()
        self.given: dict[str, Job] = {}
        self.offered: deque[float] = deque()  # heures des questions mises en file, pour max_per_hour
        self.answered = 0
        self.last_contact: float | None = None  # dernière fois que l'extension est venue chercher une question

    def offer_test(self, mint: str, token) -> Job:
        """Faux call d'essai : posé à l'agent en premier, réponse gardée dans le journal, jamais publiée."""
        symbol = (getattr(token, "symbol", "") or "").strip()
        mcap = getattr(token, "mcap_usd", None)
        values = {
            "name": (getattr(token, "name", "") or "").strip() or "?", "symbol": symbol or "?", "mint": mint,
            "mcap": fmt_usd(mcap) if mcap else "?", "caller": "test",
            "dex": f"https://dexscreener.com/solana/{mint}", "pump": f"https://pump.fun/coin/{mint}",
        }
        job = Job(f"test-{self.clock():.0f}", mint, symbol, None, fill(self.rule.template, values), self.clock(), test=True)
        self.waiting.appendleft(job)
        log.info("AI agent: TEST call on %s queued (its answer will not be posted)", mint)
        return job

    def offer(self, callout, caller: str, token, message_id: int | None) -> bool:
        """Met le call en file pour l'agent. False si la limite par heure est atteinte. Ne fait aucun réseau."""
        now = self.clock()
        while self.offered and now - self.offered[0] > 3600:
            self.offered.popleft()
        if len(self.offered) >= self.rule.max_per_hour:
            log.info("AI agent: limit of %d questions per hour reached, call on %s not asked", self.rule.max_per_hour, callout.mint)
            return False
        symbol = (getattr(token, "symbol", "") or callout.symbol or "").strip()
        name = (getattr(token, "name", "") or callout.coin_name or "").strip()
        mcap = getattr(token, "mcap_usd", None) or callout.mcap_usd
        values = {
            "name": name or "?",
            "symbol": symbol or "?",
            "mint": callout.mint,
            "mcap": fmt_usd(mcap) if mcap else "?",
            "caller": caller,
            "dex": f"https://dexscreener.com/solana/{callout.mint}",
            "pump": f"https://pump.fun/coin/{callout.mint}",
        }
        self.waiting.append(Job(callout.id, callout.mint, symbol, message_id, fill(self.rule.template, values), now))
        self.offered.append(now)
        while len(self.waiting) > MAX_WAITING:
            dropped = self.waiting.popleft()
            log.warning("AI agent: too many questions waiting, call on %s dropped", dropped.mint)
        return True

    def take(self) -> Job | None:
        """La question suivante pour l'extension, ou None. Une question trop vieille n'est plus posée."""
        now = self.clock()
        self.last_contact = now
        for job_id, job in list(self.given.items()):
            if now - (job.given_ts or now) > LEASE_S:
                del self.given[job_id]
                log.warning("AI agent: no answer received for the call on %s, given up", job.mint)
        while self.waiting:
            job = self.waiting.popleft()
            age = now - job.queued_ts
            if age > self.rule.max_age_min * 60:
                log.info("AI agent: call on %s waited %.0f min, not asked anymore", job.mint, age / 60)
                continue
            job.given_ts = now
            self.given[job.id] = job
            return job
        return None

    async def answer(self, job_id, reply) -> dict:
        """Réponse de l'agent rendue par l'extension : publiée dans le channel en réponse au call."""
        job = self.given.pop(str(job_id or ""), None)
        if job is None:
            # Jamais publiée deux fois, ni pour un call que le bot n'a pas demandé (ou oublié après un redémarrage)
            return {"ok": True, "result": IGNORED, "reason": "unknown or already answered question"}
        text = clean_reply(reply, self.rule.max_chars)
        if not text:
            log.info("AI agent: empty answer for the call on %s", job.mint)
            return {"ok": True, "result": IGNORED, "reason": "empty answer"}
        if job.test:
            log.info(
                "AI agent: TEST answer received %.0f s after the question (not posted):\n%s",
                self.clock() - job.queued_ts, format_answer(job.symbol, job.mint, text),
            )
            return {"ok": True, "result": TESTED}
        try:
            await self.sender.send(format_answer(job.symbol, job.mint, text), reply_to=job.message_id)
        except SendError as e:
            log.warning("AI agent: answer for the call on %s not sent: %s", job.mint, e)
            return {"ok": False, "result": IGNORED, "reason": f"send failed: {e}"}
        self.answered += 1
        log.info("AI agent: answer for the call on %s sent (%.0f s after the call was relayed)", job.mint, self.clock() - job.queued_ts)
        return {"ok": True, "result": DISPLAYED if self.dry else RELAYED}

    def fail(self, job_id, error) -> dict:
        """L'extension n'a pas pu poser la question ou n'a pas eu de réponse : rien n'est publié."""
        job = self.given.pop(str(job_id or ""), None)
        if job is not None:
            log.warning("AI agent: call on %s not analysed (%s)", job.mint, str(error or "?")[:200])
        return {"ok": True}

    def status(self) -> dict:
        return {"waiting": len(self.waiting), "asked": len(self.given), "answered": self.answered}
