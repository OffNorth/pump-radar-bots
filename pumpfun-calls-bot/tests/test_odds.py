"""Chances de x5 / x10 / x20 d'un call (callsbot/odds.py) : calcul, stockage, étalonnage, message, réglages, envoi d'un call."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from callsbot.config import ConfigError, parse_config
from callsbot.message import format_call
from callsbot.odds import BINS, LEVELS, PRIOR, Odds, estimate, make_key, mcap_bin, odds_text, own_counts, stage_of
from callsbot.pumpfun import Callout
from callsbot.store import SENT, Store
from tests.test_bot import GOOD, NOW, BotCase, call

WALLET = "6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP"


class PriorTest(unittest.TestCase):
    def test_prior_counts_match_the_published_totals(self):
        """328 tokens (331 moins 3 dont le stade était inconnu) : 51 x5, 20 x10, 7 x20, comme dans l'étude du 12/10/2026."""
        totals = [sum(cell[i] for cell in PRIOR.values()) for i in range(4)]
        self.assertEqual(totals, [328, 51, 20, 7])
        for n, k5, k10, k20 in PRIOR.values():
            self.assertTrue(n >= k5 >= k10 >= k20 >= 0)  # un x20 a forcément fait x10 puis x5


class CellTest(unittest.TestCase):
    def test_mcap_bins_and_stage(self):
        self.assertEqual([mcap_bin(m) for m in (5_000, 19_999, 20_000, 49_999, 50_000, 3e6)], ["<20K", "<20K", "20-50K", "20-50K", ">=50K", ">=50K"])
        self.assertEqual((stage_of(False), stage_of(True), stage_of(None)), ("courbe", "migre", "?"))
        self.assertEqual(make_key("courbe", 12_000), "courbe|<20K")


class EstimateTest(unittest.TestCase):
    def test_small_fresh_tokens_beat_big_migrated_ones(self):
        small, big = estimate("courbe", 12_000), estimate("migre", 90_000)
        self.assertGreater(small.p5, 2 * big.p5)  # ~21 % contre ~9 %
        self.assertGreater(small.p10, 4 * big.p10)  # ~12 % contre ~2 %

    def test_chances_are_ordered_and_between_0_and_1(self):
        for stage in ("courbe", "migre", "?"):
            for mcap in (5_000, 30_000, 80_000):
                o = estimate(stage, mcap)
                self.assertTrue(0 < o.p20 < o.p10 < o.p5 < 1, (stage, mcap, o))

    def test_a_tiny_cell_is_not_taken_at_its_word(self):
        """Courbe à plus de 50 K : 3 calls, aucun x5. « 0 % de chance » serait faux : le lissage la tire vers son stade."""
        o = estimate("courbe", 80_000)
        self.assertEqual(o.n, 3)
        self.assertGreater(o.p5, 0.08)
        self.assertGreater(o.p20, 0.005)

    def test_unknown_stage_groups_both_stages_of_that_size(self):
        known = estimate("courbe", 12_000)
        unknown = estimate("?", 12_000)
        self.assertEqual(unknown.n, 105 + 7)  # courbe + migré de moins de 20 K
        self.assertLess(unknown.p5, known.p5 + 0.02)  # mélange : pas plus optimiste que la courbe seule

    def test_the_bot_calibrates_itself_with_its_own_calls(self):
        base = estimate("courbe", 12_000)
        # 200 calls du bot dans cette case, aucun n'a fait x5 : les chances baissent nettement
        own = own_counts([("courbe|<20K", 1.4)] * 200)
        worse = estimate("courbe", 12_000, own)
        self.assertEqual(worse.n, 305)
        self.assertLess(worse.p5, base.p5 / 2)
        # 200 calls dont tous ont fait x20 : elles montent
        better = estimate("courbe", 12_000, own_counts([("courbe|<20K", 25.0)] * 200))
        self.assertGreater(better.p5, 0.5)

    def test_prior_weight_makes_figures_more_or_less_prudent(self):
        own = own_counts([("courbe|>=50K", 6.0)] * 3)  # 3 calls de plus, tous à x5, dans une case de 3 calls sans x5
        cautious = estimate("courbe", 80_000, own, prior_weight=200)
        trusting = estimate("courbe", 80_000, own, prior_weight=2)
        self.assertGreater(trusting.p5, cautious.p5)

    def test_own_counts_ignores_unreadable_keys(self):
        counts = own_counts([("n'importe quoi", 9.0), (None, 3.0), ("courbe|lune", 4.0), ("courbe|<20K", 5.0), ("?|<20K", 2.0)])
        self.assertEqual(counts, {("courbe", "<20K"): [1, 1, 0, 0], ("?", "<20K"): [1, 0, 0, 0]})

    def test_text(self):
        text = odds_text(Odds("courbe|<20K", 105, 0.2137, 0.1204, 0.0455))
        self.assertEqual(text, "Sur 105 calls comparables : ×5 ≈ 21 % · ×10 ≈ 12 % · ×20 ≈ 5 % (statistique, pas une promesse)")
        # Une chance sous 0,5 % ne s'écrit jamais « 0 % » : aucun comptage ne prouve que c'est impossible
        self.assertEqual(odds_text(Odds("migre|>=50K", 113, 0.09, 0.012, 0.002)), "Sur 113 calls comparables : ×5 ≈ 9 % · ×10 ≈ 1 % · ×20 < 1 % (statistique, pas une promesse)")
        self.assertEqual(LEVELS, (5.0, 10.0, 20.0))
        self.assertEqual(len(BINS), 3)


class StoreOddsTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def add(self, callout_id, mint, created, key, multiple, status=SENT, checked=True):
        self.store.db.execute(
            "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status, odds_key, max_multiple, checked_ts)"
            " VALUES (?, 'u1', 'c', 'w', ?, 'S', ?, ?, ?, ?, ?, ?)",
            (callout_id, mint, created, created, status, key, multiple, created + 60 if checked else None),
        )
        self.store.db.commit()

    def test_history_keeps_mature_tracked_calls_with_a_case(self):
        self.add("a", "m1", 100, "courbe|<20K", 6.0)
        self.add("b", "m2", 200, "migre|>=50K", 1.2)
        self.add("jeune", "m3", 9_000, "courbe|<20K", 9.0)  # pas encore mûr
        self.add("sans_case", "m4", 150, None, 9.0)  # relayé avant les chances : pas de case
        self.add("pas_suivi", "m5", 160, "courbe|<20K", None, checked=False)  # prix jamais relevé
        self.add("vieux", "m6", 170, "courbe|<20K", 3.0, status="trop_vieux")  # jamais relayé
        self.assertEqual(sorted(self.store.odds_history(5_000)), [("courbe|<20K", 6.0), ("migre|>=50K", 1.2)])

    def test_a_token_called_by_several_callers_counts_once(self):
        self.add("a", "m1", 100, "courbe|<20K", 6.0)
        self.add("b", "m1", 130, "courbe|<20K", 6.0)  # le même token, un autre caller, plus tard
        self.assertEqual(self.store.odds_history(5_000), [("courbe|<20K", 6.0)])

    def test_save_odds_roundtrip(self):
        self.add("a", "m1", 100, None, 1.0)
        self.store.save_odds("a", "courbe|<20K", 0.2, 0.1, 0.05)
        row = self.store.db.execute("SELECT odds_key, odds_p5, odds_p10, odds_p20 FROM calls WHERE callout_id = 'a'").fetchone()
        self.assertEqual(row, ("courbe|<20K", 0.2, 0.1, 0.05))

    def test_old_database_gets_the_odds_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "callers.db"
            Store(path).close()
            old = sqlite3.connect(path)
            for column in ("odds_key", "odds_p5", "odds_p10", "odds_p20"):
                old.execute(f"ALTER TABLE calls DROP COLUMN {column}")
            old.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status)"
                " VALUES ('c1', 'u1', 'cupsey', 'w', 'm', 'S', 100, 101, 'envoye')"
            )
            old.commit()
            old.close()
            store = Store(path)
            try:
                store.save_odds("c1", "courbe|<20K", 0.2, 0.1, 0.05)
                self.assertEqual(store.odds_history(5_000), [])  # prix jamais relevé : pas dans l'étalonnage
                self.assertEqual(store.db.execute("SELECT odds_key FROM calls").fetchone()[0], "courbe|<20K")
            finally:
                store.close()


class MessageAndConfigTest(unittest.TestCase):
    def callout(self):
        return Callout(
            id="c1", wallet=WALLET, mint="MintA111pump", created_ts=NOW - 5, thesis="", mcap_usd=15_000.0, price_usd=0.001,
            media_url=None, user_id="u1", user_name="x", symbol="TKN", coin_name="Token",
        )

    def test_odds_line_sits_under_the_x2_lines_and_is_optional(self):
        line = "Sur 105 calls comparables : ×5 ≈ 21 % (statistique, pas une promesse)"
        text = format_call("x", self.callout(), None, [], NOW, "réussite", "x2 vite", "baisse\nbaisse tous", line)
        self.assertIn("📉 baisse tous\n\n🎲 " + line + "\n\n<b>$TKN</b>", text)
        self.assertNotIn("🎲", format_call("x", self.callout(), None, [], NOW, "réussite", "x2 vite", "baisse"))

    def test_settings(self):
        cfg = parse_config({}, {})
        self.assertEqual((cfg.odds, cfg.odds_prior_weight, cfg.odds_mature_hours), (True, 20.0, 24.0))  # affichées par défaut
        cfg = parse_config({"message": {"odds": False}, "odds": {"prior_weight": 50, "mature_hours": 48}}, {})
        self.assertEqual((cfg.odds, cfg.odds_prior_weight, cfg.odds_mature_hours), (False, 50.0, 48.0))
        for raw in ({"message": {"odds": "oui"}}, {"odds": {"prior_weight": 0}}, {"odds": {"prior_weight": 5000}}, {"odds": {"mature_hours": 0.5}}):
            with self.assertRaises(ConfigError, msg=str(raw)):
                parse_config(raw, {})

    def test_the_shipped_config_toml_is_valid(self):
        from callsbot.config import load_config
        cfg = load_config()
        self.assertEqual((cfg.odds, cfg.odds_prior_weight, cfg.odds_mature_hours), (True, 20.0, 24.0))


class PublishOddsTest(BotCase):
    async def test_a_relayed_call_shows_and_keeps_its_odds(self):
        await self.ready()
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        await self.bot.poll_feed()
        text = self.sender.sent[-1]
        # FakeTokens ne donne pas le stade (graduated vide) : la case regroupe les deux stades pour une market cap de 50 K
        self.assertIn("🎲 Sur ", text)
        self.assertIn("calls comparables : ×5 ≈ ", text)
        self.assertIn("(statistique, pas une promesse)", text)
        key, p5 = self.store.db.execute("SELECT odds_key, odds_p5 FROM calls WHERE callout_id = 'nouveau'").fetchone()
        self.assertEqual(key, "?|>=50K")
        self.assertTrue(0 < p5 < 1)

    async def test_odds_can_be_turned_off(self):
        await self.ready()
        self.cfg.odds = False
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.assertIn("Nouveau call", self.sender.sent[-1])
        self.assertNotIn("🎲", self.sender.sent[-1])
        self.assertIsNone(self.store.db.execute("SELECT odds_key FROM calls WHERE callout_id = 'nouveau'").fetchone()[0])

    async def test_an_error_in_the_odds_never_blocks_a_call(self):
        await self.ready()
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        with mock.patch("callsbot.bot.estimate", side_effect=RuntimeError("boum")):
            await self.bot.poll_feed()
        self.assertIn("Nouveau call", self.sender.sent[-1])  # le call est parti quand même
        self.assertNotIn("🎲", self.sender.sent[-1])
        self.assertEqual(self.store.count(SENT), 1)  # relayé et noté malgré l'erreur

    async def test_the_bots_own_history_moves_the_figures(self):
        await self.ready()
        before = self.store.db.execute("SELECT 1").fetchone()
        for i in range(60):  # 60 calls mûrs de la même case, aucun n'a fait x5
            self.store.db.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status, odds_key, max_multiple, checked_ts)"
                " VALUES (?, ?, 'bonCaller', 'w', ?, 'S', ?, ?, 'envoye', '?|>=50K', 1.1, ?)",
                (f"h{i}", GOOD.user_id, f"Mint{i}", NOW - 10 * 86400, NOW - 10 * 86400, NOW - 9 * 86400),
            )
        self.store.db.commit()
        self.assertIsNotNone(before)
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        await self.bot.poll_feed()
        p5 = self.store.db.execute("SELECT odds_p5 FROM calls WHERE callout_id = 'nouveau'").fetchone()[0]
        self.assertLess(p5, estimate("?", 50_000.0).p5)  # le bot a vu 60 calls de plus sans x5 : plus prudent que le prior seul


if __name__ == "__main__":
    unittest.main()
