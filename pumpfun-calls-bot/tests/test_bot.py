import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from callsbot.bot import AWAIT_MAX_S, LIVE_STATS_GAP_S, SAFE_INTERVAL_S, Bot
from callsbot.config import Account, Alerts, Config, Live, Selection
from callsbot.holders import HoldersError
from callsbot.live import HeadRow
from callsbot.prices import Quote
from callsbot.pumpfun import ApiError, Callout, Caller, CallerStats, PumpFun, RateLimited
from callsbot.store import REJECTED, SENT, SHOWN, TOO_OLD, Store
from callsbot.telegram import SendError
from callsbot.tokens import TokenInfo

NOW = 1_800_000_000.0
GOOD = Caller("u-good", "bonCaller", "WalletGood1111111111111111111111111111111111", 1, 5000.0)
BAD = Caller("u-bad", "mauvaisCaller", "WalletBad11111111111111111111111111111111111", 2, 4000.0)
PINNED = Account("ami", "WalletPinned11111111111111111111111111111111")


def call(callout_id: str, age_s: float, caller: Caller = GOOD, mint: str = "MintA111pump", price: float = 0.001) -> Callout:
    return Callout(
        id=callout_id, wallet=caller.wallet, mint=mint, created_ts=NOW - age_s, thesis="thèse",
        mcap_usd=50_000.0, price_usd=price, media_url=None, user_id=caller.user_id, user_name=caller.name,
        symbol="TKN", coin_name="Token",
    )


class FakePump:
    def __init__(self):
        self.pages: list[list[Callout]] = [[]]  # pages du flux, de la plus récente à la plus ancienne
        self.ranking: list[Caller] = [GOOD, BAD]
        self.stats: dict[str, CallerStats | None] = {
            GOOD.wallet: CallerStats(calls=20, x2_pct=80.0, median_multiple=3.0, average_multiple=5.0),
            BAD.wallet: CallerStats(calls=20, x2_pct=20.0, median_multiple=1.3, average_multiple=1.5),
        }
        # Statistiques sur 30 jours (régularité). Absentes par défaut : le critère du mois est alors ignoré
        self.month: dict[str, CallerStats | None] = {}
        self.stats_error: ApiError | None = None
        self.feed_requests = 0
        self.log: list[str] = []  # ordre des requêtes

    async def feed_new(self, page_token="", min_position_usd=0.0):
        self.feed_requests += 1
        self.log.append("flux")
        index = int(page_token or 0)
        items = self.pages[index] if index < len(self.pages) else []
        return list(items), str(index + 1) if index + 1 < len(self.pages) else ""

    async def top_callers(self, limit):
        self.log.append("classement")
        return list(self.ranking)[:limit]

    async def caller_stats(self, wallet, window):
        self.log.append("stats")
        if self.stats_error:
            raise self.stats_error
        return self.stats[wallet]

    async def caller_stats_windows(self, wallet, windows):
        """Une seule requête pour la période jugée et le mois, comme le vrai pump.fun."""
        self.log.append("stats")
        if self.stats_error:
            raise self.stats_error
        return {windows[0]: self.stats[wallet], "monthly": self.month.get(wallet)}


class FakeTokens:
    async def lookup(self, mint):
        return TokenInfo(name="Token", symbol="TKN", mcap_usd=60_000.0, price_usd=0.0012)


class FakePrices:
    """values : les prix de DexScreener. jupiter : ceux de Jupiter (None : les mêmes ; {} : il ne connaît aucun token)."""

    def __init__(self):
        self.values: dict[str, float] = {}
        self.jupiter: dict[str, float] | None = None
        self.asked: list[str] = []  # tokens dont le prix a été redemandé aux deux sources

    async def usd(self, mints):
        jupiter = self.values if self.jupiter is None else self.jupiter
        return {m: self.values.get(m) or jupiter[m] for m in mints if m in self.values or m in jupiter}

    async def quotes(self, mint):
        self.asked.append(mint)
        sources = (("DexScreener", self.values), ("Jupiter", self.values if self.jupiter is None else self.jupiter))
        return [Quote(source, prices[mint]) for source, prices in sources if mint in prices]


class FakeSender:
    def __init__(self):
        self.sent: list[str] = []
        self.replies: list[int | None] = []
        self.error: SendError | None = None
        self.photos: list[bytes] = []
        self.photo_error: SendError | None = None
        self.videos: list[tuple[bytes, bytes | None]] = []  # (vidéo, vignette)
        self.video_error: SendError | None = None
        self.to_admins: list[str] = []
        self.admins_reached = 1

    async def send(self, text, reply_to=None):
        if self.error:
            raise self.error
        self.sent.append(text)
        self.replies.append(reply_to)
        return 100 + len(self.sent)

    async def send_admins(self, text):
        if self.error:
            raise self.error
        self.to_admins.append(text)
        return self.admins_reached

    async def send_photo(self, photo, caption, reply_to=None):
        if self.photo_error:
            raise self.photo_error
        self.photos.append(photo)
        return await self.send(caption, reply_to)

    async def send_video(self, video, caption, reply_to=None, thumbnail=None, duration_s=0.0, size=0):
        if self.video_error:
            raise self.video_error
        self.videos.append((video, thumbnail))
        return await self.send(caption, reply_to)


class FakeCards:
    """image=None : image impossible à faire. video : ce que donne la fabrication de la vidéo, si on la demande."""

    def __init__(self, image: bytes | None = b"PNG", video: bytes | None = None):
        self.image = image
        self.video = video
        self.built: list[tuple[str, float]] = []
        self.asked_video: list[bool] = []

    async def build(self, call, milestone, multiple, now, video=False):
        self.built.append((call.mint, milestone))
        self.asked_video.append(video)
        if self.image is None:
            return None
        clip = self.video if video else None
        return SimpleNamespace(
            image=self.image, video=clip, thumbnail=b"JPG" if clip else None, duration_s=6.8 if clip else 0.0, size=1200
        )


class BotCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = NOW
        self.pump, self.sender, self.prices = FakePump(), FakeSender(), FakePrices()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        # Les tests de la liste lisent les annonces dans le channel (announce = "admins" a ses propres tests)
        self.cfg = Config(selection=Selection(announce="channel"), alerts=Alerts())
        self.bot = self.make_bot()

    def make_bot(self, dry=False):
        return Bot(
            self.cfg, self.pump, FakeTokens(), self.prices, self.sender, self.store, dry=dry, clock=lambda: self.now
        )

    async def select(self, bot=None):
        """Une sélection complète : classement relu, chaque caller jugé."""
        bot = bot or self.bot
        await bot.start_selection()
        while bot.queue:
            await bot.evaluate_next()

    async def ready(self):
        """Liste établie et flux démarré : le bot est en régime normal."""
        await self.select()
        self.pump.pages = [[call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.sender.sent.clear()
        self.sender.replies.clear()


class SelectionTest(BotCase):
    async def test_keeps_callers_whose_calls_double(self):
        await self.select()
        self.assertEqual([row.name for row in self.store.good_callers()], ["bonCaller"])
        self.assertFalse(self.store.caller("u-bad").good)

    async def test_first_selection_sends_one_summary(self):
        await self.select()
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("Good callers: 1 selected out of 2", self.sender.sent[0])
        self.assertIn("bonCaller", self.sender.sent[0])
        self.assertNotIn("mauvaisCaller", self.sender.sent[0])

    async def test_caller_removed_when_calls_stop_doubling(self):
        await self.select()
        self.sender.sent.clear()
        self.pump.stats[GOOD.wallet] = CallerStats(calls=22, x2_pct=30.0, median_multiple=1.4, average_multiple=1.6)
        await self.select()
        self.assertEqual(self.store.good_callers(), [])
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("removed from the good callers", self.sender.sent[0])
        self.assertIn("x2 on 30%", self.sender.sent[0])

    async def test_caller_added_when_calls_start_doubling(self):
        await self.select()
        self.sender.sent.clear()
        self.pump.stats[BAD.wallet] = CallerStats(calls=25, x2_pct=60.0, median_multiple=2.2, average_multiple=3.0)
        await self.select()
        self.assertEqual(len(self.store.good_callers()), 2)
        self.assertIn("added to the good callers", self.sender.sent[0])

    async def test_caller_removed_when_leaving_ranking(self):
        await self.select()
        self.sender.sent.clear()
        self.pump.ranking = [BAD]
        await self.select()
        self.assertEqual(self.store.good_callers(), [])
        self.assertIn("dropped out of the pump.fun ranking", self.sender.sent[0])

    async def test_too_few_calls_not_selected(self):
        self.pump.stats[GOOD.wallet] = CallerStats(calls=3, x2_pct=100.0, median_multiple=4.0, average_multiple=4.0)
        await self.select()
        self.assertEqual(self.store.good_callers(), [])
        self.assertIn("3 calls", self.store.caller("u-good").reason)

    async def test_missing_stats_do_not_remove_a_good_caller(self):
        await self.select()
        self.pump.stats[GOOD.wallet] = None
        await self.select()
        self.assertEqual(len(self.store.good_callers()), 1)

    async def test_failed_stats_request_is_retried(self):
        await self.bot.start_selection()
        self.pump.stats_error = ApiError("panne")
        with self.assertRaises(ApiError):
            await self.bot.evaluate_next()
        self.assertEqual(len(self.bot.queue), 2)
        self.pump.stats_error = None
        while self.bot.queue:
            await self.bot.evaluate_next()
        self.assertEqual(len(self.store.good_callers()), 1)

    async def test_empty_ranking_does_not_wipe_the_list(self):
        await self.select()
        self.pump.ranking = []
        with self.assertRaises(ApiError):
            await self.bot.start_selection()
        self.assertEqual(len(self.store.good_callers()), 1)

    async def test_month_must_hold_too(self):
        """Excellent sur 7 jours mais faible sur 30 jours : pas retenu (une bonne semaine peut être de la chance)."""
        self.pump.month[GOOD.wallet] = CallerStats(calls=100, x2_pct=30.0, median_multiple=1.4, average_multiple=1.8)
        await self.select()
        self.assertEqual(self.store.good_callers(), [])
        self.assertIn("30 days", self.store.caller("u-good").reason)

    async def test_month_with_too_few_calls_not_selected(self):
        self.pump.month[GOOD.wallet] = CallerStats(calls=6, x2_pct=100.0, median_multiple=4.0, average_multiple=4.0)
        await self.select()
        self.assertEqual(self.store.good_callers(), [])
        self.assertIn("calls over 30 days", self.store.caller("u-good").reason)

    async def test_good_week_and_good_month_selected(self):
        self.pump.month[GOOD.wallet] = CallerStats(calls=100, x2_pct=78.0, median_multiple=3.0, average_multiple=5.0)
        await self.select()
        self.assertEqual([row.name for row in self.store.good_callers()], ["bonCaller"])
        self.assertIn("78% over 30 days", self.store.caller("u-good").reason)

    async def test_month_check_can_be_turned_off(self):
        self.cfg.selection.check_month = False
        self.pump.month[GOOD.wallet] = CallerStats(calls=100, x2_pct=10.0, median_multiple=1.0, average_multiple=1.0)
        await self.select()
        self.assertEqual(len(self.store.good_callers()), 1)

    async def test_stats_are_fetched_once_per_caller(self):
        """La semaine et le mois viennent de la même requête : pas de requête en plus par caller."""
        await self.select()
        self.assertEqual(self.pump.log.count("stats"), 2)  # GOOD et BAD, une requête chacun

    async def test_list_updates_itself_at_each_cycle(self):
        """Cycle complet sans intervention : un ancien bon caller sort, un nouveau entre, selon les critères."""
        await self.select()
        self.assertEqual([r.name for r in self.store.good_callers()], ["bonCaller"])
        self.sender.sent.clear()
        # Six heures plus tard : le bon caller a baissé, l'autre s'est mis à réussir
        self.pump.stats[GOOD.wallet] = CallerStats(calls=22, x2_pct=35.0, median_multiple=1.5, average_multiple=1.7)
        self.pump.stats[BAD.wallet] = CallerStats(calls=30, x2_pct=70.0, median_multiple=2.8, average_multiple=3.5)
        self.now += 6 * 3600 + 1
        self.assertTrue(self.bot.selection_due())  # le cycle repart tout seul
        await self.select()
        self.assertEqual([r.name for r in self.store.good_callers()], ["mauvaisCaller"])
        texts = " ".join(self.sender.sent)
        self.assertIn("removed from the good callers", texts)
        self.assertIn("added to the good callers", texts)

    async def test_selection_due_again_after_refresh_delay(self):
        self.assertTrue(self.bot.selection_due())
        await self.select()
        self.assertFalse(self.bot.selection_due())
        self.now += 7 * 3600
        self.assertTrue(self.bot.selection_due())

    async def test_announcements_can_be_turned_off(self):
        self.cfg.selection.announce = "off"
        await self.select()
        self.assertEqual(self.sender.sent + self.sender.to_admins, [])
        self.assertEqual(len(self.store.good_callers()), 1)

    async def test_announcements_go_to_admins_only(self):
        self.cfg.selection.announce = "admins"
        await self.select()
        self.assertEqual(self.sender.sent, [])  # rien dans le channel
        self.assertEqual(len(self.sender.to_admins), 1)
        self.assertIn("bonCaller", self.sender.to_admins[0])
        # Un caller qui sort de la liste : annoncé aux administrators, toujours pas au channel
        self.pump.stats[GOOD.wallet] = CallerStats(calls=20, x2_pct=10.0, median_multiple=1.1, average_multiple=1.2)
        self.now += 7 * 3600
        await self.select()
        self.assertEqual(self.sender.sent, [])
        self.assertEqual(len(self.sender.to_admins), 2)
        self.assertIn("bonCaller", self.sender.to_admins[-1])

    async def test_no_reachable_admin_is_reported_not_fatal(self):
        self.cfg.selection.announce = "admins"
        self.sender.admins_reached = 0
        with self.assertLogs("bot", level="WARNING") as logs:
            await self.select()
        self.assertIn("no channel administrator", " ".join(logs.output))
        self.assertEqual(len(self.store.good_callers()), 1)


class FeedTest(BotCase):
    async def test_first_poll_sends_nothing(self):
        await self.select()
        self.sender.sent.clear()
        self.pump.pages = [[call("a", 30), call("b", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(self.sender.sent, [])

    async def test_good_caller_call_relayed_once(self):
        await self.ready()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 1)
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("New call from", self.sender.sent[0])
        self.assertIn("bonCaller", self.sender.sent[0])
        self.assertIn("x2 on 80% of its 20 calls", self.sender.sent[0])
        self.assertEqual(self.store.count(SENT), 1)

    async def test_other_callers_ignored(self):
        await self.ready()
        self.pump.pages = [[call("x", 10, BAD), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(self.sender.sent, [])

    async def test_removed_caller_no_longer_relayed(self):
        await self.ready()
        self.pump.stats[GOOD.wallet] = CallerStats(calls=22, x2_pct=10.0, median_multiple=1.1, average_multiple=1.2)
        await self.select()
        self.sender.sent.clear()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)

    async def test_pinned_account_always_relayed(self):
        self.cfg.accounts = [PINNED]
        self.bot = self.make_bot()
        await self.ready()
        pinned = Caller("u-pin", "ami", PINNED.wallet, 0, 0.0)
        self.pump.pages = [[call("p", 10, pinned), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 1)
        self.assertIn("ami", self.sender.sent[0])

    async def test_not_resent_after_restart(self):
        await self.ready()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        await self.bot.poll_feed()
        again = self.make_bot()  # même base, nouveau lancement
        self.assertEqual(await again.poll_feed(), 0)
        self.assertEqual(len(self.sender.sent), 1)

    async def test_failed_send_is_retried_in_order(self):
        await self.ready()
        self.pump.pages = [[call("second", 10, mint="MintB222pump"), call("premier", 60), call("ancien", 3600)]]
        self.sender.error = SendError("Telegram injoignable")
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(self.store.count(SENT), 0)
        self.sender.error = None
        self.pump.pages = [[call("second", 10, mint="MintB222pump")]]
        self.assertEqual(await self.bot.poll_feed(), 2)
        self.assertIn("MintA111pump", self.sender.sent[0])
        self.assertIn("MintB222pump", self.sender.sent[1])
        self.assertEqual(await self.bot.poll_feed(), 0)

    async def test_call_rejected_by_telegram_does_not_block_the_next_ones(self):
        # Un message que Telegram refuse (texte invalide) ne doit pas rester en tête de file : il bloquerait tous les calls suivants
        await self.ready()
        self.pump.pages = [[call("second", 10, mint="MintB222pump"), call("premier", 60), call("ancien", 3600)]]
        real_send = self.sender.send

        async def send(text, reply_to=None):
            if "MintA111pump" in text:
                raise SendError("Bad Request: can't parse entities", permanent=True, rejected=True)
            return await real_send(text, reply_to)

        self.sender.send = send
        self.assertEqual(await self.bot.poll_feed(), 1)  # le second part malgré le refus du premier
        self.assertIn("MintB222pump", self.sender.sent[0])
        self.assertEqual(self.store.count(REJECTED), 1)
        self.assertEqual(self.bot.pending, [])  # rien à réessayer
        self.assertEqual(await self.bot.poll_feed(), 0)

    async def test_old_call_skipped(self):
        await self.ready()
        self.pump.pages = [[call("tardif", 45 * 60), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(self.store.count(TOO_OLD), 1)

    async def test_busy_feed_read_over_several_pages(self):
        await self.ready()
        self.pump.feed_requests = 0
        self.pump.pages = [
            [call(f"bruit{i}", 5 + i, BAD) for i in range(3)],
            [call("nouveau", 20), call("ancien", 3600)],
        ]
        self.assertEqual(await self.bot.poll_feed(), 1)
        self.assertEqual(self.pump.feed_requests, 2)

    async def test_console_mode_marks_shown(self):
        bot = self.make_bot(dry=True)
        await self.select(bot)
        self.pump.pages = [[call("ancien", 3600)]]
        await bot.poll_feed()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        await bot.poll_feed()
        self.assertEqual(self.store.count(SHOWN), 1)
        self.assertEqual(self.store.count(SENT), 0)


class ClockTest(BotCase):
    async def test_ages_follow_the_site_clock_not_the_pc_clock(self):
        """Horloge du PC en retard de 12 s : un call « vieux de 10 s » pour le PC en a 22 en réalité."""
        await self.ready()
        self.pump.clock_offset = 12.0
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.assertIn("Call posted 22 s ago", self.sender.sent[0])
        self.assertEqual(self.store.get("clock_offset"), "12.0")

    def test_clock_offset_read_from_the_date_header(self):
        pump = PumpFun(session=None, min_gap_s=15)
        # Sat, 03 Oct 2026 10:05:00 GMT = 1791021900 ; le PC affiche 12,5 s de moins
        pump.note_server_time("Sat, 03 Oct 2026 10:05:00 GMT", 1791021900 - 12.0)
        self.assertAlmostEqual(pump.clock_offset, 12.5)
        pump.note_server_time("pas une date", 0.0)   # en-tête illisible : l'écart connu est gardé
        pump.note_server_time("", 0.0)
        self.assertAlmostEqual(pump.clock_offset, 12.5)


class StepTest(BotCase):
    async def test_selection_alternates_with_the_feed(self):
        for _ in range(6):
            await self.bot.step()
        # Premier tour : aucun caller à relayer, un sur un. Dès que bonCaller est retenu, le flux passe avant : 2 pour 1
        self.assertEqual(self.pump.log, ["classement", "stats", "flux", "flux", "stats", "flux"])
        self.assertEqual(len(self.store.good_callers()), 1)

    async def test_busy_feed_goes_before_selection(self):
        await self.bot.step()  # classement
        await self.bot.step()  # stats du premier caller
        self.store.set("feed_head", NOW - 100)
        self.pump.pages = [[call(f"bruit{i}", 5 + i, BAD) for i in range(3)], [call("ancien", 3600)]]
        self.pump.log.clear()
        await self.bot.step()  # relevé chargé : deux pages
        await self.bot.step()  # le flux repasse devant les statistiques, et il est redevenu calme
        self.assertEqual(self.pump.log, ["flux", "flux", "flux"])
        await self.bot.step()  # les statistiques reprennent
        await self.bot.step()
        self.assertEqual(self.pump.log[-2:], ["stats", "flux"])


class SlowTokens:
    """Fiches de token lentes, pour mesurer l'attente et le parallélisme."""

    def __init__(self, delay):
        self.delay = delay
        self.running = 0
        self.max_running = 0

    async def lookup(self, mint):
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        await asyncio.sleep(self.delay)
        self.running -= 1
        return TokenInfo(name="Token", symbol="TKN", mcap_usd=60_000.0, price_usd=0.0012)


class SpeedTest(BotCase):
    async def test_feed_goes_before_statistics_while_judging(self):
        """Pendant le jugement de la liste, le flux passe avant : plus tôt on voit un call, plus tôt on est sur le graphique."""
        self.pump.ranking = [GOOD] + [Caller(f"u{i}", f"c{i}", f"W{i}" + "1" * 40, i + 3, 1.0) for i in range(6)]
        for caller in self.pump.ranking[1:]:
            self.pump.stats[caller.wallet] = CallerStats(calls=20, x2_pct=10.0, median_multiple=1.1, average_multiple=1.1)
        for _ in range(2):
            await self.bot.step()  # classement, puis les statistiques de bonCaller (retenu)
        self.pump.log.clear()
        for _ in range(9):
            await self.bot.step()
        self.assertEqual(self.pump.log, ["flux", "flux", "stats"] * 3)

    async def test_without_followed_caller_judging_goes_one_for_one(self):
        """Rien à relayer tant que personne n'est retenu : la liste se bâtit vite, un tour sur deux."""
        self.pump.stats[GOOD.wallet] = CallerStats(calls=20, x2_pct=10.0, median_multiple=1.1, average_multiple=1.1)
        for _ in range(6):
            await self.bot.step()
        self.assertEqual(self.pump.log, ["classement", "stats", "flux", "stats", "flux", "flux"])

    async def test_rate_limit_falls_back_to_the_safe_interval(self):
        self.pump.min_gap_s = 7.5
        self.bot.slow_down()
        self.assertEqual(self.pump.min_gap_s, SAFE_INTERVAL_S)
        self.pump.min_gap_s = 15.0  # déjà plus lent que le repli : on n'accélère pas
        self.bot.slow_down()
        self.assertEqual(self.pump.min_gap_s, 15.0)

    async def test_pump_loop_slows_down_after_a_block(self):
        self.pump.min_gap_s = 7.5

        async def blocked():
            raise RateLimited(600)

        self.pump.top_callers = lambda limit: blocked()

        async def stop(seconds):
            raise asyncio.CancelledError

        with mock.patch("callsbot.bot.asyncio.sleep", stop):
            with self.assertRaises(asyncio.CancelledError):
                await self.bot.pump_loop()
        self.assertEqual(self.pump.min_gap_s, SAFE_INTERVAL_S)

    async def test_slow_token_card_does_not_hold_the_call(self):
        """Fiche trop lente : le call part quand même, sans attendre plus que lookup_timeout_s."""
        await self.ready()
        self.cfg.selection.enabled = True
        self.cfg.lookup_timeout_s = 0.05
        self.bot.tokens = SlowTokens(delay=5.0)
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        started = asyncio.get_running_loop().time()
        await self.bot.poll_feed()
        self.assertLess(asyncio.get_running_loop().time() - started, 1.0)
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("New call from", self.sender.sent[0])
        self.assertNotIn("Holders", self.sender.sent[0])  # parti sans la fiche du token

    async def test_token_cards_of_one_poll_are_fetched_together(self):
        """Trois calls dans le même relevé : les fiches sont demandées ensemble, l'envoi garde l'ordre des calls."""
        await self.ready()
        self.bot.tokens = tokens = SlowTokens(delay=0.1)
        self.pump.pages = [[
            call("c3", 5, mint="MintC111pump"), call("c2", 10, mint="MintB111pump"), call("c1", 15, mint="MintA111pump"),
            call("ancien", 3600),
        ]]
        started = asyncio.get_running_loop().time()
        await self.bot.poll_feed()
        elapsed = asyncio.get_running_loop().time() - started
        self.assertEqual(tokens.max_running, 3)  # les trois fiches en même temps
        self.assertLess(elapsed, 0.28)  # et pas 3 x 0,1 s l'une après l'autre
        self.assertEqual(len(self.sender.sent), 3)
        self.assertIn("<code>MintA111pump</code>", self.sender.sent[0])  # le plus ancien call part en premier
        self.assertIn("<code>MintB111pump</code>", self.sender.sent[1])
        self.assertIn("<code>MintC111pump</code>", self.sender.sent[2])


class MilestoneTest(BotCase):
    async def relayed(self):
        await self.ready()
        self.pump.pages = [[call("nouveau", 10, price=0.001), call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.call_message_id = 100 + len(self.sender.sent)
        self.sender.sent.clear()
        self.sender.replies.clear()

    async def test_no_alert_below_x2(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0019}
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(self.sender.sent, [])

    async def test_alert_at_x2_sent_once_as_reply(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0021}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(len(self.sender.sent), 1)
        self.assertIn("×2 reached", self.sender.sent[0])
        self.assertIn("bonCaller", self.sender.sent[0])
        self.assertEqual(self.sender.replies, [self.call_message_id])

    async def test_x2_time_is_kept_once_and_shown_on_next_calls(self):
        await self.relayed()
        self.now += 120
        self.prices.values = {"MintA111pump": 0.0015}
        await self.bot.check_milestones()
        self.assertEqual(self.store.x2_delays(), [])  # sous x2 : rien à retenir
        self.now += 180
        self.prices.values = {"MintA111pump": 0.0021}
        await self.bot.check_milestones()
        first = self.store.x2_delays(GOOD.user_id)
        self.assertEqual(len(first), 1)
        self.assertAlmostEqual(first[0], 310, delta=1)  # call posté 10 s avant le relais, x2 relevé 300 s après
        self.now += 60
        self.prices.values = {"MintA111pump": 0.0060}
        await self.bot.check_milestones()
        self.assertEqual(self.store.x2_delays(GOOD.user_id), first)  # l'heure du premier x2 ne bouge plus
        self.assertEqual(self.store.x2_delays("u-inconnu"), [])

        # Un seul x2 mesuré : pas encore de quoi afficher un temps
        self.pump.pages = [[call("suivant", 5, mint="MintB111pump")]]
        await self.bot.poll_feed()
        self.assertIn("New call", self.sender.sent[-1])
        self.assertNotIn("⏱", self.sender.sent[-1])
        # Trois x2 mesurés : le call suivant donne la médiane (5 min)
        for i, delay in enumerate((120, 2000)):
            self.store.db.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status, x2_ts)"
                " VALUES (?, ?, 'bonCaller', 'w', 'm', 'S', ?, ?, 'envoye', ?)",
                (f"vieux{i}", GOOD.user_id, NOW - 9000, NOW - 9000, NOW - 9000 + delay),
            )
        self.pump.pages = [[call("encore", 4, mint="MintC111pump")]]
        await self.bot.poll_feed()
        self.assertIn("⏱ Their x2s usually come within 5 min (across 3 calls that hit x2)", self.sender.sent[-1])
        self.cfg.x2_time = False
        self.pump.pages = [[call("dernier", 3, mint="MintD111pump")]]
        await self.bot.poll_feed()
        self.assertIn("New call", self.sender.sent[-1])
        self.assertNotIn("⏱", self.sender.sent[-1])

    async def test_dip_before_x2_is_measured_and_shown_on_next_calls(self):
        await self.relayed()
        for price in (0.0008, 0.0006, 0.0015):  # le prix descend jusqu'à 40 % sous celui du call, puis remonte
            self.now += 30
            self.prices.values = {"MintA111pump": price}
            await self.bot.check_milestones()
        self.assertEqual(self.store.x2_dips(), [])  # sous x2 : rien à compter
        self.now += 30
        self.prices.values = {"MintA111pump": 0.0021}
        await self.bot.check_milestones()
        self.assertEqual([round(d, 6) for d in self.store.x2_dips(GOOD.user_id)], [40.0])
        self.now += 30
        self.prices.values = {"MintA111pump": 0.0001}  # rechute après le x2 : ne compte pas
        await self.bot.check_milestones()
        self.assertEqual([round(d, 6) for d in self.store.x2_dips()], [40.0])

        # Un seul call mesuré : pas encore de quoi afficher une baisse habituelle
        self.pump.pages = [[call("suivant", 5, mint="MintB111pump")]]
        await self.bot.poll_feed()
        self.assertIn("New call", self.sender.sent[-1])
        self.assertNotIn("📉", self.sender.sent[-1])
        # Trois calls mesurés (40 %, 10 %, 0 %) : le call suivant donne la médiane, sous le temps pour faire x2
        for i, low in enumerate((0.9, 1.0)):
            self.store.db.execute(
                "INSERT INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts, status,"
                " x2_ts, low_multiple) VALUES (?, ?, 'bonCaller', 'w', 'm', 'S', ?, ?, 'envoye', ?, ?)",
                (f"vieux{i}", GOOD.user_id, NOW - 9000, NOW - 9000, NOW - 8700, low),
            )
        self.pump.pages = [[call("encore", 4, mint="MintC111pump")]]
        await self.bot.poll_feed()
        self.assertIn(
            "(across 3 calls that hit x2)" + chr(10) * 2
            + "📉 Before their x2, their calls usually dip 10% below the call price (across 3 calls that hit x2)",
            self.sender.sent[-1],
        )
        # Et dessous, la médiane de tous les callers (ici les mêmes 3 calls)
        self.assertIn(
            "📉 Before their x2, the calls usually dip 10% below the call price (all callers, 3 calls that hit x2)",
            self.sender.sent[-1],
        )
        self.cfg.x2_dip = False
        self.pump.pages = [[call("dernier", 3, mint="MintD111pump")]]
        await self.bot.poll_feed()
        self.assertIn("⏱", self.sender.sent[-1])
        self.assertNotIn("📉", self.sender.sent[-1])

    async def test_each_milestone_alerts_in_turn(self):
        await self.relayed()
        for price, label in ((0.0025, "×2"), (0.0055, "×5"), (0.011, "×10"), (0.025, "×20")):
            self.prices.values = {"MintA111pump": price}
            self.assertEqual(await self.bot.check_milestones(), 1, label)
            self.assertIn(f"{label} reached", self.sender.sent[-1])
        self.prices.values = {"MintA111pump": 0.09}
        self.assertEqual(await self.bot.check_milestones(), 0)  # plus de palier au-dessus de x20

    async def test_jump_gives_only_the_highest_milestone(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0063}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("×5 reached", self.sender.sent[0])
        self.prices.values = {"MintA111pump": 0.0024}  # retombe : x2 n'est pas annoncé après coup
        self.assertEqual(await self.bot.check_milestones(), 0)

    async def test_failed_alert_is_retried(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0021}
        self.sender.error = SendError("Telegram injoignable")
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.sender.error = None
        self.assertEqual(await self.bot.check_milestones(), 1)

    async def test_image_sent_from_x5(self):
        self.bot.cards = FakeCards()
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0025}
        await self.bot.check_milestones()
        self.assertEqual((len(self.sender.sent), self.sender.photos, self.bot.cards.built), (1, [], []))  # x2 : texte
        self.prices.values = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual(self.bot.cards.built, [("MintA111pump", 5.0)])
        self.assertEqual(len(self.sender.photos), 1)
        self.assertIn("×5 reached", self.sender.sent[-1])  # le texte de l'alerte sert de légende
        self.assertEqual(self.sender.replies[-1], self.call_message_id)
        # La vidéo est un choix ([alerts] video) : sans lui, elle n'est ni demandée ni envoyée
        self.assertEqual((self.bot.cards.asked_video, self.sender.videos), ([False], []))

    async def test_video_replaces_the_image_when_enabled(self):
        self.cfg.alerts.video = True
        self.bot.cards = FakeCards(video=b"MP4")
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0025}
        await self.bot.check_milestones()
        self.assertEqual((len(self.sender.sent), self.bot.cards.built), (1, []))  # x2 : toujours en texte
        self.prices.values = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual(self.bot.cards.asked_video, [True])
        self.assertEqual((self.sender.videos, self.sender.photos), ([(b"MP4", b"JPG")], []))  # avec sa vignette
        self.assertIn("×5 reached", self.sender.sent[-1])
        self.assertEqual((len(self.sender.sent), self.sender.replies[-1]), (2, self.call_message_id))  # un seul message

    async def test_alert_goes_with_the_image_when_video_fails(self):
        self.cfg.alerts.video = True
        self.bot.cards = FakeCards(video=None)  # ffmpeg absent ou en échec : il reste l'image
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual((self.sender.videos, self.sender.photos), ([], [b"PNG"]))

    async def test_alert_goes_with_the_image_when_video_is_refused(self):
        self.cfg.alerts.video = True
        self.bot.cards = FakeCards(video=b"MP4")
        await self.relayed()
        self.sender.video_error = SendError("Telegram a refusé le message", permanent=True)
        self.prices.values = {"MintA111pump": 0.0055}
        with self.assertLogs("bot", level="WARNING"):
            self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual((self.sender.videos, self.sender.photos), ([], [b"PNG"]))
        self.assertEqual(len(self.sender.sent), 1)  # une seule alerte, pas une par essai
        self.assertEqual(await self.bot.check_milestones(), 0)

    async def test_alert_goes_as_text_when_video_and_photo_are_refused(self):
        self.cfg.alerts.video = True
        self.bot.cards = FakeCards(video=b"MP4")
        await self.relayed()
        self.sender.video_error = self.sender.photo_error = SendError("Telegram a refusé le message", permanent=True)
        self.prices.values = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual((self.sender.videos, self.sender.photos), ([], []))
        self.assertIn("×5 reached", self.sender.sent[-1])

    async def test_no_image_when_disabled(self):
        self.cfg.alerts.image_from = 0
        self.bot.cards = FakeCards()
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual((self.sender.photos, self.bot.cards.built), ([], []))

    async def test_alert_goes_as_text_when_image_fails(self):
        self.bot.cards = FakeCards(image=None)  # image impossible à faire
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual(self.sender.photos, [])
        self.assertIn("×5 reached", self.sender.sent[-1])

    async def test_alert_goes_as_text_when_photo_is_refused(self):
        self.bot.cards = FakeCards()
        await self.relayed()
        self.sender.photo_error = SendError("Telegram a refusé le message", permanent=True)
        self.prices.values = {"MintA111pump": 0.011}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertEqual(self.sender.photos, [])
        self.assertIn("×10 reached", self.sender.sent[-1])
        self.assertEqual(await self.bot.check_milestones(), 0)  # annoncé une seule fois

    async def test_unknown_price_is_ignored(self):
        await self.relayed()
        self.prices.values = {}
        self.assertEqual(await self.bot.check_milestones(), 0)

    async def test_tracking_stops_after_track_hours(self):
        await self.relayed()
        self.now += 73 * 3600
        self.prices.values = {"MintA111pump": 0.0100}
        self.assertEqual(await self.bot.check_milestones(), 0)


class FakeLive:
    """Canal direct factice : `is_fast` dit s'il est en régime rapide (le seul où le bot s'y fie)."""

    def __init__(self):
        self.is_fast = True
        self.fast_s = 0.0

    def fast(self):
        return self.is_fast


class FakeHolders:
    """Fausse blockchain : `pairs` = les (wallet, token) détenus."""

    def __init__(self):
        self.pairs: set[tuple[str, str]] = set()
        self.error: HoldersError | None = None
        self.asked: list[tuple[list[str], list[str]]] = []

    async def held(self, wallets, mints):
        self.asked.append((list(wallets), list(mints)))
        if self.error:
            raise self.error
        return {(w, m) for w, m in self.pairs if w in wallets and m in mints}


def announced(callout_id: str, age_s: float, mint: str = "MintB222pump", cost: float | None = 50.0, flagged=False) -> HeadRow:
    return HeadRow(callout_id, mint, NOW - age_s, cost, flagged)


class LiveTest(BotCase):
    """Le canal direct dit QUAND relever le flux ; c'est toujours le flux qui dit l'auteur et qui fait relayer."""

    def setUp(self):
        super().setUp()
        self.cfg.live = Live(enabled=True, idle_s=20.0)
        self.steady = 0.0
        self.live, self.holders = FakeLive(), FakeHolders()
        self.bot = Bot(
            self.cfg, self.pump, FakeTokens(), self.prices, self.sender, self.store, clock=lambda: self.now,
            live=self.live, holders=self.holders, steady=lambda: self.steady,
        )

    async def test_call_on_a_token_held_by_a_followed_caller_is_fetched_at_once(self):
        await self.ready()
        self.assertFalse(self.bot.turn_due())  # rien à demander à pump.fun pour l'instant
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("nouveau", 1.2), announced("autre", 0.4, mint="MintC333pump")])
        self.assertEqual(list(self.bot.awaited), ["nouveau"])
        self.assertTrue(self.bot.turn_due())
        # Une seule requête à la blockchain pour tous les calls du message
        self.assertEqual(self.holders.asked, [([GOOD.wallet], ["MintB222pump", "MintC333pump"])])
        self.pump.pages = [[call("autre", 0.4, BAD, mint="MintC333pump"), call("nouveau", 1.2, mint="MintB222pump"), call("ancien", 3600)]]
        with self.assertLogs("bot", "INFO") as logs:
            self.assertEqual(await self.bot.poll_feed(), 1)
        self.assertIn("sent 1.2 s after it was published (live channel)", "\n".join(logs.output))
        self.assertEqual((self.bot.awaited, self.bot.live_hits, self.bot.live_alarms), ({}, 1, 1))
        self.assertFalse(self.bot.turn_due())

    async def test_token_held_by_no_followed_caller_changes_nothing(self):
        await self.ready()
        self.holders.pairs = {(BAD.wallet, "MintB222pump")}  # un caller non retenu : son wallet n'est pas regardé
        await self.bot.on_head(NOW, [announced("nouveau", 1.0)])
        self.assertEqual(self.bot.awaited, {})
        self.assertFalse(self.bot.turn_due())

    async def test_false_alarm_never_publishes_anything(self):
        """Le caller suivi détient le token, mais le call est de quelqu'un d'autre : un relevé pour rien, aucun message."""
        await self.ready()
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("pas-de-lui", 1.0)])
        self.pump.pages = [[call("pas-de-lui", 1.0, BAD, mint="MintB222pump"), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual((self.sender.sent, self.bot.awaited, self.bot.live_hits), ([], {}, 0))

    async def test_token_this_caller_already_called_is_someone_elses_call(self):
        await self.ready()
        self.pump.pages = [[call("le-sien", 30, mint="MintB222pump"), call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        self.now += 60
        await self.bot.on_head(NOW + 60, [HeadRow("un-autre", "MintB222pump", NOW + 59)])
        self.assertEqual(self.bot.awaited, {})  # un seul call par personne et par token : celui-ci n'est pas de lui

    async def test_pinned_accounts_are_watched_too(self):
        self.cfg.accounts = [PINNED]
        self.bot.pinned = {PINNED.wallet: PINNED}
        await self.ready()
        self.holders.pairs = {(PINNED.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("nouveau", 1.0)])
        self.assertEqual(self.holders.asked[0][0], [GOOD.wallet, PINNED.wallet])
        self.assertIn("nouveau", self.bot.awaited)

    async def test_blockchain_failure_falls_back_to_polling(self):
        await self.ready()
        self.holders.error = HoldersError("the Solana RPC is unreachable (TimeoutError)")
        with self.assertLogs("bot", "WARNING") as logs:
            await self.bot.on_head(NOW, [announced("nouveau", 1.0)])
        # Dans le doute, on relève : le pire cas est le rythme d'avant, jamais un call manqué
        self.assertIn("nouveau", self.bot.awaited)
        self.assertIn("cannot tell who holds", logs.output[0])

    async def test_calls_already_read_hidden_or_too_small_are_not_checked(self):
        self.cfg.min_position_usd = 20.0
        await self.ready()  # le flux a été relevé jusqu'au call « ancien » (il y a une heure)
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        rows = [announced("deja-lu", 3600), announced("masque", 1.0, flagged=True), announced("petit", 1.0, cost=5.0)]
        await self.bot.on_head(NOW, rows)
        self.assertEqual((self.holders.asked, self.bot.awaited), ([], {}))
        # Le même call n'est examiné qu'une fois, même s'il revient dans dix messages
        await self.bot.on_head(NOW, [announced("nouveau", 1.0)])
        await self.bot.on_head(NOW, [announced("nouveau", 1.0)])
        self.assertEqual(len(self.holders.asked), 1)

    async def test_slow_or_silent_channel_is_ignored(self):
        await self.ready()
        self.live.is_fast = False
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("nouveau", 14.0)])
        self.assertEqual((self.holders.asked, self.bot.awaited), ([], {}))
        self.assertFalse(self.bot.live_on())
        # Le relevé repart aussitôt, à l'intervalle habituel : rien n'attend
        await asyncio.wait_for(self.bot.wait_turn(tick_s=60), 1)

    async def test_live_channel_needs_someone_to_follow_and_a_started_feed(self):
        self.assertFalse(self.bot.live_on())  # premier lancement : personne à suivre, flux jamais relevé
        await self.select()
        self.assertFalse(self.bot.live_on())
        self.pump.pages = [[call("ancien", 3600)]]
        await self.bot.poll_feed()
        self.assertTrue(self.bot.live_on())

    async def test_call_shown_late_under_a_newer_one_is_still_relayed(self):
        """Le site le dit lui-même : un call peut paraître dans le flux après un call créé plus tard."""
        await self.ready()
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("tardif", 3.0)])
        # Le relevé part, mais le flux ne montre pas encore ce call : seulement un call plus récent, d'un autre
        self.pump.pages = [[call("recent", 1.0, BAD), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 0)
        self.assertEqual(float(self.store.get("feed_head")), NOW - 1.0)
        self.assertIn("tardif", self.bot.awaited)
        self.assertTrue(self.bot.turn_due())  # toujours attendu : le relevé repart dès que pump.fun le permet
        self.pump.pages = [[call("recent", 1.0, BAD), call("tardif", 3.0, mint="MintB222pump"), call("ancien", 3600)]]
        self.assertEqual(await self.bot.poll_feed(), 1)
        self.assertEqual(float(self.store.get("feed_head")), NOW - 1.0)  # le repère du flux ne recule pas
        self.assertEqual(await self.bot.poll_feed(), 0)  # et il n'est pas relayé deux fois

    async def test_awaited_call_is_given_up_after_a_while(self):
        await self.ready()
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("jamais-vu", 1.0)])
        self.now += AWAIT_MAX_S - 2  # le call a 29 s : on le cherche encore
        self.bot.forget_stale()
        self.assertIn("jamais-vu", self.bot.awaited)
        self.now += 2
        self.bot.forget_stale()
        self.assertEqual(self.bot.awaited, {})

    async def test_background_poll_comes_back_every_idle_s(self):
        await self.ready()
        self.steady += 19
        self.assertFalse(self.bot.turn_due())
        self.steady += 1
        self.assertTrue(self.bot.turn_due())  # le filet : un call que le canal aurait manqué est pris ici
        self.pump.pages = [[call("manque", 10), call("ancien", 3600)]]
        with self.assertLogs("bot", "INFO") as logs:
            await self.bot.step()
        self.assertEqual(len(self.sender.sent), 1)
        self.assertNotIn("live channel", "\n".join(logs.output))
        self.assertFalse(self.bot.turn_due())

    async def test_failed_send_is_retried_without_waiting(self):
        await self.ready()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        self.sender.error = SendError("Telegram unreachable")
        with self.assertLogs("bot", "WARNING"):
            await self.bot.poll_feed()
        self.assertTrue(self.bot.turn_due())

    async def test_statistics_only_fill_the_gaps(self):
        await self.ready()
        self.bot.queue.extend([GOOD, BAD])
        self.pump.log.clear()
        self.assertTrue(self.bot.turn_due())  # une première requête de statistiques peut partir
        await self.bot.step()
        self.assertEqual(self.pump.log, ["stats"])
        self.assertFalse(self.bot.turn_due())  # ensuite ni le flux ni les statistiques ne sont dus
        self.steady += 15
        self.assertFalse(self.bot.turn_due())
        self.steady += 6  # le relevé de fond est dû (21 s)
        await self.bot.step()
        self.assertEqual(self.pump.log, ["stats", "flux"])
        self.assertFalse(self.bot.turn_due())
        self.steady += LIVE_STATS_GAP_S - 21  # 30 s après la requête de statistiques : la suivante est due
        self.assertTrue(self.bot.turn_due())
        await self.bot.step()
        self.assertEqual(self.pump.log, ["stats", "flux", "stats"])
        self.assertFalse(self.bot.turn_due())
        # Un call attendu passe devant les statistiques, même si elles sont dues
        self.steady += LIVE_STATS_GAP_S
        self.bot.awaited["nouveau"] = NOW
        await self.bot.step()
        self.assertEqual(self.pump.log, ["stats", "flux", "stats", "flux"])

    async def test_wait_turn_wakes_up_the_moment_a_call_is_announced(self):
        await self.ready()
        waiting = asyncio.create_task(self.bot.wait_turn(tick_s=30))
        await asyncio.sleep(0.05)
        self.assertFalse(waiting.done())  # rien à faire : le relevé attend
        self.holders.pairs = {(GOOD.wallet, "MintB222pump")}
        await self.bot.on_head(NOW, [announced("nouveau", 1.0)])
        await asyncio.wait_for(waiting, 1)  # réveillé tout de suite, sans attendre les 30 s

    async def test_wait_turn_stops_waiting_when_the_channel_slows_down(self):
        await self.ready()
        waiting = asyncio.create_task(self.bot.wait_turn(tick_s=0.05))
        await asyncio.sleep(0.02)
        self.assertFalse(waiting.done())
        self.live.is_fast = False
        await asyncio.wait_for(waiting, 1)

    async def test_without_live_channel_nothing_waits(self):
        bot = self.make_bot()  # sans canal direct : le bot d'avant
        await self.select(bot)
        await asyncio.wait_for(bot.wait_turn(tick_s=60), 1)
        self.assertFalse(bot.live_on())
        await bot.on_head(NOW, [announced("nouveau", 1.0)])
        self.assertEqual(bot.awaited, {})


class ConfirmTest(BotCase):
    """Second avis avant d'annoncer un palier ([alerts] confirm_ratio) : un relevé faux ne part pas dans le channel."""

    relayed = MilestoneTest.relayed

    def row(self):
        return self.store.db.execute(
            "SELECT milestone, max_multiple, x2_ts, low_multiple FROM calls WHERE callout_id = 'nouveau'"
        ).fetchone()

    async def test_absurd_price_from_one_source_is_neither_announced_nor_kept(self):
        # L'incident du 4 octobre 2026 : un relevé à 1 697 $ pour un token à 0,0008 $ (×1 724 297 le prix du call)
        await self.relayed()
        self.prices.values = {"MintA111pump": 1697.58}
        self.prices.jupiter = {"MintA111pump": 0.00084}
        with self.assertLogs("bot", level="WARNING") as logs:
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(self.sender.sent, [])
        self.assertEqual(self.row(), (0, None, None, 1.0))  # ni palier, ni plus haut, ni heure de x2
        self.assertIsNone(self.store.best_call())  # le « meilleur call » des aperçus ne peut plus être ce relevé
        # Le journal donne les deux prix et leur source : on sait laquelle s'est trompée
        self.assertIn("DexScreener says $1697.58", logs.output[0])
        self.assertIn("Jupiter says $0.00084", logs.output[0])
        # Tant que le désaccord dure : toujours rien, et pas une ligne de journal à chaque relevé
        with self.assertNoLogs("bot", level="WARNING"):
            self.assertEqual(await self.bot.check_milestones(), 0)
        # La source revient à la réalité : le call est suivi normalement, sous x2
        self.prices.values = {"MintA111pump": 0.00083}
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(self.sender.sent, [])
        self.assertEqual([round(v, 2) for v in self.row()[:2]], [0, 0.83])

    async def test_absurd_price_is_refused_whichever_source_gives_it(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0021}
        self.prices.jupiter = {"MintA111pump": 0.0000021}  # c'est Jupiter qui se trompe, vers le bas
        with self.assertLogs("bot", level="WARNING"):
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(self.sender.sent, [])

    async def test_after_a_disagreement_one_source_alone_is_not_enough(self):
        # Une source se trompe pendant des heures, l'autre a une panne passagère : la première n'est pas crue pour autant
        await self.relayed()
        self.prices.values = {"MintA111pump": 1697.58}
        self.prices.jupiter = {"MintA111pump": 0.00084}
        with self.assertLogs("bot", level="WARNING"):
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.prices.jupiter = {}  # Jupiter ne répond plus
        for _ in range(3):
            self.now += 30
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(self.sender.sent, [])
        self.assertEqual(self.row(), (0, None, None, 1.0))
        # Les deux sources répondent de nouveau et sont d'accord : le doute est levé, le call est suivi normalement
        self.prices.values, self.prices.jupiter = {"MintA111pump": 0.0021}, None
        self.now += 30
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("×2 reached", self.sender.sent[0])

    async def test_sources_that_agree_announce_at_once_with_the_usual_source_price(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0026}
        self.prices.jupiter = {"MintA111pump": 0.0018}  # ×1,44 d'écart : sous la limite de ×2
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("×2 reached", self.sender.sent[0])
        self.assertIn("(×2.60)", self.sender.sent[0])  # le prix annoncé reste celui de DexScreener, comme avant
        self.assertEqual(self.prices.asked, ["MintA111pump"])

    async def test_second_opinion_is_asked_only_when_a_milestone_is_crossed(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0019}
        await self.bot.check_milestones()
        self.assertEqual(self.prices.asked, [])  # sous x2 : aucune requête en plus
        self.prices.values = {"MintA111pump": 0.0021}
        await self.bot.check_milestones()
        self.prices.values = {"MintA111pump": 0.0030}  # déjà annoncé à x2, pas encore x5
        await self.bot.check_milestones()
        self.assertEqual(self.prices.asked, ["MintA111pump"])

    async def test_tighter_ratio_refuses_a_smaller_gap(self):
        self.cfg.alerts.confirm_ratio = 1.2
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0026}
        self.prices.jupiter = {"MintA111pump": 0.0018}
        with self.assertLogs("bot", level="WARNING"):
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.prices.jupiter = {"MintA111pump": 0.0024}
        self.assertEqual(await self.bot.check_milestones(), 1)

    async def test_no_check_when_disabled(self):
        self.cfg.alerts.confirm_ratio = 0
        await self.relayed()
        self.prices.values = {"MintA111pump": 1697.58}
        self.prices.jupiter = {"MintA111pump": 0.00084}
        self.assertEqual(await self.bot.check_milestones(), 1)  # comme avant le garde-fou : un seul relevé suffit
        self.assertEqual(self.prices.asked, [])

    async def test_single_source_close_to_the_previous_reading_is_announced_at_once(self):
        await self.relayed()
        self.prices.jupiter = {}  # Jupiter ne connaît pas ce token : rien à comparer, sauf le relevé précédent
        self.prices.values = {"MintA111pump": 0.0015}
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.prices.values = {"MintA111pump": 0.0026}  # ×1,73 en un relevé : sous la limite de ×2
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("(×2.60)", self.sender.sent[0])

    async def test_single_source_without_previous_reading_waits_for_the_next_one(self):
        await self.relayed()
        self.prices.jupiter = {}
        self.prices.values = {"MintA111pump": 0.0026}  # premier relevé du call, déjà au-dessus de x2
        with self.assertLogs("bot", level="INFO") as logs:
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertIn("waiting for the next reading", logs.output[0])
        self.assertEqual(self.row(), (0, None, None, 1.0))
        self.prices.values = {"MintA111pump": 0.0022}  # encore au-dessus de x2 au relevé suivant
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("(×2.20)", self.sender.sent[0])

    async def test_single_source_absurd_jump_gone_at_the_next_reading_is_not_announced(self):
        await self.relayed()
        self.prices.jupiter = {}
        self.prices.values = {"MintA111pump": 0.00084}
        await self.bot.check_milestones()
        self.prices.values = {"MintA111pump": 1697.58}  # relevé faux d'une source seule
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual([round(v, 2) for v in self.row()[:2]], [0, 0.84])  # on s'en tient au relevé précédent
        self.prices.values = {"MintA111pump": 0.00083}
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.assertEqual(self.sender.sent, [])
        self.assertEqual((self.row()[0], self.row()[2]), (0, None))

    async def test_single_source_real_jump_is_announced_one_reading_later(self):
        await self.relayed()
        self.prices.jupiter = {}
        self.prices.values = {"MintA111pump": 0.0010}
        await self.bot.check_milestones()
        self.prices.values = {"MintA111pump": 0.0055}  # ×5,5 en 30 s : possible, mais à confirmer
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.prices.values = {"MintA111pump": 0.0052}  # toujours là au relevé suivant
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("×5 reached", self.sender.sent[0])
        self.assertIn("(×5.20)", self.sender.sent[0])

    async def test_single_source_absurd_reading_announces_only_what_the_previous_reading_showed(self):
        await self.relayed()
        self.prices.jupiter = {}
        self.prices.values = {"MintA111pump": 0.0021}
        self.assertEqual(await self.bot.check_milestones(), 0)  # premier relevé : en attente
        self.prices.values = {"MintA111pump": 1697.58}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("×2 reached", self.sender.sent[0])  # pas ×20
        self.assertIn("(×2.10)", self.sender.sent[0])
        self.assertEqual([round(v, 2) for v in self.row()[:2]], [2, 2.1])

    async def test_single_source_failed_alert_is_retried_at_the_next_reading(self):
        await self.relayed()
        self.prices.jupiter = {}
        self.prices.values = {"MintA111pump": 0.0021}
        await self.bot.check_milestones()
        self.sender.error = SendError("Telegram injoignable")
        with self.assertLogs("bot", level="WARNING"):
            self.assertEqual(await self.bot.check_milestones(), 0)
        self.sender.error = None
        self.assertEqual(await self.bot.check_milestones(), 1)

    async def test_only_jupiter_knows_the_token(self):
        await self.relayed()
        self.prices.values = {}
        self.prices.jupiter = {"MintA111pump": 0.0030}
        self.assertEqual(await self.bot.check_milestones(), 0)
        self.prices.jupiter = {"MintA111pump": 0.0055}
        self.assertEqual(await self.bot.check_milestones(), 1)
        self.assertIn("×5 reached", self.sender.sent[0])

    async def test_one_source_down_falls_back_on_the_previous_reading(self):
        await self.relayed()
        self.prices.values = {"MintA111pump": 0.0015}
        await self.bot.check_milestones()
        self.prices.values = {"MintA111pump": 0.0021}

        async def nothing(mint):
            return []  # les deux sources en panne au moment du second avis

        self.prices.quotes = nothing
        self.assertEqual(await self.bot.check_milestones(), 1)  # ×1,4 depuis le relevé précédent : annoncé
        self.assertIn("(×2.10)", self.sender.sent[0])


if __name__ == "__main__":
    unittest.main()
