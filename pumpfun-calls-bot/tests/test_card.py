import io
import unittest

from PIL import Image

from callsbot.card import SIZE, CardData, CardMaker, card_data, fmt_gain, fmt_mcap, fmt_span, nice_ticks, render
from callsbot.market import Candle, Market, parse_candles, parse_token, pick_frame
from callsbot.store import TrackedCall

MINT = "DdLAc65EoiqmWN5ovfTsWUQZyYPQt5y3NK42BJrupump"
CALL = TrackedCall("c1", "bonCaller", MINT, "TKN", 1000.0, 7, 50_000.0, 0.00005, 0.0)


def candles(count: int, start: float = 0.9, growth: float = 1.05) -> list[Candle]:
    out, price = [], start
    for i in range(count):
        close = price * growth
        out.append(Candle(1000.0 + i * 60, price, close * 1.02, price * 0.98, close))
        price = close
    return out


def opened(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png))


class FormatTest(unittest.TestCase):
    def test_mcap(self):
        for value, text in ((45_600, "45.6K"), (494_000, "494K"), (50_000, "50K"), (1_234_000, "1.23M"), (950, "950")):
            self.assertEqual(fmt_mcap(value), text)

    def test_gain_and_span(self):
        self.assertEqual(fmt_gain(10.83), "+983%")
        self.assertEqual([fmt_span(s) for s in (20, 900, 8040, 100_000)], ["1m", "15m", "2h 14m", "1d 3h"])

    def test_ticks_are_round(self):
        self.assertEqual(nice_ticks(40_000, 520_000), [200_000, 400_000])
        self.assertEqual(nice_ticks(5, 5), [])


class RenderTest(unittest.TestCase):
    def data(self, **changes) -> CardData:
        values = dict(
            symbol="TKN", name="Token Protocol", mint=MINT, caller="bonCaller", call_mcap=45_600.0, multiple=5.3,
            milestone=5.0, age_s=900.0, call_ts=1300.0, candles=candles(40),
        )
        return CardData(**(values | changes))

    def test_renders_a_square_png(self):
        image = opened(render(self.data()))
        self.assertEqual((image.format, image.size), ("PNG", (SIZE, SIZE)))

    def test_renders_without_candles_or_logo(self):
        self.assertEqual(opened(render(self.data(candles=[], logo=None))).size, (SIZE, SIZE))

    def test_unreadable_logo_and_odd_names_do_not_break(self):
        data = self.data(logo=b"pas une image", symbol="🚀", name="狗狗币 " + "x" * 80, caller="un_nom_de_caller_vraiment_tres_long")
        self.assertEqual(opened(render(data)).size, (SIZE, SIZE))

    def test_huge_multiple_fits(self):
        self.assertEqual(opened(render(self.data(multiple=1234.5, milestone=20.0))).size, (SIZE, SIZE))


class CardDataTest(unittest.TestCase):
    def test_candles_become_multiples_of_the_call_price(self):
        market = Market(name="Token", candles=[Candle(1000.0, 0.00005, 0.0001, 0.00004, 0.000075)])
        data = card_data(CALL, 5.0, 5.2, 1900.0, market)
        self.assertEqual([round(v, 6) for v in data.candles[0]], [1000.0, 1.0, 2.0, 0.8, 1.5])
        self.assertEqual((data.call_mcap, data.age_s, data.name), (50_000.0, 900.0, "Token"))

    def test_mcap_falls_back_to_pumpfun_supply(self):
        call = TrackedCall("c1", "bonCaller", MINT, "TKN", 1000.0, 7, None, 0.00005, 0.0)
        self.assertEqual(card_data(call, 5.0, 5.0, 1900.0, Market()).call_mcap, 50_000.0)


class CardMakerTest(unittest.IsolatedAsyncioTestCase):
    async def test_never_raises(self):
        class Broken:
            async def fetch(self, mint, call_ts, now):
                raise RuntimeError("panne")

        with self.assertLogs("card", level="ERROR"):
            self.assertIsNone(await CardMaker(Broken(), mascot=None).build(CALL, 5.0, 5.2, 1900.0))

    async def test_builds_from_market(self):
        class Source:
            async def fetch(self, mint, call_ts, now):
                return Market(name="Token", candles=[Candle(k.ts, *(v * CALL.price_usd for v in k[1:])) for k in candles(20)])

        png = await CardMaker(Source(), mascot=None).build(CALL, 5.0, 5.2, 1900.0)
        self.assertEqual(opened(png).size, (SIZE, SIZE))


class MarketParsingTest(unittest.TestCase):
    def test_candles_sorted_and_cleaned(self):
        data = {"data": {"attributes": {"ohlcv_list": [[120, 2, 3, 1, 2.5, 9], [60, 1, 2, 1, 2, 9], [0, 0, 0, 0, 0, 0], "x"]}}}
        self.assertEqual(parse_candles(data), [Candle(60, 1, 2, 1, 2), Candle(120, 2, 3, 1, 2.5)])
        self.assertEqual(parse_candles(None), [])

    def test_token_sheet(self):
        data = {
            "data": {"attributes": {"name": "Token", "symbol": "TKN", "image_url": "https://assets.example/logo.png"}},
            "included": [
                {"type": "pool", "attributes": {"address": "petit", "pool_created_at": "2026-10-03T21:15:09Z", "reserve_in_usd": "559"}},
                {"type": "pool", "attributes": {"address": "gros", "pool_created_at": "2026-10-03T21:06:33Z", "reserve_in_usd": "15932"}},
            ],
        }
        name, symbol, image, pools = parse_token(data)
        self.assertEqual((name, symbol, image), ("Token", "TKN", "https://assets.example/logo.png"))
        self.assertEqual([p.address for p in pools], ["gros", "petit"])
        self.assertEqual(parse_token({"data": {"attributes": {"image_url": "missing.png"}}}), ("", "", "", []))

    def test_frame_keeps_the_chart_under_80_candles(self):
        self.assertEqual(pick_frame(20 * 60)[0], 60)
        self.assertEqual(pick_frame(3 * 3600)[0], 300)
        self.assertEqual(pick_frame(72 * 3600)[0], 3600)


if __name__ == "__main__":
    unittest.main()
