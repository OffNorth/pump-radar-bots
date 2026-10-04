import unittest

from callsbot.pumpfun import PumpFun

STATS = {
    "daily": {"calloutsWithMultiple": 2, "twoXPercent": 50},
    "weekly": {"calloutsWithMultiple": 22, "twoXPercent": 81.8, "medianMultiple": 4.3, "averageMultiple": 9.0},
    "monthly": {"calloutsWithMultiple": 100, "twoXPercent": 78, "medianMultiple": 3.0, "averageMultiple": 5.4},
}


class StatsWindowsTest(unittest.IsolatedAsyncioTestCase):
    async def test_week_and_month_come_from_one_request(self):
        """pump.fun renvoie toutes les périodes ensemble : la régularité ne coûte aucune requête de plus."""
        pump = PumpFun(None, 0.0)
        paths: list[str] = []

        async def fake_get(path, params=None):
            paths.append(path)
            return STATS

        pump._get = fake_get
        result = await pump.caller_stats_windows("Wallet1", ("weekly", "monthly"))
        self.assertEqual(paths, ["/users/Wallet1/callout-stats"])
        self.assertEqual((result["weekly"].calls, round(result["weekly"].x2_pct)), (22, 82))
        self.assertEqual((result["monthly"].calls, result["monthly"].x2_pct), (100, 78.0))

    async def test_missing_period_gives_none(self):
        pump = PumpFun(None, 0.0)

        async def fake_get(path, params=None):
            return {"weekly": STATS["weekly"]}  # pas de mois

        pump._get = fake_get
        result = await pump.caller_stats_windows("Wallet1", ("weekly", "monthly"))
        self.assertIsNotNone(result["weekly"])
        self.assertIsNone(result["monthly"])


if __name__ == "__main__":
    unittest.main()
