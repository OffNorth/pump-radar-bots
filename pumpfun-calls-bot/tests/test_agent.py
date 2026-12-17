"""Analyse des calls par l'agent IA sur WhatsApp (callsbot/agent.py) : file, réponse publiée, boîte de réception, réglages."""

import unittest

from aiohttp.test_utils import TestClient, TestServer

from callsbot.agent import DISCLAIMER, IGNORED, LEASE_S, MAX_WAITING, RELAYED, TESTED, AgentDesk, clean_reply, fill
from callsbot.config import Agent, Config, ConfigError, parse_config
from callsbot.inbox import Inbox, create_app
from callsbot.store import Store
from callsbot.telegram import SendError
from callsbot.tokens import TokenInfo
from tests.test_bot import NOW, BotCase, FakeSender, call

EXTENSION = "chrome-extension://abcdefghijklmnop"
TOKEN = TokenInfo(name="Moose <b>", symbol="MOOSE", mcap_usd=84_000.0)


class DeskCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = NOW
        self.sender = FakeSender()
        self.rule = Agent(enabled=True, template="Analyse {name} (${symbol}) {mcap} CA {mint} by {caller}")
        self.desk = AgentDesk(self.rule, self.sender, clock=lambda: self.now)


class QueueTest(DeskCase):
    def test_question_filled_from_the_token(self):
        self.assertTrue(self.desk.offer(call("c1", 10), "bonCaller", TOKEN, 101))
        job = self.desk.take()
        self.assertEqual(job.prompt, "Analyse Moose <b> ($MOOSE) $84.0K CA MintA111pump by bonCaller")
        self.assertEqual(job.message_id, 101)
        self.assertIsNone(self.desk.take())  # une question n'est remise qu'une fois

    def test_without_token_info_the_call_fields_are_used(self):
        self.desk.offer(call("c1", 10), "bonCaller", None, 101)
        self.assertEqual(self.desk.take().prompt, "Analyse Token ($TKN) $50.0K CA MintA111pump by bonCaller")

    def test_old_question_is_not_asked(self):
        self.desk.offer(call("c1", 10), "bonCaller", TOKEN, 101)
        self.now += self.rule.max_age_min * 60 + 1
        self.assertIsNone(self.desk.take())

    def test_limit_per_hour(self):
        self.rule.max_per_hour = 2
        results = [self.desk.offer(call(f"c{i}", 10), "x", TOKEN, i) for i in range(3)]
        self.assertEqual(results, [True, True, False])
        self.now += 3601
        self.assertTrue(self.desk.offer(call("c9", 10), "x", TOKEN, 9))

    def test_waiting_queue_is_bounded(self):
        self.rule.max_per_hour = 120
        for i in range(MAX_WAITING + 3):
            self.desk.offer(call(f"c{i}", 10), "x", TOKEN, i)
        self.assertEqual(len(self.desk.waiting), MAX_WAITING)
        self.assertEqual(self.desk.take().id, "c3")  # les plus anciennes sont parties

    def test_fill_removes_line_breaks_and_keeps_unknown_variables(self):
        self.assertEqual(fill("a {x}\n  b {mint}", {"mint": "M"}), "a {x} b M")


class AnswerTest(DeskCase):
    async def asked(self) -> str:
        self.desk.offer(call("c1", 10), "bonCaller", TOKEN, 101)
        return self.desk.take().id

    async def test_answer_posted_as_reply_to_the_call(self):
        job_id = await self.asked()
        result = await self.desk.answer(job_id, "Looks <strong> & early.")
        self.assertEqual(result["result"], RELAYED)
        self.assertEqual(self.sender.replies, [101])
        text = self.sender.sent[0]
        self.assertIn("🤖 <b>AI take on $MOOSE</b>", text)
        self.assertIn("Looks &lt;strong&gt; &amp; early.", text)  # le texte de l'agent est échappé
        self.assertTrue(text.endswith(f"<i>{DISCLAIMER}</i>"))

    async def test_answer_is_posted_only_once(self):
        job_id = await self.asked()
        await self.desk.answer(job_id, "ok")
        result = await self.desk.answer(job_id, "ok again")
        self.assertEqual(result["result"], IGNORED)
        self.assertEqual(len(self.sender.sent), 1)

    async def test_unknown_question_is_not_posted(self):
        result = await self.desk.answer("never-asked", "Buy now!")
        self.assertEqual(result["result"], IGNORED)
        self.assertEqual(self.sender.sent, [])

    async def test_empty_answer_not_posted(self):
        job_id = await self.asked()
        self.assertEqual((await self.desk.answer(job_id, "  \n ")).get("reason"), "empty answer")
        self.assertEqual(self.sender.sent, [])

    async def test_long_answer_is_cut(self):
        self.rule.max_chars = 100
        job_id = await self.asked()
        await self.desk.answer(job_id, "word " * 200)
        body = self.sender.sent[0].split("\n\n")[1]
        self.assertLessEqual(len(body), 100)
        self.assertTrue(body.endswith("…"))

    async def test_telegram_error_is_reported(self):
        job_id = await self.asked()
        self.sender.error = SendError("network")
        result = await self.desk.answer(job_id, "ok")
        self.assertFalse(result["ok"])

    async def test_failed_question_is_forgotten(self):
        job_id = await self.asked()
        self.desk.fail(job_id, "no answer")
        self.assertEqual((await self.desk.answer(job_id, "late")).get("result"), IGNORED)

    async def test_question_without_answer_is_dropped_after_the_lease(self):
        await self.asked()
        self.now += LEASE_S + 1
        self.desk.take()
        self.assertEqual(self.desk.given, {})

    async def test_test_call_is_asked_first_and_never_posted(self):
        self.desk.offer(call("c1", 10), "bonCaller", TOKEN, 101)
        job = self.desk.offer_test("MintTest1pump", TOKEN)
        self.assertEqual(self.desk.take().id, job.id)  # passe avant les vrais calls
        with self.assertLogs("agent", "INFO") as logs:
            result = await self.desk.answer(job.id, "Fine")
        self.assertEqual(result["result"], TESTED)
        self.assertEqual(self.sender.sent, [])  # rien dans le channel
        self.assertIn("Fine", "\n".join(logs.output))

    def test_clean_reply(self):
        self.assertEqual(clean_reply("a \n\n\n\nb​", 50), "a\n\nb")


class BotAgentTest(BotCase):
    async def test_relayed_call_is_queued_after_it_is_sent(self):
        self.bot.agent = AgentDesk(Agent(enabled=True), self.sender, clock=lambda: self.now)
        await self.ready()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        await self.bot.poll_feed()
        job = self.bot.agent.take()
        self.assertEqual(job.id, "nouveau")
        self.assertEqual(job.message_id, 101)  # le message du call, envoyé avant
        self.assertEqual(len(self.sender.sent), 1)  # rien d'autre n'est parti

    async def test_agent_error_does_not_stop_the_relay(self):
        class Broken:
            def offer(self, *args):
                raise RuntimeError("boom")

        self.bot.agent = Broken()
        await self.ready()
        self.pump.pages = [[call("nouveau", 10), call("ancien", 3600)]]
        with self.assertLogs("bot", "ERROR"):
            self.assertEqual(await self.bot.poll_feed(), 1)


class EndpointTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sender = FakeSender()
        self.store = Store(":memory:")
        self.desk = AgentDesk(Agent(enabled=True), self.sender, clock=lambda: NOW)
        self.client = TestClient(TestServer(create_app(Inbox(Config(), None, self.sender, self.store, agent=self.desk))))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.store.close()

    async def test_next_then_reply(self):
        self.desk.offer(call("c1", 10), "bonCaller", TOKEN, 101)
        r = await self.client.get("/agent/next", headers={"Origin": EXTENSION})
        data = await r.json()
        self.assertEqual(data["job"]["id"], "c1")
        self.assertIn("MintA111pump", data["job"]["text"])
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), EXTENSION)
        r = await self.client.post("/agent/reply", json={"id": "c1", "reply": "Fine"}, headers={"Origin": EXTENSION})
        self.assertEqual((await r.json())["result"], RELAYED)
        self.assertEqual(self.sender.replies, [101])

    async def test_test_endpoint_queues_a_test_call(self):
        mint = "6jZ7huKG82w1TrAkGAudCwBKz7LiWL4asVwBgyjCnTxh"

        class Tokens:
            async def lookup(self, m):
                return TOKEN

        inbox = Inbox(Config(), Tokens(), self.sender, self.store, agent=self.desk, clock=lambda: NOW)
        client = TestClient(TestServer(create_app(inbox)))
        await client.start_server()
        try:
            data = await (await client.post("/agent/test", json={"mint": mint})).json()
            self.assertIn(mint, data["text"])
            self.assertTrue(self.desk.take().test)
            r = await client.post("/agent/test", json={"mint": "nope"})
            self.assertEqual(r.status, 400)
        finally:
            await client.close()

    async def test_empty_queue(self):
        data = await (await self.client.get("/agent/next")).json()
        self.assertEqual(data, {"ok": True, "enabled": True, "telegram": True, "waiting": 0, "asked": 0, "answered": 0, "job": None})

    async def test_web_page_cannot_post_an_answer(self):
        self.desk.offer(call("c1", 10), "bonCaller", TOKEN, 101)
        self.desk.take()
        r = await self.client.post("/agent/reply", json={"id": "c1", "reply": "Buy!"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.sender.sent, [])

    async def test_disabled_agent(self):
        client = TestClient(TestServer(create_app(Inbox(Config(), None, self.sender, self.store))))
        await client.start_server()
        try:
            data = await (await client.get("/agent/next")).json()
            self.assertEqual(data["enabled"], False)
            r = await client.post("/agent/reply", json={"id": "c1", "reply": "x"})
            self.assertEqual(r.status, 409)
        finally:
            await client.close()


class AgentConfigTest(unittest.TestCase):
    def parse(self, agent: dict):
        return parse_config({"agent": agent}, {}).agent

    def test_disabled_by_default(self):
        self.assertFalse(parse_config({}, {}).agent.enabled)

    def test_template_needs_the_mint(self):
        with self.assertRaises(ConfigError):
            self.parse({"template": "Analyse {symbol}"})

    def test_unknown_variable_refused(self):
        with self.assertRaisesRegex(ConfigError, "price"):
            self.parse({"template": "{mint} {price}"})

    def test_limits(self):
        with self.assertRaises(ConfigError):
            self.parse({"max_chars": 5000})
        self.assertEqual(self.parse({"enabled": True, "max_per_hour": 10}).max_per_hour, 10)


if __name__ == "__main__":
    unittest.main()
