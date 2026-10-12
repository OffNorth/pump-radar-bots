import json
import unittest

from callsbot.live import (
    DEFAULT_SUBJECT, FAST_MESSAGES, FRESH_S, QUIET_S, Access, HeadRow, LiveError, LiveFeed, Wire, connect_line,
    parse_access, parse_head,
)


def head_message(*rows, as_of=1_791_586_010_848, kind="head") -> bytes:
    return json.dumps({"v": 1, "kind": kind, "chain": "solana", "asOf": as_of, "head": list(rows)}).encode()


def row(callout_id="c-1", mint="MintA111pump", micros=1_791_586_009_597_623, cost=67.8, flagged=False) -> dict:
    return {
        "token": f"{micros}:{callout_id}", "calloutId": callout_id, "coinMint": mint, "chain": "solana",
        "costBasisUsd": cost, "calledOutAtMcap": 29889, "flagged": flagged,
    }


def nats(subject: str, payload: bytes) -> bytes:
    return f"MSG {subject} 1 {len(payload)}\r\n".encode() + payload + b"\r\n"


class WireTest(unittest.TestCase):
    def test_reads_the_handshake_lines(self):
        events = Wire().feed(b'INFO {"auth_required":true,"max_payload":8192}\r\nPING\r\nPONG\r\n+OK\r\n')
        self.assertEqual(events, [("info", {"auth_required": True, "max_payload": 8192}), ("ping",), ("pong",)])

    def test_reads_a_message_whatever_the_way_it_is_cut(self):
        payload = head_message(row())
        data = nats(DEFAULT_SUBJECT, payload) + b"PING\r\n"
        # Les octets arrivent comme le réseau les coupe : en un bloc, octet par octet, ou coupés au milieu
        for size in (len(data), 1, 7, 100):
            wire, events = Wire(), []
            for start in range(0, len(data), size):
                events += wire.feed(data[start:start + size])
            self.assertEqual(events, [("msg", DEFAULT_SUBJECT, payload), ("ping",)], size)

    def test_reads_a_message_with_headers_and_a_reply_subject(self):
        headers, body = b"NATS/1.0\r\nX: 1\r\n\r\n", b'{"kind":"head"}'
        data = f"HMSG sujet 1 reponse {len(headers)} {len(headers) + len(body)}\r\n".encode() + headers + body + b"\r\n"
        self.assertEqual(Wire().feed(data), [("msg", "sujet", body)])

    def test_reports_a_server_error(self):
        self.assertEqual(Wire().feed(b"-ERR 'Authorization Violation'\r\n"), [("err", "Authorization Violation")])

    def test_refuses_what_is_not_the_protocol(self):
        for data in (b"MSG sujet 1 beaucoup\r\n", b"MSG sujet 1 99999999\r\n", b"HMSG sujet 1 50 10\r\n", b"x" * 20_000):
            with self.assertRaises(LiveError):
                Wire().feed(data)


class HeadTest(unittest.TestCase):
    def test_reads_the_calls_and_their_time(self):
        as_of, rows = parse_head(head_message(row("c-2", "MintB", 1_791_586_011_461_923, cost=0.92), row()))
        self.assertAlmostEqual(as_of, 1_791_586_010.848)
        self.assertEqual(rows[0], HeadRow("c-2", "MintB", 1_791_586_011.461923, 0.92, False))
        self.assertEqual(rows[1].id, "c-1")

    def test_keeps_the_moderation_flag(self):
        _, rows = parse_head(head_message(row(flagged=True)))
        self.assertTrue(rows[0].flagged)

    def test_skips_incomplete_rows(self):
        broken = [{"calloutId": "x"}, "texte", {**row("c-3"), "token": "pas-une-heure:c-3"}, {**row("c-4"), "coinMint": ""}]
        _, rows = parse_head(head_message(*broken, row("c-5", cost=None)))
        self.assertEqual([r.id for r in rows], ["c-5"])
        self.assertIsNone(rows[0].cost_usd)

    def test_other_messages_are_not_a_head(self):
        for payload in (b"pas du json", b"[]", head_message(kind="heartbeat"), b'{"kind":"head","head":"?"}'):
            self.assertIsNone(parse_head(payload))


def site_page(core: dict, escaped: bool = True) -> str:
    """Un extrait de la page d'accueil du site, avec les réglages des serveurs comme elle les porte."""
    configs = json.dumps({"configs": {"ADVANCED": {"servers": "wss://autre.pump.fun", "user": "a", "pass": "b"}, "CORE": core}})
    if escaped:
        configs = json.dumps(configs)[1:-1]  # les guillemets précédés d'une barre oblique, comme dans la page
    return f"<html><script>self.__next_f.push([1,\"{configs}\"])</script></html>"


CORE = {"timeout": 5000, "pingInterval": 5000, "servers": "wss://prod-v2.nats.realtime.pump.fun", "user": "visiteur", "pass": 'mot"de\\passe'}


class AccessTest(unittest.TestCase):
    def test_reads_the_core_server_settings_from_the_page(self):
        for escaped in (True, False):
            access = parse_access(site_page(CORE, escaped))
            self.assertEqual(access.server, "wss://prod-v2.nats.realtime.pump.fun")
            self.assertEqual((access.user, access.password), ("visiteur", 'mot"de\\passe'))

    def test_credentials_never_show_when_printed(self):
        access = parse_access(site_page(CORE))
        self.assertNotIn("visiteur", repr(access))
        self.assertNotIn("passe", repr(access))

    def test_only_connects_to_pump_fun(self):
        for server in ("wss://exemple.com", "ws://prod-v2.nats.realtime.pump.fun", "wss://pump.fun.exemple.com", ""):
            with self.assertRaises(LiveError):
                parse_access(site_page({**CORE, "servers": server}))

    def test_page_without_settings_is_reported(self):
        for page in ("<html></html>", '<html>\\"CORE\\":{pas du json}</html>'):
            with self.assertRaises(LiveError) as caught:
                parse_access(page)
            self.assertIn("site may have changed", str(caught.exception))

    def test_connect_line_carries_the_credentials_of_the_page(self):
        line = connect_line(Access("wss://x.pump.fun", "visiteur", "secret"))
        self.assertTrue(line.startswith(b"CONNECT {") and line.endswith(b"\r\n"))
        options = json.loads(line[8:])
        self.assertEqual((options["user"], options["pass"]), ("visiteur", "secret"))
        self.assertNotIn("auth_token", options)
        self.assertEqual(json.loads(connect_line(Access("wss://x.pump.fun", token="jeton"))[8:])["auth_token"], "jeton")


class FeedStateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1000.0  # horloge du PC
        self.site = 1_791_586_000.0  # horloge du site
        self.count = 0
        self.heads: list[tuple[float, list[HeadRow]]] = []

        async def on_head(as_of, rows):
            self.heads.append((as_of, rows))

        self.feed = LiveFeed(None, on_head, steady=lambda: self.now)

    async def push(self, gap_s: float, *ages: float):
        """Un message `gap_s` secondes après le précédent, qui annonce des calls publiés il y a `ages` secondes."""
        self.now += gap_s
        self.site += gap_s
        rows = []
        for age in ages:
            self.count += 1
            rows.append(row(f"c-{self.count}", micros=int((self.site - age) * 1_000_000)))
        await self.feed._message(head_message(*rows, as_of=int(self.site * 1000)))

    async def test_fast_when_calls_are_announced_within_seconds(self):
        self.assertFalse(self.feed.fast())  # jamais connecté
        await self.push(0, 0.5, 3.0, 40.0)  # premier message : tout y est nouveau, il ne dit rien du rythme
        self.assertFalse(self.feed.fast())
        for _ in range(FAST_MESSAGES):
            self.assertFalse(self.feed.fast())  # pas encore assez de messages pour juger
            await self.push(2, 1.1, 0.4)
        self.assertTrue(self.feed.fast())
        self.assertEqual(len(self.heads), 1 + FAST_MESSAGES)

    async def test_not_fast_when_messages_come_every_15_seconds(self):
        # Régime lent mesuré le 10 octobre 2026 : un message toutes les 15 s, qui annonce d'un coup 15 s de calls
        await self.push(0, 1.0)
        for _ in range(6):
            await self.push(15, 0.3, 4.0, 9.0, 14.5)
            self.assertFalse(self.feed.fast())

    async def test_one_late_announcement_is_enough_to_stop_trusting_it(self):
        await self.push(0, 1.0)
        for _ in range(FAST_MESSAGES):
            await self.push(2, 1.0)
        self.assertTrue(self.feed.fast())
        await self.push(2, 0.5, FRESH_S + 3)  # un call annoncé 8 s après sa publication
        self.assertFalse(self.feed.fast())
        for _ in range(FAST_MESSAGES):  # il faut de nouveau une série de messages à l'heure
            self.assertFalse(self.feed.fast())
            await self.push(2, 1.0)
        self.assertTrue(self.feed.fast())

    async def test_not_fast_any_more_once_it_goes_quiet(self):
        await self.push(0, 1.0)
        for _ in range(FAST_MESSAGES):
            await self.push(2, 1.0)
        self.now += QUIET_S - 0.5
        self.assertTrue(self.feed.fast())
        self.now += 1
        self.assertFalse(self.feed.fast())  # plus de message : le bot reprend son relevé habituel
        await self.push(2, 1.0)  # il reparle, à l'heure : la série précédente compte encore
        self.assertTrue(self.feed.fast())

    async def test_a_message_without_new_call_counts_as_on_time(self):
        await self.push(0, 1.0)
        for _ in range(FAST_MESSAGES):
            await self.push(2)  # la tête du flux n'a pas bougé
        self.assertTrue(self.feed.fast())
        before = len(self.heads)
        await self.feed._message(head_message(kind="heartbeat"))  # un signe de vie n'est pas remis au bot
        self.assertEqual(len(self.heads), before)

    async def test_time_spent_fast_is_counted(self):
        await self.push(0, 1.0)
        for _ in range(FAST_MESSAGES + 5):
            await self.push(2, 1.0)
        self.assertAlmostEqual(self.feed.fast_s, 10.0)  # les 5 intervalles de 2 s passés en régime rapide

    async def test_a_failing_handler_does_not_cut_the_channel(self):
        async def broken(as_of, rows):
            raise RuntimeError("boum")

        self.feed.on_head = broken
        with self.assertLogs("live", "ERROR"):
            await self.push(0, 1.0)
        self.assertEqual(self.feed.messages, 1)

    def test_subject_comes_from_the_feed_when_it_is_sane(self):
        self.assertEqual(self.feed.current_subject(), DEFAULT_SUBJECT)
        self.feed.subject = lambda: "homeFeedNew.head.solana.v2"
        self.assertEqual(self.feed.current_subject(), "homeFeedNew.head.solana.v2")
        # Un sujet est recopié dans une ligne du protocole : on n'y laisse passer ni espace ni retour à la ligne
        for bad in ("a b", "x\r\nPUB y 1", "", None):
            self.feed.subject = lambda bad=bad: bad
            self.assertEqual(self.feed.current_subject(), DEFAULT_SUBJECT)


if __name__ == "__main__":
    unittest.main()
