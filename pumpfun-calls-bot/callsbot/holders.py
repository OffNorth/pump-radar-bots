"""
Qui, parmi les callers suivis, détient un token : lecture SEULE de la blockchain Solana, sans aucune clé.

Sert au canal direct (live.py). pump.fun y annonce chaque nouveau call avec son token, mais SANS son auteur.
Or un call n'existe que si son auteur détient le token (CLAUDE.md §6) : si aucun caller suivi ne le détient,
le call n'est pas pour nous. Sur les 439 calls relayés avant ce module, le wallet du call était toujours celui
du classement : ce filtre les aurait tous laissés passer.

Le compte qui porte les tokens d'un wallet a une adresse calculable d'avance (« compte de tokens associé ») :
on calcule celle de chaque caller suivi pour le token, et UNE requête au RPC dit lesquelles existent et ce
qu'elles contiennent. Aucune requête à pump.fun.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib

import aiohttp

# Programmes Solana officiels : les deux programmes de tokens (pump.fun crée les siens avec l'un ou l'autre
# selon leur date) et celui qui fixe l'adresse du compte de tokens d'un wallet.
TOKEN_PROGRAMS = (
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
)
ASSOCIATED_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"

# Adresses par requête : le maximum accepté par getMultipleAccounts
MAX_ACCOUNTS = 100
# Temps maximal accordé au RPC, en secondes. Le canal direct annonce un call toutes les 2 s environ : attendre
# plus longtemps ferait perdre l'avance qu'il donne. Passé ce délai, le bot relève le flux sans attendre la réponse.
RPC_TIMEOUT_S = 2.0
# Adresses calculées gardées en mémoire (le calcul prend une fraction de milliseconde, mais il revient souvent)
CACHE_SIZE = 20_000

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
INDEX = {char: i for i, char in enumerate(ALPHABET)}

# Courbe ed25519 : y² - x² = 1 + d·x²·y² modulo P
P = 2**255 - 19
D = -121665 * pow(121666, -1, P) % P


class HoldersError(Exception):
    """Le RPC n'a pas répondu ou sa réponse est inutilisable. Le message dit la nature de la panne, jamais l'adresse."""


def b58decode(text: str) -> bytes:
    number = 0
    for char in text:
        if char not in INDEX:
            raise ValueError("not a base58 address")
        number = number * 58 + INDEX[char]
    zeros = len(text) - len(text.lstrip("1"))
    return b"\x00" * zeros + number.to_bytes((number.bit_length() + 7) // 8, "big")


def b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    out = []
    while number:
        number, rest = divmod(number, 58)
        out.append(ALPHABET[rest])
    zeros = len(data) - len(data.lstrip(b"\x00"))
    return "1" * zeros + "".join(reversed(out))


def on_curve(point: bytes) -> bool:
    """
    Ces 32 octets sont-ils un point de la courbe ed25519 ? Une adresse « dérivée » (comme celle d'un compte de
    tokens) est justement choisie HORS de la courbe : c'est ce qui garantit qu'aucune clé privée ne lui correspond.
    """
    y = (int.from_bytes(point, "little") & ((1 << 255) - 1)) % P
    y2 = y * y % P
    x2 = (y2 - 1) * pow(D * y2 + 1, P - 2, P) % P
    # x² doit avoir une racine carrée modulo P (critère d'Euler)
    return x2 == 0 or pow(x2, (P - 1) // 2, P) == 1


def derived_address(seeds: list[bytes], program: bytes) -> bytes:
    """Adresse dérivée d'un programme : le premier résultat hors courbe, en essayant les suffixes de 255 à 0."""
    for bump in range(255, -1, -1):
        candidate = hashlib.sha256(b"".join(seeds) + bytes([bump]) + program + b"ProgramDerivedAddress").digest()
        if not on_curve(candidate):
            return candidate
    raise ValueError("no derived address")


def token_account(wallet: str, mint: str, token_program: str) -> str:
    """Adresse du compte qui porte les tokens `mint` du wallet. ValueError si une adresse n'est pas une adresse Solana."""
    parts = [b58decode(wallet), b58decode(token_program), b58decode(mint)]
    if any(len(part) != 32 for part in parts):
        raise ValueError("not a Solana address")
    return b58encode(derived_address(parts, b58decode(ASSOCIATED_PROGRAM)))


class Holders:
    def __init__(self, session: aiohttp.ClientSession, rpc_url: str, timeout_s: float = RPC_TIMEOUT_S):
        self.session = session
        self.rpc_url = rpc_url
        self.timeout_s = timeout_s
        self.requests = 0
        self._addresses: dict[tuple[str, str, str], str | None] = {}

    def _address(self, wallet: str, mint: str, program: str) -> str | None:
        key = (wallet, mint, program)
        if key not in self._addresses:
            if len(self._addresses) >= CACHE_SIZE:
                self._addresses.clear()
            try:
                self._addresses[key] = token_account(wallet, mint, program)
            except ValueError:
                self._addresses[key] = None  # adresse d'une autre blockchain : rien à vérifier ici
        return self._addresses[key]

    async def _balances(self, addresses: list[str]) -> list[int]:
        """Le nombre de tokens porté par chaque compte (0 : compte absent ou vide), en une requête."""
        body = {
            "jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
            # Les 8 octets à partir du 64e sont la quantité détenue : inutile de rapatrier le reste du compte
            "params": [addresses, {"commitment": "confirmed", "encoding": "base64", "dataSlice": {"offset": 64, "length": 8}}],
        }
        self.requests += 1
        try:
            async with self.session.post(
                self.rpc_url, json=body, timeout=aiohttp.ClientTimeout(total=self.timeout_s)
            ) as resp:
                if resp.status != 200:
                    raise HoldersError(f"the Solana RPC answered HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise HoldersError(f"the Solana RPC is unreachable ({type(e).__name__})") from None
        except ValueError:
            raise HoldersError("unreadable Solana RPC response") from None
        accounts = ((data.get("result") or {}).get("value") if isinstance(data, dict) else None)
        if not isinstance(accounts, list) or len(accounts) != len(addresses):
            raise HoldersError("the Solana RPC refused the request")
        balances = []
        for account in accounts:
            try:
                balances.append(int.from_bytes(base64.b64decode(account["data"][0]), "little") if account else 0)
            except (KeyError, IndexError, TypeError, ValueError):
                balances.append(0)
        return balances

    async def held(self, wallets: list[str], mints: list[str]) -> set[tuple[str, str]]:
        """Les couples (wallet, token) où le wallet détient le token en ce moment. HoldersError si le RPC ne répond pas."""
        slots: list[tuple[str, str, str]] = []  # (wallet, token, adresse du compte)
        for mint in mints:
            for wallet in wallets:
                for program in TOKEN_PROGRAMS:
                    address = self._address(wallet, mint, program)
                    if address:
                        slots.append((wallet, mint, address))
        if not slots:
            return set()
        chunks = [slots[i:i + MAX_ACCOUNTS] for i in range(0, len(slots), MAX_ACCOUNTS)]
        results = await asyncio.gather(*(self._balances([address for _, _, address in chunk]) for chunk in chunks))
        return {
            (wallet, mint)
            for chunk, balances in zip(chunks, results)
            for (wallet, mint, _), balance in zip(chunk, balances)
            if balance > 0
        }
