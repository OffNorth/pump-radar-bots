import asyncio
import base64
import unittest

import aiohttp

from callsbot.holders import (
    MAX_ACCOUNTS, TOKEN_PROGRAMS, Holders, HoldersError, b58decode, b58encode, on_curve, token_account,
)

# Un vrai cas, vérifié sur la blockchain le 10 octobre 2026 : le compte calculé existe et son contenu nomme
# bien ce token et ce wallet (programme Token-2022). Ce sont des adresses publiques.
WALLET = "AvGiSdrkwtGYhrrFXZPtdhNhV4pASUR67TmRjfaKGdMP"
MINT = "4orJ3SG287KVLqtw7Ui2MwmF3pYjJ6f8KeqAna2Hpump"
ACCOUNT_2022 = "7Wy8rAmGdAoG83xPgSDMDmrBo7oTPRqh2XVJyn5UXX8b"
OTHER = "6qudAN2kV8mtCcYJxb5QQ6Vr15itdHHdeVbYm99NKMhy"


class AddressTest(unittest.TestCase):
    def test_base58_round_trip(self):
        for address in (WALLET, MINT, ACCOUNT_2022, TOKEN_PROGRAMS[0], "11111111111111111111111111111111"):
            raw = b58decode(address)
            self.assertEqual(len(raw), 32)
            self.assertEqual(b58encode(raw), address)

    def test_base58_rejects_other_alphabets(self):
        with self.assertRaises(ValueError):
            b58decode("0xa2250D22D7eb8Bf6534ff1CEE20fFc98110fA8eE")  # adresse Ethereum : le 0 n'existe pas en base58

    def test_token_account_matches_the_chain(self):
        self.assertEqual(token_account(WALLET, MINT, TOKEN_PROGRAMS[1]), ACCOUNT_2022)
        # L'autre programme de tokens donne une autre adresse : les deux sont à vérifier
        self.assertNotEqual(token_account(WALLET, MINT, TOKEN_PROGRAMS[0]), ACCOUNT_2022)

    def test_token_account_is_off_the_curve_and_wallets_are_on_it(self):
        self.assertFalse(on_curve(b58decode(ACCOUNT_2022)))
        self.assertTrue(on_curve(b58decode(WALLET)))  # un wallet est une clé publique : un point de la courbe

    def test_token_account_refuses_non_solana_addresses(self):
        with self.assertRaises(ValueError):
            token_account("abc", MINT, TOKEN_PROGRAMS[0])
        with self.assertRaises(ValueError):
            token_account(WALLET, "0xa2250D22D7eb8Bf6534ff1CEE20fFc98110fA8eE", TOKEN_PROGRAMS[0])


class FakeResponse:
    def __init__(self, status, payload):
        self.status, self.payload = status, payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeRpc:
    """Faux RPC : `balances` donne le solde de chaque compte de tokens (absent = compte inexistant)."""

    def __init__(self, balances=None):
        self.balances: dict[str, int] = balances or {}
        self.calls: list[list[str]] = []
        self.status = 200
        self.error: Exception | None = None
        self.reply = None  # réponse imposée, à la place des soldes

    def post(self, url, json=None, timeout=None):
        if self.error:
            raise self.error
        addresses = json["params"][0]
        self.calls.append(addresses)
        self.options = json["params"][1]
        if self.reply is not None:
            return FakeResponse(self.status, self.reply)
        value = [
            {"data": [base64.b64encode(self.balances[a].to_bytes(8, "little")).decode(), "base64"]}
            if a in self.balances else None
            for a in addresses
        ]
        return FakeResponse(self.status, {"jsonrpc": "2.0", "result": {"value": value}, "id": 1})


class HoldersTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.rpc = FakeRpc()
        self.holders = Holders(self.rpc, "https://rpc.example")

    async def test_wallet_holding_the_token_is_found(self):
        self.rpc.balances = {ACCOUNT_2022: 9_560_334_519_086}
        held = await self.holders.held([WALLET, OTHER], [MINT])
        self.assertEqual(held, {(WALLET, MINT)})
        # Une seule requête pour tous les wallets et les deux programmes de tokens
        self.assertEqual(len(self.rpc.calls), 1)
        self.assertEqual(len(self.rpc.calls[0]), 4)
        self.assertEqual(self.rpc.options["dataSlice"], {"offset": 64, "length": 8})

    async def test_empty_or_missing_account_is_not_a_holding(self):
        self.rpc.balances = {ACCOUNT_2022: 0}  # tout vendu : le compte existe encore, vide
        self.assertEqual(await self.holders.held([WALLET, OTHER], [MINT]), set())

    async def test_many_addresses_are_split_into_several_requests(self):
        mints = [b58encode(bytes([i + 1]) * 32) for i in range(30)]
        self.rpc.balances = {token_account(OTHER, mints[29], TOKEN_PROGRAMS[0]): 5}
        held = await self.holders.held([WALLET, OTHER], mints)
        self.assertEqual(held, {(OTHER, mints[29])})
        self.assertEqual([len(call) for call in self.rpc.calls], [MAX_ACCOUNTS, 20])

    async def test_addresses_of_another_chain_are_skipped(self):
        held = await self.holders.held([WALLET], ["0xa2250D22D7eb8Bf6534ff1CEE20fFc98110fA8eE"])
        self.assertEqual(held, set())
        self.assertEqual(self.rpc.calls, [])  # rien à demander

    async def test_rpc_failures_are_reported_without_the_address(self):
        cases = []
        self.rpc.status = 429
        cases.append("HTTP 429")
        for expected in cases:
            with self.assertRaises(HoldersError) as caught:
                await self.holders.held([WALLET], [MINT])
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn("rpc.example", str(caught.exception))
        self.rpc.status = 200
        for error in (aiohttp.ClientConnectionError("https://rpc.example/?api-key=SECRET"), asyncio.TimeoutError()):
            self.rpc.error = error
            with self.assertRaises(HoldersError) as caught:
                await self.holders.held([WALLET], [MINT])
            self.assertNotIn("SECRET", str(caught.exception))
        self.rpc.error = None
        for reply in ({"error": {"code": -32005, "message": "limit"}}, {"result": {"value": []}}, ["?"], ValueError("json")):
            self.rpc.reply = reply
            with self.assertRaises(HoldersError):
                await self.holders.held([WALLET], [MINT])


if __name__ == "__main__":
    unittest.main()
