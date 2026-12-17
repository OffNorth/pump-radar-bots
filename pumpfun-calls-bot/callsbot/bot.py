"""
Le bot : tenir la liste des bons callers, relayer leurs calls, annoncer les paliers atteints.

Trois activités se partagent le temps :
- la sélection : toutes les quelques heures, le classement pump.fun est relu et chaque
  caller rejugé sur ses statistiques (une requête par caller) ;
- le flux : les nouveaux calls de tout le site sont relevés, ceux des bons callers relayés ;
- le suivi des prix : chaque call relayé est comparé à son prix au call, et une alerte
  part quand il atteint x2, x5, x10, x20.

Les deux premières passent par pump.fun, qui n'accepte qu'une requête toutes les 15 s
environ : pendant une sélection, les relevés du flux alternent avec les statistiques et
sont donc deux fois moins fréquents. Quand le flux est chargé, il passe devant. Le suivi
des prix utilise d'autres sources et tourne à part.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque

from .config import Config
from .discord import DiscordError
from .holders import HoldersError
from .message import format_call, format_change, format_milestone, format_selection, x2_dip_text, x2_time_text
from .odds import fit_own, load_model, odds_text, own_rows, predict, raw_features, stage_of
from .pumpfun import ApiError, Callout, Caller, RateLimited
from .selection import judge
from .store import ADDED, LEFT_RANKING, NOT_MIGRATED, REJECTED, REMOVED, SENT, SHOWN, TOO_OLD, CallerRow, Store, TrackedCall
from .telegram import SendError

log = logging.getLogger("bot")

MAX_PAUSE_S = 1800.0
REMINDER_EVERY_S = 600.0
HEARTBEAT_EVERY_S = 3600.0
# Pages du flux relues au plus pour rattraper un retard (50 calls par page, une requête chacune)
MAX_FEED_PAGES = 3
# Cadence de repli : après un blocage de pump.fun (HTTP 429) à une cadence plus rapide, le bot
# passe à cet écart (en secondes) jusqu'au prochain démarrage. 10 s a tenu 8 minutes sans blocage.
SAFE_INTERVAL_S = 10.0
# Pendant le jugement de la liste des callers, combien de relevés du flux pour une requête de
# statistiques, quand il y a des callers à relayer : le flux passe avant (plus tôt on voit le call,
# plus tôt on est sur le graphique). Sans caller suivi, un sur un : rien à relayer, la liste se bâtit vite.
FEED_PER_STATS = 2
# Canal direct : un call qu'il a annoncé et que le flux ne montre pas encore est cherché au plus ce temps
# (secondes). Passé ce délai on cesse de le chercher (modération du site, filtre) ; s'il paraît plus tard, le
# relevé de fond le prend comme n'importe quel call.
AWAIT_MAX_S = 30.0
# Canal direct en régime rapide, pendant le jugement de la liste : écart entre deux requêtes de statistiques,
# en secondes. Chaque requête à pump.fun retient la suivante 7,5 s : espacées, elles laissent le relevé libre
# de partir à l'instant où un call paraît. 100 callers à juger prennent alors 50 minutes au lieu de 37.
LIVE_STATS_GAP_S = 30.0
# Identifiants de calls du canal direct gardés en mémoire, pour ne pas vérifier deux fois le même
HEAD_SEEN_MAX = 2000
# Après un désaccord entre les deux sources de prix sur un call, durée (en secondes) pendant laquelle une seule
# source ne suffit plus à confirmer un palier de ce call. Sans ça, une source qui se trompe pendant des heures
# finirait par être crue à la première panne passagère de l'autre (un call est relevé 8 640 fois en 72 h).
DOUBT_S = 1800.0

# Scan manuel de la liste des callers : nom du fichier de demande, posé dans data/ à côté de callers.db par la
# commande /scan d'abo-bot (c'est lui qui lit les messages privés, et il n'écrit jamais dans la base : il pose ce
# fichier). Le bot des calls le voit au tour suivant, le supprime et relit le classement sans attendre refresh_hours.
SCAN_REQUEST = "scan.request"


class Bot:
    def __init__(
        self, cfg: Config, pump, tokens, prices, sender, store: Store, dry: bool = False, clock=time.time,
        cards=None, mirror=None, live=None, holders=None, steady=time.monotonic, agent=None,
    ):
        self.cards = cards  # fabrique des images et vidéos de calls (None : alertes en texte seulement)
        # File des questions pour l'agent IA sur WhatsApp (agent.py, option [agent]). None : aucun call ne lui est posé
        self.agent = agent
        self.mirror = mirror  # copie d'une partie des calls vers Discord (None : rien ne part sur Discord)
        # Canal direct de pump.fun (live.py) et lecture de la blockchain qui va avec (holders.py). None : le bot
        # relève le flux à intervalle fixe, comme avant. Le canal ne publie rien : il dit seulement QUAND relever.
        self.live = live
        self.holders = holders
        self.steady = steady  # horloge qui ne recule jamais, pour les délais entre requêtes
        # Calls annoncés par le canal direct et attendus dans le flux : identifiant → heure du call
        self.awaited: dict[str, float] = {}
        self._head_seen: dict[str, None] = {}  # calls du canal direct déjà examinés
        self._wake = asyncio.Event()  # levé quand un call attendu vient d'être noté
        self._last_feed = float("-inf")  # dernier relevé du flux et dernière requête de statistiques (horloge steady)
        self._last_stats = float("-inf")
        self.live_alarms = 0  # calls annoncés par le canal direct qui ont fait relever le flux
        self.live_hits = 0  # calls relayés que le canal direct avait annoncés
        self._fast_mark = 0.0
        self.cfg = cfg
        self.pump = pump
        self.tokens = tokens
        self.prices = prices
        self.sender = sender
        self.store = store
        self.dry = dry  # pas de Telegram : les messages sont affichés, pas envoyés
        self.clock = clock
        self.odds_model = load_model(store.get("odds_model"))  # modèle des chances de x5 / x10 / x20 : poids de départ, ou étalonnés par le bot
        self.polls = 0
        self.sent = 0
        self.alerts = 0
        self.queue: deque[Caller] = deque()  # callers du classement qui attendent d'être jugés
        # Fichier de demande de scan manuel (SCAN_REQUEST dans data/), posé par run.py ; None : pas de scan manuel (tests)
        self.scan_request = None
        self.manual_scan = False  # la sélection en cours répond à une demande : un bilan est envoyé à la fin
        self.examined = 0
        self.pending: list[Callout] = []  # calls dont l'envoi a échoué, à retenter
        self.pinned = {account.wallet: account for account in cfg.accounts}
        self.good: dict[str, CallerRow] = {}
        self.good_wallets: dict[str, CallerRow] = {}
        # Relevés du flux depuis la dernière requête de statistiques (grand au départ : on commence par les statistiques)
        self._feed_streak = 99
        self._feed_busy = False  # le dernier relevé a dû lire plusieurs pages
        self._last_problem = ("", 0.0)
        # Multiple relevé au relevé précédent (30 s avant), par call : le point de comparaison d'un palier
        # que seule une source de prix voit (voir confirmed_multiple)
        self._last: dict[str, float] = {}
        # Par call : heure du dernier désaccord entre les deux sources de prix (voir DOUBT_S), et heure de la
        # dernière ligne de journal à ce sujet (pas une ligne toutes les 30 s tant que le désaccord dure)
        self._doubted: dict[str, float] = {}
        self._doubt_logged: dict[str, float] = {}
        self.reload_good()

    # --- utilitaires -------------------------------------------------------------------

    def _warn(self, message: str):
        """Un même problème qui dure n'est rappelé que toutes les 10 minutes."""
        last, when = self._last_problem
        if message != last or self.clock() - when >= REMINDER_EVERY_S:
            log.warning(message)
            self._last_problem = (message, self.clock())

    def now(self) -> float:
        """Heure de pump.fun : celle de ce PC, corrigée de son écart avec celle du site."""
        return self.clock() + getattr(self.pump, "clock_offset", 0.0)

    def reload_good(self):
        rows = self.store.good_callers() if self.cfg.selection.enabled else []
        # Un seuil relevé dans config.toml s'applique tout de suite, sans attendre la prochaine sélection
        rows = [row for row in rows if row.x2_pct is None or row.x2_pct >= self.cfg.selection.min_x2_pct]
        self.good = {row.user_id: row for row in rows}
        self.good_wallets = {row.wallet: row for row in rows}

    def followed_wallets(self) -> list[str]:
        return list(dict.fromkeys([*self.good_wallets, *self.pinned]))

    def author(self, callout: Callout) -> tuple[str, str] | None:
        """Nom et réussite de l'auteur s'il est suivi, None sinon."""
        row = self.good.get(callout.user_id) or self.good_wallets.get(callout.wallet)
        if row:
            return row.name, row.reason
        account = self.pinned.get(callout.wallet)
        if account:
            return account.name, ""
        return None

    async def announce(self, text: str):
        """Message d'information sur la liste : s'il ne part pas, tant pis, le bot continue."""
        mode = self.cfg.selection.announce
        if mode == "off":
            return
        try:
            if mode == "admins":
                # La vie de la liste regarde ceux qui gèrent le channel, pas les abonnés
                if not await self.sender.send_admins(text):
                    self._warn("Announcement not delivered: no channel administrator has opened the bot in private (/start)")
            else:
                await self.sender.send(text)
        except SendError as e:
            self._warn(f"Announcement not sent: {e}")

    # --- sélection des bons callers ----------------------------------------------------

    def scan_requested(self) -> bool:
        """Une demande de scan manuel attend-elle (fichier posé par la commande /scan d'abo-bot) ?"""
        return self.scan_request is not None and self.scan_request.exists()

    def accept_scan(self):
        """
        Prend la demande de scan manuel : le fichier est supprimé (une demande = un scan) et la sélection qui démarre,
        ou celle déjà en cours, se terminera par un bilan. Fichier impossible à supprimer : le scan manuel est coupé
        jusqu'au redémarrage, sinon le bot relirait le classement sans fin.
        """
        try:
            self.scan_request.unlink(missing_ok=True)
        except OSError as e:
            self._warn(f"Manual scan request could not be cleared ({type(e).__name__}): manual scans are off until restart")
            self.scan_request = None
        self.manual_scan = True
        log.info("Manual scan of the callers requested from Telegram")

    def selection_due(self) -> bool:
        if not self.cfg.selection.enabled or self.queue:
            return False
        if self.scan_requested():
            return True  # demande manuelle : sans attendre refresh_hours
        last = float(self.store.get("selection_ts") or 0)
        return self.clock() - last >= self.cfg.selection.refresh_hours * 3600

    async def start_selection(self):
        """Relit le classement : ceux qui en sont sortis quittent la liste, les autres seront rejugés."""
        callers = await self.pump.top_callers(self.cfg.selection.top)
        if not callers:
            raise ApiError("caller ranking is empty")
        if self.scan_requested():
            self.accept_scan()  # prise seulement une fois le classement lu : en cas de panne, la demande reste
        dropped = self.store.drop_missing({c.user_id for c in callers}, self.clock())
        self.reload_good()
        for row in dropped:
            log.info("%s removed from the good callers: %s", row.name, LEFT_RANKING)
            await self.announce(format_change(row.name, row.wallet, REMOVED, LEFT_RANKING))
        self.queue.extend(callers)
        self.examined = len(callers)
        log.info("Selection: %d ranked callers to judge", len(callers))

    async def evaluate_next(self):
        """Juge un caller du classement sur ses statistiques pump.fun."""
        rule = self.cfg.selection
        caller = self.queue.popleft()
        try:
            # Une seule requête donne la période jugée et les 30 jours (régularité)
            windows = await self.pump.caller_stats_windows(caller.wallet, (rule.window, "monthly"))
            stats, month = windows[rule.window], windows["monthly"]
        except ApiError:
            self.queue.appendleft(caller)  # rejugé au prochain tour
            raise
        previous = self.store.caller(caller.user_id)
        if stats is None and previous is not None:
            # Statistiques momentanément absentes : on ne retire personne sur une panne
            log.info("%s: statistics unavailable, keeping the previous verdict", caller.name)
        else:
            verdict = judge(stats, rule, month)
            change = self.store.save_verdict(caller, stats, verdict, self.clock())
            if change:
                self.reload_good()
                log.info("%s %s the good callers: %s", caller.name, "added to" if change == ADDED else "removed from", verdict.reason)
                if self.store.get("selection_announced"):
                    await self.announce(format_change(caller.name, caller.wallet, change, verdict.reason))
        if not self.queue:
            await self.finish_selection()

    async def finish_selection(self):
        self.store.set("selection_ts", self.clock())
        good = self.store.good_callers()
        log.info("Selection finished: %d good callers out of %d examined", len(good), self.examined)
        if not self.store.get("selection_announced"):
            # La première fois, un seul message résume la liste au lieu d'une annonce par caller
            await self.announce(format_selection(good, self.examined, self.cfg.selection))
            self.store.set("selection_announced", 1)
        elif self.manual_scan:
            # Scan demandé à la main : le bilan dit qu'il est fini, même si aucun caller n'est entré ni sorti
            await self.announce(format_selection(good, self.examined, self.cfg.selection))
        self.manual_scan = False

    # --- relais des calls --------------------------------------------------------------

    async def lookup_token(self, mint: str):
        """Fiche du token, au plus lookup_timeout_s : passé ce délai le call part sans fiche (None)."""
        try:
            return await asyncio.wait_for(self.tokens.lookup(mint), self.cfg.lookup_timeout_s)
        except asyncio.TimeoutError:
            log.info("Token info for %s too slow (over %.1f s): sending the call without it", mint, self.cfg.lookup_timeout_s)
            return None

    async def publish(self, callout: Callout, caller: str, record: str, token=None, looked_up: bool = False) -> int | None:
        """Envoie le call et le note. Renvoie l'identifiant du message Telegram (None en mode console)."""
        # La fiche est normalement demandée d'avance pour tous les calls du relevé à la fois (poll_feed)
        if not looked_up:
            token = await self.lookup_token(callout.mint)
        x2_time = x2_dip = ""
        if self.cfg.x2_time:
            x2_time = x2_time_text(self.store.x2_delays(callout.user_id), self.store.x2_delays())
        if self.cfg.x2_dip:
            x2_dip = x2_dip_text(self.store.x2_dips(callout.user_id), self.store.x2_dips())
        scored = self.call_odds(callout, token)
        text = format_call(caller, callout, token, self.cfg.links, self.now(), record, x2_time, x2_dip, odds_text(scored[0]) if scored else "")
        message_id = await self.sender.send(text)
        self.store.record(callout, caller, SHOWN if self.dry else SENT, self.clock(), message_id)
        if scored:
            odds, features = scored
            self.store.save_odds(callout.id, json.dumps(features), odds.p5, odds.p10, odds.p20)
        return message_id

    def ask_agent(self, callout: Callout, caller: str, token, message_id: int | None):
        """
        Met le call en file pour l'agent IA ([agent]). Après l'envoi Telegram, jamais avant : ne fait aucun réseau, et
        une erreur ici ne doit jamais gêner le relais (le call est déjà parti, seule l'analyse manque).
        """
        if self.agent is None:
            return
        try:
            self.agent.offer(callout, caller, token, message_id)
        except Exception:
            log.exception("Unexpected error while queueing the call for the AI agent")

    def call_odds(self, callout: Callout, token):
        """
        Les chances de x5 / x10 / x20 de CE call (callsbot/odds.py) avec ses critères, ou None : option éteinte, market cap au call
        inconnue, ou erreur. Une erreur ici ne doit JAMAIS retarder ni empêcher l'envoi d'un call : la ligne est simplement omise.
        """
        if not self.cfg.odds or not callout.mcap_usd:
            return None
        try:
            row = self.store.caller(callout.user_id)  # % de x2 du caller sur 7 jours (compte épinglé sans fiche : inconnu = neutre)
            features = raw_features(
                callout.mcap_usd, stage_of(getattr(token, "graduated", None)), row.x2_pct if row else None,
                getattr(token, "holders", None), getattr(token, "liquidity_usd", None),
            )
            return predict(self.odds_model, features), features
        except Exception as e:  # noqa: BLE001
            self._warn(f"x5 / x10 / x20 odds not computed for {callout.mint}: {e}")
            return None

    async def refit_odds(self) -> bool:
        """
        Étalonne les chances sur l'histoire du bot : reprend ses calls relayés mûrs, refait les poids (calcul dans un fil à part : il ne
        retarde ni les calls ni les alertes) et garde le modèle en base. Renvoie False s'il n'y a pas encore assez de calls propres
        (`[odds] min_calls`) ou si l'étalonnage a échoué : le modèle en cours reste alors inchangé.
        """
        rows = own_rows(self.store.odds_history(self.clock() - self.cfg.odds_mature_hours * 3600))
        if len(rows) < self.cfg.odds_min_calls:
            return False
        try:
            model = await asyncio.to_thread(fit_own, load_model(None), rows, self.cfg.odds_prior_weight, self.clock())
        except Exception:
            log.exception("x5 / x10 / x20 odds could not be recalibrated: the current model is kept")
            return False
        self.odds_model = model
        self.store.set("odds_model", model.to_json())
        log.info("x5 / x10 / x20 odds recalibrated on %d of the bot's own calls (x5: %d, model built on %d calls in total)", model.own_n, sum(1 for _, m in rows if m >= 5), model.n)
        return True

    async def odds_loop(self):
        """Étalonne les chances toutes les `[odds] refit_hours` heures (et une première fois au démarrage, si le bot a assez de calls)."""
        while True:
            try:
                await self.refit_odds()
            except Exception:
                log.exception("Unexpected error while recalibrating the odds")
            await asyncio.sleep(self.cfg.odds_refit_hours * 3600)

    async def copy_to_discord(self, callout: Callout, caller: str, token):
        """
        Recopie le call sur Discord si c'est le tour de ce caller ([discord] dans config.toml).
        Après l'envoi Telegram, jamais avant, et sans jamais le gêner : un échec de Discord est
        signalé dans le journal, le call n'est pas retenté là-bas et le relais continue.
        """
        if self.mirror is None:
            return
        try:
            await self.mirror.offer(callout, caller, token)
        except DiscordError as e:
            self._warn(f"Call on {callout.mint} not copied to Discord: {e}")
        except Exception:
            log.exception("Unexpected error while copying to Discord")

    # --- canal direct ------------------------------------------------------------------

    def live_on(self) -> bool:
        """
        Le bot se fie-t-il au canal direct à cet instant ? Seulement s'il est en régime rapide (live.py), qu'il y
        a quelqu'un à suivre et que le flux a déjà été relevé une fois. Sinon le bot relève à intervalle fixe.
        """
        return (
            self.live is not None and self.holders is not None and self.live.fast()
            and bool(self.good_wallets or self.pinned) and bool(self.store.get("feed_head"))
        )

    def forget_stale(self):
        """Cesse d'attendre les calls annoncés depuis plus de AWAIT_MAX_S secondes."""
        if self.awaited:
            limit = self.now() - AWAIT_MAX_S
            self.awaited = {callout_id: ts for callout_id, ts in self.awaited.items() if ts >= limit}

    async def on_head(self, as_of: float, rows) -> None:
        """
        Un message du canal direct : les calls les plus récents du site, sans leur auteur. Ceux dont le token est
        détenu par un caller suivi (lecture de la blockchain) viennent peut-être de lui : ils sont notés comme
        attendus et le relevé du flux part tout de suite. C'est le flux qui dira l'auteur et qui fera relayer :
        une fausse alerte ne coûte qu'un relevé fait plus tôt, jamais un message faux.
        """
        if not self.live_on():
            return
        head = float(self.store.get("feed_head") or 0)
        floor = self.cfg.min_position_usd
        fresh = []
        for row in rows:
            if row.id in self._head_seen:
                continue
            self._head_seen[row.id] = None
            if row.created_ts <= head or row.flagged:
                continue  # déjà couvert par un relevé, ou masqué par le site
            if floor and row.cost_usd is not None and row.cost_usd < floor:
                continue  # sous min_position_usd : le flux ne le montrera pas
            fresh.append(row)
        while len(self._head_seen) > HEAD_SEEN_MAX:
            del self._head_seen[next(iter(self._head_seen))]
        if not fresh:
            return
        wallets = self.followed_wallets()
        try:
            held = await self.holders.held(wallets, sorted({row.mint for row in fresh}))
        except HoldersError as e:
            # Sans réponse de la blockchain on ne sait pas : dans le doute on relève, au rythme d'avant
            self._warn(f"Live channel: cannot tell who holds the new tokens ({e}); polling at the regular pace meanwhile")
            suspects = fresh
        else:
            # Un caller suivi détient le token et n'a pas encore de call dessus : ce call est peut-être le sien
            suspects = [
                row for row in fresh
                if any((wallet, row.mint) in held and not self.store.called(wallet, row.mint) for wallet in wallets)
            ]
        for row in suspects:
            self.awaited[row.id] = row.created_ts
        if suspects:
            self.live_alarms += len(suspects)
            self._wake.set()

    def turn_due(self) -> bool:
        """Canal direct en régime rapide : y a-t-il une raison d'interroger pump.fun maintenant ?"""
        if self.awaited or self.pending or self.selection_due():
            return True
        now = self.steady()
        if now - self._last_feed >= self.cfg.live.idle_s:
            return True  # relevé de fond : le filet si le canal direct a manqué un call
        return bool(self.queue) and now - self._last_stats >= LIVE_STATS_GAP_S

    async def wait_turn(self, tick_s: float = 1.0):
        """
        Canal direct en régime rapide : le relevé n'a plus à tourner sans cesse. On attend une raison d'interroger
        pump.fun (turn_due). Comme aucune requête n'est partie depuis un moment, celle du call attendu part alors
        sans attendre son tour. Sans canal direct, ou s'il n'est plus rapide, on n'attend rien : le relevé repart
        aussitôt, à l'intervalle habituel.
        """
        while self.live_on():
            self.forget_stale()
            if self.turn_due():
                return
            self._wake.clear()
            try:
                # Réveil au plus tard dans tick_s : c'est aussi le délai pour remarquer que le canal a ralenti
                await asyncio.wait_for(self._wake.wait(), tick_s)
            except asyncio.TimeoutError:
                pass

    async def poll_feed(self) -> int:
        """Relève les nouveaux calls du site et relaie ceux des callers suivis. Renvoie le nombre relayé."""
        head = float(self.store.get("feed_head") or 0)
        first_run = head == 0
        self.forget_stale()
        # Calls annoncés par le canal direct : on les prend même si le flux les montre après un call plus récent
        # (le site dit lui-même qu'un call peut y paraître en retard, sous des calls créés après lui)
        awaited = set(self.awaited)
        collected: list[Callout] = []
        token = ""
        pages = 0
        for _ in range(MAX_FEED_PAGES):
            pages += 1
            items, token = await self.pump.feed_new(token, self.cfg.min_position_usd)
            self._last_feed = self.steady()
            for c in items:
                self.awaited.pop(c.id, None)  # vu dans le flux : plus à attendre
            fresh = [c for c in items if c.created_ts > head or c.id in awaited]
            collected += fresh
            # Page entamée par des calls déjà vus : tout ce qui est nouveau a été lu
            if first_run or len(fresh) < len(items) or not items or not token:
                break
        else:
            oldest = min(c.created_ts for c in collected)
            log.warning(
                "Too many calls since the last poll: those published between %s and %s were not read",
                time.strftime("%H:%M:%S", time.localtime(head)), time.strftime("%H:%M:%S", time.localtime(oldest)),
            )
        self.polls += 1
        self._feed_busy = pages > 1
        if collected:
            # Jamais en arrière : un call attendu peut être plus ancien que le dernier relevé
            self.store.set("feed_head", max(head, max(c.created_ts for c in collected)))
            # Lu par le Memebot, qui date les calls avec la même horloge que ce bot
            self.store.set("clock_offset", f"{getattr(self.pump, 'clock_offset', 0.0):.1f}")
        if first_run:
            log.info("Call feed: tracking started, calls already published are ignored")
            return 0

        followed = [c for c in collected if self.author(c)]
        known = self.store.known([c.id for c in followed]) | {c.id for c in self.pending}
        # Du plus ancien au plus récent, pour que le channel garde l'ordre des calls
        todo = self.pending + sorted((c for c in followed if c.id not in known), key=lambda c: c.created_ts)
        self.pending = []
        sent = 0
        # Les fiches de tous les calls à envoyer sont demandées en même temps : plusieurs calls dans le même
        # relevé n'attendent plus les fiches les uns des autres. L'envoi, lui, garde l'ordre des calls.
        wanted = [c for c in todo if self.author(c) and self.now() - c.created_ts <= self.cfg.max_age_min * 60]
        tokens = dict(zip((c.id for c in wanted), await asyncio.gather(*(self.lookup_token(c.mint) for c in wanted))))
        for i, callout in enumerate(todo):
            author = self.author(callout)
            if author is None:
                continue  # retiré de la liste entre-temps
            caller, record = author
            age = self.now() - callout.created_ts
            if age > self.cfg.max_age_min * 60:
                self.store.record(callout, caller, TOO_OLD, self.clock())
                log.info("%s: call on %s too old (%.0f min), not sent", caller, callout.mint, age / 60)
                continue
            if self.cfg.only_migrated:
                # [polling] only_migrated : seuls les tokens déjà sortis de la bonding curve passent. Stade inconnu
                # (pas de fiche, fiche trop lente, launchpad que la fiche ne décrit pas) : écarté aussi, pour ne
                # jamais envoyer un token sur la courbe par erreur.
                stage = getattr(tokens.get(callout.id), "graduated", None)
                if stage is not True:
                    self.store.record(callout, caller, NOT_MIGRATED, self.clock())
                    why = "still on the bonding curve" if stage is False else "stage unknown"
                    log.info("%s: call on %s not sent (%s, only migrated tokens are relayed)", caller, callout.mint, why)
                    continue
            try:
                message_id = await self.publish(callout, caller, record, tokens.get(callout.id), looked_up=callout.id in tokens)
            except SendError as e:
                if e.rejected:
                    # Telegram refuse ce message-là : le garder en attente bloquerait tous les calls suivants
                    self.store.record(callout, caller, REJECTED, self.clock())
                    self._warn(f"Call by {caller} on {callout.mint} rejected by Telegram, skipped: {e}")
                    continue
                self._warn(f"Call by {caller} on {callout.mint} not sent: {e}")
                self.pending = todo[i:]  # retentés au prochain relevé, dans le même ordre
                break
            sent += 1
            self.sent += 1
            via = ""
            if callout.id in awaited:
                self.live_hits += 1
                via = " (live channel)"
            log.info("%s: call on %s sent %.1f s after it was published%s", caller, callout.mint, age, via)
            self.ask_agent(callout, caller, tokens.get(callout.id), message_id)
            await self.copy_to_discord(callout, caller, tokens.get(callout.id))
        return sent

    # --- paliers atteints --------------------------------------------------------------

    async def send_alert(self, call: TrackedCall, reached: float, multiple: float, now: float):
        """
        L'alerte d'un palier, en réponse au call : avec l'image du call pour les gros paliers, ou sa
        vidéo si [alerts] video est activé. La vidéo et l'image ne sont qu'un plus : si la vidéo
        manque ou est refusée, l'alerte part avec l'image ; sans image non plus, en texte.
        """
        text = format_milestone(call, reached, multiple, self.cfg.links, now)
        image_from = self.cfg.alerts.image_from
        if self.cards is not None and image_from and reached >= image_from:
            card = await self.cards.build(call, reached, multiple, now, video=self.cfg.alerts.video)
            if card and card.video:
                try:
                    await self.sender.send_video(
                        card.video, text, reply_to=call.message_id, thumbnail=card.thumbnail,
                        duration_s=card.duration_s, size=card.size,
                    )
                    return
                except SendError as e:
                    self._warn(f"Video for the ×{reached:g} alert on {call.mint} not sent: {e}")
            if card:
                try:
                    await self.sender.send_photo(card.image, text, reply_to=call.message_id)
                    return
                except SendError as e:
                    self._warn(f"Image for the ×{reached:g} alert on {call.mint} not sent: {e}")
        await self.sender.send(text, reply_to=call.message_id)

    async def confirmed_multiple(self, call: TrackedCall, multiple: float, previous: float | None) -> float | None:
        """
        Second avis sur un relevé qui franchit un palier : le multiple à retenir, ou None si le relevé n'est
        pas confirmé (rien n'est alors annoncé ni noté). previous : le multiple du relevé précédent, s'il y en a un.

        Pourquoi : le 4 octobre 2026, UN relevé d'UNE source a donné ×1 724 297 pour un token resté sous ×1,4,
        et l'alerte ×20 est partie. Un palier annoncé à tort est une fausse information dans le channel.

        La règle : un palier n'est annoncé que sur un prix proche d'un autre prix, à [alerts] confirm_ratio près (×2).
        - Les deux sources connaissent le token : l'autre prix est celui de l'autre source, au même instant.
          D'accord : on retient le prix de la source habituelle, relu à l'instant (rien de plus strict qu'avant
          quand tout va bien). Pas d'accord : le relevé est ignoré et le journal donne les deux prix, pour
          savoir laquelle s'est trompée. Pendant DOUBT_S ensuite, une source seule ne suffit plus pour ce call.
        - Une seule source le connaît (1 token suivi sur 10, souvent les tout nouveaux ; mesuré le 7 octobre
          2026) ou l'autre ne répond pas : l'autre prix est celui du relevé précédent, 30 s avant. Proche :
          annoncé tout de suite. Bond de plus de ×2 en un relevé, ou pas de relevé précédent : on s'en tient au
          relevé précédent, et c'est le relevé suivant qui tranche (30 s de retard sur un vrai bond).
        """
        ratio = self.cfg.alerts.confirm_ratio
        if not ratio:
            return multiple
        quotes = await self.prices.quotes(call.mint)
        if len(quotes) >= 2:
            low, high = min(quotes, key=lambda q: q.usd), max(quotes, key=lambda q: q.usd)
            if high.usd > low.usd * ratio:
                self._doubted[call.callout_id] = self.clock()
                if self.clock() - self._doubt_logged.get(call.callout_id, 0.0) >= REMINDER_EVERY_S:
                    self._doubt_logged[call.callout_id] = self.clock()
                    log.warning(
                        "%s: price of %s not confirmed, milestone not announced: %s says $%.6g (×%.2f), %s says $%.6g"
                        " (×%.2f), more than ×%g apart",
                        call.caller, call.mint, high.source, high.usd, high.usd / call.price_usd,
                        low.source, low.usd, low.usd / call.price_usd, ratio,
                    )
                return None
            self._doubted.pop(call.callout_id, None)
            return quotes[0].usd / call.price_usd
        if self.clock() - self._doubted.get(call.callout_id, -DOUBT_S) < DOUBT_S:
            return None  # les deux sources se contredisaient il y a peu sur ce call : une seule ne suffit pas
        current = quotes[0].usd / call.price_usd if quotes else multiple
        self._last[call.callout_id] = current
        if previous is not None and current <= previous * ratio:
            return current
        log.info(
            "%s: ×%.2f on %s seen by one price source only (previous reading: %s), waiting for the next reading",
            call.caller, current, call.mint, "none" if previous is None else f"×{previous:.2f}",
        )
        return previous

    async def check_milestones(self) -> int:
        """Compare le prix des calls relayés à leur prix au call. Renvoie le nombre d'alertes envoyées."""
        multiples = self.cfg.alerts.multiples
        now = self.now()
        calls = self.store.tracked_calls(now - self.cfg.alerts.track_hours * 3600, multiples[-1])
        # Ce qui est gardé en mémoire par call ne sert que tant que le call est suivi
        tracked = {call.callout_id for call in calls}
        self._last = {key: value for key, value in self._last.items() if key in tracked}
        self._doubted = {key: value for key, value in self._doubted.items() if key in tracked}
        self._doubt_logged = {key: value for key, value in self._doubt_logged.items() if key in tracked}
        if not calls:
            return 0
        prices = await self.prices.usd([call.mint for call in calls])
        alerts = 0
        for call in calls:
            price = prices.get(call.mint)
            if not price:
                continue
            multiple = price / call.price_usd
            previous, self._last[call.callout_id] = self._last.get(call.callout_id), multiple
            reached = max((m for m in multiples if m <= multiple), default=0.0)
            if reached > call.milestone:
                # Avant d'annoncer : second avis ([alerts] confirm_ratio). Un relevé non confirmé n'est même pas noté
                multiple = await self.confirmed_multiple(call, multiple, previous)
                if multiple is None:
                    continue
                reached = max((m for m in multiples if m <= multiple), default=0.0)
            if reached <= call.milestone:
                self.store.save_progress(call.callout_id, multiple, now)
                continue
            # Un bond de x1 à x6 donne une seule alerte, celle du palier le plus haut franchi
            try:
                await self.send_alert(call, reached, multiple, now)
            except SendError as e:
                self._warn(f"×{reached:g} alert on {call.mint} not sent: {e}")
                self.store.save_progress(call.callout_id, multiple, now)
                continue
            self.store.save_progress(call.callout_id, multiple, now, milestone=reached)
            alerts += 1
            self.alerts += 1
            log.info("%s: ×%g reached on %s (×%.2f)", call.caller, reached, call.mint, multiple)
        return alerts

    # --- boucles -----------------------------------------------------------------------

    async def step(self):
        """Une action auprès de pump.fun : la sélection quand elle est due, sinon le flux."""
        if self.selection_due():
            await self.start_selection()
            return
        if self.scan_requested():
            if self.queue:
                self.accept_scan()  # une sélection tourne déjà : c'est elle qui répond à la demande
            else:
                # Sélection désactivée ([selection] enabled = false) : la demande ne peut pas être servie
                self._warn("Manual scan requested but the caller selection is disabled ([selection] enabled)")
                self.accept_scan()
                self.manual_scan = False
        if self.live_on():
            # Canal direct : le flux part dès qu'il a une raison (call attendu, envoi à retenter, relevé de fond dû) ;
            # les statistiques n'occupent que les creux
            feed_due = bool(self.awaited or self.pending) or self.steady() - self._last_feed >= self.cfg.live.idle_s
            if self.queue and not feed_due:
                self._last_stats = self.steady()
                await self.evaluate_next()
                return
            await self.poll_feed()
            return
        # Le flux passe avant les statistiques : FEED_PER_STATS relevés pour une requête de statistiques
        # quand il y a des callers à relayer (un sur un sinon), et jamais de statistiques si le flux a du retard
        feed_per_stats = FEED_PER_STATS if (self.good or self.pinned) else 1
        if self.queue and self._feed_streak >= feed_per_stats and not self._feed_busy:
            self._feed_streak = 0
            self._last_stats = self.steady()
            await self.evaluate_next()
            return
        self._feed_streak += 1
        await self.poll_feed()

    def slow_down(self):
        """Premier blocage à une cadence rapide : le bot repasse à SAFE_INTERVAL_S jusqu'au prochain démarrage."""
        gap = getattr(self.pump, "min_gap_s", None)
        if gap is not None and gap < SAFE_INTERVAL_S:
            self.pump.min_gap_s = SAFE_INTERVAL_S
            log.warning(
                "Polling interval raised from %.1f s to %.0f s until the next restart (pump.fun blocked the fast rate)",
                gap, SAFE_INTERVAL_S,
            )

    async def pump_loop(self):
        failures = 0
        last_heartbeat = self.clock()
        while True:
            pause = 0.0
            try:
                await self.wait_turn()
                await self.step()
                if failures:
                    log.info("pump.fun is responding again")
                failures = 0
            except RateLimited as e:
                pause = min(max(e.retry_after, self.cfg.interval_s), MAX_PAUSE_S)
                log.warning("pump.fun is rate limiting: pausing for %.0f s", pause)
                self.slow_down()
            except ApiError as e:
                failures += 1
                pause = min(self.cfg.interval_s * 2 ** min(failures, 5), 300.0)
                self._warn(f"Poll failed: {e}")
            except Exception:
                # Une erreur imprévue ne doit pas arrêter le bot
                failures += 1
                pause = 60.0
                log.exception("Unexpected error")
            if pause:
                await asyncio.sleep(pause)

            if self.clock() - last_heartbeat >= HEARTBEAT_EVERY_S:
                last_heartbeat = self.clock()
                log.info(
                    "Still running: %d good callers, %d polls, %d calls relayed, %d alerts since launch",
                    len(self.good), self.polls, self.sent, self.alerts,
                )
                if self.live is not None:
                    fast_s = getattr(self.live, "fast_s", 0.0)
                    log.info(
                        "Live channel: fast for %.0f min of the last hour; since launch %d calls relayed through it,"
                        " %d early polls asked",
                        (fast_s - self._fast_mark) / 60, self.live_hits, self.live_alarms,
                    )
                    self._fast_mark = fast_s

    async def milestone_loop(self):
        while True:
            try:
                await self.check_milestones()
            except Exception:
                log.exception("Unexpected error while tracking prices")
            await asyncio.sleep(self.cfg.alerts.check_s)

    async def run(self):
        followed = [f"{len(self.good)} good callers"] if self.cfg.selection.enabled else []
        followed += [account.name for account in self.cfg.accounts]
        log.info("Following %s; one poll every %.0f s", ", ".join(followed), self.cfg.interval_s)
        loops = [self.pump_loop(), self.milestone_loop()]
        if self.live is not None:
            log.info(
                "Live channel enabled: while it is fast, the feed is polled when a followed caller may have called,"
                " and every %.0f s otherwise", self.cfg.live.idle_s,
            )
            loops.append(self.live.run())
        if self.cfg.odds:
            loops.append(self.odds_loop())  # les chances de x5 / x10 / x20 s'étalonnent toutes seules
        await asyncio.gather(*loops)
