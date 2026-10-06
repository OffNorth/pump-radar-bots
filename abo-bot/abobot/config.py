"""
Réglages : config.toml pour ce qui se partage (essai, formules, wallet qui encaisse),
.env pour ce qui ne se partage pas (token du bot Telegram, groupe gardé).
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent

# Adresse Solana : 32 octets en base58
WALLET_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

LAMPORTS_PER_SOL = 10**9
DEFAULT_RPC = "https://api.mainnet-beta.solana.com"

# Le bot des calls a déjà un token et un groupe : ils servent tant que .env n'en donne pas d'autres
SIBLING_ENV = ROOT.parent / "pumpfun-calls-bot" / ".env"
ENV_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    label: str
    days: float
    lamports: int


@dataclass
class Config:
    trial_days: float = 7.0
    # Dépôt demandé pour activer l'essai, en lamports (0 : essai gratuit sans rien payer).
    # Il est déduit du premier abonnement, et un même wallet ne sert qu'à un seul essai.
    trial_deposit_lamports: int = 0
    # true : un membre déjà présent, vu quand il écrit dans le groupe, reçoit lui aussi l'essai
    enroll_on_message: bool = True
    plans: list[Plan] = field(default_factory=lambda: [Plan("1 mois", 30.0, LAMPORTS_PER_SOL)])
    wallet: str = ""
    rpc_url: str = DEFAULT_RPC
    order_minutes: float = 120.0
    check_s: float = 20.0
    reminder_hours: list[float] = field(default_factory=lambda: [48.0, 24.0])
    remind_in_group: bool = True
    contact: str = ""
    telegram_token: str = ""
    telegram_chat_id: str = ""
    db_path: Path = ROOT / "data" / "abonnes.db"
    log_path: Path = ROOT / "data" / "bot.log"
    # Mémoire du bot des calls, lue en lecture seule par /callers, /stats et /etat
    calls_db_path: Path = ROOT.parent / "pumpfun-calls-bot" / "data" / "callers.db"


def read_env_file(path: Path) -> dict[str, str]:
    """Lit un fichier .env (lignes CLÉ=valeur). Un fichier absent donne un dictionnaire vide."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _number(table: dict, key: str, default: float, minimum: float, section: str) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[{section}] {key} must be a number")
    if value < minimum:
        raise ConfigError(f"[{section}] {key} must be at least {minimum:g}")
    return float(value)


def _flag(table: dict, key: str, default: bool, section: str) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"[{section}] {key} must be true or false")
    return value


def _plans(raw: dict) -> list[Plan]:
    plans: list[Plan] = []
    for i, item in enumerate(raw.get("plans") or [], start=1):
        label = str(item.get("label") or "").strip()
        days, sol = item.get("days"), item.get("sol")
        if not label:
            raise ConfigError(f"formule n°{i} : label manquant")
        if isinstance(days, bool) or not isinstance(days, (int, float)) or days <= 0:
            raise ConfigError(f"plan #{i}: days must be a number of days greater than 0")
        try:
            # Passage par le texte : 0.1 SOL doit donner 100 000 000 lamports, pas 99 999 999
            lamports = int(Decimal(str(sol)) * LAMPORTS_PER_SOL)
        except (InvalidOperation, ValueError):
            raise ConfigError(f"plan #{i}: sol must be a price in SOL") from None
        if isinstance(sol, bool) or lamports <= 0:
            raise ConfigError(f"plan #{i}: sol must be a price in SOL greater than 0")
        plans.append(Plan(label, float(days), lamports))
    if not plans:
        raise ConfigError("no plan: add a [[plans]] block in config.toml")
    return plans


def _deposit(access: dict, plans: list[Plan]) -> int:
    """Dépôt d'essai [access] trial_deposit_sol, converti en lamports. 0 : pas de dépôt."""
    value = access.get("trial_deposit_sol", 0)
    try:
        # Passage par le texte, comme pour les formules : 0.05 SOL = 50 000 000 lamports exactement
        lamports = int(Decimal(str(value)) * LAMPORTS_PER_SOL)
    except (InvalidOperation, ValueError):
        raise ConfigError("[access] trial_deposit_sol must be an amount of SOL") from None
    if isinstance(value, bool) or lamports < 0:
        raise ConfigError("[access] trial_deposit_sol must be an amount of SOL, 0 or more")
    # Le dépôt est déduit du premier abonnement : il doit rester quelque chose à payer
    if lamports and lamports >= min(p.lamports for p in plans):
        raise ConfigError("[access] trial_deposit_sol must be lower than the price of the cheapest plan")
    return lamports


def parse_config(raw: dict, env: dict[str, str], root: Path = ROOT) -> Config:
    access = raw.get("access") or {}
    payment = raw.get("payment") or {}
    reminders = raw.get("reminders") or {}

    wallet = str(payment.get("wallet") or "").strip()
    if not wallet:
        raise ConfigError("[payment] wallet is empty: put the Solana address that receives payments")
    if not WALLET_RE.match(wallet):
        raise ConfigError(f"[payment] wallet: \"{wallet}\" is not a Solana address")
    rpc_url = str(payment.get("rpc_url") or DEFAULT_RPC).strip()
    # http:// seulement vers cet ordinateur : l'adresse d'un RPC contient souvent une clé, qui ne doit pas circuler en clair
    parsed = urlparse(rpc_url)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if not parsed.hostname or not (parsed.scheme == "https" or (parsed.scheme == "http" and local)):
        raise ConfigError("[payment] rpc_url must be an https:// address (http:// only for localhost)")

    hours = reminders.get("hours", [48, 24])
    if not isinstance(hours, list) or any(isinstance(h, bool) or not isinstance(h, (int, float)) or h <= 0 for h in hours):
        raise ConfigError("[reminders] hours must be a list of hours, for example [48, 24]")

    plans = _plans(raw)
    # Mémoire du bot des calls : par défaut le dossier voisin ; un chemin relatif part de ce dossier-ci
    calls_db = str((raw.get("calls_bot") or {}).get("db_path") or "").strip()
    calls_db_path = (root / calls_db).resolve() if calls_db else root.parent / "pumpfun-calls-bot" / "data" / "callers.db"
    return Config(
        trial_days=_number(access, "trial_days", 7.0, 0.0, "access"),
        trial_deposit_lamports=_deposit(access, plans),
        enroll_on_message=_flag(access, "enroll_on_message", True, "access"),
        plans=plans,
        wallet=wallet,
        rpc_url=rpc_url,
        order_minutes=_number(payment, "order_minutes", 120.0, 10.0, "payment"),
        check_s=_number(payment, "check_s", 20.0, 5.0, "payment"),
        reminder_hours=sorted({float(h) for h in hours}, reverse=True),
        remind_in_group=_flag(reminders, "in_group", True, "reminders"),
        contact=str(access.get("contact") or "").strip(),
        telegram_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=env.get("TELEGRAM_CHAT_ID", "").strip(),
        db_path=root / "data" / "abonnes.db",
        log_path=root / "data" / "bot.log",
        calls_db_path=calls_db_path,
    )


def load_config(path: str | os.PathLike | None = None) -> Config:
    config_path = Path(path) if path else ROOT / "config.toml"
    if not config_path.exists():
        raise ConfigError(f"fichier introuvable : {config_path}")
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{config_path.name} illisible : {e}") from None
    root = config_path.resolve().parent
    env = read_env_file(root / ".env")
    sibling = read_env_file(SIBLING_ENV)
    for key in ENV_KEYS:
        # Ordre de priorité : variable d'environnement, .env d'ici, .env du bot des calls
        if os.environ.get(key):
            env[key] = os.environ[key]
        elif not env.get(key) and sibling.get(key):
            env[key] = sibling[key]
    cfg = parse_config(raw, env, root)
    if not cfg.telegram_token or not cfg.telegram_chat_id:
        raise ConfigError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be filled in .env")
    return cfg
