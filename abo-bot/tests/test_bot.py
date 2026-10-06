import unittest
from unittest import mock

from abobot.bot import AMOUNT_STEP, DAY_S, Bot, fmt_left, fmt_sol
from abobot.config import LAMPORTS_PER_SOL, Config, ConfigError, Plan, parse_config
from abobot.solana import Payment, Rpc, RpcError
from abobot.store import Store
from abobot.telegram import TelegramError

NOW = 1_800_000_000.0
CHAT = -1001234
OWNER = {"id": 1, "first_name": "Chef", "username": "chef"}
ALICE = {"id": 100, "first_name": "Alice", "username": "alice"}
BOB = {"id": 200, "first_name": "Bob"}
WALLET = "Wa11et1111111111111111111111111111111111111"


class FakeTelegram:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.sent: list[tuple[int, str, list | None]] = []
        self.present: set[int] = set()
        self.unreachable: set[int] = set()  # n'ont jamais ouvert le bot en privé
        self.links = 0

    async def call(self, method, payload=None, timeout=15):
        payload = payload or {}
        self.calls.append((method, payload))
        if method == "getMe":
            return {"id": 999, "username": "portier_bot"}
        if method == "getChat":
            return {"id": CHAT, "type": "supergroup", "title": "Pump Radar"}
        if method == "getChatAdministrators":
            return [{"status": "creator", "user": OWNER}, {"status": "administrator", "user": {"id": 999, "is_bot": True}}]
        if method == "getChatMember":
            return {"status": "member" if payload["user_id"] in self.present else "left"}
        if method == "createChatInviteLink":
            self.links += 1
            return {"invite_link": f"https://t.me/+lien{self.links}"}
        if method == "banChatMember":
            self.present.discard(payload["user_id"])
        return True

    async def send(self, chat_id, text, buttons=None):
        if chat_id in self.unreachable:
            raise TelegramError("refused", 403, "Forbidden: bot can't initiate conversation with a user")
        self.sent.append((chat_id, text, buttons))

    def methods(self, name):
        return [payload for method, payload in self.calls if method == name]

    def texts(self, chat_id):
        return [text for cid, text, _ in self.sent if cid == chat_id]


class FakeRpc:
    def __init__(self):
        self.chain: list[dict] = []  # de la plus ancienne à la plus récente
        self.txs: dict[str, Payment | None] = {}
        self.broken: set[str] = set()

    def add(self, signature, lamports, err=None, sender="Sender111"):
        self.chain.append({"signature": signature, "err": err})
        self.txs[signature] = Payment(signature, lamports, sender) if lamports > 0 else None

    async def signatures(self, address, until=None, limit=1000):
        newest_first = list(reversed(self.chain))
        if until:
            index = next((i for i, e in enumerate(newest_first) if e["signature"] == until), len(newest_first))
            newest_first = newest_first[:index]
        return newest_first[:limit]

    async def received(self, signature, wallet):
        if signature in self.broken:
            raise RpcError("transaction not available yet")
        return self.txs[signature]


def joined(user, chat=CHAT):
    return {"chat_member": {"chat": {"id": chat}, "old_chat_member": {"status": "left", "user": user},
                            "new_chat_member": {"status": "member", "user": user}}}


def private(user, text):
    return {"message": {"chat": {"id": user["id"], "type": "private"}, "from": user, "text": text}}


def click(user, data):
    return {"callback_query": {"id": "q", "from": user, "data": data}}


class BotTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = NOW
        self.tg, self.rpc, self.store = FakeTelegram(), FakeRpc(), Store(":memory:")
        self.cfg = Config(
            plans=[Plan("1 month", 30.0, LAMPORTS_PER_SOL), Plan("3 months", 90.0, 3 * LAMPORTS_PER_SOL)], wallet=WALLET
        )
        self.bot = Bot(self.cfg, self.tg, self.rpc, self.store, now=lambda: self.clock)
        await self.bot.setup()
        await self.bot.check_payments()  # premier passage : pose le repère

    def tearDown(self):
        self.store.close()

    async def pay(self, signature, lamports):
        self.rpc.add(signature, lamports)
        await self.bot.check_payments()

    async def order(self, user, index=0) -> int:
        await self.bot.handle(click(user, f"plan:{index}"))
        return self.store.pending_order(user["id"]).lamports

    async def test_start_gives_trial_and_single_use_link(self):
        await self.bot.handle(private(ALICE, "/start"))
        m = self.store.member(100)
        self.assertEqual(m.until, NOW + 7 * DAY_S)
        self.assertEqual(self.tg.methods("createChatInviteLink")[0]["member_limit"], 1)
        _, text, buttons = self.tg.sent[-1]
        self.assertIn("7 days free trial", text)
        self.assertEqual(buttons[0][0]["url"], "https://t.me/+lien1")

    async def test_trial_is_given_once(self):
        await self.bot.handle(private(ALICE, "/start"))
        self.clock += 8 * DAY_S
        await self.bot.handle(private(ALICE, "/start"))
        self.assertEqual(self.store.member(100).until, NOW + 7 * DAY_S)
        self.assertIn("free trial has ended", self.tg.sent[-1][1])
        self.assertEqual(self.tg.links, 1)

    async def test_join_without_start_begins_trial(self):
        self.tg.present.add(200)
        await self.bot.handle(joined(BOB))
        m = self.store.member(200)
        self.assertEqual((m.in_chat, m.until), (1, NOW + 7 * DAY_S))
        self.assertEqual(self.tg.methods("banChatMember"), [])

    async def test_expired_member_is_kicked_not_banned(self):
        self.tg.present.add(100)
        await self.bot.handle(joined(ALICE))
        self.clock += 7 * DAY_S + 1
        await self.bot.sweep()
        self.assertEqual(self.tg.methods("banChatMember")[0]["user_id"], 100)
        self.assertTrue(self.tg.methods("unbanChatMember")[0]["only_if_banned"])
        self.assertEqual(self.store.member(100).in_chat, 0)
        self.assertIn("removed you from the group", self.tg.sent[-1][1])
        await self.bot.sweep()
        self.assertEqual(len(self.tg.methods("banChatMember")), 1)

    async def test_member_who_pays_during_the_sweep_is_not_kicked(self):
        # La ronde attend le réseau à chaque personne sortie : un paiement crédité pendant ce temps ne doit pas être ignoré
        await self.bot.handle(joined(ALICE))
        await self.bot.handle(joined(BOB))
        self.clock += 8 * DAY_S
        real_call = self.tg.call

        async def call(method, payload=None, timeout=15):
            result = await real_call(method, payload, timeout)
            if method == "banChatMember" and payload["user_id"] == 100:
                self.store.update(200, until=self.clock + 30 * DAY_S, paid=1)  # le paiement de Bob arrive à ce moment
            return result

        self.tg.call = call
        await self.bot.sweep()
        banned = [p["user_id"] for p in self.tg.methods("banChatMember")]
        self.assertEqual(banned, [100])
        self.assertEqual(self.store.member(200).in_chat, 1)

    async def test_gift_refuses_absurd_numbers_of_days(self):
        await self.bot.handle(joined(ALICE))
        for days in ("nan", "inf", "-5", "0", "99999", "abc"):
            await self.bot.handle(private(OWNER, f"/gift @alice {days}"))
            self.assertIn("Usage: /gift", self.tg.texts(1)[-1], days)
        self.assertLess(self.store.member(100).until, self.clock + 8 * DAY_S)  # rien n'a été ajouté
        await self.bot.handle(private(OWNER, "/gift @alice 30"))
        self.assertIn("access until", self.tg.texts(1)[-1])

    async def test_wallet_flooded_with_transactions_warns_the_owner(self):
        # Seuil réduit pour le test : le vrai (5 000 transactions en 20 s) est trop gros pour un faux RPC
        with mock.patch.multiple("abobot.bot", PAGE=10, MAX_PAGES=1):
            for i in range(12):
                self.rpc.add(f"spam{i}", 0)
            await self.bot.check_payments()
        self.assertIn("transactions arrived at once", self.tg.texts(1)[-1])

    async def test_expired_member_coming_back_is_kicked_again(self):
        await self.bot.handle(joined(ALICE))
        self.clock += 8 * DAY_S
        await self.bot.sweep()
        await self.bot.handle(joined(ALICE))
        self.assertEqual(len(self.tg.methods("banChatMember")), 2)

    async def test_admin_is_never_kicked(self):
        await self.bot.handle(joined(OWNER))
        self.clock += 400 * DAY_S
        await self.bot.sweep()
        self.assertEqual(self.tg.methods("banChatMember"), [])

    async def test_other_chat_is_ignored(self):
        await self.bot.handle(joined(ALICE, chat=-42))
        self.assertIsNone(self.store.member(100))

    async def test_existing_member_enrolled_when_writing(self):
        message = {"message": {"chat": {"id": CHAT, "type": "supergroup"}, "from": BOB, "text": "gm"}}
        await self.bot.handle(message)
        self.assertEqual(self.store.member(200).until, NOW + 7 * DAY_S)
        self.cfg.enroll_on_message = False
        message["message"]["from"] = ALICE
        await self.bot.handle(message)
        self.assertIsNone(self.store.member(100))

    async def test_reminders_sent_once_each(self):
        await self.bot.handle(joined(ALICE))
        count = len(self.tg.sent)
        self.clock = NOW + 5 * DAY_S + 60  # sous les 48 h
        await self.bot.sweep()
        await self.bot.sweep()
        self.assertEqual(len(self.tg.sent), count + 1)
        self.clock = NOW + 6 * DAY_S + 60  # sous les 24 h
        await self.bot.sweep()
        await self.bot.sweep()
        self.assertEqual(len(self.tg.sent), count + 2)
        self.assertIn("ends in", self.tg.sent[-1][1])

    async def test_reminder_goes_to_group_when_dm_impossible(self):
        self.tg.unreachable.add(200)
        await self.bot.handle(joined(BOB))
        self.clock = NOW + 6 * DAY_S + 60
        await self.bot.sweep()
        self.assertIn("tg://user?id=200", self.tg.texts(CHAT)[0])

    async def test_orders_get_distinct_amounts(self):
        a = await self.order(ALICE)
        b = await self.order(BOB)
        self.assertEqual((a, b), (LAMPORTS_PER_SOL + AMOUNT_STEP, LAMPORTS_PER_SOL + 2 * AMOUNT_STEP))
        self.assertEqual(await self.order(ALICE), a)  # même formule : même montant
        self.assertIn("<code>1.0001</code>", self.tg.texts(100)[-1])
        self.assertIn(WALLET, self.tg.texts(100)[-1])
        # Une autre formule ne reprend pas un montant encore en circulation
        self.assertEqual(await self.order(ALICE, 1), 3 * LAMPORTS_PER_SOL + AMOUNT_STEP)

    async def test_payment_extends_after_trial_and_notifies_owner(self):
        self.tg.present.add(100)
        await self.bot.handle(joined(ALICE))
        amount = await self.order(ALICE)
        await self.pay("sig1", amount)
        m = self.store.member(100)
        self.assertEqual((m.until, m.paid), (NOW + 37 * DAY_S, 1))
        self.assertIn("Payment received", self.tg.texts(100)[-1])
        self.assertIn("1.0001 SOL", self.tg.texts(1)[-1])
        self.assertEqual(self.tg.links, 0)  # déjà dans le groupe : pas de lien
        await self.bot.check_payments()
        self.assertEqual(self.store.member(100).until, NOW + 37 * DAY_S)

    async def test_payment_after_expiry_gives_link(self):
        await self.bot.handle(joined(ALICE))
        self.clock += 10 * DAY_S
        await self.bot.sweep()
        amount = await self.order(ALICE)
        self.clock += 3 * 3600  # commande expirée entre-temps : le paiement compte quand même
        await self.bot.sweep()
        await self.pay("sig1", amount)
        self.assertEqual(self.store.member(100).until, self.clock + 30 * DAY_S)
        self.assertEqual(self.tg.sent[-2][2][0][0]["url"], "https://t.me/+lien1")
        self.tg.present.add(100)
        await self.bot.handle(joined(ALICE))
        self.assertEqual(len(self.tg.methods("banChatMember")), 1)  # celui de l'expiration seulement

    async def test_wrong_amount_goes_to_owner_not_member(self):
        amount = await self.order(ALICE)
        await self.pay("sig1", amount - AMOUNT_STEP)
        self.assertEqual(self.store.member(100).until, 0)
        self.assertIn("matches no order", self.tg.texts(1)[-1])
        await self.pay("dust", 5000)
        self.assertEqual(len(self.tg.texts(1)), 1)

    async def test_history_and_failed_transactions_do_not_count(self):
        store = Store(":memory:")
        self.rpc.add("ancien", LAMPORTS_PER_SOL + AMOUNT_STEP)
        bot = Bot(self.cfg, self.tg, self.rpc, store, now=lambda: self.clock)
        await bot.setup()
        await bot.handle(click(ALICE, "plan:0"))
        await bot.check_payments()
        self.rpc.add("rate", 0, err={"InstructionError": []})
        await bot.check_payments()
        self.assertEqual(store.member(100).until, 0)
        store.close()

    async def test_unreadable_transaction_is_retried_before_the_next(self):
        amount = await self.order(ALICE)
        self.rpc.add("sig1", amount)
        self.rpc.broken.add("sig1")
        with self.assertRaises(RpcError):
            await self.bot.check_payments()
        self.rpc.broken.clear()
        await self.bot.check_payments()
        self.assertEqual(self.store.member(100).paid, 1)

    async def test_admin_commands(self):
        await self.bot.handle(joined(ALICE))
        await self.bot.handle(private(OWNER, "/gift @alice 30"))
        self.assertEqual(self.store.member(100).until, NOW + 37 * DAY_S)
        await self.bot.handle(private(OWNER, "/members"))
        self.assertIn("@alice", self.tg.texts(1)[-1])
        await self.bot.handle(private(OWNER, "/remove 100"))
        self.assertEqual(self.tg.methods("banChatMember")[0]["user_id"], 100)
        # Un simple membre ne commande pas le bot
        await self.bot.handle(private(BOB, "/gift 200 999"))
        self.assertIsNone(self.store.member(200))

    async def test_abonnes_groupes_et_decoupe(self):
        """/abonnes : blocs essai / abonnés / expirés, triés par échéance ; découpé si la liste est longue."""
        await self.bot.handle(joined(ALICE))
        await self.bot.handle(private(OWNER, "/gift @alice 30"))        # alice : abonnée
        await self.bot.handle(joined(BOB))                               # bob : en essai
        text = self.bot.members_text(self.clock)
        self.assertIn("On trial (1)", text)
        self.assertIn("Subscribed (1)", text)
        self.assertNotIn("Expired (", text)
        self.store.touch({"id": 777, "first_name": "Sans Pseudo"}, self.clock)  # personne sans @pseudo
        self.store.update(777, trial_used=1, until=self.clock + DAY_S)
        self.assertIn('👤 <a href="tg://user?id=777">Sans Pseudo</a>', self.bot.members_text(self.clock))
        self.store.update(777, until=self.clock - 1)                     # expire aussitôt
        self.clock += 40 * DAY_S                                         # tout le monde a expiré
        self.assertIn("Expired (3)", self.bot.members_text(self.clock))
        # Liste énorme : plusieurs messages, aucun au-dessus de la limite Telegram
        for i in range(300):
            self.store.touch({"id": 5000 + i, "username": f"user{i}", "first_name": "x"}, self.clock)
            self.store.update(5000 + i, trial_used=1, until=self.clock + (i + 1) * 3600)
        texts = self.bot.members_texts(self.clock)
        self.assertGreater(len(texts), 1)
        self.assertTrue(all(len(t) < 4096 for t in texts))

    async def test_join_request(self):
        request = {"chat_join_request": {"chat": {"id": CHAT}, "from": ALICE, "user_chat_id": 100}}
        await self.bot.handle(request)
        self.assertEqual(self.tg.calls[-1][0], "approveChatJoinRequest")
        self.clock += 8 * DAY_S
        await self.bot.handle(request)
        self.assertEqual(self.tg.calls[-1][0], "declineChatJoinRequest")


class RpcTest(unittest.IsolatedAsyncioTestCase):
    async def test_received_reads_balance_change(self):
        rpc = Rpc(None, "https://rpc.invalid")
        tx = {"meta": {"err": None, "preBalances": [5_000_000_000, 10], "postBalances": [3_999_000_000, 1_000_300_010],
                       "loadedAddresses": {"writable": [], "readonly": []}},
              "transaction": {"message": {"accountKeys": ["Sender111", WALLET]}}}

        async def call(method, params):
            return tx

        rpc.call = call
        self.assertEqual(await rpc.received("s", WALLET), Payment("s", 1_000_300_000, "Sender111"))
        self.assertIsNone(await rpc.received("s", "Sender111"))  # sortie de fonds
        tx["meta"]["err"] = {"x": 1}
        self.assertIsNone(await rpc.received("s", WALLET))


class FormatTest(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(fmt_sol(1_000_300_000), "1.0003")
        self.assertEqual(fmt_sol(10 * LAMPORTS_PER_SOL), "10")
        self.assertEqual(fmt_left(6 * DAY_S + 3600 * 5 + 10), "6 d 5 h")
        self.assertEqual(fmt_left(3700), "1 h 1 min")
        self.assertEqual(fmt_left(20), "1 min")

    def test_config(self):
        raw = {"plans": [{"label": "1 month", "days": 30, "sol": 0.1}], "payment": {"wallet": WALLET}}
        cfg = parse_config(raw, {})
        self.assertEqual(cfg.plans[0].lamports, 100_000_000)
        self.assertEqual(cfg.reminder_hours, [48.0, 24.0])
        with self.assertRaises(ConfigError):
            parse_config({"plans": raw["plans"], "payment": {"wallet": ""}}, {})
        with self.assertRaises(ConfigError):
            parse_config({"payment": {"wallet": WALLET}}, {})


if __name__ == "__main__":
    unittest.main()
