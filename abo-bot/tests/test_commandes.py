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
from abobot.config import LAMPORTS_PER_SOL, Config, Plan, parse_config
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
        self.cfg = Config(plans=[Plan("1 mois", 30.0, LAMPORTS_PER_SOL)], wallet=WALLET, calls_db_path=self.path)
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
        self.assertIn("<b>2 callers suivis</b> (au moins 60 % de x2) sur 3 jugés", text)
        self.assertLess(text.index("fort"), text.index("faible"))  # le meilleur d'abord
        self.assertNotIn("ecarte", text)
        self.assertIn("il y a 3 h", text)
        self.assertIn("90 % de x2 · 30 calls", text)

    async def test_callers_below_the_threshold_are_not_counted_as_followed(self):
        """Retenus avec un ancien seuil (50 %) : la base dit encore « retenu » mais le bot des calls ne relaie plus leurs calls."""
        for i in range(12):
            self.caller(f"bon{i:02d}", True, 60.0 + i, 20, rank=i + 1)
        for i in range(10):
            self.caller(f"ancien{i}", True, 54.0, 30, rank=20 + i)  # retenus à l'ancien seuil de 50 %
        self.meta("selection_ts", NOW - (5 * 3600 + 18 * 60))
        text = await self.ask("/callers")
        self.assertIn("<b>12 callers suivis</b> (au moins 60 % de x2) sur 22 jugés", text)
        self.assertNotIn("ancien0", text)
        self.assertIn("10 autres avaient été retenus avec un ancien seuil", text)
        self.assertIn("leurs calls ne sont plus relayés", text)
        self.assertIn("dans environ 42 min", text)  # 6 h - 5 h 18

    async def test_callers_reads_threshold_and_rhythm_from_the_calls_bot_config(self):
        (Path(self.folder.name) / "config.toml").write_text(
            "[selection]\nmin_x2_pct = 50\nrefresh_hours = 12\n", encoding="utf-8")
        self.caller("limite", True, 54.0, 30)
        text = await self.ask("/callers")
        self.assertIn("<b>1 callers suivis</b> (au moins 50 % de x2)", text)
        self.assertIn("toutes les 12 h", text)
        self.assertNotIn("ancien seuil", text)

    async def test_unreadable_calls_config_falls_back_to_the_code_defaults(self):
        (Path(self.folder.name) / "config.toml").write_text("ceci n'est pas du toml [[[", encoding="utf-8")
        self.caller("limite", True, 54.0, 30)
        self.assertIn("<b>0 callers suivis</b> (au moins 60 % de x2)", await self.ask("/callers"))

    async def test_callers_list_is_cut_after_fifteen(self):
        for i in range(20):
            self.caller(f"c{i:02d}", True, 70.0 + i, 10, rank=i + 1)
        text = await self.ask("/callers")
        self.assertIn("20 callers suivis", text)
        self.assertIn("… et 5 autres", text)
        self.assertEqual(text.count(" de x2 · "), 15)

    async def test_callers_names_are_escaped(self):
        self.caller("<b>pirate</b>", True, 80.0, 10)
        self.assertNotIn("<b>pirate</b>", await self.ask("/callers"))

    async def test_callers_when_nobody_qualifies(self):
        self.caller("ecarte", False, 20.0, 40)
        self.assertIn("Aucun caller ne remplit les critères", await self.ask("/callers"))

    # --- /stats ---

    async def test_stats_counts_relayed_calls(self):
        self.sent_call("a", 3600)  # 1 h
        self.sent_call("b", 2 * DAY_S)  # 2 jours : dans les 7 jours, pas dans les 24 h
        self.sent_call("c", 10 * DAY_S)  # trop vieux
        self.sent_call("d", 600, status="trop_vieux")  # jamais relayé : ne compte pas
        text = await self.ask("/stats")
        self.assertIn("dernières 24 h : <b>1</b>", text)
        self.assertIn("7 derniers jours : <b>2</b>", text)

    async def test_stats_x2_rate_uses_only_finished_tracking(self):
        # 12 calls relayés il y a 4 jours : 6 montés à x2 (dont 2 à x5), 6 non. Un call récent montré à x10 ne doit pas compter.
        for i in range(12):
            self.sent_call(f"old{i}", 4 * DAY_S, milestone=[5.0, 5.0, 2.0, 2.0, 2.0, 2.0][i] if i < 6 else 0.0)
        self.sent_call("recent", 3600, milestone=10.0)
        text = await self.ask("/stats")
        self.assertIn("<b>6 sur 12</b> (50 %)", text)
        self.assertIn("x5 ou plus : 2 (17 %)", text)
        self.assertIn("le prix a touché x2", text)  # l'avertissement sur le sens de « x2 » accompagne le chiffre

    async def test_stats_without_enough_history_gives_no_percentage(self):
        for i in range(3):
            self.sent_call(f"old{i}", 4 * DAY_S, milestone=2.0)
        text = await self.ask("/stats")
        self.assertIn("pas encore assez de recul (3 calls", text)
        self.assertNotIn("%)", text)

    async def test_stats_shows_members(self):
        await self.bot.handle(private(ALICE, "/start"))
        text = await self.ask("/stats")
        self.assertIn("1 en essai, 0 abonnés, 0 expirés", text)

    # --- /etat ---

    async def test_etat_running(self):
        self.meta("feed_head", NOW - 12)
        self.meta("selection_ts", NOW - 7200)
        self.caller("fort", True, 90.0, 30)
        self.sent_call("a", 1800)
        text = await self.ask("/etat")
        self.assertIn("✅ En marche : dernier call vu sur pump.fun il y a 1 min", text)
        self.assertIn("Dernier call relayé dans le channel : il y a 30 min", text)
        self.assertIn("il y a 2 h, 1 callers suivis", text)

    async def test_etat_counts_only_callers_really_relayed(self):
        self.caller("fort", True, 90.0, 30)
        self.caller("ancien", True, 54.0, 30)  # sous le seuil de 60 % : plus relayé
        self.meta("feed_head", NOW - 5)
        self.meta("selection_ts", NOW - 3600)
        self.assertIn("il y a 1 h, 1 callers suivis", await self.ask("/etat"))

    async def test_etat_stale_feed_warns(self):
        self.meta("feed_head", NOW - 20 * 60)
        text = await self.ask("/etat")
        self.assertIn("semble arrêté ou bloqué", text)

    async def test_etat_nothing_read_yet(self):
        text = await self.ask("/etat")
        self.assertIn("rien lu sur pump.fun", text)
        self.assertIn("Aucun call relayé", text)

    # --- sécurité et robustesse ---

    async def test_only_admins_get_answers(self):
        self.caller("fort", True, 90.0, 30)
        for command in ("/callers", "/stats", "/etat"):
            self.assertEqual(await self.ask(command, user=ALICE), "", command)

    async def test_missing_database_gives_a_clear_message(self):
        self.cfg.calls_db_path = Path(self.folder.name) / "absent.db"
        for command in ("/callers", "/stats", "/etat"):
            self.assertIn("Je ne trouve pas la mémoire du bot des calls", await self.ask(command), command)

    async def test_unexpected_format_gives_a_clear_message(self):
        other = Path(self.folder.name) / "autre.db"
        db = sqlite3.connect(other)
        db.executescript("CREATE TABLE autre (x INTEGER);")
        db.close()  # Windows refuse de supprimer un fichier encore ouvert
        self.cfg.calls_db_path = other
        self.assertIn("n'a pas le format attendu", await self.ask("/callers"))

    async def test_commands_never_modify_the_calls_database(self):
        self.caller("fort", True, 90.0, 30)
        self.sent_call("a", 3600)
        self.meta("feed_head", NOW - 5)
        self.db.close()
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        for command in ("/callers", "/stats", "/etat"):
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
        text = await self.ask("/aide")
        for command in ("/abonnes", "/offrir", "/retirer", "/callers", "/stats", "/etat", "/aide"):
            self.assertIn(command, text)
        self.assertIn("/callers", await self.ask("/start"))  # l'aide d'un administrateur à /start


class ConfigTest(unittest.TestCase):
    RAW = {"plans": [{"label": "1 mois", "days": 30, "sol": 1.0}], "payment": {"wallet": WALLET}}

    def test_default_path_is_the_sibling_folder(self):
        root = Path(tempfile.gettempdir()) / "abo-bot"
        cfg = parse_config(self.RAW, {}, root)
        self.assertEqual(cfg.calls_db_path, root.parent / "pumpfun-calls-bot" / "data" / "callers.db")

    def test_relative_path_starts_from_the_bot_folder(self):
        root = Path(tempfile.gettempdir()) / "abo-bot"
        cfg = parse_config({**self.RAW, "calls_bot": {"db_path": "../ailleurs/c.db"}}, {}, root)
        self.assertEqual(cfg.calls_db_path, (root.parent / "ailleurs" / "c.db").resolve())


if __name__ == "__main__":
    unittest.main()
