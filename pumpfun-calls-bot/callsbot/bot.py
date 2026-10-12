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
from .message import format_call, format_change, format_milestone, format_selection, x2_dip_text, x2_time_text
from .odds import fit_own, load_model, odds_text, own_rows, predict, raw_features, stage_of
from .pumpfun import ApiError, Callout, Caller, RateLimited
from .selection import judge
from .store import ADDED, LEFT_RANKING, REMOVED, SENT, SHOWN, TOO_OLD, CallerRow, Store, TrackedCall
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


class Bot:
    def __init__(
        self, cfg: Config, pump, tokens, prices, sender, store: Store, dry: bool = False, clock=time.time,
        cards=None, mirror=None,
    ):
        self.cards = cards  # fabrique des images et vidéos de calls (None : alertes en texte seulement)
        self.mirror = mirror  # copie d'une partie des calls vers Discord (None : rien ne part sur Discord)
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
        self.examined = 0
        self.pending: list[Callout] = []  # calls dont l'envoi a échoué, à retenter
        self.pinned = {account.wallet: account for account in cfg.accounts}
        self.good: dict[str, CallerRow] = {}
        self.good_wallets: dict[str, CallerRow] = {}
        # Relevés du flux depuis la dernière requête de statistiques (grand au départ : on commence par les statistiques)
        self._feed_streak = 99
        self._feed_busy = False  # le dernier relevé a dû lire plusieurs pages
        self._last_problem = ("", 0.0)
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
                    self._warn("Annonce non remise : aucun administrateur du channel n'a ouvert le bot en privé (/start)")
            else:
                await self.sender.send(text)
        except SendError as e:
            self._warn(f"Annonce non envoyée : {e}")

    # --- sélection des bons callers ----------------------------------------------------

    def selection_due(self) -> bool:
        if not self.cfg.selection.enabled or self.queue:
            return False
        last = float(self.store.get("selection_ts") or 0)
        return self.clock() - last >= self.cfg.selection.refresh_hours * 3600

    async def start_selection(self):
        """Relit le classement : ceux qui en sont sortis quittent la liste, les autres seront rejugés."""
        callers = await self.pump.top_callers(self.cfg.selection.top)
        if not callers:
            raise ApiError("classement des callers vide")
        dropped = self.store.drop_missing({c.user_id for c in callers}, self.clock())
        self.reload_good()
        for row in dropped:
            log.info("%s retiré des bons callers : %s", row.name, LEFT_RANKING)
            await self.announce(format_change(row.name, row.wallet, REMOVED, LEFT_RANKING))
        self.queue.extend(callers)
        self.examined = len(callers)
        log.info("Sélection : %d callers du classement à juger", len(callers))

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
            log.info("%s : statistiques indisponibles, verdict précédent conservé", caller.name)
        else:
            verdict = judge(stats, rule, month)
            change = self.store.save_verdict(caller, stats, verdict, self.clock())
            if change:
                self.reload_good()
                log.info("%s %s aux bons callers : %s", caller.name, "ajouté" if change == ADDED else "retiré", verdict.reason)
                if self.store.get("selection_announced"):
                    await self.announce(format_change(caller.name, caller.wallet, change, verdict.reason))
        if not self.queue:
            await self.finish_selection()

    async def finish_selection(self):
        self.store.set("selection_ts", self.clock())
        good = self.store.good_callers()
        log.info("Sélection terminée : %d bons callers sur %d examinés", len(good), self.examined)
        if not self.store.get("selection_announced"):
            # La première fois, un seul message résume la liste au lieu d'une annonce par caller
            await self.announce(format_selection(good, self.examined, self.cfg.selection))
            self.store.set("selection_announced", 1)

    # --- relais des calls --------------------------------------------------------------

    async def lookup_token(self, mint: str):
        """Fiche du token, au plus lookup_timeout_s : passé ce délai le call part sans fiche (None)."""
        try:
            return await asyncio.wait_for(self.tokens.lookup(mint), self.cfg.lookup_timeout_s)
        except asyncio.TimeoutError:
            log.info("Fiche de %s trop lente (plus de %.1f s) : le call part sans elle", mint, self.cfg.lookup_timeout_s)
            return None

    async def publish(self, callout: Callout, caller: str, record: str, token=None, looked_up: bool = False):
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
            self._warn(f"Chances de x5 / x10 / x20 non calculées pour {callout.mint} : {e}")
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
            log.exception("Étalonnage des chances de x5 / x10 / x20 impossible : le modèle en cours est gardé")
            return False
        self.odds_model = model
        self.store.set("odds_model", model.to_json())
        log.info("Chances de x5 / x10 / x20 étalonnées sur %d calls du bot (x5 : %d, modèle sur %d calls au total)", model.own_n, sum(1 for _, m in rows if m >= 5), model.n)
        return True

    async def odds_loop(self):
        """Étalonne les chances toutes les `[odds] refit_hours` heures (et une première fois au démarrage, si le bot a assez de calls)."""
        while True:
            try:
                await self.refit_odds()
            except Exception:
                log.exception("Erreur inattendue pendant l'étalonnage des chances")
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
            self._warn(f"Call sur {callout.mint} non recopié sur Discord : {e}")
        except Exception:
            log.exception("Erreur inattendue pendant la copie vers Discord")

    async def poll_feed(self) -> int:
        """Relève les nouveaux calls du site et relaie ceux des callers suivis. Renvoie le nombre relayé."""
        head = float(self.store.get("feed_head") or 0)
        first_run = head == 0
        collected: list[Callout] = []
        token = ""
        pages = 0
        for _ in range(MAX_FEED_PAGES):
            pages += 1
            items, token = await self.pump.feed_new(token, self.cfg.min_position_usd)
            fresh = [c for c in items if c.created_ts > head]
            collected += fresh
            # Page entamée par des calls déjà vus : tout ce qui est nouveau a été lu
            if first_run or len(fresh) < len(items) or not items or not token:
                break
        else:
            oldest = min(c.created_ts for c in collected)
            log.warning(
                "Trop de calls depuis le dernier relevé : ceux publiés entre %s et %s n'ont pas été lus",
                time.strftime("%H:%M:%S", time.localtime(head)), time.strftime("%H:%M:%S", time.localtime(oldest)),
            )
        self.polls += 1
        self._feed_busy = pages > 1
        if collected:
            self.store.set("feed_head", max(c.created_ts for c in collected))
            # Lu par le Memebot, qui date les calls avec la même horloge que ce bot
            self.store.set("clock_offset", f"{getattr(self.pump, 'clock_offset', 0.0):.1f}")
        if first_run:
            log.info("Flux des calls : suivi démarré, les calls déjà publiés sont ignorés")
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
                log.info("%s : call sur %s trop ancien (%.0f min), non envoyé", caller, callout.mint, age / 60)
                continue
            try:
                await self.publish(callout, caller, record, tokens.get(callout.id), looked_up=callout.id in tokens)
            except SendError as e:
                self._warn(f"Call de {caller} sur {callout.mint} non envoyé : {e}")
                self.pending = todo[i:]  # retentés au prochain relevé, dans le même ordre
                break
            sent += 1
            self.sent += 1
            log.info("%s : call sur %s envoyé %.0f s après sa publication", caller, callout.mint, age)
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
                    self._warn(f"Vidéo de l'alerte ×{reached:g} sur {call.mint} non envoyée : {e}")
            if card:
                try:
                    await self.sender.send_photo(card.image, text, reply_to=call.message_id)
                    return
                except SendError as e:
                    self._warn(f"Image de l'alerte ×{reached:g} sur {call.mint} non envoyée : {e}")
        await self.sender.send(text, reply_to=call.message_id)

    async def check_milestones(self) -> int:
        """Compare le prix des calls relayés à leur prix au call. Renvoie le nombre d'alertes envoyées."""
        multiples = self.cfg.alerts.multiples
        now = self.now()
        calls = self.store.tracked_calls(now - self.cfg.alerts.track_hours * 3600, multiples[-1])
        if not calls:
            return 0
        prices = await self.prices.usd([call.mint for call in calls])
        alerts = 0
        for call in calls:
            price = prices.get(call.mint)
            if not price:
                continue
            multiple = price / call.price_usd
            reached = max((m for m in multiples if m <= multiple), default=0.0)
            if reached <= call.milestone:
                self.store.save_progress(call.callout_id, multiple, now)
                continue
            # Un bond de x1 à x6 donne une seule alerte, celle du palier le plus haut franchi
            try:
                await self.send_alert(call, reached, multiple, now)
            except SendError as e:
                self._warn(f"Alerte ×{reached:g} sur {call.mint} non envoyée : {e}")
                self.store.save_progress(call.callout_id, multiple, now)
                continue
            self.store.save_progress(call.callout_id, multiple, now, milestone=reached)
            alerts += 1
            self.alerts += 1
            log.info("%s : ×%g atteint sur %s (×%.2f)", call.caller, reached, call.mint, multiple)
        return alerts

    # --- boucles -----------------------------------------------------------------------

    async def step(self):
        """Une action auprès de pump.fun : la sélection quand elle est due, sinon le flux."""
        if self.selection_due():
            await self.start_selection()
            return
        # Le flux passe avant les statistiques : FEED_PER_STATS relevés pour une requête de statistiques
        # quand il y a des callers à relayer (un sur un sinon), et jamais de statistiques si le flux a du retard
        feed_per_stats = FEED_PER_STATS if (self.good or self.pinned) else 1
        if self.queue and self._feed_streak >= feed_per_stats and not self._feed_busy:
            self._feed_streak = 0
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
                "Cadence ramenée de %.1f s à %.0f s jusqu'au prochain démarrage (pump.fun a bloqué la cadence rapide)",
                gap, SAFE_INTERVAL_S,
            )

    async def pump_loop(self):
        failures = 0
        last_heartbeat = self.clock()
        while True:
            pause = 0.0
            try:
                await self.step()
                if failures:
                    log.info("pump.fun répond de nouveau")
                failures = 0
            except RateLimited as e:
                pause = min(max(e.retry_after, self.cfg.interval_s), MAX_PAUSE_S)
                log.warning("pump.fun limite les requêtes : pause de %.0f s", pause)
                self.slow_down()
            except ApiError as e:
                failures += 1
                pause = min(self.cfg.interval_s * 2 ** min(failures, 5), 300.0)
                self._warn(f"Relevé impossible : {e}")
            except Exception:
                # Une erreur imprévue ne doit pas arrêter le bot
                failures += 1
                pause = 60.0
                log.exception("Erreur inattendue")
            if pause:
                await asyncio.sleep(pause)

            if self.clock() - last_heartbeat >= HEARTBEAT_EVERY_S:
                last_heartbeat = self.clock()
                log.info(
                    "Toujours en marche : %d bons callers, %d relevés, %d calls relayés, %d alertes depuis le lancement",
                    len(self.good), self.polls, self.sent, self.alerts,
                )

    async def milestone_loop(self):
        while True:
            try:
                await self.check_milestones()
            except Exception:
                log.exception("Erreur inattendue pendant le suivi des prix")
            await asyncio.sleep(self.cfg.alerts.check_s)

    async def run(self):
        followed = [f"{len(self.good)} bons callers"] if self.cfg.selection.enabled else []
        followed += [account.name for account in self.cfg.accounts]
        log.info("Suivi de %s ; un relevé toutes les %.0f s", ", ".join(followed), self.cfg.interval_s)
        loops = [self.pump_loop(), self.milestone_loop()]
        if self.cfg.odds:
            loops.append(self.odds_loop())  # les chances de x5 / x10 / x20 s'étalonnent toutes seules
        await asyncio.gather(*loops)
