import io
import time
import unittest
from unittest import mock

from PIL import Image

from callsbot.card import (
    FINAL, SIZE, CardData, CardMaker, Moment, Scene, card_data, chart_candles, fmt_gain, fmt_mcap, fmt_span,
    nice_ticks, render, thumbnail, trace,
)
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
        # Dans la vidéo, le prix peut passer sous celui du call avant le palier
        self.assertEqual([fmt_gain(m) for m in (1.0, 0.999, 0.8)], ["+0%", "+0%", "-20%"])
        self.assertEqual([fmt_span(s) for s in (20, 900, 8040, 100_000)], ["1m", "15m", "2h 14m", "1d 3h"])

    def test_ticks_are_round(self):
        self.assertEqual(nice_ticks(40_000, 520_000), [200_000, 400_000])
        self.assertEqual(nice_ticks(5, 5), [])


class RenderTest(unittest.TestCase):
    def data(self, **changes) -> CardData:
        return data(**changes)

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


def data(**changes) -> CardData:
    values = dict(
        symbol="TKN", name="Token Protocol", mint=MINT, caller="bonCaller", call_mcap=45_600.0, multiple=5.3,
        milestone=5.0, age_s=900.0, call_ts=1300.0, candles=candles(40),
    )
    return CardData(**(values | changes))


class TraceTest(unittest.TestCase):
    """Le tracé du graphique dans la vidéo : de l'arrêt au call (0) au palier (1)."""

    def setUp(self):
        # Le call est fait pendant la 6e bougie (1300 à 1360 s), au rang 5
        self.data = data()
        self.candles = chart_candles(self.data)

    def test_starts_at_the_call(self):
        shown, multiple = trace(self.data, self.candles, 0.0)
        self.assertEqual((shown, multiple), (self.candles[:5], 1.0))  # ce qui précède le call, et +0 %

    def test_ends_at_the_alert(self):
        shown, multiple = trace(self.data, self.candles, 1.0)
        self.assertEqual((len(shown), multiple, shown[-1].close), (40, 5.3, 5.3))
        self.assertEqual(trace(self.data, self.candles, 7.0), trace(self.data, self.candles, 1.0))  # borné

    def test_candles_come_one_by_one_and_the_last_one_grows(self):
        # 35 bougies à tracer : à 1/35 la bougie du call est entière, à 1,5/35 la suivante est à moitié
        shown, multiple = trace(self.data, self.candles, 1 / 35)
        self.assertEqual((shown, multiple), (self.candles[:6], self.candles[5].close))
        shown, multiple = trace(self.data, self.candles, 1.5 / 35)
        whole, half = self.candles[6], shown[-1]
        self.assertEqual((len(shown), half.open), (7, whole.open))
        self.assertAlmostEqual(half.close, (whole.open + whole.close) / 2)
        self.assertAlmostEqual(half.high, (whole.open + whole.high) / 2)
        self.assertAlmostEqual(multiple, (self.candles[5].close + whole.close) / 2)

    def test_multiple_follows_the_real_candles_even_down(self):
        # Le prix baisse après le call avant de monter : la vidéo le montre, elle n'invente pas une montée
        dip = [Candle(1000.0 + i * 60, 1.0, 1.0, 0.5, 0.6) for i in range(6)] + candles(34, start=0.6, growth=1.08)
        late = data(candles=dip, call_ts=1000.0, multiple=5.3)
        self.assertLess(trace(late, chart_candles(late), 3 / 40)[1], 1.0)

    def test_without_candles_the_multiple_follows_the_curve(self):
        flat = data(candles=[])
        self.assertEqual(chart_candles(flat), [])
        self.assertEqual([trace(flat, [], p) for p in (0.0, 1.0)], [([], 1.0), ([], 5.3)])
        self.assertTrue(1.0 < trace(flat, [], 0.5)[1] < 5.3)


class SceneTest(unittest.TestCase):
    """L'image à un instant donné de la vidéo."""

    @classmethod
    def setUpClass(cls):
        cls.start, cls.middle = Moment(0.0, 0.0), Moment(0.5, 0.0)
        cls.scene = Scene(data(), None, [cls.start, cls.middle, FINAL])

    def small(self, moment: Moment) -> bytes:
        return self.scene.image(moment).convert("RGB").reduce(8).tobytes()

    def test_the_picture_changes_along_the_way(self):
        self.assertEqual(len({self.small(self.start), self.small(self.middle), self.small(FINAL)}), 3)

    def test_same_moment_same_picture(self):
        self.assertEqual(self.small(self.middle), self.small(self.middle))

    def test_multiple_shown_goes_from_the_call_to_the_alert(self):
        self.assertEqual((self.scene.multiple(self.start), self.scene.multiple(FINAL)), (1.0, 5.3))

    def test_still_image_is_the_last_moment(self):
        # L'image fixe de render() et la dernière image d'une scène à un seul instant sont la même chose
        self.assertEqual(render(data()), Scene(data()).png())

    def test_draws_every_moment_without_candles(self):
        scene = Scene(data(candles=[]), None, [self.start, self.middle, FINAL])
        for moment in (self.start, self.middle, FINAL):
            self.assertEqual(scene.image(moment).size, (2 * SIZE, 2 * SIZE))

    def test_thumbnail_fits_telegram_limits(self):
        picture = thumbnail(self.scene.png())
        self.assertEqual((opened(picture).format, opened(picture).size), ("JPEG", (320, 320)))
        self.assertLess(len(picture), 200_000)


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
        card = await CardMaker(Source(), mascot=None).build(CALL, 5.0, 5.2, 1900.0)
        self.assertEqual(opened(card.image).size, (SIZE, SIZE))
        self.assertIsNone(card.video)

    async def test_video_only_when_asked_and_possible(self):
        film = FakeFilm()
        card = await CardMaker(Source(), mascot=None, film=film).build(CALL, 5.0, 5.2, 1900.0)
        self.assertEqual((card.video, film.shot), (None, 0))  # pas demandée
        card = await CardMaker(Source(), mascot=None).build(CALL, 5.0, 5.2, 1900.0, video=True)
        self.assertEqual((card.video, card.thumbnail), (None, None))  # demandée, mais pas de ffmpeg

    async def test_builds_the_video_with_its_thumbnail(self):
        film = FakeFilm()
        card = await CardMaker(Source(), mascot=None, film=film).build(CALL, 5.0, 5.2, 1900.0, video=True)
        self.assertEqual((card.video, card.duration_s, film.shot), (b"MP4", 2.0, 1))
        self.assertEqual(opened(card.image).size, (SIZE, SIZE))  # l'image reste là, en secours
        self.assertEqual(opened(card.thumbnail).format, "JPEG")

    async def test_failed_video_leaves_the_image(self):
        film = FakeFilm(error=RuntimeError("ffmpeg a échoué"))
        with self.assertLogs("card", level="WARNING"):
            card = await CardMaker(Source(), mascot=None, film=film).build(CALL, 5.0, 5.2, 1900.0, video=True)
        self.assertEqual((card.video, card.thumbnail), (None, None))
        self.assertEqual(opened(card.image).size, (SIZE, SIZE))

    async def test_slow_video_is_dropped_and_told_to_stop(self):
        film = FakeFilm(slow=True)
        with mock.patch("callsbot.card.VIDEO_TIMEOUT_S", 0.05), self.assertLogs("card", level="WARNING"):
            card = await CardMaker(Source(), mascot=None, film=film).build(CALL, 5.0, 5.2, 1900.0, video=True)
        self.assertIsNone(card.video)
        self.assertEqual(opened(card.image).size, (SIZE, SIZE))
        for _ in range(100):  # la fabrication tourne à part : elle voit le signal d'arrêt juste après
            if film.stopped:
                break
            time.sleep(0.02)
        self.assertTrue(film.stopped)


class Source:
    """Faux GeckoTerminal : vingt bougies qui montent."""

    async def fetch(self, mint, call_ts, now):
        return Market(name="Token", candles=[Candle(k.ts, *(v * CALL.price_usd for v in k[1:])) for k in candles(20)])


class FakeFilm:
    """Faux video.Film : pas de ffmpeg. error : la fabrication échoue. slow : elle dure jusqu'au signal d'arrêt."""

    def __init__(self, error: Exception | None = None, slow: bool = False):
        self.moments = [Moment(0.0, 0.0), FINAL]
        self.duration_s = 2.0
        self.error, self.slow = error, slow
        self.shot = 0
        self.stopped = False

    def shoot(self, scene, stop=None):
        self.shot += 1
        if self.slow:
            self.stopped = stop.wait(5)
        if self.error:
            raise self.error
        return b"MP4"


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
