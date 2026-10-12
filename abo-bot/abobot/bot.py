"""
Le portier : il donne l'essai gratuit aux nouveaux, vend l'abonnement en SOL, laisse
entrer ceux qui sont à jour et sort ceux qui ne le sont plus.
"""

from __future__ import annotations

import html
import logging
import time
from decimal import Decimal

from . import callsinfo
from .callsinfo import CallsDbError
from .config import LAMPORTS_PER_SOL, Config, Plan
from .solana import MAX_PAGES, PAGE, Payment, RpcError
from .store import TRIAL, Member, Store
from .telegram import TelegramError

log = logging.getLogger("bot")

DAY_S = 86400.0
# Chaque commande reçoit un montant à elle : le prix plus un multiple de 0,0001 SOL
AMOUNT_STEP = 100_000
# Un montant n'est pas redonné à quelqu'un d'autre pendant ce délai, et un paiement en
# retard est encore attribué à sa commande pendant ce délai
MATCH_WINDOW_S = DAY_S
# En dessous, un versement non attribué est du bruit (poussières, publicités) : pas d'alerte
DUST_LAMPORTS = 10_000_000
# Plus long qu'un /gift ne peut offrir : au-delà, c'est une faute de frappe (ou « inf », qui ferait planter les dates)
MAX_GIFT_DAYS = 3650
ADMINS_REFRESH_S = 600.0
# Une transaction que le RPC ne retrouve pas est abandonnée après ce nombre d'essais
MAX_TX_ATTEMPTS = 20


# Anciens noms français des commandes, toujours acceptés : nom reçu -> nom principal (anglais)
COMMAND_ALIASES = {
    "/payer": "/pay", "/abonnement": "/subscription", "/prix": "/price", "/abonnes": "/members",
    "/offrir": "/gift", "/retirer": "/remove", "/etat": "/status", "/aide": "/help", "/scanner": "/scan",
}


def fmt_sol(lamports: int) -> str:
    return format((Decimal(lamports) / LAMPORTS_PER_SOL).normalize(), "f")


def fmt_left(seconds: float) -> str:
    minutes = max(int(seconds // 60), 1)
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h" if hours else f"{days} d"
    if hours:
        return f"{hours} h {mins} min" if mins else f"{hours} h"
    return f"{mins} min"


def fmt_days(days: float) -> str:
    return f"{days:g} day" + ("s" if days != 1 else "")


def fmt_date(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def is_present(member: dict) -> bool:
    """Lit un ChatMember de Telegram : la personne est-elle dans le groupe ?"""
    status = member.get("status")
    return status in ("member", "administrator", "creator") or (status == "restricted" and bool(member.get("is_member")))


def button(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


class Bot:
    def __init__(self, cfg: Config, tg, rpc, store: Store, now=None):
        self.cfg = cfg
        self.tg = tg
        self.rpc = rpc
        self.store = store
        self.now = now or tg.now
        self.chat_id = 0
        self.chat_type = ""
        self.chat_title = ""
        self.username = ""
        self.public = False
        self.admins: set[int] = set()
        self.owner_id = 0
        self.admins_ts = 0.0
        self._stuck: tuple[str, int] = ("", 0)

    # --- démarrage ---

    async def setup(self):
        """Vérifie le token et le groupe. Lève TelegramError si l'un des deux est faux."""
        me = await self.tg.call("getMe")
        self.username = me.get("username") or ""
        chat = await self.tg.call("getChat", {"chat_id": self.cfg.telegram_chat_id})
        self.chat_id = chat["id"]
        self.chat_type = chat.get("type") or ""
        self.chat_title = chat.get("title") or "the group"
        self.public = bool(chat.get("username"))
        await self.refresh_admins(force=True)

    async def refresh_admins(self, force: bool = False):
        """Les administrateurs du groupe ne paient pas et commandent le bot."""
        if not force and self.now() - self.admins_ts < ADMINS_REFRESH_S:
            return
        try:
            admins = await self.tg.call("getChatAdministrators", {"chat_id": self.chat_id})
        except TelegramError as e:
            if not self.admins_ts:
                raise
            log.warning("Administrator list not refreshed: %s", e)
            return
        self.admins = {a["user"]["id"] for a in admins}
        owners = [a["user"]["id"] for a in admins if a.get("status") == "creator"]
        self.owner_id = owners[0] if owners else 0
        self.admins_ts = self.now()

    @property
    def is_group(self) -> bool:
        return self.chat_type in ("group", "supergroup")

    @property
    def place(self) -> str:
        return "group" if self.is_group else "channel"

    # --- envois ---

    async def dm(self, user_id: int, text: str, buttons: list[list[dict]] | None = None) -> bool:
        """Message privé. False si la personne n'a jamais ouvert le bot ou l'a bloqué."""
        try:
            await self.tg.send(user_id, text, buttons)
            return True
        except TelegramError as e:
            if not e.unreachable_user:
                log.warning("Private message to %s not sent: %s", user_id, e)
            return False

    async def tell_owner(self, text: str):
        if self.owner_id and not await self.dm(self.owner_id, text):
            log.warning("The group owner has not opened the bot in private: message not delivered")

    def help_line(self) -> str:
        return f"\n\nAny problem? Contact {html.escape(self.cfg.contact)}." if self.cfg.contact else ""

    def plan_buttons(self) -> list[list[dict]]:
        return [[button(f"{p.label} · {fmt_sol(p.lamports)} SOL", f"plan:{i}")] for i, p in enumerate(self.cfg.plans)]

    def prices_text(self) -> str:
        return "\n".join(f"• {html.escape(p.label)}: <b>{fmt_sol(p.lamports)} SOL</b>" for p in self.cfg.plans)

    def status_text(self, m: Member, now: float) -> str:
        if m.until <= now:
            return "⛔ Your access has ended."
        kind = "✅ Active subscription" if m.paid else "🎁 Free trial"
        return f"{kind}: <b>{fmt_left(m.until - now)}</b> left (until {fmt_date(m.until)})."

    # --- accès ---

    @property
    def deposit_required(self) -> bool:
        """true : l'essai n'est plus gratuit, il s'active en versant le dépôt (trial_deposit_sol)."""
        return self.cfg.trial_days > 0 and self.cfg.trial_deposit_lamports > 0

    def start_trial(self, m: Member, now: float) -> bool:
        """
        Donne l'essai gratuit à qui ne l'a jamais eu. Une seule fois par compte Telegram.
        Avec un dépôt exigé, rien n'est donné ici : l'essai démarre quand le dépôt est reçu (credit_trial).
        """
        if m.trial_used or self.cfg.trial_days <= 0 or self.deposit_required:
            return False
        m.trial_used, m.until, m.reminded_h = 1, now + self.cfg.trial_days * DAY_S, None
        self.store.update(m.user_id, trial_used=1, until=m.until, reminded_h=None)
        log.info("Free trial started for %s (%s)", m.shown, m.user_id)
        return True

    async def in_chat(self, m: Member) -> bool:
        """Demande à Telegram si la personne est dans le groupe et le note."""
        try:
            present = is_present(await self.tg.call("getChatMember", {"chat_id": self.chat_id, "user_id": m.user_id}))
        except TelegramError:
            return bool(m.in_chat)
        if present != bool(m.in_chat):
            m.in_chat = int(present)
            self.store.update(m.user_id, in_chat=m.in_chat)
        return present

    async def invite(self, m: Member) -> str | None:
        """Lien d'entrée valable pour une seule personne. L'ancien lien de ce membre est annulé."""
        try:
            if m.invite_link:
                try:
                    await self.tg.call("revokeChatInviteLink", {"chat_id": self.chat_id, "invite_link": m.invite_link})
                except TelegramError:
                    pass  # déjà annulé ou supprimé à la main
            link = await self.tg.call(
                "createChatInviteLink", {"chat_id": self.chat_id, "member_limit": 1, "name": f"abo {m.user_id}"[:32]}
            )
        except TelegramError as e:
            log.error("Cannot create invite link (the bot must be allowed to invite): %s", e)
            return None
        m.invite_link = link["invite_link"]
        self.store.update(m.user_id, invite_link=m.invite_link)
        return m.invite_link

    async def entry_buttons(self, m: Member) -> tuple[list[list[dict]], str]:
        """Bouton d'entrée pour qui a un accès mais n'est pas dans le groupe."""
        if await self.in_chat(m):
            return [], ""
        link = await self.invite(m)
        if not link:
            return [], "\n\nI can't create your entry link right now: try again with /start." + self.help_line()
        return [[{"text": f"🚪 Enter the {self.place}", "url": link}]], "\n\nYour entry link is personal: it only works once."

    async def kick(self, user_id: int) -> bool:
        """Sort la personne sans la bannir : elle pourra revenir en payant."""
        try:
            await self.tg.call("banChatMember", {"chat_id": self.chat_id, "user_id": user_id})
        except TelegramError as e:
            log.error("Cannot remove %s (the bot must be allowed to ban): %s", user_id, e)
            return False
        self.store.update(user_id, in_chat=0)
        for _ in range(2):
            try:
                await self.tg.call("unbanChatMember", {"chat_id": self.chat_id, "user_id": user_id, "only_if_banned": True})
                break
            except TelegramError as e:
                log.error("%s was removed but is still banned, unban by hand if it lasts: %s", user_id, e)
        return True

    def needs_deposit(self, m: Member) -> bool:
        """La personne n'a jamais eu d'essai et l'essai demande un dépôt."""
        return self.deposit_required and not m.trial_used

    def trial_offer_text(self, intro: str) -> str:
        return (
            f"{intro}\n\nTo get into <b>{html.escape(self.chat_title)}</b>, activate your <b>{fmt_days(self.cfg.trial_days)}</b> trial "
            f"with a deposit of <b>{fmt_sol(self.cfg.trial_deposit_lamports)} SOL</b>.\n\n"
            "This deposit is <b>deducted from your first subscription</b>. One trial per wallet."
            f"\n\nPlans afterwards:\n{self.prices_text()}{self.help_line()}"
        )

    def trial_buttons(self) -> list[list[dict]]:
        return [[button(f"🎁 Activate trial · {fmt_sol(self.cfg.trial_deposit_lamports)} SOL", "trial")]]

    async def offer(self, m: Member, intro: str, reach_id: int | None = None):
        if self.needs_deposit(m):
            await self.dm(reach_id or m.user_id, self.trial_offer_text(intro), self.trial_buttons())
            return
        await self.dm(
            reach_id or m.user_id,
            f"{intro}\n\nTo come back to <b>{html.escape(self.chat_title)}</b>, choose a plan:\n"
            f"{self.prices_text()}{self.help_line()}",
            self.plan_buttons(),
        )

    def welcome_text(self, m: Member) -> str:
        return (
            f"👋 Welcome! You have a <b>{fmt_days(self.cfg.trial_days)} free trial</b> on "
            f"<b>{html.escape(self.chat_title)}</b>, until {fmt_date(m.until)}.\n\n"
            f"After that, access is paid:\n{self.prices_text()}\n\n"
            f"Without a subscription at the end of the trial, you are removed from the {self.place} automatically. "
            "I'll warn you beforehand."
        )

    async def on_join(self, user: dict, reach_id: int | None = None):
        """Quelqu'un est dans le groupe : il a un accès, ou droit à l'essai, ou il ressort."""
        now = self.now()
        m = self.store.touch(user, now)
        await self.refresh_admins()
        if m.user_id in self.admins:
            self.store.update(m.user_id, in_chat=1)
            return
        started = self.start_trial(m, now)
        if m.until > now:
            self.store.update(m.user_id, in_chat=1)
            if started:
                await self.dm(reach_id or m.user_id, self.welcome_text(m), [[button("💳 View plans", "plans")]])
            return
        if await self.kick(m.user_id):
            log.info("%s (%s) joined without access: removed", m.shown, m.user_id)
            if self.needs_deposit(m):
                intro = f"⛔ You don't have access yet: I removed you from the {self.place}."
            else:
                intro = f"⛔ Your access has ended: I removed you from the {self.place}."
            await self.offer(m, intro)

    async def on_join_request(self, request: dict):
        """Lien d'invitation « avec approbation » : le bot répond à la place des admins."""
        now = self.now()
        user = request["from"]
        m = self.store.touch(user, now)
        await self.refresh_admins()
        started = self.start_trial(m, now)
        allowed = m.user_id in self.admins or m.until > now
        method = "approveChatJoinRequest" if allowed else "declineChatJoinRequest"
        try:
            await self.tg.call(method, {"chat_id": self.chat_id, "user_id": m.user_id})
        except TelegramError as e:
            log.warning("Join request from %s not processed: %s", m.user_id, e)
            return
        # Telegram laisse écrire à l'auteur d'une demande même s'il n'a jamais ouvert le bot
        reach = request.get("user_chat_id") or m.user_id
        if started:
            await self.dm(reach, self.welcome_text(m), [[button("💳 View plans", "plans")]])
        elif not allowed and self.needs_deposit(m):
            await self.offer(m, "👋 Welcome!", reach)
        elif not allowed:
            await self.dm(
                reach,
                f"⛔ Your access to <b>{html.escape(self.chat_title)}</b> has ended.\n\n"
                f"Choose a plan to come back:\n{self.prices_text()}{self.help_line()}",
                self.plan_buttons(),
            )

    # --- messages privés ---

    async def cmd_start(self, user: dict):
        now = self.now()
        m = self.store.touch(user, now)
        await self.refresh_admins()
        if m.user_id in self.admins:
            await self.dm(m.user_id, self.admin_help())
            return
        if self.start_trial(m, now):
            buttons, note = await self.entry_buttons(m)
            await self.dm(m.user_id, self.welcome_text(m) + note, buttons + [[button("💳 View plans", "plans")]])
        elif m.until > now:
            buttons, note = await self.entry_buttons(m)
            label = "➕ Extend" if m.paid else "💳 View plans"
            await self.dm(m.user_id, self.status_text(m, now) + note, buttons + [[button(label, "plans")]])
        elif self.needs_deposit(m):
            await self.offer(m, "👋 Welcome!")
        else:
            intro = "⛔ Your subscription has ended." if m.paid else "⛔ Your free trial has ended."
            await self.offer(m, intro)

    async def send_plans(self, user: dict):
        now = self.now()
        m = self.store.touch(user, now)
        await self.dm(
            m.user_id,
            f"{self.status_text(m, now)}\n\nPlans for <b>{html.escape(self.chat_title)}</b>:\n{self.prices_text()}\n\n"
            "Time you buy is added to what you have left.",
            self.plan_buttons(),
        )

    def unique_amount(self, base: int, now: float) -> int:
        """Montant à envoyer pour une commande de `base` lamports : le prix plus un multiple de 0,0001 SOL, jamais déjà donné."""
        taken = self.store.unpaid_amounts(now - MATCH_WINDOW_S)
        lamports = base + AMOUNT_STEP
        while lamports in taken:
            lamports += AMOUNT_STEP
        return lamports

    def pay_text(self, head: str, lamports: int, note: str = "") -> str:
        """Consigne de paiement commune aux abonnements et au dépôt d'essai."""
        return (
            f"{head}, send <b>exactly</b>:\n\n"
            f"<code>{fmt_sol(lamports)}</code> SOL\n\nto this address (tap to copy):\n\n"
            f"<code>{self.cfg.wallet}</code>\n\n"
            "⚠️ This exact amount is how I know the payment comes from you: to the last decimal, "
            "no more, no less. Send from a wallet (Phantom, Solflare…), not from an exchange "
            f"that takes its fees out of the amount.{note}\n\n"
            f"The amount is reserved for {fmt_left(self.cfg.order_minutes * 60)}. "
            f"I confirm it automatically, about a minute after you send it.{self.help_line()}"
        )

    async def order(self, user: dict, index: int):
        if not 0 <= index < len(self.cfg.plans):
            return
        plan = self.cfg.plans[index]
        now = self.now()
        m = self.store.touch(user, now)
        expires = now + self.cfg.order_minutes * 60
        current = self.store.pending_order(m.user_id)
        # Le dépôt d'essai déjà versé est déduit (il reste toujours au moins un pas à payer)
        base = max(plan.lamports - m.credit_lamports, AMOUNT_STEP)
        if current and current.kind != TRIAL and current.label == plan.label and current.days == plan.days:
            # Même formule redemandée : même montant, pour ne pas en laisser deux en circulation
            self.store.extend_order(current.id, expires)
            lamports = current.lamports
        else:
            lamports = self.store.create_order(
                m.user_id, plan.label, plan.days, self.unique_amount(base, now), now, expires
            ).lamports
        note = ""
        if m.credit_lamports:
            note = f"\n\n🎁 Your trial deposit ({fmt_sol(m.credit_lamports)} SOL) is already deducted from this price."
        await self.dm(m.user_id, self.pay_text(f"For <b>{html.escape(plan.label)}</b>", lamports, note))

    async def order_trial(self, user: dict):
        """Bouton « Activer l'essai » : donne le montant du dépôt à envoyer."""
        now = self.now()
        m = self.store.touch(user, now)
        if not self.deposit_required or m.trial_used:
            await self.send_plans(user)
            return
        expires = now + self.cfg.order_minutes * 60
        current = self.store.pending_order(m.user_id)
        if current and current.kind == TRIAL:
            self.store.extend_order(current.id, expires)  # même dépôt redemandé : même montant
            lamports = current.lamports
        else:
            lamports = self.store.create_order(
                m.user_id, "Trial deposit", self.cfg.trial_days,
                self.unique_amount(self.cfg.trial_deposit_lamports, now), now, expires, kind=TRIAL,
            ).lamports
        note = "\n\n🎁 This deposit is deducted from your first subscription. One trial per wallet."
        head = f"To activate your <b>{fmt_days(self.cfg.trial_days)}</b> trial"
        await self.dm(m.user_id, self.pay_text(head, lamports, note))

    async def on_private(self, message: dict):
        user = message["from"]
        command, _, arg = (message.get("text") or "").strip().partition(" ")
        command = COMMAND_ALIASES.get(command.split("@")[0].lower(), command.split("@")[0].lower())
        if command == "/start":
            await self.cmd_start(user)
        elif command in ("/plans", "/pay", "/subscription", "/price"):
            await self.send_plans(user)
        elif command == "/id":
            await self.dm(user["id"], f"Your Telegram ID: <code>{user['id']}</code>")
        elif command in ("/members", "/gift", "/remove", "/callers", "/stats", "/status", "/scan", "/help"):
            await self.refresh_admins()
            if user["id"] in self.admins:
                await self.admin_command(user["id"], command, arg.split())
        else:
            await self.cmd_start(user)

    async def on_callback(self, query: dict):
        try:
            await self.tg.call("answerCallbackQuery", {"callback_query_id": query["id"]})
        except TelegramError:
            pass  # bouton trop ancien : la suite marche quand même
        data = str(query.get("data") or "")
        if data == "plans":
            await self.send_plans(query["from"])
        elif data == "trial":
            await self.order_trial(query["from"])
        elif data.startswith("plan:") and data[5:].isdigit():
            await self.order(query["from"], int(data[5:]))

    # --- commandes des administrateurs ---

    def admin_help(self) -> str:
        return (
            f"🛡 You are an administrator of <b>{html.escape(self.chat_title)}</b>: you have nothing to pay.\n\n"
            "/members: who is on trial, subscribed, expired\n"
            "/gift <code>@username 30</code>: add days to someone (or use their ID)\n"
            "/remove <code>@username</code>: cut someone's access and remove them\n\n"
            "/callers: how many callers are followed, and which ones\n"
            "/stats: calls relayed, observed x2 rate, subscribers\n"
            "/status: is the calls bot running?\n"
            "/scan: rescan the caller ranking now (25 to 50 min)\n"
            "/help: this list\n\n"
            "I notify you here on every payment."
        )

    def find(self, who: str) -> Member | None:
        return self.store.member(int(who)) if who.isascii() and who.isdigit() else self.store.by_username(who)

    async def admin_command(self, admin_id: int, command: str, args: list[str]):
        now = self.now()
        if command == "/members":
            for text in self.members_texts(now):
                await self.dm(admin_id, text)
            return
        if command == "/help":
            await self.dm(admin_id, self.admin_help())
            return
        if command in ("/callers", "/stats", "/status"):
            await self.dm(admin_id, self.calls_report(command, now))
            return
        if command == "/scan":
            await self.dm(admin_id, self.scan_text(now))
            return
        m = self.find(args[0]) if args else None
        if m is None:
            await self.dm(
                admin_id,
                "I don't know this person: they must have opened the bot or joined "
                f"the {self.place}. They can get their ID with /id.",
            )
            return
        if command == "/gift":
            try:
                days = float(args[1].replace(",", "."))
            except (IndexError, ValueError):
                days = 0.0
            if not 0 < days <= MAX_GIFT_DAYS:  # écrit ainsi pour refuser aussi « nan » (toutes ses comparaisons sont fausses)
                await self.dm(admin_id, f"Usage: /gift <code>@username 30</code> (number of days, at most {MAX_GIFT_DAYS})")
                return
            m.until = max(now, m.until) + days * DAY_S
            self.store.update(m.user_id, until=m.until, trial_used=1, paid=1, reminded_h=None)
            buttons, note = await self.entry_buttons(m)
            await self.dm(m.user_id, f"🎁 {fmt_days(days)} of access gifted. " + self.status_text(m, now) + note, buttons)
            await self.dm(admin_id, f"✅ {html.escape(m.shown)}: access until {fmt_date(m.until)}.")
        else:
            self.store.update(m.user_id, until=now, trial_used=1)
            kicked = await self.kick(m.user_id)
            await self.dm(admin_id, f"✅ Access for {html.escape(m.shown)} cut" + ("." if kicked else ", but I could not remove them."))

    # --- ce que fait le bot des calls (lecture seule de sa mémoire) ---

    def calls_report(self, command: str, now: float) -> str:
        """Text of /callers, /stats or /status. Une base introuvable ou illisible donne un message clair, jamais une erreur."""
        try:
            if command == "/callers":
                return self.callers_text(now)
            if command == "/stats":
                return self.stats_text(now)
            return self.health_text(now)
        except CallsDbError as e:
            return f"⚠️ {html.escape(str(e), quote=False)}"

    def scan_text(self, now: float) -> str:
        """/scan : demande au bot des calls de relire le classement et de rejuger les callers, sans attendre son prochain tour."""
        try:
            waiting = callsinfo.request_scan(self.cfg.calls_db_path, now)
        except CallsDbError as e:
            return f"⚠️ {html.escape(str(e), quote=False)}"
        if waiting is None:
            return (
                "🔎 <b>Caller scan requested.</b>\n"
                "The calls bot rereads the pump.fun ranking and judges every caller again: 25 to 50 minutes. "
                "Callers added or removed are announced as usual, then a summary of the list when it is done.\n"
                "Calls keep being relayed meanwhile. Nothing starts if the calls bot is stopped: /status"
            )
        if waiting > callsinfo.SCAN_STUCK_S:
            return (
                f"⚠️ A scan was requested {fmt_left(waiting)} ago and the calls bot has not picked it up: "
                "it is probably stopped (/status). The scan will start when it runs again."
            )
        return "🔎 A scan was just requested: the calls bot is about to start it."

    def callers_text(self, now: float, shown: int = 15) -> str:
        settings = callsinfo.calls_settings(self.cfg.calls_db_path)
        info = callsinfo.callers_overview(self.cfg.calls_db_path, settings.min_x2_pct)
        if info.selection_ts:
            when = f"Last full selection: {fmt_left(now - info.selection_ts)} ago ({fmt_date(info.selection_ts)})."
        else:
            when = "No full selection yet (did the calls bot just start?)."
        lines = [
            f"👥 <b>{len(info.followed)} callers followed</b> (at least {settings.min_x2_pct:.0f}% x2) out of {info.judged} judged.",
            when,
        ]
        if info.below_threshold:
            # Retenus avec un ancien seuil : le bot des calls ne relaie déjà plus leurs calls, la base les retire à la prochaine sélection
            if info.selection_ts and info.selection_ts + settings.refresh_hours * 3600 > now:
                eta = f"in about {fmt_left(info.selection_ts + settings.refresh_hours * 3600 - now)}"
            else:
                eta = "very soon"
            lines.append(
                f"⏳ {info.below_threshold} others were selected under an old threshold: their calls are no longer relayed, "
                f"they will be removed from the list at the next selection ({eta})."
            )
        lines.append("")
        for i, c in enumerate(info.followed[:shown], start=1):
            lines.append(f"{i}. <b>{html.escape(c.name)}</b> · {c.x2_pct or 0:.0f}% x2 · {c.calls or 0} calls")
        if len(info.followed) > shown:
            lines.append(f"… and {len(info.followed) - shown} more")
        if not info.followed:
            lines.append("No caller meets the criteria right now.")
        lines.append(f"\nThe list updates itself: the calls bot re-judges everyone every {settings.refresh_hours:g} h.")
        return "\n".join(lines)

    def stats_text(self, now: float) -> str:
        act = callsinfo.activity(self.cfg.calls_db_path, now)
        members = [m for m in self.store.all_members() if m.user_id not in self.admins and m.trial_used]
        active = [m for m in members if m.until > now]
        payments, total = self.store.revenue()
        lines = [
            "📊 <b>Calls relayed</b>",
            f"• last 24 h: <b>{act.relayed_24h}</b>",
            f"• last 7 days: <b>{act.relayed_7d}</b>",
        ]
        if act.rate_calls >= callsinfo.MIN_CALLS_FOR_RATE:
            lines.append(
                f"• reached x2 or more: <b>{act.rate_x2} of {act.rate_calls}</b> ({100 * act.rate_x2 / act.rate_calls:.0f}%), "
                f"x5 or more: {act.rate_x5} ({100 * act.rate_x5 / act.rate_calls:.0f}%)"
            )
            lines.append("  <i>(calls relayed 3 to 7 days ago, 72 h tracking finished; \"x2\" = the price touched x2 from the call price)</i>")
        else:
            lines.append(f"• x2 rate: not enough history yet ({act.rate_calls} calls older than 3 days, {callsinfo.MIN_CALLS_FOR_RATE} needed)")
        lines += [
            "",
            "👥 <b>Subscribers</b>",
            f"• {sum(1 for m in active if not m.paid)} on trial, {sum(1 for m in active if m.paid)} subscribed, {len(members) - len(active)} expired",
            f"• {payments} payments, {fmt_sol(total)} SOL collected",
        ]
        return "\n".join(lines)

    def health_text(self, now: float) -> str:
        h = callsinfo.health(self.cfg.calls_db_path, callsinfo.calls_settings(self.cfg.calls_db_path).min_x2_pct)
        lines = ["🩺 <b>Calls bot status</b>"]
        if h.feed_ts is None:
            lines.append("• ⚠️ It has not read anything from pump.fun yet (not started?).")
        elif now - h.feed_ts > callsinfo.FEED_STALE_S:
            lines.append(f"• ⚠️ Last call seen on pump.fun <b>{fmt_left(now - h.feed_ts)}</b> ago: the calls bot seems stopped or blocked.")
        else:
            lines.append(f"• ✅ Running: last call seen on pump.fun {fmt_left(now - h.feed_ts)} ago.")
        lines.append(
            f"• Last call relayed in the channel: {fmt_left(now - h.last_relayed_ts)} ago." if h.last_relayed_ts
            else "• No call relayed yet."
        )
        lines.append(
            f"• Last caller selection: {fmt_left(now - h.selection_ts)} ago, {h.followed} callers followed." if h.selection_ts
            else f"• Caller selection in progress (first time): {h.followed} callers selected so far."
        )
        return "\n".join(lines)

    def members_text(self, now: float) -> str:
        """/members en un seul texte (les tests et les petites listes) ; l'envoi réel passe par members_texts."""
        return "\n\n".join(self.members_texts(now))

    def members_texts(self, now: float) -> list[str]:
        """/members : un résumé, puis un bloc par groupe (essai, abonnés, expirés), le plus pressé en premier.
        Découpé en plusieurs messages si besoin (Telegram refuse plus de 4096 caractères)."""
        members = [m for m in self.store.all_members() if m.user_id not in self.admins and m.trial_used]
        trial = sorted((m for m in members if m.until > now and not m.paid), key=lambda m: m.until)
        subscribed = sorted((m for m in members if m.until > now and m.paid), key=lambda m: m.until)
        expired = sorted((m for m in members if m.until <= now), key=lambda m: m.until, reverse=True)  # les plus récents d'abord
        payments, total = self.store.revenue()

        def who(m: Member) -> str:
            if m.username:
                return f"{html.escape(m.shown)} (<code>{m.user_id}</code>)"
            # Pas de pseudo : 👤 + nom cliquable (lien tg://user ouvre le profil, donc la conversation, par l'identifiant)
            return f'👤 <a href="tg://user?id={m.user_id}">{html.escape(m.shown)}</a> (<code>{m.user_id}</code>)'

        def soon(m: Member) -> str:
            """Repère visuel : 🔴 moins de 24 h, 🟠 moins de 48 h (mêmes seuils que les rappels envoyés aux membres)."""
            left = m.until - now
            return "🔴" if left < 24 * 3600 else "🟠" if left < 48 * 3600 else "▫️"

        blocks = [
            "👥 <b>Group members</b>\n"
            f"🆓 {len(trial)} on trial · ⭐ {len(subscribed)} subscribed · ⌛ {len(expired)} expired\n"
            f"💰 {payments} payment{'s' if payments != 1 else ''} · {fmt_sol(total)} SOL collected"
        ]
        if not members:
            blocks.append("Nobody yet.")
        if trial:
            blocks.append(
                f"🆓 <b>On trial ({len(trial)})</b> — ending soonest first\n"
                + "\n".join(f"{soon(m)} {who(m)} · {fmt_left(m.until - now)}" for m in trial)
            )
        if subscribed:
            blocks.append(
                f"⭐ <b>Subscribed ({len(subscribed)})</b>\n"
                + "\n".join(f"{soon(m)} {who(m)} · until {fmt_date(m.until)} ({fmt_left(m.until - now)})" for m in subscribed)
            )
        if expired:
            shown = expired[:15]  # la liste des expirés ne sert qu'à relancer : les plus récents suffisent
            blocks.append(
                f"⌛ <b>Expired ({len(expired)})</b> — most recent\n"
                + "\n".join(f"▫️ {who(m)} · {fmt_left(now - m.until)} ago" for m in shown)
                + (f"\n… and {len(expired) - len(shown)} more" if len(expired) > len(shown) else "")
            )
        if trial or subscribed:
            blocks.append("🔴 under 24 h · 🟠 under 48 h")

        # Regroupe les blocs en messages de moins de 3500 caractères, sans couper un bloc en deux (sauf bloc géant)
        texts: list[str] = []
        current = ""
        for block in blocks:
            parts = [block]
            if len(block) > 3500:  # un seul groupe énorme : on le coupe par lignes
                head, *rows = block.split("\n")
                parts, chunk = [], head
                for row in rows:
                    if len(chunk) + len(row) + 1 > 3500:
                        parts.append(chunk)
                        chunk = row
                    else:
                        chunk += "\n" + row
                parts.append(chunk)
            for part in parts:
                if current and len(current) + len(part) + 2 > 3500:
                    texts.append(current)
                    current = part
                else:
                    current = f"{current}\n\n{part}" if current else part
        if current:
            texts.append(current)
        return texts

    # --- ce que Telegram signale ---

    async def handle(self, update: dict):
        if "message" in update:
            message = update["message"]
            chat = message.get("chat") or {}
            user = message.get("from") or {}
            if chat.get("type") == "private":
                await self.on_private(message)
            elif chat.get("id") == self.chat_id and self.cfg.enroll_on_message:
                # Membre présent avant l'arrivée du bot : il se révèle en écrivant
                if user and not user.get("is_bot") and not message.get("sender_chat"):
                    known = self.store.member(user["id"])
                    if not (known and known.in_chat):
                        await self.on_join(user)
        elif "callback_query" in update:
            await self.on_callback(update["callback_query"])
        elif "chat_member" in update:
            change = update["chat_member"]
            user = change["new_chat_member"]["user"]
            if change["chat"]["id"] != self.chat_id or user.get("is_bot"):
                return
            was, now_in = is_present(change["old_chat_member"]), is_present(change["new_chat_member"])
            if change["new_chat_member"].get("status") != change["old_chat_member"].get("status"):
                self.admins_ts = min(self.admins_ts, self.now() - ADMINS_REFRESH_S)  # promotions et retraits
            if now_in and not was:
                await self.on_join(user)
            elif was and not now_in:
                self.store.touch(user, self.now())
                self.store.update(user["id"], in_chat=0)
        elif "chat_join_request" in update:
            if update["chat_join_request"]["chat"]["id"] == self.chat_id:
                await self.on_join_request(update["chat_join_request"])

    # --- rondes ---

    async def sweep(self):
        """Prévient ceux dont l'accès se termine bientôt et sort ceux dont il est terminé."""
        now = self.now()
        self.store.expire_orders(now)
        await self.refresh_admins()
        for snapshot in self.store.present():
            # Relu à chaque tour : la ronde attend le réseau pour chaque personne sortie, et un paiement a pu
            # être crédité entre-temps à quelqu'un d'autre de la liste (sinon on sortirait quelqu'un qui vient de payer)
            m = self.store.member(snapshot.user_id) or snapshot
            if m.user_id in self.admins or not m.in_chat:
                continue
            left = m.until - now
            if left <= 0:
                if self.start_trial(m, now):
                    continue  # ancien administrateur redevenu simple membre
                if await self.kick(m.user_id):
                    log.info("Access of %s (%s) ended: removed", m.shown, m.user_id)
                    intro = "⛔ Your subscription has ended" if m.paid else "⛔ Your free trial has ended"
                    await self.offer(m, f"{intro}: I removed you from the {self.place}.")
                continue
            due = [h for h in self.cfg.reminder_hours if left <= h * 3600 and (m.reminded_h is None or h < m.reminded_h)]
            if due:
                self.store.update(m.user_id, reminded_h=min(due))
                await self.remind(m, left)

    async def remind(self, m: Member, left: float):
        what = "Your subscription" if m.paid else "Your free trial"
        sent = await self.dm(
            m.user_id,
            f"⏳ {what} on <b>{html.escape(self.chat_title)}</b> ends in <b>{fmt_left(left)}</b>.\n\n"
            f"To stay, choose a plan:\n{self.prices_text()}",
            self.plan_buttons(),
        )
        if sent or not (self.is_group and self.cfg.remind_in_group):
            return
        # Jamais ouvert le bot en privé : le rappel passe par le groupe
        mention = f'<a href="tg://user?id={m.user_id}">{html.escape(m.name or m.username or "you")}</a>'
        try:
            await self.tg.send(
                self.chat_id,
                f"⏳ {mention}, your access ends in <b>{fmt_left(left)}</b>. "
                f"To stay, message me in private: @{self.username}",
            )
        except TelegramError as e:
            log.warning("Reminder in the group not sent: %s", e)

    async def check_payments(self):
        """Lit les nouvelles transactions du wallet et crédite celles qui règlent une commande."""
        wallet = self.cfg.wallet
        if self.store.get("cursor_ready") is None:
            # Premier lancement : l'historique du wallet ne règle aucune commande
            latest = await self.rpc.signatures(wallet, limit=1)
            self.store.set("cursor", latest[0]["signature"] if latest else "")
            self.store.set("cursor_ready", "1")
            return
        entries = await self.rpc.signatures(wallet, until=self.store.get("cursor") or None)
        if len(entries) >= PAGE * MAX_PAGES:
            # Les plus anciennes ne sont pas dans la liste et le repère va sauter par-dessus : un paiement a pu être manqué
            log.error("%d new transactions at once on the wallet: the oldest were not read", len(entries))
            await self.tell_owner(
                f"⚠️ {len(entries)} transactions arrived at once on the wallet (spam?). The oldest ones were not read: "
                "if a member says they paid and got nothing, check the wallet history and use /gift."
            )
        for entry in reversed(entries):
            signature = entry["signature"]
            if not entry.get("err") and not self.store.has_payment(signature):
                try:
                    payment = await self.rpc.received(signature, wallet)
                except RpcError:
                    attempts = self._stuck[1] + 1 if self._stuck[0] == signature else 1
                    self._stuck = (signature, attempts)
                    if attempts < MAX_TX_ATTEMPTS:
                        raise  # on reprendra ici au prochain passage
                    log.error("Transaction %s unreadable after %d attempts: ignored", signature, attempts)
                    await self.tell_owner(f"⚠️ Unreadable transaction, check by hand:\n<code>{signature}</code>")
                    payment = None
                if payment:
                    await self.credit(payment)
            self.store.set("cursor", signature)

    async def credit_trial(self, payment: Payment, order, m: Member, now: float):
        """Dépôt d'essai reçu : l'essai démarre, sauf si cette personne ou ce wallet en a déjà eu un."""
        if m.trial_used or self.store.sender_has_trial(payment.sender):
            # Le paiement est noté mais n'active rien : l'administrateur décide (remboursement ou /offrir)
            self.store.record_payment(payment, now)
            log.warning("Trial deposit refused for %s (%s): trial already used", m.shown, m.user_id)
            await self.dm(
                m.user_id,
                "⚠️ I received your deposit, but this trial has already been used (by you or from this wallet), "
                f"so I am not reactivating it.{self.help_line()}",
                self.plan_buttons(),
            )
            await self.tell_owner(
                f"⚠️ Trial deposit of <b>{fmt_sol(payment.lamports)} SOL</b> refused: trial already used.\n"
                f"Member: {html.escape(m.shown)} (<code>{m.user_id}</code>)\nFrom: <code>{payment.sender}</code>\n"
                f"Transaction: <code>{payment.signature}</code>\n\nRefund it, or /gift <code>@username 30</code>."
            )
            return
        until = now + self.cfg.trial_days * DAY_S
        # On ne crédite que le dépôt demandé : le petit supplément du montant unique ne se déduit pas
        credit = min(payment.lamports, self.cfg.trial_deposit_lamports)
        self.store.record_payment(payment, now, order, until, credit)
        m.until, m.trial_used, m.credit_lamports = until, 1, m.credit_lamports + credit
        log.info(
            "Trial deposit of %s SOL: %s (%s) trial until %s", fmt_sol(payment.lamports), m.shown, m.user_id, fmt_date(until)
        )
        buttons, note = await self.entry_buttons(m)
        await self.dm(
            m.user_id,
            f"✅ Deposit received, your trial is active!\n\n{self.status_text(m, now)}\n\n"
            f"Your deposit of <b>{fmt_sol(credit)} SOL</b> will be deducted from your first subscription.{note}",
            buttons + [[button("💳 View plans", "plans")]],
        )
        await self.tell_owner(
            f"🎁 Trial deposit of <b>{fmt_sol(payment.lamports)} SOL</b>: {html.escape(m.shown)} "
            f"(<code>{m.user_id}</code>), trial until {fmt_date(until)}."
        )

    async def credit(self, payment: Payment):
        now = self.now()
        order = self.store.match_order(payment.lamports, now - MATCH_WINDOW_S)
        if order is None:
            self.store.record_payment(payment, now)
            if payment.lamports >= DUST_LAMPORTS:
                log.warning("Payment of %s SOL not matched (%s)", fmt_sol(payment.lamports), payment.signature)
                await self.tell_owner(
                    f"⚠️ Received <b>{fmt_sol(payment.lamports)} SOL</b> that matches no order.\n"
                    f"From: <code>{payment.sender}</code>\nTransaction: <code>{payment.signature}</code>\n\n"
                    "If it is a member who sent the wrong amount: /gift <code>@username 30</code>"
                )
            return
        m = self.store.member(order.user_id)
        if order.kind == TRIAL:
            await self.credit_trial(payment, order, m, now)
            return
        until = max(now, m.until) + order.days * DAY_S
        self.store.record_payment(payment, now, order, until)
        m.until, m.paid = until, 1
        log.info("Payment of %s SOL: %s (%s) subscribed until %s", fmt_sol(payment.lamports), m.shown, m.user_id, fmt_date(until))
        buttons, note = await self.entry_buttons(m)
        await self.dm(
            m.user_id,
            f"✅ Payment received, thank you! Plan <b>{html.escape(order.label)}</b>.\n\n{self.status_text(m, now)}{note}",
            buttons,
        )
        await self.tell_owner(
            f"💰 <b>{fmt_sol(payment.lamports)} SOL</b> from {html.escape(m.shown)} (<code>{m.user_id}</code>): "
            f"{html.escape(order.label)}, access until {fmt_date(until)}."
        )
