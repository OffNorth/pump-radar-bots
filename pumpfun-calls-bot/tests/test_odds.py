"""Chances de x5 / x10 / x20 d'UN call (callsbot/odds.py) : modèle, étalonnage automatique, stockage, message, réglages, envoi d'un call."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from callsbot.config import ConfigError, load_config, parse_config
from callsbot.message import format_call
from callsbot.odds import FEATURES, LEVELS, MU, SD, W5, W10, Model, Odds, fit_own, load_model, odds_text, own_rows, pct, predict, raw_features, stage_of
from callsbot.pumpfun import Callout
from callsbot.store import SENT, Store
from tests.test_bot import GOOD, NOW, BotCase, FakeTokens, call
from callsbot.tokens import TokenInfo

WALLET = "6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP"


def feats(mcap=30_000.0, courbe=1.0, pct7=70.0, holders=240, liq=10_500.0):
    return raw_features(mcap, courbe, pct7, holders, liq)


class ModelTest(unittest.TestCase):
    def test_constants_are_consistent(self):
        self.assertEqual((len(FEATURES), len(MU), len(SD), len(W5), len(W10)), (5, 5, 5, 6, 6))
        self.assertTrue(all(s > 0 for s in SD))
        self.assertEqual(LEVELS, (5.0, 10.0, 20.0))

    def test_chances_are_ordered_and_never_certain_or_impossible(self):
        for mcap in (3_000, 30_000, 300_000, 5_000_000):
            for courbe in (0.0, 1.0, None):
                o = predict(Model(), feats(mcap=mcap, courbe=courbe))
                self.assertTrue(0 < o.p20 < o.p10 <= o.p5 < 1, (mcap, courbe, o))

    def test_each_call_gets_its_own_figures_in_the_right_direction(self):
        model = Model()
        small = predict(model, feats(mcap=8_000, courbe=1.0, holders=40, liq=5_000, pct7=85))
        big = predict(model, feats(mcap=120_000, courbe=0.0, holders=700, liq=30_000, pct7=62))
        self.assertGreater(small.p5, 2 * big.p5)  # ~25 % contre ~8 %
        self.assertGreater(small.p10, 2 * big.p10)
        # un critère à la fois : plus gros = moins de chances ; courbe et caller régulier = plus
        self.assertGreater(predict(model, feats(mcap=10_000)).p5, predict(model, feats(mcap=100_000)).p5)
        self.assertGreater(predict(model, feats(courbe=1.0)).p5, predict(model, feats(courbe=0.0)).p5)
        self.assertGreater(predict(model, feats(pct7=90)).p5, predict(model, feats(pct7=62)).p5)
        self.assertGreater(predict(model, feats(holders=50)).p5, predict(model, feats(holders=900)).p5)

    def test_unknown_criteria_are_neutral(self):
        model = Model()
        average = predict(model, feats(mcap=10 ** MU[0], courbe=MU[1], pct7=MU[2] * 100, holders=10 ** MU[3] - 1, liq=10 ** MU[4] - 1))
        unknown = predict(model, raw_features(10 ** MU[0], None, None, None, None))
        self.assertAlmostEqual(average.p5, unknown.p5, places=6)  # inconnu = la moyenne : ni plus haut ni plus bas
        junk = predict(model, {"mcap": 30_000, "courbe": "oups", "pct7": object(), "holders": "x"})
        self.assertTrue(0 < junk.p5 < 1)  # une valeur illisible ne fait pas planter

    def test_x20_follows_x10_through_the_observed_share(self):
        self.assertAlmostEqual(predict(Model(), feats()).p20 / predict(Model(), feats()).p10, (7 + 1) / (20 + 2), places=6)
        more = predict(Model(k20=107), feats())  # 100 x20 de plus parmi les x10 : la part monte
        self.assertGreater(more.p20, predict(Model(), feats()).p20)

    def test_load_and_save_model(self):
        model = Model(W5, W10, 25, 9, 500, 169, 1_800_000_000.0)
        self.assertEqual(load_model(model.to_json()), model)
        for bad in (None, "", "pas du json", "[]", "{}", json.dumps({"w5": [1], "w10": [1], "k10": 1, "k20": 1, "n": 1, "own_n": 1, "fitted_ts": 1}),
                    json.dumps({"w5": [float("nan")] * 6, "w10": [0.0] * 6, "k10": 1, "k20": 1, "n": 1, "own_n": 0, "fitted_ts": 1})):
            self.assertEqual(load_model(bad), Model(), bad)  # illisible : poids de départ, jamais d'erreur

    def test_text_and_stage(self):
        self.assertEqual(
            odds_text(Odds(331, 0.2437, 0.1121, 0.0004)),
            "Odds for this call: ×5 ≈ 24% · ×10 ≈ 11% · ×20 < 1% (estimate from 331 past calls, not a promise)",
        )
        self.assertEqual((pct(0.2), pct(0.0151), pct(0.0049), pct(0.005)), ("≈ 20%", "≈ 2%", "< 1%", "< 1%"))  # jamais « ≈ 0% »
        self.assertEqual((stage_of(False), stage_of(True), stage_of(None)), (1.0, 0.0, None))  # courbe = 1


class FitOwnTest(unittest.TestCase):
    def rows(self, n, good_when_big):
        """n calls synthétiques : les gros (mcap 200 K) font x5 si good_when_big, les petits (5 K) jamais ; alternés."""
        out = []
        for i in range(n):
            big = i % 2 == 0
            out.append((feats(mcap=200_000.0 if big else 5_000.0), 6.0 if (big and good_when_big) else 1.1))
        return out

    def test_no_own_calls_keeps_the_start_model(self):
        self.assertEqual(fit_own(Model(), [], 150.0, 1.0), Model())

    def test_many_own_calls_overrule_the_start_weights(self):
        """Le départ dit « plus gros = moins de chances ». Si les 400 calls du bot montrent l'inverse, le modèle suit le bot."""
        start = Model()
        fitted = fit_own(start, self.rows(400, good_when_big=True), kappa=150.0, now=5.0)
        self.assertGreater(fitted.w5[1], 0.3)  # poids de la market cap : de négatif (départ -0,19) à franchement positif
        self.assertGreater(predict(fitted, feats(mcap=200_000.0)).p5, predict(fitted, feats(mcap=5_000.0)).p5)
        self.assertEqual((fitted.own_n, fitted.n, fitted.fitted_ts), (400, 331 + 400, 5.0))
        self.assertEqual(fitted.k10, 20)  # ces x6 n'ont pas fait x10 : la part x10 -> x20 ne bouge pas

    def test_x10_x20_counts_follow_the_calls(self):
        rows = [(feats(), 25.0)] * 3 + [(feats(), 12.0)] * 2 + [(feats(), 2.0)] * 5
        fitted = fit_own(Model(), rows, kappa=150.0, now=1.0)
        self.assertEqual((fitted.k10, fitted.k20), (20 + 5, 7 + 3))

    def test_few_own_calls_barely_move_the_start_weights(self):
        fitted = fit_own(Model(), self.rows(10, good_when_big=True), kappa=150.0, now=5.0)
        self.assertLess(abs(fitted.w5[1] - W5[1]), 0.1)  # 10 calls face à 150 calls fictifs : presque rien ne bouge
        stubborn = fit_own(Model(), self.rows(400, good_when_big=True), kappa=100_000.0, now=5.0)
        self.assertLess(abs(stubborn.w5[1] - W5[1]), 0.1)  # un poids de départ énorme garde le départ

    def test_own_rows_skips_unreadable_lines(self):
        good = json.dumps(feats())
        self.assertEqual(len(own_rows([(good, 6.0), ("pas du json", 3.0), (None, 2.0), ("[]", 1.0), (json.dumps({"mcap": 0}), 1.0)])), 1)


class StoreOddsTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def add(self, callout_id, mint, created, feat, multiple, status=SENT, checked=True):
        self.store.db.execute(
            "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status, odds_feat, max_multiple, checked_ts)"
            " VALUES (?, 'u1', 'c', 'w', ?, 'S', ?, ?, ?, ?, ?, ?)",
            (callout_id, mint, created, created, status, feat, multiple, created + 60 if checked else None),
        )
        self.store.db.commit()

    def test_history_keeps_mature_tracked_calls_with_criteria_oldest_first(self):
        self.add("b", "m2", 200, '{"mcap": 2}', 1.2)
        self.add("a", "m1", 100, '{"mcap": 1}', 6.0)
        self.add("jeune", "m3", 9_000, '{"mcap": 3}', 9.0)  # pas encore mûr
        self.add("sans_critere", "m4", 150, None, 9.0)  # relayé avant les chances
        self.add("pas_suivi", "m5", 160, '{"mcap": 5}', None, checked=False)  # prix jamais relevé
        self.add("vieux", "m6", 170, '{"mcap": 6}', 3.0, status="trop_vieux")  # jamais relayé
        self.assertEqual(self.store.odds_history(5_000), [('{"mcap": 1}', 6.0), ('{"mcap": 2}', 1.2)])

    def test_a_token_called_by_several_callers_counts_once(self):
        self.add("a", "m1", 100, '{"mcap": 1}', 6.0)
        self.add("b", "m1", 130, '{"mcap": 1}', 6.0)
        self.assertEqual(self.store.odds_history(5_000), [('{"mcap": 1}', 6.0)])

    def test_save_odds_roundtrip(self):
        self.add("a", "m1", 100, None, 1.0)
        self.store.save_odds("a", '{"mcap": 1}', 0.2, 0.1, 0.05)
        row = self.store.db.execute("SELECT odds_feat, odds_p5, odds_p10, odds_p20 FROM calls WHERE callout_id = 'a'").fetchone()
        self.assertEqual(row, ('{"mcap": 1}', 0.2, 0.1, 0.05))

    def test_old_database_gets_the_odds_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "callers.db"
            Store(path).close()
            old = sqlite3.connect(path)
            for column in ("odds_feat", "odds_p5", "odds_p10", "odds_p20"):
                old.execute(f"ALTER TABLE calls DROP COLUMN {column}")
            old.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status)"
                " VALUES ('c1', 'u1', 'cupsey', 'w', 'm', 'S', 100, 101, 'envoye')"
            )
            old.commit()
            old.close()
            store = Store(path)
            try:
                store.save_odds("c1", '{"mcap": 1}', 0.2, 0.1, 0.05)
                self.assertEqual(store.odds_history(5_000), [])  # prix jamais relevé : pas dans l'étalonnage
                self.assertEqual(store.db.execute("SELECT odds_feat FROM calls").fetchone()[0], '{"mcap": 1}')
            finally:
                store.close()


class MessageAndConfigTest(unittest.TestCase):
    def callout(self):
        return Callout(
            id="c1", wallet=WALLET, mint="MintA111pump", created_ts=NOW - 5, thesis="", mcap_usd=15_000.0, price_usd=0.001,
            media_url=None, user_id="u1", user_name="x", symbol="TKN", coin_name="Token",
        )

    def test_odds_line_sits_under_the_x2_lines_and_is_optional(self):
        line = "Odds for this call: ×5 ≈ 24% (estimate from 331 past calls, not a promise)"
        text = format_call("x", self.callout(), None, [], NOW, "réussite", "x2 vite", "baisse\nbaisse tous", line)
        self.assertIn("📉 baisse tous\n\n🎲 " + line + "\n\n<b>$TKN</b>", text)
        self.assertNotIn("🎲", format_call("x", self.callout(), None, [], NOW, "réussite", "x2 vite", "baisse"))

    def test_settings(self):
        cfg = parse_config({}, {})
        self.assertEqual((cfg.odds, cfg.odds_prior_weight, cfg.odds_mature_hours, cfg.odds_min_calls, cfg.odds_refit_hours), (False, 150.0, 24.0, 40, 6.0))  # désactivé par défaut
        cfg = parse_config({"message": {"odds": True}, "odds": {"prior_weight": 50, "mature_hours": 48, "min_calls": 100, "refit_hours": 12}}, {})
        self.assertEqual((cfg.odds, cfg.odds_prior_weight, cfg.odds_mature_hours, cfg.odds_min_calls, cfg.odds_refit_hours), (True, 50.0, 48.0, 100, 12.0))
        for raw in ({"message": {"odds": "oui"}}, {"odds": {"prior_weight": 0}}, {"odds": {"mature_hours": 0.5}}, {"odds": {"min_calls": 2}}, {"odds": {"refit_hours": 0}}):
            with self.assertRaises(ConfigError, msg=str(raw)):
                parse_config(raw, {})

    def test_the_shipped_config_toml_is_valid(self):
        cfg = load_config()
        self.assertEqual((cfg.odds, cfg.odds_prior_weight, cfg.odds_min_calls, cfg.odds_refit_hours), (False, 150.0, 40, 6.0))


class RichTokens(FakeTokens):
    """Une fiche complète : le stade, les détenteurs et la liquidité sont connus."""

    async def lookup(self, mint):
        return TokenInfo(name="Token", symbol="TKN", mcap_usd=60_000.0, price_usd=0.0012, holders=55, liquidity_usd=6_000.0, graduated=False)


class PublishOddsTest(BotCase):
    async def test_a_relayed_call_shows_and_keeps_its_own_odds(self):
        await self.ready()
        self.cfg.odds = True  # désactivé par défaut : allumé pour ces tests
        self.bot.tokens = RichTokens()
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        await self.bot.poll_feed()
        text = self.sender.sent[-1]
        self.assertIn("🎲 Odds for this call: ×5 ≈ ", text)
        self.assertIn("(estimate from 331 past calls, not a promise)", text)
        feat, p5, p10, p20 = self.store.db.execute("SELECT odds_feat, odds_p5, odds_p10, odds_p20 FROM calls WHERE callout_id = 'nouveau'").fetchone()
        # critères gardés : market cap du call (50 K), courbe, 80 % de x2 du caller (FakePump), 55 détenteurs, 6 K de liquidité
        self.assertEqual(json.loads(feat), {"mcap": 50_000.0, "courbe": 1.0, "pct7": 80.0, "holders": 55, "liq": 6_000.0})
        self.assertTrue(0 < p20 < p10 <= p5 < 1)
        # même caller, mais un token migré et plus gros : d'autres chances pour CE call
        self.bot.tokens.lookup = mock.AsyncMock(return_value=TokenInfo(name="T", symbol="T", holders=900, liquidity_usd=40_000.0, graduated=True))
        self.pump.pages = [[call("second", 5, mint="MintS111pump"), call("nouveau", 10, mint="MintN111pump")]]
        await self.bot.poll_feed()
        p5_second = self.store.db.execute("SELECT odds_p5 FROM calls WHERE callout_id = 'second'").fetchone()[0]
        self.assertLess(p5_second, p5)

    async def test_odds_can_be_turned_off(self):
        await self.ready()
        self.cfg.odds = True  # désactivé par défaut : allumé pour ces tests
        self.cfg.odds = False
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.assertIn("New call", self.sender.sent[-1])
        self.assertNotIn("🎲", self.sender.sent[-1])
        self.assertIsNone(self.store.db.execute("SELECT odds_feat FROM calls WHERE callout_id = 'nouveau'").fetchone()[0])

    async def test_an_error_in_the_odds_never_blocks_a_call(self):
        await self.ready()
        self.cfg.odds = True  # désactivé par défaut : allumé pour ces tests
        self.pump.pages = [[call("nouveau", 10, mint="MintN111pump"), call("ancien", 3600)]]
        with mock.patch("callsbot.bot.predict", side_effect=RuntimeError("boum")):
            await self.bot.poll_feed()
        self.assertIn("New call", self.sender.sent[-1])  # le call est parti quand même
        self.assertNotIn("🎲", self.sender.sent[-1])
        self.assertEqual(self.store.count(SENT), 1)  # relayé et noté malgré l'erreur


class SelfCalibrationTest(BotCase):
    def add_history(self, n, big_hits):
        """n calls mûrs du bot : market cap de 5 K (jamais x5) ou de 200 K (x5 si big_hits)."""
        for i in range(n):
            big = i % 2 == 0
            feat = json.dumps(feats(mcap=200_000.0 if big else 5_000.0))
            self.store.db.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status, odds_feat, max_multiple, checked_ts)"
                " VALUES (?, ?, 'bonCaller', 'w', ?, 'S', ?, ?, 'envoye', ?, ?, ?)",
                (f"h{i}", GOOD.user_id, f"Mint{i}", NOW - 10 * 86400 + i, NOW - 10 * 86400, feat, 6.0 if (big and big_hits) else 1.1, NOW - 9 * 86400),
            )
        self.store.db.commit()

    async def test_not_enough_own_calls_keeps_the_start_model(self):
        self.add_history(self.cfg.odds_min_calls - 1, big_hits=True)
        self.assertFalse(await self.bot.refit_odds())
        self.assertEqual(self.bot.odds_model, Model())
        self.assertIsNone(self.store.get("odds_model"))

    async def test_the_bot_recalibrates_itself_and_remembers_it_after_a_restart(self):
        before = predict(self.bot.odds_model, feats(mcap=200_000.0)).p5
        self.add_history(300, big_hits=True)
        self.assertTrue(await self.bot.refit_odds())
        self.assertEqual((self.bot.odds_model.own_n, self.bot.odds_model.n), (300, 631))
        self.assertGreater(predict(self.bot.odds_model, feats(mcap=200_000.0)).p5, 2 * before)  # le bot a vu des gros qui montent : il le sait
        # un nouveau Bot (redémarrage) reprend le modèle étalonné, pas celui de départ
        again = self.make_bot()
        self.assertEqual(again.odds_model, self.bot.odds_model)

    async def test_a_failed_calibration_keeps_the_current_model(self):
        self.add_history(100, big_hits=True)
        with mock.patch("callsbot.bot.fit_own", side_effect=RuntimeError("boum")):
            self.assertFalse(await self.bot.refit_odds())
        self.assertEqual(self.bot.odds_model, Model())


if __name__ == "__main__":
    unittest.main()
