import sqlite3
import tempfile
import unittest
from pathlib import Path

from callsbot.pumpfun import Callout
from callsbot.store import SENT, TOO_OLD, Store


class MigrationTest(unittest.TestCase):
    def test_old_database_gets_x2_ts_and_keeps_its_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "callers.db"
            store = Store(path)
            store.db.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status)"
                " VALUES ('c1', 'u1', 'cupsey', 'w', 'm', 'S', 100, 101, 'envoye')"
            )
            store.db.commit()
            store.close()
            # Base telle qu'avant l'ajout de la colonne
            old = sqlite3.connect(path)
            old.execute("ALTER TABLE calls DROP COLUMN x2_ts")
            old.commit()
            old.close()

            store = Store(path)
            try:
                self.assertEqual(store.x2_delays(), [])
                store.save_progress("c1", 2.4, 400.0)
                store.save_progress("c1", 3.0, 900.0)
                self.assertEqual(store.x2_delays("u1"), [300.0])
            finally:
                store.close()  # avant la suppression du dossier : Windows refuse d'effacer un fichier ouvert

    def test_old_database_gets_low_multiple_and_old_calls_stay_unmeasured(self):
        """Un call relayé avant que le bot ne garde le plus bas n'entre pas dans la baisse moyenne : son début n'a pas été suivi."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "callers.db"
            store = Store(path)
            store.close()
            # Base telle qu'avant l'ajout de la colonne, avec un call en cours de suivi
            old = sqlite3.connect(path)
            old.execute("ALTER TABLE calls DROP COLUMN low_multiple")
            old.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status)"
                " VALUES ('c1', 'u1', 'cupsey', 'w', 'm', 'S', 100, 101, 'envoye')"
            )
            old.commit()
            old.close()

            store = Store(path)
            try:
                store.save_progress("c1", 0.6, 200.0)
                store.save_progress("c1", 2.4, 400.0)
                self.assertEqual(store.x2_delays("u1"), [300.0])  # le temps pour faire x2 reste mesuré
                self.assertEqual(store.x2_dips(), [])  # mais pas la baisse : on ne sait pas ce qui précédait
            finally:
                store.close()


class DipTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def relay(self, callout_id: str, user_id: str = "u1", status: str = SENT):
        callout = Callout(
            id=callout_id, wallet="w", mint="m" + callout_id, created_ts=100.0, thesis="", mcap_usd=50_000.0,
            price_usd=0.001, media_url=None, user_id=user_id, user_name="cupsey", symbol="S", coin_name="Coin",
        )
        self.store.record(callout, "cupsey", status, 105.0, 1)

    def test_lowest_reading_before_x2_is_kept_then_frozen(self):
        self.relay("c1")
        self.store.save_progress("c1", 0.9, 130.0)
        self.store.save_progress("c1", 0.7, 160.0)  # le plus bas : 30 % sous le prix du call
        self.store.save_progress("c1", 1.4, 190.0)
        self.assertEqual(self.store.x2_dips(), [])  # pas encore à x2 : rien à compter
        self.store.save_progress("c1", 2.1, 220.0)
        self.assertEqual([round(d, 6) for d in self.store.x2_dips()], [30.0])
        # Après le x2, une rechute ne change plus rien : c'est la baisse AVANT le x2 qui est mesurée
        self.store.save_progress("c1", 0.2, 250.0)
        self.assertEqual([round(d, 6) for d in self.store.x2_dips("u1")], [30.0])
        self.assertEqual(self.store.x2_dips("u-inconnu"), [])

    def test_call_never_read_below_its_price_counts_for_zero(self):
        self.relay("c1")
        self.store.save_progress("c1", 1.3, 130.0)
        self.store.save_progress("c1", 2.5, 160.0)
        self.assertEqual(self.store.x2_dips(), [0.0])

    def test_calls_below_x2_and_unsent_calls_are_left_out(self):
        self.relay("c1")
        self.store.save_progress("c1", 0.1, 130.0)  # jamais monté à x2
        self.relay("c2", status=TOO_OLD)
        self.store.save_progress("c2", 2.5, 130.0)  # jamais relayé
        self.assertEqual(self.store.x2_dips(), [])


class CalledTest(unittest.TestCase):
    def test_a_wallet_has_called_a_token_once_any_call_is_recorded(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        self.assertFalse(store.called("wallet-1", "mint-1"))
        callout = Callout("c1", "wallet-1", "mint-1", 100.0, "", None, 0.001, None, user_id="u1")
        store.record(callout, "cupsey", TOO_OLD, 130.0)  # même non relayé, le call existe : le suivant n'est pas de lui
        self.assertTrue(store.called("wallet-1", "mint-1"))
        self.assertFalse(store.called("wallet-1", "mint-2"))
        self.assertFalse(store.called("wallet-2", "mint-1"))


if __name__ == "__main__":
    unittest.main()
