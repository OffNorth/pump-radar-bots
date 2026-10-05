import asyncio
import unittest

import aiohttp

from callsbot.bot import Bot
from callsbot.config import Alerts, Config, ConfigError, Link, Selection, parse_config
from callsbot.config import Discord as DiscordConfig
from callsbot.discord import Discord, DiscordError, Mirror, format_discord_call
from callsbot.store import SENT, Store
from callsbot.telegram import SendError
from callsbot.tokens import TokenInfo
from tests.test_bot import BAD, GOOD, NOW, FakePrices, FakePump, FakeSender, FakeTokens, call

WEBHOOK = "https://discord.com/api/webhooks/123456/secret-TOKEN_abc"
LINKS = [Link("Terminal", "https://trade.padre.gg/trade/solana/{mint}"), Link("GMGN", "https://gmgn.ai/sol/token/{mint}")]


class FakeDiscord:
    """Faux salon Discord : garde les messages reçus, ou refuse avec l'erreur donnée."""

    def __init__(self):
        self.sent: list[str] = []
        self.error: Exception | None = None

    async def send(self, text):
        if self.error:
            raise self.error
        self.sent.append(text)


class FakeResponse:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class FakeSession:
    """Fausse connexion : note ce qui est posté, répond le statut donné ou lève l'erreur donnée."""

    def __init__(self, status=204, error: Exception | None = None):
        self.status = status
        self.error = error
        self.posts: list[tuple[str, dict]] = []

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        if self.error:
            raise self.error
        return FakeResponse(self.status)


class FormatTest(unittest.TestCase):
    def test_message_gives_the_token_and_never_the_caller(self):
        text = format_discord_call(call("a", 10), TokenInfo(name="Token", symbol="TKN"), LINKS)
        self.assertIn("**$TKN** (Token)", text)
        self.assertIn("`MintA111pump`", text)
        self.assertIn("Market cap : **$50.0k**", text)
        # Liens entre chevrons : pas d'aperçu sous le message
        self.assertIn("[Terminal](<https://trade.padre.gg/trade/solana/MintA111pump>)", text)
        self.assertIn("[GMGN](<https://gmgn.ai/sol/token/MintA111pump>)", text)
        # Ni le nom du caller, ni sa thèse, ni son wallet
        for hidden in (GOOD.name, "thèse", GOOD.wallet):
            self.assertNotIn(hidden, text)

    def test_token_name_cannot_format_or_mention(self):
        token = TokenInfo(name="**gras** @everyone [lien](x)", symbol="A_B")
        text = format_discord_call(call("a", 10), token, [])
        self.assertIn(r"**$A\_B**", text)
        self.assertIn(r"\*\*gras\*\* @everyone \[lien\]\(x\)", text)

    def test_footer_and_missing_token_card(self):
        text = format_discord_call(call("a", 10), None, LINKS, footer="Plus de signaux : <https://t.me/exemple>")
        self.assertIn("**$TKN** (Token)", text)  # sans fiche : le symbole et le nom donnés par le call
        self.assertTrue(text.endswith("\n\nPlus de signaux : <https://t.me/exemple>"))


class SenderTest(unittest.IsolatedAsyncioTestCase):
    async def test_posts_under_the_chosen_name_without_mentions_or_previews(self):
        session = FakeSession(204)
        await Discord(session, WEBHOOK, "Zig", "https://exemple.com/zig.png").send("bonjour")
        url, payload = session.posts[0]
        self.assertEqual(url, WEBHOOK)
        self.assertEqual(payload["content"], "bonjour")
        self.assertEqual(payload["username"], "Zig")
        self.assertEqual(payload["avatar_url"], "https://exemple.com/zig.png")
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(payload["flags"], 4)

    async def test_no_avatar_field_when_empty(self):
        session = FakeSession(200)
        await Discord(session, WEBHOOK, "Zig").send("bonjour")
        self.assertNotIn("avatar_url", session.posts[0][1])

    async def test_errors_never_show_the_webhook_address(self):
        cases = [
            (FakeSession(404), True),  # webhook supprimé : à corriger dans .env
            (FakeSession(429), False),
            (FakeSession(502), False),
            (FakeSession(error=aiohttp.ClientConnectionError(f"Cannot connect to {WEBHOOK}")), False),
            (FakeSession(error=asyncio.TimeoutError()), False),
        ]
        for session, permanent in cases:
            with self.assertRaises(DiscordError) as raised:
                await Discord(session, WEBHOOK, "Zig").send("bonjour")
            self.assertEqual(raised.exception.permanent, permanent)
            self.assertNotIn("secret-TOKEN_abc", str(raised.exception))
            self.assertNotIn("webhooks/", str(raised.exception))


class MirrorCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = NOW
        self.pump, self.sender, self.discord = FakePump(), FakeSender(), FakeDiscord()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.cfg = Config(selection=Selection(announce="off"), alerts=Alerts(), links=LINKS)
        self.rule = DiscordConfig(enabled=True, callers=["BONCALLER"], every=3, username="Zig")

    def make_bot(self, rule=None, store=None):
        store = store or self.store
        mirror = Mirror(rule or self.rule, self.discord, store, self.cfg.links)
        return Bot(
            self.cfg, self.pump, FakeTokens(), FakePrices(), self.sender, store, clock=lambda: self.now, mirror=mirror
        )

    async def ready(self, bot):
        """Liste établie et flux démarré, comme dans les tests du bot."""
        await bot.start_selection()
        while bot.queue:
            await bot.evaluate_next()
        self.pump.pages = [[call("ancien", 3600)]]
        await bot.poll_feed()
        self.sender.sent.clear()

    async def relay(self, bot, *callouts):
        """
        Un relevé du flux qui découvre ces calls (du plus récent au plus ancien). D'un relevé au
        suivant, les calls doivent être plus récents (âge plus petit), sinon le bot les a déjà lus.
        """
        self.pump.pages = [list(callouts) + [call("ancien", 3600)]]
        return await bot.poll_feed()


class MirrorTest(MirrorCase):
    async def test_one_call_out_of_three_is_copied(self):
        bot = self.make_bot()
        await self.ready(bot)
        for i in range(7):
            await self.relay(bot, call(f"c{i}", 500 - 10 * i, mint=f"Mint{i}pump"))
        # Les 7 calls sont partis sur Telegram ; le 1er, le 4e et le 7e sont aussi sur Discord
        self.assertEqual(len(self.sender.sent), 7)
        self.assertEqual(len(self.discord.sent), 3)
        for message, mint in zip(self.discord.sent, ("Mint0pump", "Mint3pump", "Mint6pump")):
            self.assertIn(mint, message)
            self.assertNotIn(GOOD.name, message)

    async def test_caller_matched_by_name_whatever_the_case_or_by_wallet(self):
        by_wallet = DiscordConfig(enabled=True, callers=[GOOD.wallet], every=1)
        bot = self.make_bot(by_wallet)
        await self.ready(bot)
        await self.relay(bot, call("a", 10))
        self.assertEqual(len(self.discord.sent), 1)

    async def test_other_followed_callers_are_not_copied(self):
        # L'autre caller devient bon lui aussi : relayé sur Telegram, mais absent de [discord] callers
        self.pump.stats[BAD.wallet] = self.pump.stats[GOOD.wallet]
        bot = self.make_bot()
        await self.ready(bot)
        await self.relay(bot, call("b", 10, BAD))
        self.assertEqual(len(self.sender.sent), 1)
        self.assertEqual(self.discord.sent, [])

    async def test_every_one_copies_all_calls(self):
        bot = self.make_bot(DiscordConfig(enabled=True, callers=["boncaller"], every=1))
        await self.ready(bot)
        await self.relay(bot, call("b", 10, mint="MintB222pump"), call("a", 20))
        self.assertEqual(len(self.discord.sent), 2)
        # Même ordre que sur Telegram : du plus ancien au plus récent
        self.assertIn("MintA111pump", self.discord.sent[0])
        self.assertIn("MintB222pump", self.discord.sent[1])

    async def test_count_survives_a_restart(self):
        bot = self.make_bot()
        await self.ready(bot)
        await self.relay(bot, call("c0", 400, mint="Mint0pump"))
        await self.relay(bot, call("c1", 300, mint="Mint1pump"))
        self.assertEqual(len(self.discord.sent), 1)
        # Redémarrage : nouveau bot, même mémoire. Le 3e call n'est pas recopié, le 4e l'est.
        again = self.make_bot()
        await self.relay(again, call("c2", 200, mint="Mint2pump"))
        self.assertEqual(len(self.discord.sent), 1)
        await self.relay(again, call("c3", 100, mint="Mint3pump"))
        self.assertEqual(len(self.discord.sent), 2)
        self.assertIn("Mint3pump", self.discord.sent[1])

    async def test_discord_failure_never_blocks_telegram(self):
        bot = self.make_bot(DiscordConfig(enabled=True, callers=["boncaller"], every=1))
        await self.ready(bot)
        self.discord.error = DiscordError("Discord en panne (HTTP 502)")
        self.assertEqual(await self.relay(bot, call("b", 290, mint="MintB222pump"), call("a", 300)), 2)
        self.assertEqual(len(self.sender.sent), 2)
        self.assertEqual(self.store.count(SENT), 2)
        # Une erreur imprévue non plus
        self.discord.error = RuntimeError("imprévu")
        self.assertEqual(await self.relay(bot, call("c", 200, mint="MintC333pump")), 1)
        # Discord revenu : le call suivant passe, les calls manqués ne sont pas rattrapés
        self.discord.error = None
        self.assertEqual(await self.relay(bot, call("d", 100, mint="MintD444pump")), 1)
        self.assertEqual(len(self.discord.sent), 1)
        self.assertIn("MintD444pump", self.discord.sent[0])

    async def test_call_not_sent_to_telegram_is_not_copied_nor_counted(self):
        bot = self.make_bot()
        await self.ready(bot)
        self.sender.error = SendError("Telegram injoignable")
        self.assertEqual(await self.relay(bot, call("a", 10)), 0)
        self.assertEqual(self.discord.sent, [])
        # Telegram revenu : le call part, et c'est bien le 1er du caller (donc recopié)
        self.sender.error = None
        self.assertEqual(await self.relay(bot, call("a", 10)), 1)
        self.assertEqual(len(self.discord.sent), 1)

    async def test_without_mirror_nothing_changes(self):
        bot = Bot(self.cfg, self.pump, FakeTokens(), FakePrices(), self.sender, self.store, clock=lambda: self.now)
        await self.ready(bot)
        self.assertEqual(await self.relay(bot, call("a", 10)), 1)
        self.assertEqual(self.discord.sent, [])


class DiscordConfigTest(unittest.TestCase):
    def test_off_by_default(self):
        cfg = parse_config({}, {})
        self.assertFalse(cfg.discord.enabled)
        self.assertFalse(cfg.discord_ready)
        self.assertEqual((cfg.discord.every, cfg.discord.callers), (3, []))

    def test_ready_needs_the_switch_and_the_webhook(self):
        table = {"discord": {"enabled": True, "callers": ["ely"], "every": 3, "username": "Zig"}}
        self.assertFalse(parse_config(table, {}).discord_ready)
        cfg = parse_config(table, {"DISCORD_WEBHOOK_URL": WEBHOOK})
        self.assertTrue(cfg.discord_ready)
        self.assertEqual((cfg.discord.callers, cfg.discord.every, cfg.discord.username), (["ely"], 3, "Zig"))
        # Le webhook seul, sans l'interrupteur, n'envoie rien
        self.assertFalse(parse_config({}, {"DISCORD_WEBHOOK_URL": WEBHOOK}).discord_ready)

    def test_bad_values_are_refused_with_a_clear_message(self):
        bad = [
            {"enabled": True},  # personne à recopier
            {"callers": "ely"},
            {"callers": ["ely"], "every": 0},
            {"callers": ["ely"], "username": ""},
            {"callers": ["ely"], "username": "Discord officiel"},
            {"callers": ["ely"], "avatar_url": "zig.png"},
            {"callers": ["ely"], "footer": 12},
        ]
        for table in bad:
            with self.assertRaises(ConfigError, msg=str(table)):
                parse_config({"discord": table}, {})

    def test_bad_webhook_is_refused_without_repeating_it(self):
        for url in ("https://exemple.com/api/webhooks/1/secret-TOKEN_abc", "discord.com/api/webhooks/1/secret-TOKEN_abc"):
            with self.assertRaises(ConfigError) as raised:
                parse_config({}, {"DISCORD_WEBHOOK_URL": url})
            self.assertNotIn("secret-TOKEN_abc", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
