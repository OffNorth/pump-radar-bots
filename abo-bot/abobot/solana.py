"""
Lecture des paiements reçus par le wallet, par un RPC Solana.

L'adresse du RPC peut contenir une clé (Helius, QuickNode…) : elle n'est jamais écrite
dans un journal.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import aiohttp

PAGE = 1000
MAX_PAGES = 5


class RpcError(Exception):
    pass


@dataclass(frozen=True)
class Payment:
    signature: str
    lamports: int
    sender: str


class Rpc:
    def __init__(self, session: aiohttp.ClientSession, url: str):
        self.session = session
        self.url = url

    async def call(self, method: str, params: list):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        try:
            async with self.session.post(self.url, json=body, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                status = resp.status
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise RpcError(f"RPC Solana injoignable ({type(e).__name__})") from None
        except ValueError:
            raise RpcError(f"réponse du RPC Solana illisible (HTTP {status})") from None
        if status == 429:
            raise RpcError("le RPC Solana limite les requêtes")
        if status != 200 or not isinstance(data, dict) or "error" in data:
            detail = (data.get("error") or {}).get("message") if isinstance(data, dict) else ""
            raise RpcError(f"{method} refusé par le RPC Solana (HTTP {status} {detail or ''})".rstrip())
        return data.get("result")

    async def signatures(self, address: str, until: str | None = None, limit: int = PAGE) -> list[dict]:
        """
        Transactions finalisées touchant l'adresse, de la plus récente à la plus ancienne,
        en s'arrêtant avant `until` (la dernière déjà traitée).
        """
        found: list[dict] = []
        before = None
        for _ in range(MAX_PAGES):
            options: dict = {"limit": limit, "commitment": "finalized"}
            if until:
                options["until"] = until
            if before:
                options["before"] = before
            page = await self.call("getSignaturesForAddress", [address, options]) or []
            found.extend(page)
            if limit < PAGE or len(page) < limit:
                break
            before = page[-1]["signature"]
        return found

    async def received(self, signature: str, wallet: str) -> Payment | None:
        """Ce que la transaction a apporté au wallet en SOL, ou None si elle ne lui a rien apporté."""
        options = {"encoding": "json", "commitment": "finalized", "maxSupportedTransactionVersion": 0}
        tx = await self.call("getTransaction", [signature, options])
        if tx is None:
            raise RpcError("transaction pas encore disponible")
        meta = tx.get("meta") or {}
        if meta.get("err"):
            return None
        keys = list(((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or [])
        # Transactions versionnées : les comptes des tables d'adresses suivent, dans cet ordre
        loaded = meta.get("loadedAddresses") or {}
        keys += list(loaded.get("writable") or []) + list(loaded.get("readonly") or [])
        try:
            index = keys.index(wallet)
            delta = int(meta["postBalances"][index]) - int(meta["preBalances"][index])
        except (ValueError, KeyError, IndexError):
            return None
        if delta <= 0:
            return None
        return Payment(signature=signature, lamports=delta, sender=keys[0])

    async def balance(self, address: str) -> int:
        result = await self.call("getBalance", [address, {"commitment": "finalized"}])
        return int((result or {}).get("value") or 0)
