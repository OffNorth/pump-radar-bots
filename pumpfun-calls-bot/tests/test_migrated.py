"""[polling] only_migrated : seuls les calls dont le token a déjà quitté la bonding curve sont relayés."""

import unittest
from dataclasses import replace

from callsbot.config import ConfigError, parse_config
from callsbot.store import NOT_MIGRATED, SENT
from callsbot.tokens import TokenInfo, from_dexscreener
from tests.test_bot import BotCase, call


class StageTokens:
    """Fiche du token selon son adresse : stage[mint] = True (migré), False (courbe), None (inconnu) ; absent = pas de fiche."""

    def __init__(self, stage: dict):
        self.stage = stage

    async def lookup(self, mint):
        if mint not in self.stage:
            return None
        return TokenInfo(name="Token", symbol="TKN", mcap_usd=90_000.0, price_usd=0.0012, graduated=self.stage[mint])


class OnlyMigratedTest(BotCase):
    def setUp(self):
        super().setUp()
        self.cfg = replace(self.cfg, only_migrated=True)
        self.bot = self.make_bot()
        self.bot.tokens = StageTokens({"MigrA111pump": True, "CurvB222pump": False, "UnknC333pump": None})

    async def test_only_migrated_tokens_are_relayed(self):
        await self.ready()
        self.pump.pages = [[
            call("migre", 10, mint="MigrA111pump"),
            call("courbe", 12, mint="CurvB222pump"),
            call("inconnu", 14, mint="UnknC333pump"),
            call("sans-fiche", 16, mint="NoneD444pump"),
            call("ancien", 3600),
        ]]
        self.assertEqual(await self.bot.poll_feed(), 1)
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("MigrA111pump", self.sender.sent[0])
        self.assertEqual(self.store.count(SENT), 1)
        self.assertEqual(self.store.count(NOT_MIGRATED), 3)

    async def test_skipped_call_is_never_sent_later(self):
        await self.ready()
        self.pump.pages = [[call("courbe", 10, mint="CurvB222pump"), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)
        # Le token migre entre-temps : le call écarté reste écarté (il est noté en base)
        self.bot.tokens.stage["CurvB222pump"] = True
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(self.sender.sent, [])

    async def test_off_relays_everything(self):
        self.cfg = replace(self.cfg, only_migrated=False)
        self.bot = self.make_bot()
        self.bot.tokens = StageTokens({"CurvB222pump": False})
        await self.ready()
        self.pump.pages = [[call("courbe", 10, mint="CurvB222pump"), call("sans-fiche", 12, mint="NoneD444pump"), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 2)
        self.assertEqual(self.store.count(NOT_MIGRATED), 0)


class DexScreenerStageTest(unittest.TestCase):
    def pair(self, dex, liquidity=1000):
        return {"chainId": "solana", "dexId": dex, "baseToken": {"symbol": "A"}, "liquidity": {"usd": liquidity}}

    def test_pump_token_with_only_its_curve_pair_is_not_migrated(self):
        self.assertIs(from_dexscreener([self.pair("pumpfun")]).graduated, False)

    def test_pump_token_with_another_pool_is_migrated(self):
        self.assertIs(from_dexscreener([self.pair("pumpfun", 10), self.pair("pumpswap", 9000)]).graduated, True)

    def test_other_tokens_stage_unknown(self):
        self.assertIsNone(from_dexscreener([self.pair("raydium")]).graduated)


class ConfigTest(unittest.TestCase):
    def test_off_by_default_and_read_from_polling(self):
        self.assertFalse(parse_config({}, {}).only_migrated)
        self.assertTrue(parse_config({"polling": {"only_migrated": True}}, {}).only_migrated)

    def test_rejects_non_boolean(self):
        with self.assertRaises(ConfigError):
            parse_config({"polling": {"only_migrated": "yes"}}, {})


if __name__ == "__main__":
    unittest.main()
