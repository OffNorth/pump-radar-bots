"""Lecture d'une transaction par Rpc.received, avec un faux RPC (aucun réseau)."""

import asyncio
import unittest

from abobot.solana import Rpc

WALLET = "Wallet1111"
SENDER = "Sender1111"


class FakeCallRpc(Rpc):
    """Rpc dont l'appel réseau est remplacé : garde les paramètres reçus et renvoie une transaction préparée."""

    def __init__(self, tx):
        super().__init__(session=None, url="http://rpc.invalid")
        self.tx = tx
        self.seen: list[tuple[str, list]] = []

    async def call(self, method, params):
        self.seen.append((method, params))
        return self.tx


def version1_tx(delta: int) -> dict:
    """Transaction de version 1, de la forme renvoyée par le RPC le 17 décembre 2026 (champ transactionConfig en plus)."""
    return {
        "version": 1,
        "transaction": {"message": {
            "accountKeys": [SENDER, "Other1111"],
            "header": {}, "instructions": [], "recentBlockhash": "x", "transactionConfig": {},
        }},
        "meta": {
            "err": None,
            "preBalances": [5_000_000_000, 0, 1_000_000_000],
            "postBalances": [5_000_000_000 - delta - 5000, 0, 1_000_000_000 + delta],
            "loadedAddresses": {"writable": [WALLET], "readonly": []},
        },
    }


class ReceivedTest(unittest.TestCase):
    def test_demande_les_transactions_de_version_1(self):
        # Avec maxSupportedTransactionVersion = 0, le RPC refuse les transactions de version 1 et la lecture bloque
        rpc = FakeCallRpc(version1_tx(1_000_000_000))
        asyncio.run(rpc.received("sig", WALLET))
        method, params = rpc.seen[0]
        self.assertEqual(method, "getTransaction")
        self.assertGreaterEqual(params[1]["maxSupportedTransactionVersion"], 1)

    def test_lit_un_paiement_dans_une_transaction_de_version_1(self):
        payment = asyncio.run(FakeCallRpc(version1_tx(1_000_100_000)).received("sig", WALLET))
        self.assertIsNotNone(payment)
        self.assertEqual(payment.lamports, 1_000_100_000)
        self.assertEqual(payment.sender, SENDER)


if __name__ == "__main__":
    unittest.main()
