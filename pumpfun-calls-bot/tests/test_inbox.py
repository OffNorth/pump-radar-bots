import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from callsbot.config import Config, Extension
from callsbot.inbox import (
    DISPLAYED, IGNORED, RELAYED, Inbox, create_app, is_solana_address, message_url, to_count, tweet_created_ts, tweet_kind,
)
from callsbot.message import format_signal, format_tweet, source_label
from callsbot.store import Store
from callsbot.telegram import SendError
from callsbot.tokens import TokenInfo

MINT = "6jZ7huKG82w1TrAkGAudCwBKz7LiWL4asVwBgyjCnTxh"
OTHER = "HXxJdaQbrYRvwTAM8M8mUPyoRPvmyuUbPFBRkiAAMASS"
WALLET = "6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP"   # une adresse valide, mais pas un token
EXTENSION = "chrome-extension://abcdefghijklmnop"
# Un vrai identifiant de tweet (3 octobre 2026) : X y range l'heure de publication
TWEET_ID = "2106364213417373772"
TWEET = f"https://x.com/elonmusk/status/{TWEET_ID}"
POSTED_AT = tweet_created_ts(TWEET_ID, TWEET)
NOW = POSTED_AT + 20


def token_payload(mint=MINT, text="New viral animal story " + MINT, **extra) -> dict:
    return {"mint": mint, "text": text, "links": [], "tweet": TWEET, "host": "j7tracker.io", **extra}


def tweet_payload(**extra) -> dict:
    return {
        "id": TWEET_ID, "author": "@elonmusk", "name": "Elon Musk", "followers": 221_000_000, "kind": "posted",
        "tweet": TWEET, "text": "Kekius Maximus", "links": [], "mints": [], "host": "j7tracker.io", **extra,
    }


class FakeTokens:
    def __init__(self):
        self.known = {
            MINT: TokenInfo(name="Justice For The Troy Moose", symbol="Moose", mcap_usd=84_000.0, liquidity_usd=12_700.0),
            OTHER: TokenInfo(name="Ansemmas", symbol="Ansemmas", mcap_usd=240_000.0),
        }
        self.lookups = 0

    async def lookup(self, mint):
        self.lookups += 1
        return self.known.get(mint)


class FakeSender:
    def __init__(self):
        self.sent: list[str] = []
        self.error: SendError | None = None

    async def send(self, text, reply_to=None):
        if self.error:
            raise self.error
        self.sent.append(text)
        return 500 + len(self.sent)


class InboxCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = NOW
        self.tokens, self.sender = FakeTokens(), FakeSender()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.cfg = Config(extension=Extension(authors=["elonmusk", "realdonaldtrump"], max_per_hour=3))
        self.inbox = Inbox(self.cfg, self.tokens, self.sender, self.store, clock=lambda: self.now)


class TweetTest(InboxCase):
    async def test_followed_account_is_relayed(self):
        result = await self.inbox.handle_tweet(tweet_payload())
        self.assertEqual(result["result"], RELAYED)
        text = self.sender.sent[0]
        self.assertIn('🗣 <b>Elon Musk</b> (<a href="https://x.com/elonmusk">@elonmusk</a>) posted', text)
        self.assertIn("👥 221M followers", text)
        self.assertIn("💬 <i>Kekius Maximus</i>", text)
        self.assertIn(f'<a href="{TWEET}">View post</a>', text)

    async def test_other_accounts_are_ignored(self):
        result = await self.inbox.handle_tweet(tweet_payload(author="@livedoornews", followers=2_217_780))
        self.assertEqual((result["result"], result["reason"]), (IGNORED, "account not in the list"))
        self.assertEqual(self.sender.sent, [])

    async def test_account_names_ignore_case_and_at_sign(self):
        self.assertEqual((await self.inbox.handle_tweet(tweet_payload(author="ElonMusk")))["result"], RELAYED)

    async def test_same_message_not_relayed_twice(self):
        await self.inbox.handle_tweet(tweet_payload())
        again = await self.inbox.handle_tweet(tweet_payload())
        self.assertEqual((again["result"], again["reason"]), (IGNORED, "already relayed"))
        # Même après un redémarrage du bot : la mémoire est dans la base
        restarted = Inbox(self.cfg, self.tokens, self.sender, self.store, clock=lambda: self.now)
        self.assertEqual((await restarted.handle_tweet(tweet_payload()))["reason"], "already relayed")
        self.assertEqual(len(self.sender.sent), 1)

    async def test_old_message_not_relayed(self):
        """La page rechargée réaffiche d'anciens messages : leur âge se lit dans l'identifiant du tweet."""
        self.now = POSTED_AT + 45 * 60
        result = await self.inbox.handle_tweet(tweet_payload())
        self.assertEqual(result["result"], IGNORED)
        self.assertIn("old message (45 min)", result["reason"])

    async def test_replies_and_retweets_follow_the_settings(self):
        self.assertEqual((await self.inbox.handle_tweet(tweet_payload(kind="↪ replied to")))["result"], RELAYED)
        self.assertIn("replied", self.sender.sent[0])
        result = await self.inbox.handle_tweet(tweet_payload(id="2106364213417373773", kind="↻ retweeted"))
        self.assertEqual(result["reason"], "repost, not relayed")
        self.cfg.extension.replies = False
        result = await self.inbox.handle_tweet(tweet_payload(id="2106364213417373774", kind="↪ replied to"))
        self.assertEqual(result["reason"], "reply, not relayed")

    async def test_quote_is_labelled(self):
        await self.inbox.handle_tweet(tweet_payload(kind="↗ quoted"))
        self.assertIn("quoted a post", self.sender.sent[0])

    async def test_truth_social_post(self):
        url = "https://truthsocial.com/@realDonaldTrump/posts/115312345678901234"
        result = await self.inbox.handle_tweet(tweet_payload(
            id="115312345678901234", author="@realDonaldTrump", name="Donald J. Trump", tweet=url, text="MAGA!",
        ))
        self.assertEqual(result["result"], RELAYED)
        text = self.sender.sent[0]
        self.assertIn('<a href="https://truthsocial.com/@realdonaldtrump">@realdonaldtrump</a>) posted on Truth Social', text)
        self.assertIn(f'<a href="{url}">View post</a>', text)

    async def test_token_card_joined_when_the_message_cites_one(self):
        await self.inbox.handle_tweet(tweet_payload(text="CA " + MINT, mints=[WALLET, MINT]))
        text = self.sender.sent[0]
        self.assertIn("<b>$Moose</b> · Justice For The Troy Moose", text)
        self.assertIn(f"<code>{MINT}</code>", text)
        self.assertIn(f'<a href="https://trade.padre.gg/trade/solana/{MINT}">Terminal</a>', text)

    async def test_hourly_cap(self):
        results = [(await self.inbox.handle_tweet(tweet_payload(id=str(int(TWEET_ID) + i))))["result"] for i in range(4)]
        self.assertEqual(results, [RELAYED, RELAYED, RELAYED, IGNORED])

    async def test_failed_send_can_be_retried(self):
        self.sender.error = SendError("Telegram injoignable")
        with self.assertLogs("inbox", level="WARNING"):
            self.assertFalse((await self.inbox.handle_tweet(tweet_payload()))["ok"])
        self.sender.error = None
        self.assertEqual((await self.inbox.handle_tweet(tweet_payload()))["result"], RELAYED)

    async def test_untrusted_link_is_dropped_and_text_escaped(self):
        await self.inbox.handle_tweet(tweet_payload(tweet="javascript:alert(1)", text="<b>gras</b> & co"))
        text = self.sender.sent[0]
        self.assertNotIn("javascript", text)
        self.assertIn("&lt;b&gt;gras&lt;/b&gt; &amp; co", text)

    async def test_empty_message_ignored(self):
        result = await self.inbox.handle_tweet(tweet_payload(id="", tweet="", text=""))
        self.assertEqual(result["reason"], "empty message")

    async def test_console_mode(self):
        inbox = Inbox(self.cfg, self.tokens, self.sender, self.store, dry=True, clock=lambda: self.now)
        self.assertEqual((await inbox.handle_tweet(tweet_payload()))["result"], DISPLAYED)


class TokenSignalTest(InboxCase):
    def setUp(self):
        super().setUp()
        self.cfg.extension.relay_tokens = True

    async def test_off_by_default(self):
        self.cfg.extension.relay_tokens = False
        result = await self.inbox.handle(token_payload())
        self.assertEqual((result["result"], result["reason"]), (IGNORED, "token relay disabled"))
        self.assertEqual(self.tokens.lookups, 0)

    async def test_real_token_is_relayed(self):
        result = await self.inbox.handle(token_payload(author="@KrutzkyTrades", followers=8289))
        self.assertEqual((result["result"], result["symbol"]), (RELAYED, "$Moose"))
        text = self.sender.sent[0]
        self.assertIn("📡 <b>Spotted on J7Tracker</b>", text)
        self.assertIn('👤 <a href="https://x.com/KrutzkyTrades">@KrutzkyTrades</a> · 8.3K followers', text)
        self.assertIn(f"<code>{MINT}</code>", text)
        self.assertIn("Mcap: <b>$84.0K</b>", text)

    async def test_same_token_not_relayed_twice(self):
        await self.inbox.handle(token_payload())
        again = await self.inbox.handle(token_payload())
        self.assertIn("already relayed", again["reason"])
        self.now += 7 * 3600
        self.assertEqual((await self.inbox.handle(token_payload()))["result"], RELAYED)

    async def test_address_that_is_not_a_token_is_dropped(self):
        result = await self.inbox.handle(token_payload(mint=WALLET))
        self.assertEqual((result["result"], result["reason"]), (IGNORED, "not a known token"))
        await self.inbox.handle(token_payload(mint=WALLET))
        self.assertEqual(self.tokens.lookups, 1)   # pas redemandée à chaque réaffichage

    async def test_invalid_addresses_rejected_without_lookup(self):
        for bad in ("", "pas-une-adresse", "So11111111111111111111111111111111111111112", "0" * 40, None, 12):
            self.assertEqual((await self.inbox.handle({"mint": bad}))["result"], IGNORED, bad)
        self.assertEqual(self.tokens.lookups, 0)

    async def test_small_accounts_and_small_caps_filtered(self):
        result = await self.inbox.handle(token_payload(author="@petit", followers=231))
        self.assertEqual(result["reason"], "author with few followers (231)")
        self.cfg.extension.min_mcap_usd = 100_000
        self.assertEqual((await self.inbox.handle(token_payload()))["reason"], "market cap too small")
        self.assertEqual((await self.inbox.handle(token_payload(mint=OTHER)))["result"], RELAYED)


class HelpersTest(unittest.TestCase):
    def test_solana_addresses(self):
        for good in (MINT, OTHER, WALLET, "So11111111111111111111111111111111111111112", "11111111111111111111111111111111"):
            self.assertTrue(is_solana_address(good), good)
        for bad in ("", "abc", "0" * 40, "O" * 40, "l" * 40, MINT[:-3], MINT + "abc", "z" * 44, 42, None):
            self.assertFalse(is_solana_address(bad), bad)

    def test_kinds(self):
        self.assertEqual(tweet_kind("posted"), "post")
        self.assertEqual(tweet_kind("↗ quoted"), "quote")
        self.assertEqual(tweet_kind("↪ replied to"), "reply")
        self.assertEqual(tweet_kind("↻ retweeted"), "retweet")
        self.assertEqual(tweet_kind(""), "post")
        self.assertEqual(tweet_kind(None), "post")

    def test_tweet_time_from_its_id(self):
        # L'identifiant et l'heure affichée viennent de la même carte J7 : 03/10/2026 14:42:17 à Paris
        self.assertAlmostEqual(POSTED_AT, 1791031337, delta=40)
        self.assertIsNone(tweet_created_ts("115312345678901234", "https://truthsocial.com/@x/posts/115312345678901234"))
        self.assertIsNone(tweet_created_ts("abc", TWEET))

    def test_message_links(self):
        self.assertEqual(message_url(TWEET), TWEET)
        self.assertEqual(message_url("https://twitter.com/a/status/1"), "https://twitter.com/a/status/1")
        for bad in ("javascript:alert(1)", "http://x.com/a/status/1", "https://x.com.evil.example/a", "", None):
            self.assertEqual(message_url(bad), "", bad)

    def test_source_names(self):
        self.assertEqual(source_label("www.j7tracker.io"), "J7Tracker")
        self.assertEqual(source_label("exemple.com"), "exemple.com")
        self.assertEqual(source_label(""), "the extension")

    def test_messages_are_bounded(self):
        token = TokenInfo(symbol="<X>")
        text = format_signal("j7tracker.io", MINT, token, "<script>alert(1)</script> " + "mot " * 400, "", [], NOW)
        self.assertNotIn("<script>", text)
        self.assertLess(len(text), 1200)
        long_tweet = format_tweet("elonmusk", "Elon Musk", None, "post", "mot " * 2000, TWEET, "", None, [], NOW)
        self.assertLess(len(long_tweet), 1400)

    def test_address_alone_gives_no_quote(self):
        text = format_signal("j7tracker.io", MINT, TokenInfo(symbol="X"), MINT, "", [], NOW)
        self.assertNotIn("💬", text)


class CountTest(unittest.TestCase):
    def test_only_finite_numbers_are_counts(self):
        self.assertEqual(to_count(8289), 8289)
        self.assertEqual(to_count(8289.9), 8289)
        for bad in (True, "12", None, float("nan"), float("inf"), float("-inf")):
            self.assertIsNone(to_count(bad), bad)


class ServerTest(InboxCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg.db_path = Path(self.dir.name) / "data" / "callers.db"
        self.client = TestClient(TestServer(create_app(self.inbox)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_extension_can_post_a_tweet(self):
        response = await self.client.post("/tweet", json=tweet_payload(), headers={"Origin": EXTENSION})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["result"], RELAYED)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], EXTENSION)

    async def test_status_gives_the_followed_accounts(self):
        status = await (await self.client.get("/status", headers={"Origin": EXTENSION})).json()
        self.assertEqual((status["ok"], status["telegram"], status["relay_tokens"]), (True, True, False))
        self.assertEqual(status["authors"], ["elonmusk", "realdonaldtrump"])

    async def test_web_pages_are_refused(self):
        for origin in ("https://evil.example", "http://127.0.0.1:8790", "null"):
            response = await self.client.post("/tweet", json=tweet_payload(), headers={"Origin": origin})
            self.assertEqual(response.status, 403, origin)
        self.assertEqual(self.sender.sent, [])

    async def test_other_host_names_are_refused(self):
        # DNS rebinding : une page web dont le nom pointe vers 127.0.0.1 envoie son propre nom dans l'en-tête Host
        for host in ("evil.example", "evil.example:8790", "127.0.0.1.evil.example"):
            response = await self.client.get("/status", headers={"Host": host})
            self.assertEqual(response.status, 403, host)
            response = await self.client.post("/tweet", json=tweet_payload(), headers={"Host": host})
            self.assertEqual(response.status, 403, host)
        self.assertEqual(self.sender.sent, [])
        for host in ("127.0.0.1:8790", "localhost:8790"):
            self.assertEqual((await self.client.get("/status", headers={"Host": host})).status, 200, host)

    async def test_form_posts_are_refused(self):
        # Un formulaire de page web peut poster sans pré-vérification, mais jamais en JSON
        response = await self.client.post("/tweet", data={"author": "elonmusk"})
        self.assertEqual(response.status, 415)
        response = await self.client.post("/tweet", data="pas du json", headers={"Content-Type": "application/json"})
        self.assertEqual(response.status, 400)
        self.assertEqual(self.sender.sent, [])

    async def test_preflight(self):
        response = await self.client.options("/tweet", headers={"Origin": EXTENSION, "Access-Control-Request-Method": "POST"})
        self.assertEqual(response.status, 204)
        self.assertEqual(response.headers["Access-Control-Allow-Private-Network"], "true")

    async def test_snapshot_saved_next_to_the_database(self):
        page = {"url": "https://j7tracker.io/app", "title": "J7", "html": "<html><body>tweets</body></html>"}
        response = await self.client.post("/snapshot", json=page, headers={"Origin": EXTENSION})
        saved = Path((await response.json())["file"])
        self.assertEqual(saved.parent, self.cfg.db_path.parent)
        self.assertIn("<body>tweets</body>", saved.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
