"""Scan manuel de la liste des callers : le fichier de demande posé par la commande /scan d'abo-bot (SCAN_REQUEST)."""

import tempfile
from pathlib import Path

from callsbot.bot import SCAN_REQUEST
from callsbot.pumpfun import ApiError
from tests.test_bot import BotCase, call


class ManualScanTest(BotCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.request = Path(folder.name) / SCAN_REQUEST
        self.bot.scan_request = self.request

    async def test_a_request_starts_a_selection_without_waiting_for_the_refresh_delay(self):
        await self.select()
        self.sender.sent.clear()
        self.assertFalse(self.bot.selection_due())  # la liste vient d'être faite
        self.request.write_text("1")
        self.assertTrue(self.bot.selection_due())
        await self.bot.step()  # relit le classement
        self.assertFalse(self.request.exists())  # une demande = un scan
        self.assertTrue(self.bot.queue)
        while self.bot.queue:
            await self.bot.evaluate_next()
        # un bilan à la fin, même quand personne n'est entré ni sorti
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("Good callers: 1 selected out of 2", self.sender.sent[0])
        self.assertFalse(self.bot.selection_due())

    async def test_a_scheduled_selection_sends_no_summary(self):
        await self.select()
        self.sender.sent.clear()
        self.now += 7 * 3600
        await self.select()
        self.assertEqual(self.sender.sent, [])

    async def test_a_request_during_a_selection_is_answered_by_it(self):
        await self.select()
        self.sender.sent.clear()
        self.now += 7 * 3600
        await self.bot.start_selection()  # sélection normale en cours
        self.request.write_text("1")
        self.pump.pages = [[call("ancien", 3600)]]
        await self.bot.step()
        self.assertFalse(self.request.exists())
        while self.bot.queue:
            await self.bot.evaluate_next()
        self.assertEqual(len(self.sender.sent), 1)  # le bilan de la sélection en cours
        self.assertFalse(self.bot.selection_due())  # pas de second scan derrière

    async def test_the_request_stays_when_the_ranking_cannot_be_read(self):
        await self.select()
        self.request.write_text("1")
        self.pump.top_callers = self.failing
        with self.assertRaises(ApiError):
            await self.bot.step()
        self.assertTrue(self.request.exists())  # retenté au tour suivant

    async def failing(self, top):
        raise ApiError("panne")

    async def test_no_request_file_means_no_manual_scan(self):
        self.bot.scan_request = None  # comme dans tous les autres tests
        await self.select()
        self.assertFalse(self.bot.scan_requested())
        self.assertFalse(self.bot.selection_due())

    async def test_a_request_is_dropped_when_the_selection_is_disabled(self):
        self.cfg.selection.enabled = False
        self.request.write_text("1")
        self.pump.pages = [[call("ancien", 3600)]]
        await self.bot.step()
        self.assertFalse(self.request.exists())
        self.assertFalse(self.bot.manual_scan)
