"""
Commandes d'administration /callers, /stats, /etat, /aide : elles lisent la mémoire du bot des calls en lecture seule.
Les tests fabriquent une vraie base SQLite avec la structure du bot des calls (lue dans son store.py quand il est là).
"""

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from abobot import callsinfo
from abobot.bot import DAY_S, Bot
from abobot.config import LAMPORTS_PER_SOL, Config, ConfigError, Plan, parse_config
from abobot.store import Store

from .test_bot import ALICE, NOW, OWNER, WALLET, FakeRpc, FakeTelegram, private

CALLS_STORE = Path(__file__).resolve().parents[2] / "pumpfun-calls-bot" / "callsbot" / "store.py"


def calls_schema() -> str:
    """La structure de la mémoire du bot des calls, copiée de son store.py : si elle change, ces tests le disent."""
    if not CALLS_STORE.exists():
        raise unittest.SkipTest("pumpfun-calls-bot introuvable à côté de abo-bot")
    text = CALLS_STORE.read_text(encoding="utf-8")
    start = text.index('SCHEMA = """') + len('SCHEMA = """')
    return text[start:text.index('"""', start)]


class CommandesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        # Même disposition que les vrais dossiers : <bot des calls>/data/callers.db et <bot des calls>/config.toml
        (Path(self.folder.name) / "data").mkdir()
        self.path = Path(self.folder.name) / "data" / "callers.db"
        self.db = sqlite3.connect(self.path)
        self.db.executescript(calls_schema())
        self.clock = NOW
        self.tg, self.rpc, self.store = FakeTelegram(), FakeRpc(), Store(":memory:")
        self.addCleanup(self.store.close)
        self.cfg = Config(plans=[Plan("1 month", 30.0, LAMPORTS_PER_SOL)], wallet=WALLET, calls_db_path=self.path)
        self.bot = Bot(self.cfg, self.tg, self.rpc, self.store, now=lambda: self.clock)
        await self.bot.setup()

    def tearDown(self):
        self.db.close()

    # --- fabrication de la base du bot des calls ---

    def caller(self, name, good, x2, calls, rank=1):
        self.db.execute(
            "INSERT INTO callers (user_id, wallet, name, rank, paid_usd, good, reason, calls, x2_pct, median_multiple,"
            " checked_ts, changed_ts) VALUES (?, ?, ?, ?, 1.0, ?, '', ?, ?, 2.0, ?, ?)",
            (f"u-{name}", f"W-{name}", name, rank, int(good), calls, x2, NOW, NOW),
        )
        self.db.commit()

    def sent_call(self, call_id, age_s, milestone=0.0, status="envoye"):
        self.db.execute(
            "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status, milestone)"
            " VALUES (?, 'u', 'c', 'w', ?, 'TKN', ?, ?, ?, ?)",
            (call_id, f"M{call_id}", NOW - age_s, NOW - age_s, status, milestone),
        )
        self.db.commit()

    def meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, str(value)))
        self.db.commit()

    async def ask(self, command, user=OWNER) -> str:
        before = len(self.tg.texts(user["id"]))
        await self.bot.handle(private(user, command))
        texts = self.tg.texts(user["id"])
        return texts[-1] if len(texts) > before else ""

    # --- /callers ---

    async def test_callers_counts_followed_and_sorts_by_x2(self):
        self.caller("faible", True, 62.0, 8, rank=3)
        self.caller("fort", True, 90.0, 30, rank=9)
        self.caller("ecarte", False, 20.0, 40, rank=1)
        self.meta("selection_ts", NOW - 3 * 3600)
        text = await self.ask("/callers")
        self.assertIn("<b>2 callers followed</b> (at least 60% x2) out of 3 judged", text)
        self.assertLess(text.index("fort"), text.index("faible"))  # le meilleur d'abord
        self.assertNotIn("ecarte", text)
        self.assertIn("3 h ago", text)
        self.assertIn("90% x2 · 30 calls", text)

    async def test_callers_below_the_threshold_are_not_counted_as_followed(self):
        """Retenus avec un ancien seuil (50 %) : la base dit encore « retenu » mais le bot des calls ne relaie plus leurs calls."""
        for i in range(12):
            self.caller(f"bon{i:02d}", True, 60.0 + i, 20, rank=i + 1)
        for i in range(10):
            self.caller(f"ancien{i}", True, 54.0, 30, rank=20 + i)  # retenus à l'ancien seuil de 50 %
        self.meta("selection_ts", NOW - (5 * 3600 + 18 * 60))
        text = await self.ask("/callers")
        self.assertIn("<b>12 callers followed</b> (at least 60% x2) out of 22 judged", text)
        self.assertNotIn("ancien0", text)
        self.assertIn("10 others were selected under an old threshold", text)
        self.assertIn("their calls are no longer relayed", text)
        self.assertIn("in about 42 min", text)  # 6 h - 5 h 18

    async def test_callers_reads_threshold_and_rhythm_from_the_calls_bot_config(self):
        (Path(self.folder.name) / "config.toml").write_text(
            "[selection]\nmin_x2_pct = 50\nrefresh_hours = 12\n", encoding="utf-8")
        self.caller("limite", True, 54.0, 30)
        text = await self.ask("/callers")
        self.assertIn("<b>1 callers followed</b> (at least 50% x2)", text)
        self.assertIn("every 12 h", text)
        self.assertNotIn("ancien seuil", text)

    async def test_unreadable_calls_config_falls_back_to_the_code_defaults(self):
        (Path(self.folder.name) / "config.toml").write_text("ceci n'est pas du toml [[[", encoding="utf-8")
        self.caller("limite", True, 54.0, 30)
        self.assertIn("<b>0 callers followed</b> (at least 60% x2)", await self.ask("/callers"))

    async def test_callers_list_is_cut_after_fifteen(self):
        for i in range(20):
            self.caller(f"c{i:02d}", True, 70.0 + i, 10, rank=i + 1)
        text = await self.ask("/callers")
        self.assertIn("20 callers followed", text)
        self.assertIn("… and 5 more", text)
        self.assertEqual(text.count("% x2 · "), 15)

    async def test_callers_names_are_escaped(self):
        self.caller("<b>pirate</b>", True, 80.0, 10)
        self.assertNotIn("<b>pirate</b>", await self.ask("/callers"))

    async def test_callers_when_nobody_qualifies(self):
        self.caller("ecarte", False, 20.0, 40)
        self.assertIn("No caller meets the criteria", await self.ask("/callers"))

    # --- /stats ---

    async def test_stats_counts_relayed_calls(self):
        self.sent_call("a", 3600)  # 1 h
        self.sent_call("b", 2 * DAY_S)  # 2 jours : dans les 7 jours, pas dans les 24 h
        self.sent_call("c", 10 * DAY_S)  # trop vieux
        self.sent_call("d", 600, status="trop_vieux")  # jamais relayé : ne compte pas
        text = await self.ask("/stats")
        self.assertIn("last 24 h: <b>1</b>", text)
        self.assertIn("last 7 days: <b>2</b>", text)

    async def test_stats_x2_rate_uses_only_finished_tracking(self):
        # 12 calls relayés il y a 4 jours : 6 montés à x2 (dont 2 à x5), 6 non. Un call récent montré à x10 ne doit pas compter.
        for i in range(12):
            self.sent_call(f"old{i}", 4 * DAY_S, milestone=[5.0, 5.0, 2.0, 2.0, 2.0, 2.0][i] if i < 6 else 0.0)
        self.sent_call("recent", 3600, milestone=10.0)
        text = await self.ask("/stats")
        self.assertIn("<b>6 of 12</b> (50%)", text)
        self.assertIn("x5 or more: 2 (17%)", text)
        self.assertIn("the price touched x2", text)  # l'avertissement sur le sens de « x2 » accompagne le chiffre

    async def test_stats_without_enough_history_gives_no_percentage(self):
        for i in range(3):
            self.sent_call(f"old{i}", 4 * DAY_S, milestone=2.0)
        text = await self.ask("/stats")
        self.assertIn("not enough history yet (3 calls", text)
        self.assertNotIn("%)", text)

    async def test_stats_shows_members(self):
        await self.bot.handle(private(ALICE, "/start"))
        text = await self.ask("/stats")
        self.assertIn("1 on trial, 0 subscribed, 0 expired", text)

    # --- /etat ---

    async def test_etat_running(self):
        self.meta("feed_head", NOW - 12)
        self.meta("selection_ts", NOW - 7200)
        self.caller("fort", True, 90.0, 30)
        self.sent_call("a", 1800)
        text = await self.ask("/status")
        self.assertIn("✅ Running: last call seen on pump.fun 1 min ago", text)
        self.assertIn("Last call relayed in the channel: 30 min ago", text)
        self.assertIn("2 h ago, 1 callers followed", text)

    async def test_etat_counts_only_callers_really_relayed(self):
        self.caller("fort", True, 90.0, 30)
        self.caller("ancien", True, 54.0, 30)  # sous le seuil de 60 % : plus relayé
        self.meta("feed_head", NOW - 5)
        self.meta("selection_ts", NOW - 3600)
        self.assertIn("1 h ago, 1 callers followed", await self.ask("/status"))

    async def test_etat_stale_feed_warns(self):
        self.meta("feed_head", NOW - 20 * 60)
        text = await self.ask("/status")
        self.assertIn("seems stopped or blocked", text)

    async def test_etat_nothing_read_yet(self):
        text = await self.ask("/status")
        self.assertIn("not read anything from pump.fun", text)
        self.assertIn("No call relayed", text)

    # --- sécurité et robustesse ---

    async def test_only_admins_get_answers(self):
        self.caller("fort", True, 90.0, 30)
        for command in ("/callers", "/stats", "/status"):
            self.assertEqual(await self.ask(command, user=ALICE), "", command)

    # --- /scan ---

    async def test_scan_leaves_a_request_for_the_calls_bot_and_never_touches_its_database(self):
        request = self.path.parent / callsinfo.SCAN_REQUEST
        before = self.path.read_bytes()
        self.assertIn("Caller scan requested", await self.ask("/scan"))
        self.assertTrue(request.exists())
        self.assertEqual(self.path.read_bytes(), before)  # la base du bot des calls n'est pas modifiée
        # une seconde demande pendant que la première attend : rien de plus, et on le dit
        self.assertIn("just requested", await self.ask("/scanner"))
        self.clock += 600
        self.assertIn("has not picked it up", await self.ask("/scan"))  # le bot des calls est sans doute arrêté
        request.unlink()  # le bot des calls a pris la demande
        self.assertIn("Caller scan requested", await self.ask("/scan"))

    async def test_scan_is_for_admins_only(self):
        self.assertEqual(await self.ask("/scan", user=ALICE), "")
        self.assertFalse((self.path.parent / callsinfo.SCAN_REQUEST).exists())

    async def test_scan_without_the_calls_bot_folder_gives_a_clear_message(self):
        self.cfg.calls_db_path = Path(self.folder.name) / "absent" / "callers.db"
        self.assertIn("Cannot leave the scan request", await self.ask("/scan"))

    async def test_missing_database_gives_a_clear_message(self):
        self.cfg.calls_db_path = Path(self.folder.name) / "absent.db"
        for command in ("/callers", "/stats", "/status"):
            self.assertIn("I can't find the calls bot's memory", await self.ask(command), command)

    async def test_unexpected_format_gives_a_clear_message(self):
        other = Path(self.folder.name) / "autre.db"
        db = sqlite3.connect(other)
        db.executescript("CREATE TABLE autre (x INTEGER);")
        db.close()  # Windows refuse de supprimer un fichier encore ouvert
        self.cfg.calls_db_path = other
        self.assertIn("does not have the expected format", await self.ask("/callers"))

    async def test_commands_never_modify_the_calls_database(self):
        self.caller("fort", True, 90.0, 30)
        self.sent_call("a", 3600)
        self.meta("feed_head", NOW - 5)
        self.db.close()
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        for command in ("/callers", "/stats", "/status"):
            await self.ask(command)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        self.db = sqlite3.connect(self.path)  # pour tearDown

    async def test_database_opened_read_only(self):
        conn = callsinfo._open(self.path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO meta (key, value) VALUES ('x', 'y')")
        finally:
            conn.close()

    async def test_aide_lists_every_command(self):
        text = await self.ask("/help")
        for command in ("/members", "/gift", "/remove", "/callers", "/stats", "/status", "/help"):
            self.assertIn(command, text)
        self.assertIn("/callers", await self.ask("/start"))  # l'aide d'un administrateur à /start

    async def test_old_french_command_names_still_work(self):
        # Avant le passage à l'anglais, ces commandes avaient un nom français : les administrateurs qui l'ont gardé en tête ne sont pas perdus
        self.assertEqual(await self.ask("/aide"), await self.ask("/help"))
        self.assertEqual(await self.ask("/abonnes"), await self.ask("/members"))
        self.assertIn("Calls bot status", await self.ask("/etat"))


class ConfigTest(unittest.TestCase):
    RAW = {"plans": [{"label": "1 month", "days": 30, "sol": 1.0}], "payment": {"wallet": WALLET}}

    def test_default_path_is_the_sibling_folder(self):
        root = Path(tempfile.gettempdir()) / "abo-bot"
        cfg = parse_config(self.RAW, {}, root)
        self.assertEqual(cfg.calls_db_path, root.parent / "pumpfun-calls-bot" / "data" / "callers.db")

    def test_relative_path_starts_from_the_bot_folder(self):
        root = Path(tempfile.gettempdir()) / "abo-bot"
        cfg = parse_config({**self.RAW, "calls_bot": {"db_path": "../ailleurs/c.db"}}, {}, root)
        self.assertEqual(cfg.calls_db_path, (root.parent / "ailleurs" / "c.db").resolve())

    def test_rpc_address_must_be_https_unless_local(self):
        # L'adresse d'un RPC contient souvent une clé d'accès : elle ne circule pas en clair sur Internet
        for url in ("https://api.mainnet-beta.solana.com", "http://localhost:8899", "http://127.0.0.1:8899"):
            self.assertEqual(parse_config({**self.RAW, "payment": {"wallet": WALLET, "rpc_url": url}}, {}).rpc_url, url)
        for url in ("http://rpc.example.com/KEY", "http://localhost.evil.example", "ftp://x", "https://", "rpc.example.com"):
            with self.assertRaises(ConfigError, msg=url):
                parse_config({**self.RAW, "payment": {"wallet": WALLET, "rpc_url": url}}, {})


if __name__ == "__main__":
    unittest.main()
