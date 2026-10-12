import unittest

import aiohttp

from callsbot.prices import DEXSCREENER, JUPITER, Prices, Quote

MINT = "MintA111pump"


class FakeResponse:
    def __init__(self, status, data):
        self.status = status
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def json(self, content_type=None):
        return self.data


class FakeSession:
    """Fausses sources de prix : ce que répond DexScreener (liste de paires) et Jupiter (prix par token)."""

    def __init__(self, dexscreener=None, jupiter=None):
        self.dexscreener = dexscreener  # None : la source ne répond pas (erreur 500)
        self.jupiter = jupiter
        self.error: Exception | None = None
        self.urls: list[str] = []

    def get(self, url, params=None, timeout=None):
        self.urls.append(url)
        if self.error:
            raise self.error
        if url.startswith(DEXSCREENER):
            data = self.dexscreener
        elif self.jupiter is None:
            data = None
        else:
            # Comme le vrai Jupiter : seulement les tokens demandés
            data = {mint: info for mint, info in self.jupiter.items() if mint in params["ids"].split(",")}
        return FakeResponse(200 if data is not None else 500, data)


def pair(mint, price, liquidity=5000):
    return {"baseToken": {"address": mint}, "priceUsd": str(price), "liquidity": {"usd": liquidity}}


class QuotesTest(unittest.IsolatedAsyncioTestCase):
    async def test_both_sources_are_asked_and_named_usual_source_first(self):
        session = FakeSession([pair(MINT, 0.002)], {MINT: {"usdPrice": 0.0021}})
        self.assertEqual(await Prices(session).quotes(MINT), [Quote("DexScreener", 0.002), Quote("Jupiter", 0.0021)])
        self.assertEqual(sorted(session.urls), sorted([DEXSCREENER + MINT, JUPITER]))

    async def test_source_that_does_not_know_the_token_is_left_out(self):
        self.assertEqual(await Prices(FakeSession([], {MINT: {"usdPrice": 0.0021}})).quotes(MINT), [Quote("Jupiter", 0.0021)])
        self.assertEqual(await Prices(FakeSession([pair(MINT, 0.002)], {})).quotes(MINT), [Quote("DexScreener", 0.002)])
        # Un prix nul ou illisible ne compte pas comme un prix
        self.assertEqual(await Prices(FakeSession([pair(MINT, 0)], {MINT: {"usdPrice": "?"}})).quotes(MINT), [])

    async def test_source_down_is_left_out_and_never_raises(self):
        self.assertEqual(await Prices(FakeSession(None, {MINT: {"usdPrice": 0.0021}})).quotes(MINT), [Quote("Jupiter", 0.0021)])
        session = FakeSession([pair(MINT, 0.002)], {MINT: {"usdPrice": 0.0021}})
        session.error = aiohttp.ClientError("réseau coupé")
        self.assertEqual(await Prices(session).quotes(MINT), [])

    async def test_usd_still_asks_jupiter_only_for_what_dexscreener_does_not_know(self):
        session = FakeSession([pair("A", 0.5)], {"B": {"usdPrice": 2.0}, "A": {"usdPrice": 9.0}})
        self.assertEqual(await Prices(session).usd(["A", "B", "A"]), {"A": 0.5, "B": 2.0})
        self.assertEqual(session.urls, [DEXSCREENER + "A,B", JUPITER])
        session = FakeSession([pair("A", 0.5)], {})
        self.assertEqual(await Prices(session).usd(["A"]), {"A": 0.5})
        self.assertEqual(session.urls, [DEXSCREENER + "A"])  # tout est connu : Jupiter n'est pas appelé


if __name__ == "__main__":
    unittest.main()
