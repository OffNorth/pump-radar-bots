"""
Réglages : config.toml pour ce qui se partage (sélection des callers, alertes, liens),
.env pour ce qui ne se partage pas (token du bot Telegram, channel, webhook Discord).
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent

# Adresse Solana : 32 octets en base58
WALLET_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

# Écart minimal accepté entre deux requêtes à pump.fun. Mesuré le 2 octobre 2026 : à 15 s,
# aucun blocage en 30 minutes ; à 10 s, aucun blocage sur un essai de 8 minutes ; à 5 s, blocage
# dès la 17e requête (80 secondes, soit environ 12 par minute). pump.fun tolère donc environ 10
# requêtes par minute : à 7,5 s on en fait 8 par minute, avec une marge. Mesuré aussi sur un
# autre bot de Valentin : une requête toutes les 6 s passe, plus rapide est bloqué (HTTP 429).
# Si un blocage survient quand même, le bot repasse seul à SAFE_INTERVAL_S (voir bot.py).
MIN_INTERVAL_S = 7.5

WINDOWS = {"daily": "24 hours", "weekly": "7 days", "monthly": "30 days"}
MAX_TOP = 200  # taille maximale d'une page du classement
# Plus petit [alerts] confirm_ratio accepté. Mesuré le 7 octobre 2026 sur les 115 tokens suivis connus de DexScreener
# et de Jupiter : même prix à 0,06 % près en médiane, mais 1 sur 10 s'écarte de plus de 2,7 % et le pire de 42 %
# (pool de 341 $). Plus serré que 1,1, trop de vrais paliers seraient refusés.
MIN_CONFIRM_RATIO = 1.1

# Les formats de Terminal (trade.padre.gg) et d'Axiom sont ceux qu'utilise J7Tracker lui-même
DEFAULT_LINKS = [
    ("Terminal", "https://trade.padre.gg/trade/solana/{mint}"),
    ("pump.fun", "https://pump.fun/coin/{mint}"),
    ("Axiom", "https://axiom.trade/t/{mint}?chain=sol"),
    ("GMGN", "https://gmgn.ai/sol/token/{mint}"),
    ("DexScreener", "https://dexscreener.com/solana/{mint}"),
]

# Grandes personnalités dont les messages sont relayés par défaut quand l'extension Chrome
# les voit passer sur J7Tracker (noms de compte X, sans @)
DEFAULT_AUTHORS = [
    "elonmusk", "realDonaldTrump", "POTUS", "WhiteHouse", "JDVance", "VP", "DonaldJTrumpJr", "EricTrump",
    "MELANIATRUMP", "FLOTUS", "cz_binance", "VitalikButerin", "saylor", "brian_armstrong", "justinsuntron",
    "aeyakovenko", "sama", "JeffBezos", "BillGates", "tim_cook", "MrBeast", "kanyewest", "BarackObama",
    "nayibbukele", "JMilei", "RobertKennedyJr",
]


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Account:
    name: str
    wallet: str


@dataclass(frozen=True)
class Link:
    label: str
    url: str


@dataclass
class Selection:
    """Qui est un « bon caller » : pris dans le classement pump.fun, gardé tant que ses calls font x2."""

    enabled: bool = True
    # Callers examinés dans le classement. Le classement est trié par récompenses reçues, pas par
    # fiabilité : un caller régulier mais moins bien classé n'est vu que si la liste est assez large.
    top: int = 100
    window: str = "weekly"
    min_calls: int = 5
    min_x2_pct: float = 60.0
    # Régularité : en plus de la période jugée, le caller doit aussi tenir sur 30 jours. Un caller
    # excellent une seule semaine (chance) est écarté. pump.fun donne les deux dans la même requête.
    check_month: bool = True
    month_min_calls: int = 10
    month_min_x2_pct: float = 50.0
    refresh_hours: float = 6.0
    # Qui est prévenu des entrées et sorties de la liste : "admins" (les administrateurs du channel,
    # en privé), "channel" (tout le channel) ou "off" (personne)
    announce: str = "admins"

    @property
    def window_label(self) -> str:
        return WINDOWS[self.window]


@dataclass
class Alerts:
    """Alertes envoyées quand le prix d'un call relayé atteint un multiple de son prix au call."""

    multiples: list[float] = field(default_factory=lambda: [2.0, 5.0, 10.0, 20.0])
    track_hours: float = 72.0
    check_s: float = 30.0
    # À partir de ce palier, l'alerte part avec l'image du call (0 : jamais d'image)
    image_from: float = 5.0
    # À la place de l'image, une vidéo de 7 secondes où le graphique se trace du call au palier.
    # Demande ffmpeg (paquet imageio-ffmpeg) et retarde l'alerte de 5 à 7 secondes.
    video: bool = False
    # Second avis avant d'annoncer un palier : le prix est redemandé aux deux sources (DexScreener, Jupiter),
    # et le palier n'est annoncé que si la plus haute ne dépasse pas la plus basse de plus de ce rapport.
    # Token connu d'une seule source : même limite, par rapport au relevé précédent (Bot.confirmed_multiple).
    # 0 : aucun contrôle (un seul relevé d'une seule source suffit, comme avant le 7 octobre 2026).
    confirm_ratio: float = 2.0


@dataclass
class Extension:
    """Ce que l'extension Chrome lit sur une page ouverte dans le navigateur (J7Tracker)."""

    enabled: bool = True
    port: int = 8790
    # Messages des comptes suivis : tout ce que ces comptes publient est relayé
    authors: list[str] = field(default_factory=lambda: sorted(a.lower() for a in DEFAULT_AUTHORS))
    replies: bool = True
    retweets: bool = False
    max_age_min: float = 10.0
    max_per_hour: int = 30
    # Adresses de tokens citées par n'importe quel compte : désactivé par défaut
    relay_tokens: bool = False
    cooldown_min: float = 360.0
    min_mcap_usd: float = 0.0
    min_followers: int = 1000


# Adresse d'un webhook Discord (les deux domaines existent). Le secret est dans l'adresse.
WEBHOOK_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$")


@dataclass
class Discord:
    """Vitrine sur Discord : une partie des calls de quelques callers est recopiée dans un salon."""

    enabled: bool = False
    # Callers recopiés : nom pump.fun (sans tenir compte des majuscules) ou adresse de wallet.
    # Seuls leurs calls relayés sur Telegram comptent : un caller sorti de la liste n'est plus recopié.
    callers: list[str] = field(default_factory=list)
    # Un call sur combien est recopié, par caller (3 : le 1er, le 4e, le 7e…). 1 : tous.
    every: int = 3
    # Nom affiché comme auteur des messages dans le salon (celui du webhook), 80 caractères au plus
    username: str = "Pump Radar"
    # Image de profil affichée à côté de ce nom (adresse https d'une image). Vide : celle du webhook.
    avatar_url: str = ""
    # Dernière ligne ajoutée à chaque message (texte libre, mise en forme Discord). Vide : aucune.
    footer: str = ""


# Question posée par défaut à l'agent IA. En anglais : sa réponse est publiée telle quelle dans le channel, dont les
# textes sont en anglais. Les retours à la ligne sont remplacés par des espaces (dans WhatsApp, Entrée envoie).
DEFAULT_AGENT_TEMPLATE = (
    "New Solana memecoin call: {name} (${symbol}), market cap {mcap}. CA: {mint}. "
    "Give a short analysis in English, 5 lines max."
)
# Variables qu'on peut mettre dans [agent] template
AGENT_VARIABLES = ("name", "symbol", "mint", "mcap", "caller", "dex", "pump")


@dataclass
class Agent:
    """
    Analyse des calls par un agent IA sur WhatsApp (callsbot/agent.py) : chaque call relayé lui est posé par
    l'extension Chrome whatsapp-agent/, et sa réponse est publiée dans le channel en réponse au call.
    """

    enabled: bool = False
    # Question tapée dans WhatsApp, voir AGENT_VARIABLES ; doit contenir {mint}
    template: str = DEFAULT_AGENT_TEMPLATE
    # Un call que l'extension n'a pas pris dans ce délai (minutes) n'est plus posé : une analyse tardive ne sert plus
    max_age_min: float = 5.0
    # Questions posées à l'agent par heure, au plus (protège le compte WhatsApp et le channel d'un afflux de calls)
    max_per_hour: int = 30
    # Longueur maximale de la réponse publiée, en caractères (Telegram : 4 096 par message)
    max_chars: int = 1500


# RPC Solana public : suffit pour la lecture que fait le canal direct (une petite requête toutes les 2 s au plus)
DEFAULT_RPC = "https://api.mainnet-beta.solana.com"


@dataclass
class Live:
    """
    Canal direct de pump.fun (live.py) : le site y annonce les nouveaux calls sans qu'on les demande. Quand il est
    rapide, le bot relève le flux à l'instant où un caller suivi a peut-être fait un call, au lieu d'attendre son
    tour ; quand il est lent ou muet (c'est pump.fun qui décide), le bot relève à intervalle fixe, comme sans lui.
    """

    enabled: bool = False
    # Canal rapide : relevé de fond du flux toutes les idle_s secondes, pour rattraper un call que le canal
    # aurait manqué. Plus c'est long, plus le relevé est libre de partir à l'instant d'un call (une requête
    # retient la suivante 7,5 s), mais plus un call manqué attend.
    idle_s: float = 20.0
    # Adresse du RPC Solana qui dit quels callers suivis détiennent un token. Lecture seule, aucune clé de wallet.
    # Une adresse avec clé d'accès (Helius, QuickNode…) est un secret : la mettre dans .env (SOLANA_RPC_URL).
    rpc_url: str = DEFAULT_RPC


@dataclass
class Config:
    accounts: list[Account] = field(default_factory=list)  # toujours suivis, quelle que soit leur réussite
    selection: Selection = field(default_factory=Selection)
    alerts: Alerts = field(default_factory=Alerts)
    extension: Extension = field(default_factory=Extension)
    discord: Discord = field(default_factory=Discord)
    live: Live = field(default_factory=Live)
    agent: Agent = field(default_factory=Agent)
    interval_s: float = 7.5
    # Temps maximal accordé à la fiche du token (Jupiter / DexScreener) avant d'envoyer le call :
    # passé ce délai le call part sans la fiche, plutôt que d'attendre. En temps normal elle répond en 0,1 s.
    lookup_timeout_s: float = 2.0
    max_age_min: float = 30.0
    min_position_usd: float = 0.0
    # Ne relayer que les calls dont le token a déjà quitté la bonding curve de pump.fun (migré) au moment de l'envoi.
    # Stade inconnu (fiche absente ou trop lente) : pas envoyé non plus.
    only_migrated: bool = False
    link_preview: bool = False
    # Sous le nom du caller : le temps que mettent d'habitude ses calls relayés à faire x2
    x2_time: bool = True
    # Dessous : de combien ses calls relayés baissent d'habitude sous le prix du call avant leur x2
    x2_dip: bool = True
    # Dessous encore : les chances que ce call monte à x5, x10, x20 (callsbot/odds.py). Désactivé par défaut : jamais vu dans le vrai channel
    odds: bool = False
    # Poids des réglages de départ face à l'histoire du bot, en calls fictifs (voir [odds] dans config.toml)
    odds_prior_weight: float = 150.0
    # Âge minimal, en heures, d'un call relayé pour entrer dans l'étalonnage des chances (voir [odds] dans config.toml)
    odds_mature_hours: float = 24.0
    # Nombre minimal de calls propres mûrs avant le premier étalonnage, et délai entre deux étalonnages en heures (voir [odds] dans config.toml)
    odds_min_calls: int = 40
    odds_refit_hours: float = 6.0
    links: list[Link] = field(default_factory=lambda: [Link(*pair) for pair in DEFAULT_LINKS])
    telegram_token: str = ""
    telegram_chat_id: str = ""
    # Adresse du webhook Discord (.env, DISCORD_WEBHOOK_URL) : un secret, comme le token Telegram
    discord_webhook_url: str = ""
    db_path: Path = ROOT / "data" / "callers.db"
    log_path: Path = ROOT / "data" / "bot.log"

    @property
    def telegram_ready(self) -> bool:
        return bool(self.telegram_token and self.telegram_chat_id)

    @property
    def discord_ready(self) -> bool:
        """La copie vers Discord est activée et son webhook est renseigné."""
        return bool(self.discord.enabled and self.discord_webhook_url)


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


def _number(table: dict, key: str, default: float, minimum: float, section: str, maximum: float | None = None) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[{section}] {key} must be a number")
    if value < minimum:
        raise ConfigError(f"[{section}] {key} must be at least {minimum:g}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"[{section}] {key} must be at most {maximum:g}")
    return float(value)


def _flag(table: dict, key: str, default: bool, section: str) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"[{section}] {key} must be true or false")
    return value


def _accounts(raw: dict) -> list[Account]:
    accounts: list[Account] = []
    for i, item in enumerate(raw.get("accounts") or [], start=1):
        wallet = str(item.get("wallet") or "").strip()
        if not WALLET_RE.match(wallet):
            raise ConfigError(f"account #{i}: \"{wallet}\" is not a Solana wallet address")
        if any(a.wallet == wallet for a in accounts):
            raise ConfigError(f"account #{i}: wallet {wallet} is already in the list")
        name = str(item.get("name") or "").strip() or wallet[:4] + "…" + wallet[-4:]
        accounts.append(Account(name=name, wallet=wallet))
    return accounts


ANNOUNCE_MODES = ("admins", "channel", "off")


def _announce(table: dict) -> str:
    """[selection] announce. true et false, les valeurs d'avant, valent "channel" et "off"."""
    value = table.get("announce", "admins")
    if isinstance(value, bool):
        return "channel" if value else "off"
    if value not in ANNOUNCE_MODES:
        raise ConfigError('[selection] announce must be "admins", "channel" or "off"')
    return value


def _selection(table: dict) -> Selection:
    window = table.get("window", "weekly")
    if window not in WINDOWS:
        raise ConfigError(f"[selection] window must be one of {', '.join(WINDOWS)}")
    return Selection(
        enabled=_flag(table, "enabled", True, "selection"),
        top=int(_number(table, "top", 100, 1, "selection", MAX_TOP)),
        window=window,
        min_calls=int(_number(table, "min_calls", 5, 1, "selection")),
        min_x2_pct=_number(table, "min_x2_pct", 60.0, 0.0, "selection", 100.0),
        check_month=_flag(table, "check_month", True, "selection"),
        month_min_calls=int(_number(table, "month_min_calls", 10, 1, "selection")),
        month_min_x2_pct=_number(table, "month_min_x2_pct", 50.0, 0.0, "selection", 100.0),
        refresh_hours=_number(table, "refresh_hours", 6.0, 1.0, "selection"),
        announce=_announce(table),
    )


def _alerts(table: dict) -> Alerts:
    multiples = table.get("multiples", [2, 5, 10, 20])
    if not isinstance(multiples, list) or any(
        isinstance(m, bool) or not isinstance(m, (int, float)) or m <= 1 for m in multiples
    ):
        raise ConfigError("[alerts] multiples must be a list of numbers greater than 1, for example [2, 5, 10, 20]")
    # Un rapport de 1 ou moins refuserait tous les paliers : deux sources ne donnent jamais exactement le même prix
    confirm_ratio = _number(table, "confirm_ratio", 2.0, 0.0, "alerts")
    if 0 < confirm_ratio < MIN_CONFIRM_RATIO:
        raise ConfigError(
            f"[alerts] confirm_ratio must be 0 (no check) or at least {MIN_CONFIRM_RATIO:g}, for example 2"
        )
    return Alerts(
        multiples=sorted({float(m) for m in multiples}),
        track_hours=_number(table, "track_hours", 72.0, 1.0, "alerts"),
        check_s=_number(table, "check_s", 30.0, 30.0, "alerts"),
        image_from=_number(table, "image_from", 5.0, 0.0, "alerts"),
        video=_flag(table, "video", False, "alerts"),
        confirm_ratio=confirm_ratio,
    )


def _extension(table: dict) -> Extension:
    authors = table.get("authors", DEFAULT_AUTHORS)
    if not isinstance(authors, list) or any(not isinstance(a, str) or not a.strip().lstrip("@") for a in authors):
        raise ConfigError('[extension] authors must be a list of X accounts, for example ["elonmusk", "@realDonaldTrump"]')
    return Extension(
        enabled=_flag(table, "enabled", True, "extension"),
        # L'extension Chrome ne connaît que le port 8790 : le changer ici oblige à le changer chez elle
        port=int(_number(table, "port", 8790, 1024, "extension", 65535)),
        authors=sorted({a.strip().lstrip("@").lower() for a in authors}),
        replies=_flag(table, "replies", True, "extension"),
        retweets=_flag(table, "retweets", False, "extension"),
        max_age_min=_number(table, "max_age_min", 10.0, 1.0, "extension"),
        max_per_hour=int(_number(table, "max_per_hour", 30, 1, "extension")),
        relay_tokens=_flag(table, "relay_tokens", False, "extension"),
        cooldown_min=_number(table, "cooldown_min", 360.0, 0.0, "extension"),
        min_mcap_usd=_number(table, "min_mcap_usd", 0.0, 0.0, "extension"),
        min_followers=int(_number(table, "min_followers", 1000, 0, "extension")),
    )


def _discord(table: dict) -> Discord:
    callers = table.get("callers", [])
    if not isinstance(callers, list) or any(not isinstance(c, str) or not c.strip() for c in callers):
        raise ConfigError('[discord] callers must be a list of caller names, for example ["ely"]')
    enabled = _flag(table, "enabled", False, "discord")
    if enabled and not callers:
        raise ConfigError('[discord] callers is empty: give at least one caller, for example ["ely"]')
    texts = {}
    for key, default in (("username", "Pump Radar"), ("avatar_url", ""), ("footer", "")):
        value = table.get(key, default)
        if not isinstance(value, str):
            raise ConfigError(f"[discord] {key} must be text in quotes")
        texts[key] = value.strip()
    # Limites de Discord : nom de 1 à 80 caractères, sans « discord » ni « clyde » dedans (refusés)
    name = texts["username"]
    if not 1 <= len(name) <= 80 or any(word in name.lower() for word in ("discord", "clyde")):
        raise ConfigError('[discord] username must be 1 to 80 characters, without "discord" or "clyde"')
    if texts["avatar_url"] and not texts["avatar_url"].startswith("https://"):
        raise ConfigError("[discord] avatar_url must be the https address of an image, or stay empty")
    if len(texts["footer"]) > 300:
        raise ConfigError("[discord] footer must be 300 characters at most")
    return Discord(
        enabled=enabled,
        callers=[c.strip() for c in callers],
        every=int(_number(table, "every", 3, 1, "discord", 100)),
        **texts,
    )


def _agent(table: dict) -> Agent:
    template = table.get("template", DEFAULT_AGENT_TEMPLATE)
    if not isinstance(template, str) or not template.strip():
        raise ConfigError("[agent] template must be text in quotes")
    if "{mint}" not in template:
        raise ConfigError("[agent] template must contain {mint} (the token address), or the agent cannot tell which token it is")
    if len(template) > 1000:
        raise ConfigError("[agent] template must be 1000 characters at most")
    unknown = sorted(set(re.findall(r"\{(\w+)\}", template)) - set(AGENT_VARIABLES))
    if unknown:
        raise ConfigError(
            f"[agent] template: unknown variable {{{unknown[0]}}} (available: "
            + ", ".join("{" + v + "}" for v in AGENT_VARIABLES) + ")"
        )
    return Agent(
        enabled=_flag(table, "enabled", False, "agent"),
        template=template.strip(),
        max_age_min=_number(table, "max_age_min", 5.0, 1.0, "agent", 60.0),
        max_per_hour=int(_number(table, "max_per_hour", 30, 1, "agent", 120)),
        # Au-delà de 3 500, le titre, la mention et l'échappement HTML risqueraient de dépasser 4 096
        max_chars=int(_number(table, "max_chars", 1500, 100, "agent", 3500)),
    )


# Au-delà, plus de 50 calls (une page du flux) peuvent s'accumuler entre deux relevés de fond aux heures chargées
MAX_IDLE_S = 30.0


def _live(table: dict, env: dict[str, str], interval_s: float) -> Live:
    # .env passe devant config.toml : une adresse de RPC avec clé d'accès n'a pas sa place dans Git
    from_env = env.get("SOLANA_RPC_URL", "").strip()
    rpc_url = from_env or table.get("rpc_url", DEFAULT_RPC)
    where = "SOLANA_RPC_URL (.env)" if from_env else "[live] rpc_url"
    parts = urlsplit(rpc_url) if isinstance(rpc_url, str) else None
    local = parts is not None and parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts is None or not parts.hostname or parts.scheme not in ("https", "http") or (parts.scheme == "http" and not local):
        # L'adresse n'est pas répétée dans l'erreur : elle peut contenir une clé d'accès
        raise ConfigError(f"{where} must be an https:// address (http:// only for localhost)")
    return Live(
        enabled=_flag(table, "enabled", False, "live"),
        # Pas plus court que l'intervalle des requêtes : le relevé de fond ne peut pas aller plus vite que lui
        idle_s=_number(table, "idle_s", max(20.0, interval_s), interval_s, "live", MAX_IDLE_S),
        rpc_url=rpc_url.strip(),
    )


def parse_config(raw: dict, env: dict[str, str], root: Path = ROOT) -> Config:
    accounts = _accounts(raw)
    selection = _selection(raw.get("selection") or {})
    if not accounts and not selection.enabled:
        raise ConfigError(
            "nobody to follow: enable [selection] or add an [[accounts]] block in config.toml"
        )

    polling = raw.get("polling") or {}
    message = raw.get("message") or {}

    webhook = env.get("DISCORD_WEBHOOK_URL", "").strip()
    if webhook and not WEBHOOK_RE.match(webhook):
        # L'adresse n'est pas répétée dans l'erreur : elle contient le secret du webhook
        raise ConfigError(
            "DISCORD_WEBHOOK_URL (.env) is not a Discord webhook address"
            " (expected: https://discord.com/api/webhooks/…)"
        )

    links = [Link(*pair) for pair in DEFAULT_LINKS]
    if "links" in message:
        links = []
        for item in message["links"]:
            label, url = str(item.get("label") or "").strip(), str(item.get("url") or "").strip()
            if not label or not url.startswith(("https://", "http://", "tg://")):
                raise ConfigError(f"[message] invalid link: {item}")
            links.append(Link(label, url))

    interval_s = _number(polling, "interval_s", 7.5, MIN_INTERVAL_S, "polling")
    return Config(
        accounts=accounts,
        selection=selection,
        alerts=_alerts(raw.get("alerts") or {}),
        extension=_extension(raw.get("extension") or {}),
        discord=_discord(raw.get("discord") or {}),
        live=_live(raw.get("live") or {}, env, interval_s),
        agent=_agent(raw.get("agent") or {}),
        interval_s=interval_s,
        lookup_timeout_s=_number(polling, "lookup_timeout_s", 2.0, 0.5, "polling", 15.0),
        max_age_min=_number(polling, "max_age_min", 30.0, 1.0, "polling"),
        min_position_usd=_number(polling, "min_position_usd", 0.0, 0.0, "polling"),
        only_migrated=_flag(polling, "only_migrated", False, "polling"),
        link_preview=_flag(message, "link_preview", False, "message"),
        x2_time=_flag(message, "x2_time", True, "message"),
        x2_dip=_flag(message, "x2_dip", True, "message"),
        odds=_flag(message, "odds", False, "message"),
        odds_prior_weight=_number(raw.get("odds") or {}, "prior_weight", 150.0, 1.0, "odds", 100000.0),
        odds_mature_hours=_number(raw.get("odds") or {}, "mature_hours", 24.0, 1.0, "odds", 720.0),
        odds_min_calls=int(_number(raw.get("odds") or {}, "min_calls", 40, 5, "odds", 100000)),
        odds_refit_hours=_number(raw.get("odds") or {}, "refit_hours", 6.0, 1.0, "odds", 168.0),
        links=links,
        telegram_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=env.get("TELEGRAM_CHAT_ID", "").strip(),
        discord_webhook_url=webhook,
        db_path=root / "data" / "callers.db",
        log_path=root / "data" / "bot.log",
    )


def load_config(path: str | os.PathLike | None = None) -> Config:
    config_path = Path(path) if path else ROOT / "config.toml"
    if not config_path.exists():
        raise ConfigError(f"file not found: {config_path}")
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{config_path.name} unreadable: {e}") from None
    root = config_path.resolve().parent
    # Les variables d'environnement passent devant le fichier .env
    env = read_env_file(root / ".env")
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL", "SOLANA_RPC_URL"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return parse_config(raw, env, root)
