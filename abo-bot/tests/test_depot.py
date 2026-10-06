"""
Essai avec dépôt (config trial_deposit_sol) : l'essai n'est donné qu'après un petit paiement en SOL,
déduit du premier abonnement, et un même wallet ne sert qu'à un seul essai.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from abobot.bot import AMOUNT_STEP, DAY_S, Bot
from abobot.config import LAMPORTS_PER_SOL, Config, ConfigError, Plan, parse_config
from abobot.store import Store

from .test_bot import ALICE, BOB, NOW, WALLET, FakeRpc, FakeTelegram, click, joined, private

DEPOSIT = LAMPORTS_PER_SOL // 20  # 0,05 SOL


class DepositTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = NOW
        self.tg, self.rpc, self.store = FakeTelegram(), FakeRpc(), Store(":memory:")
        self.cfg = Config(
            plans=[Plan("1 month", 30.0, LAMPORTS_PER_SOL)], wallet=WALLET, trial_deposit_lamports=DEPOSIT
        )
        self.bot = Bot(self.cfg, self.tg, self.rpc, self.store, now=lambda: self.clock)
        await self.bot.setup()
        await self.bot.check_payments()  # premier passage : pose le repère

    def tearDown(self):
        self.store.close()

    async def deposit(self, user, signature, sender="Sender111", extra=0) -> int:
        """Demande l'essai, envoie le dépôt demandé (plus `extra`) et laisse le bot le lire."""
        await self.bot.handle(click(user, "trial"))
        lamports = self.store.pending_order(user["id"]).lamports
        self.rpc.add(signature, lamports + extra, sender=sender)
        await self.bot.check_payments()
        return lamports

    async def test_start_gives_no_trial_but_offers_deposit(self):
        await self.bot.handle(private(ALICE, "/start"))
        m = self.store.member(100)
        self.assertEqual((m.trial_used, m.until), (0, 0))
        self.assertEqual(self.tg.methods("createChatInviteLink"), [])  # pas de lien sans accès
        _, text, buttons = self.tg.sent[-1]
        self.assertIn("0.05 SOL", text)
        self.assertEqual(buttons[0][0]["callback_data"], "trial")

    async def test_joining_without_deposit_is_kicked_with_deposit_offer(self):
        self.tg.present.add(100)
        await self.bot.handle(joined(ALICE))
        self.assertEqual(self.tg.methods("banChatMember")[0]["user_id"], 100)
        self.assertIn("don't have access yet", self.tg.texts(100)[-1])
        self.assertEqual(self.tg.sent[-1][2][0][0]["callback_data"], "trial")

    async def test_deposit_order_has_unique_amount_and_is_reused(self):
        await self.bot.handle(click(ALICE, "trial"))
        a = self.store.pending_order(100).lamports
        await self.bot.handle(click(BOB, "trial"))
        b = self.store.pending_order(200).lamports
        self.assertEqual((a, b), (DEPOSIT + AMOUNT_STEP, DEPOSIT + 2 * AMOUNT_STEP))
        await self.bot.handle(click(ALICE, "trial"))
        self.assertEqual(self.store.pending_order(100).lamports, a)  # même demande : même montant
        self.assertIn("<code>0.0501</code>", self.tg.texts(100)[-1])

    async def test_deposit_starts_trial_and_gives_entry_link(self):
        await self.deposit(ALICE, "dep1")
        m = self.store.member(100)
        self.assertEqual((m.trial_used, m.paid, m.until), (1, 0, NOW + 7 * DAY_S))
        self.assertEqual(m.credit_lamports, DEPOSIT)
        _, text, buttons = next(row for row in reversed(self.tg.sent) if row[0] == 100)  # dernier message à Alice
        self.assertIn("trial is active", text)
        self.assertEqual(buttons[0][0]["url"], "https://t.me/+lien1")
        self.assertTrue(any("Trial deposit" in t for t in self.tg.texts(1)))  # le propriétaire est prévenu

    async def test_first_subscription_is_reduced_by_the_deposit_once(self):
        await self.deposit(ALICE, "dep1")
        await self.bot.handle(click(ALICE, "plan:0"))
        lamports = self.store.pending_order(100).lamports
        self.assertEqual(lamports, LAMPORTS_PER_SOL - DEPOSIT + AMOUNT_STEP)
        self.assertIn("already deducted", self.tg.texts(100)[-1])
        self.rpc.add("sub1", lamports, sender="Sender111")
        await self.bot.check_payments()
        m = self.store.member(100)
        self.assertEqual((m.paid, m.credit_lamports), (1, 0))
        self.assertEqual(m.until, NOW + 7 * DAY_S + 30 * DAY_S)
        # Deuxième abonnement : plein tarif, le crédit est consommé
        await self.bot.handle(click(ALICE, "plan:0"))
        self.assertEqual(self.store.pending_order(100).lamports, LAMPORTS_PER_SOL + AMOUNT_STEP)

    async def test_deposit_is_not_deducted_twice_through_two_orders(self):
        self.cfg.plans.append(Plan("3 months", 90.0, 3 * LAMPORTS_PER_SOL))
        await self.deposit(ALICE, "dep1")
        await self.bot.handle(click(ALICE, "plan:0"))
        one = self.store.pending_order(100).lamports
        await self.bot.handle(click(ALICE, "plan:1"))
        three = self.store.pending_order(100).lamports
        self.assertEqual(three, 3 * LAMPORTS_PER_SOL - DEPOSIT + AMOUNT_STEP)
        self.rpc.add("sub1", one, sender="Sender111")
        await self.bot.check_payments()
        until = self.store.member(100).until
        # L'autre commande déduisait le même dépôt : la payer ne donne rien, le propriétaire est prévenu
        self.rpc.add("sub2", three, sender="Sender111")
        await self.bot.check_payments()
        self.assertEqual(self.store.member(100).until, until)
        self.assertIn("matches no order", self.tg.texts(1)[-1])
        # Redemandée, la formule est au plein tarif, sur un montant jamais donné
        await self.bot.handle(click(ALICE, "plan:1"))
        self.assertEqual(self.store.pending_order(100).lamports, 3 * LAMPORTS_PER_SOL + AMOUNT_STEP)

    async def test_extra_in_the_unique_amount_is_not_credited(self):
        lamports = await self.deposit(ALICE, "dep1")
        self.assertEqual(lamports, DEPOSIT + AMOUNT_STEP)
        self.assertEqual(self.store.member(100).credit_lamports, DEPOSIT)

    async def test_same_wallet_cannot_get_a_second_trial(self):
        await self.deposit(ALICE, "dep1", sender="WalletA")
        await self.deposit(BOB, "dep2", sender="WalletA")
        bob = self.store.member(200)
        self.assertEqual((bob.trial_used, bob.until, bob.credit_lamports), (0, 0, 0))
        self.assertIn("already been used", self.tg.texts(200)[-1])
        self.assertTrue(any("refused" in t and "WalletA" in t for t in self.tg.texts(1)))
        self.assertEqual(self.store.revenue()[0], 1)  # seul le premier dépôt est attribué
        # Un autre wallet reste accepté
        await self.deposit(BOB, "dep3", sender="WalletB")
        self.assertEqual(self.store.member(200).until, NOW + 7 * DAY_S)

    async def test_member_who_already_had_a_trial_cannot_redeposit(self):
        await self.deposit(ALICE, "dep1", sender="WalletA")
        await self.bot.handle(click(ALICE, "trial"))  # déjà eu l'essai : on lui montre les formules
        self.assertIsNone(self.store.pending_order(100))
        self.assertIn("Plans for", self.tg.texts(100)[-1])

    async def test_expiry_then_plans_not_deposit(self):
        await self.deposit(ALICE, "dep1")
        self.tg.present.add(100)
        await self.bot.handle(joined(ALICE))
        self.clock += 7 * DAY_S + 1
        await self.bot.sweep()
        self.assertEqual(self.tg.methods("banChatMember")[0]["user_id"], 100)
        self.assertEqual(self.tg.sent[-1][2][0][0]["callback_data"], "plan:0")  # formules, pas un 2e dépôt

    async def test_deposit_zero_keeps_free_trial(self):
        self.cfg.trial_deposit_lamports = 0
        await self.bot.handle(private(BOB, "/start"))
        self.assertEqual(self.store.member(200).until, NOW + 7 * DAY_S)

    async def test_admin_offrir_works_without_deposit(self):
        await self.bot.handle(private(ALICE, "/start"))
        await self.bot.handle(private({"id": 1, "first_name": "Chef"}, "/gift 100 30"))
        self.assertEqual(self.store.member(100).until, NOW + 30 * DAY_S)


class DepositStoreTest(unittest.TestCase):
    def test_old_database_gets_new_columns(self):
        """Une base créée avant cette fonction reçoit les nouvelles colonnes sans perdre ses membres."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            db = sqlite3.connect(path)
            db.executescript(
                "CREATE TABLE members (user_id INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '',"
                " name TEXT NOT NULL DEFAULT '', first_seen REAL NOT NULL, trial_used INTEGER NOT NULL DEFAULT 0,"
                " until REAL NOT NULL DEFAULT 0, paid INTEGER NOT NULL DEFAULT 0, in_chat INTEGER NOT NULL DEFAULT 0,"
                " reminded_h REAL, invite_link TEXT);"
                "CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,"
                " label TEXT NOT NULL, days REAL NOT NULL, lamports INTEGER NOT NULL, created_ts REAL NOT NULL,"
                " expires_ts REAL NOT NULL, status TEXT NOT NULL, signature TEXT);"
                "INSERT INTO members (user_id, first_seen) VALUES (5, 1.0);"
            )
            db.commit()
            db.close()
            store = Store(path)
            self.assertEqual(store.member(5).credit_lamports, 0)  # ancien membre conservé
            store.close()


class DepositConfigTest(unittest.TestCase):
    RAW = {"plans": [{"label": "1 month", "days": 30, "sol": 1.0}], "payment": {"wallet": WALLET}}

    def parse(self, deposit):
        return parse_config({**self.RAW, "access": {"trial_deposit_sol": deposit}}, {})

    def test_deposit_is_converted_exactly(self):
        self.assertEqual(self.parse(0.05).trial_deposit_lamports, 50_000_000)
        self.assertEqual(parse_config(self.RAW, {}).trial_deposit_lamports, 0)  # absent : essai gratuit

    def test_bad_deposits_are_refused(self):
        for bad in (-0.1, "abc", True, 1.0, 2):  # négatif, texte, booléen, pas inférieur au prix de 1 SOL
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.parse(bad)


if __name__ == "__main__":
    unittest.main()
