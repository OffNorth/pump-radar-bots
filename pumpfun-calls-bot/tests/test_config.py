import tempfile
import unittest
from pathlib import Path

from callsbot.config import ConfigError, load_config, parse_config, read_env_file
from callsbot.telegram import SendError, Telegram, explain

WALLET = "6DQAGJT7VZPVBsuG4kn3AvpyHCEi7B2RFFvMZdbqQqqP"


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        cfg = parse_config({}, {})
        self.assertTrue(cfg.selection.enabled)
        self.assertEqual((cfg.selection.top, cfg.selection.window, cfg.selection.min_calls), (100, "weekly", 5))
        self.assertEqual(cfg.selection.min_x2_pct, 60.0)
        # Régularité sur 30 jours : activée par défaut
        self.assertEqual(
            (cfg.selection.check_month, cfg.selection.month_min_calls, cfg.selection.month_min_x2_pct), (True, 10, 50.0)
        )
        self.assertEqual(cfg.alerts.multiples, [2.0, 5.0, 10.0, 20.0])
        self.assertEqual(cfg.alerts.image_from, 5.0)
        self.assertFalse(cfg.alerts.video)  # la vidéo des gros paliers est un choix : image par défaut
        self.assertTrue(parse_config({"alerts": {"video": True}}, {}).alerts.video)
        # Second avis avant d'annoncer un palier : activé par défaut (×2 d'écart au plus entre les deux sources de prix)
        self.assertEqual(cfg.alerts.confirm_ratio, 2.0)
        self.assertEqual(parse_config({"alerts": {"confirm_ratio": 0}}, {}).alerts.confirm_ratio, 0.0)  # 0 : aucun contrôle
        self.assertEqual(parse_config({"alerts": {"confirm_ratio": 1.3}}, {}).alerts.confirm_ratio, 1.3)
        self.assertTrue(cfg.x2_dip)  # la baisse moyenne avant le x2 est affichée par défaut, comme le temps pour faire x2
        self.assertFalse(parse_config({"message": {"x2_dip": False}}, {}).x2_dip)
        self.assertEqual(cfg.interval_s, 7.5)
        self.assertEqual(cfg.lookup_timeout_s, 2.0)
        self.assertEqual(cfg.accounts, [])
        self.assertFalse(cfg.telegram_ready)
        self.assertEqual([link.label for link in cfg.links[:2]], ["Terminal", "pump.fun"])
        self.assertEqual(cfg.links[0].url, "https://trade.padre.gg/trade/solana/{mint}")

    def test_live_channel_settings(self):
        cfg = parse_config({}, {})
        self.assertFalse(cfg.live.enabled)  # le canal direct est un choix : sans [live], le bot relève comme avant
        self.assertEqual((cfg.live.idle_s, cfg.live.rpc_url), (20.0, "https://api.mainnet-beta.solana.com"))
        cfg = parse_config({"live": {"enabled": True, "idle_s": 15, "rpc_url": "https://rpc.example/"}}, {})
        self.assertEqual((cfg.live.enabled, cfg.live.idle_s, cfg.live.rpc_url), (True, 15.0, "https://rpc.example/"))
        # Une adresse avec clé d'accès se met dans .env, qui passe devant config.toml
        cfg = parse_config({"live": {"rpc_url": "https://rpc.example/"}}, {"SOLANA_RPC_URL": "https://rpc.prive/?api-key=SECRET"})
        self.assertEqual(cfg.live.rpc_url, "https://rpc.prive/?api-key=SECRET")
        self.assertEqual(parse_config({"live": {"rpc_url": "http://localhost:8899"}}, {}).live.rpc_url, "http://localhost:8899")
        # Le relevé de fond ne peut pas être plus rapide que l'intervalle des requêtes
        self.assertEqual(parse_config({"polling": {"interval_s": 25}}, {}).live.idle_s, 25.0)

    def test_live_channel_rejects_bad_values(self):
        for raw, env in (
            ({"live": {"enabled": "oui"}}, {}),
            ({"live": {"idle_s": 5}}, {}),  # sous l'intervalle des requêtes à pump.fun
            ({"live": {"idle_s": 10}, "polling": {"interval_s": 15}}, {}),
            ({"live": {"idle_s": 120}}, {}),  # plus d'une page de calls s'accumulerait entre deux relevés
            ({"live": {"rpc_url": "http://rpc.example/"}}, {}),  # en clair sur Internet
            ({"live": {"rpc_url": "rpc.example"}}, {}),
            ({"live": {"rpc_url": 12}}, {}),
            ({}, {"SOLANA_RPC_URL": "ftp://rpc.prive/?api-key=SECRET"}),
        ):
            with self.assertRaises(ConfigError, msg=str(raw)) as caught:
                parse_config(raw, env)
            self.assertNotIn("SECRET", str(caught.exception))  # l'adresse peut contenir une clé : jamais dans l'erreur

    def test_announce_modes(self):
        self.assertEqual(parse_config({}, {}).selection.announce, "admins")
        self.assertEqual(parse_config({"selection": {"announce": "channel"}}, {}).selection.announce, "channel")
        # Les valeurs d'avant restent lues : true = le channel, false = personne
        self.assertEqual(parse_config({"selection": {"announce": True}}, {}).selection.announce, "channel")
        self.assertEqual(parse_config({"selection": {"announce": False}}, {}).selection.announce, "off")

    def test_fast_interval_is_accepted(self):
        self.assertEqual(parse_config({"polling": {"interval_s": 7.5}}, {}).interval_s, 7.5)
        self.assertEqual(parse_config({"polling": {"interval_s": 10}}, {}).interval_s, 10.0)

    def test_pinned_accounts(self):
        cfg = parse_config({"accounts": [{"name": "cupsey", "wallet": WALLET}, {"wallet": "7" * 44}]}, {})
        self.assertEqual(cfg.accounts[0].name, "cupsey")
        self.assertEqual(cfg.accounts[1].name, "7777…7777")

    def test_multiples_sorted_and_deduplicated(self):
        cfg = parse_config({"alerts": {"multiples": [10, 2, 2, 3.5]}}, {})
        self.assertEqual(cfg.alerts.multiples, [2.0, 3.5, 10.0])

    def test_rejects_bad_values(self):
        for raw in (
            {"selection": {"enabled": False}},  # plus personne à suivre
            {"accounts": [{"wallet": "pas-une-adresse"}]},
            {"accounts": [{"wallet": WALLET}, {"wallet": WALLET}]},
            {"polling": {"interval_s": 5}},
            {"polling": {"interval_s": 7}},  # sous le minimum de 7,5 s : pump.fun bloque
            {"polling": {"lookup_timeout_s": 0.1}},
            {"polling": {"lookup_timeout_s": 60}},
            {"polling": {"interval_s": "vite"}},
            {"selection": {"window": "yearly"}},
            {"selection": {"top": 500}},
            {"selection": {"min_x2_pct": 150}},
            {"selection": {"announce": "oui"}},
            {"selection": {"check_month": "oui"}},
            {"selection": {"month_min_calls": 0}},
            {"selection": {"month_min_x2_pct": 150}},
            {"alerts": {"multiples": [1, 2]}},
            {"alerts": {"multiples": "x2"}},
            {"alerts": {"check_s": 5}},
            {"alerts": {"image_from": -1}},
            {"alerts": {"image_from": "x5"}},
            {"alerts": {"video": "oui"}},
            {"alerts": {"confirm_ratio": 1}},  # refuserait tous les paliers : deux sources ne donnent jamais le même prix
            {"alerts": {"confirm_ratio": 0.5}},
            {"alerts": {"confirm_ratio": -2}},
            {"alerts": {"confirm_ratio": "x2"}},
            {"alerts": {"confirm_ratio": True}},
            {"extension": {"authors": "elonmusk"}},
            {"extension": {"replies": "oui"}},
            {"extension": {"authors": ["@"]}},
            {"extension": {"max_per_hour": 0}},
            {"extension": {"port": 80}},
            {"message": {"links": [{"label": "x", "url": "javascript:alert(1)"}]}},
            {"message": {"x2_dip": "oui"}},
        ):
            with self.assertRaises(ConfigError, msg=str(raw)):
                parse_config(raw, {})

    def test_extension_settings(self):
        cfg = parse_config({}, {})
        self.assertEqual((cfg.extension.enabled, cfg.extension.port, cfg.extension.relay_tokens), (True, 8790, False))
        # Par défaut : les grandes personnalités, leurs réponses mais pas leurs repartages
        self.assertIn("elonmusk", cfg.extension.authors)
        self.assertIn("realdonaldtrump", cfg.extension.authors)
        self.assertEqual((cfg.extension.replies, cfg.extension.retweets), (True, False))
        cfg = parse_config({"extension": {"authors": ["@ElonMusk", "sama ", "elonmusk"], "retweets": True}}, {})
        self.assertEqual(cfg.extension.authors, ["elonmusk", "sama"])
        self.assertTrue(cfg.extension.retweets)

    def test_selection_can_be_replaced_by_pinned_accounts(self):
        cfg = parse_config({"selection": {"enabled": False}, "accounts": [{"wallet": WALLET}]}, {})
        self.assertFalse(cfg.selection.enabled)

    def test_telegram_from_env(self):
        env = {"TELEGRAM_BOT_TOKEN": " 123:abc ", "TELEGRAM_CHAT_ID": "@mon_channel"}
        cfg = parse_config({}, env)
        self.assertTrue(cfg.telegram_ready)
        self.assertEqual(cfg.telegram_token, "123:abc")

    def test_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text('# commentaire\nTELEGRAM_BOT_TOKEN="123:abc"\n\nTELEGRAM_CHAT_ID = -1001234\n', encoding="utf-8")
            self.assertEqual(read_env_file(path), {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "-1001234"})
            self.assertEqual(read_env_file(Path(tmp) / "absent"), {})

    def test_shipped_config_is_valid(self):
        cfg = load_config(Path(__file__).resolve().parent.parent / "config.toml")
        self.assertTrue(cfg.selection.enabled)
        self.assertEqual(cfg.alerts.multiples, [2.0, 5.0, 10.0, 20.0])
        self.assertTrue(all("{mint}" in link.url for link in cfg.links))


class TelegramErrorsTest(unittest.TestCase):
    def test_explanations(self):
        self.assertIn("TELEGRAM_BOT_TOKEN", explain(401, "Unauthorized"))
        self.assertIn("TELEGRAM_CHAT_ID", explain(400, "Bad Request: chat not found"))
        self.assertIn("administrator", explain(403, "Forbidden: bot is not a member of the channel chat"))
        self.assertIn("administrator", explain(400, "Bad Request: need administrator rights in the channel chat"))
        self.assertIn("can't parse entities", explain(400, "Bad Request: can't parse entities"))


class FakeResponse:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._data


class FakeSession:
    def __init__(self, status, data):
        self.response = FakeResponse(status, data)

    def post(self, url, **kwargs):
        return self.response


class RejectedMessageTest(unittest.IsolatedAsyncioTestCase):
    async def send_with(self, status, description):
        telegram = Telegram(FakeSession(status, {"ok": False, "description": description}), "123:SECRETVALUE", "@chan")
        with self.assertRaises(SendError) as raised:
            await telegram.send("hello")
        return raised.exception

    async def test_unusable_message_is_flagged_as_rejected(self):
        for description in ("Bad Request: can't parse entities: Unsupported start tag", "Bad Request: message is too long"):
            error = await self.send_with(400, description)
            self.assertTrue(error.rejected and error.permanent, description)

    async def test_settings_problems_are_not_rejections(self):
        # Mauvais token, channel introuvable, droits manquants : tous les messages échouent, on réessaie après correction
        for status, description in ((401, "Unauthorized"), (400, "Bad Request: chat not found"), (403, "Forbidden: bot was kicked")):
            error = await self.send_with(status, description)
            self.assertTrue(error.permanent and not error.rejected, description)
            self.assertNotIn("SECRETVALUE", str(error))  # le token ne sort jamais dans un message d'erreur


if __name__ == "__main__":
    unittest.main()
