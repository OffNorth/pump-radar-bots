import sqlite3
import tempfile
import unittest
from pathlib import Path

from callsbot.store import Store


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


if __name__ == "__main__":
    unittest.main()
