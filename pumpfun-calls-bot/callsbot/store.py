"""
Mémoire du bot (SQLite) : la liste des callers et leur verdict, les calls relayés et les
multiples qu'ils ont atteints. C'est elle qui évite d'envoyer deux fois le même call ou la
même alerte, même après un redémarrage.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .pumpfun import Callout, Caller, CallerStats
from .selection import Verdict

# Ce qu'il est advenu d'un call
SENT = "envoye"
SHOWN = "affiche"  # affiché dans la console, Telegram n'étant pas configuré
TOO_OLD = "trop_vieux"  # découvert trop tard (bot arrêté entre-temps)
REJECTED = "refuse"  # Telegram refuse ce message-là (texte invalide ou trop long) : inutile de le réessayer
NOT_MIGRATED = "non_migre"  # [polling] only_migrated : token encore sur la bonding curve (ou stade inconnu) au moment du call, pas envoyé

# Changement de la liste des bons callers
ADDED = "ajoute"
REMOVED = "retire"

LEFT_RANKING = "dropped out of the pump.fun ranking"

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    callout_id   TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    caller       TEXT NOT NULL,
    wallet       TEXT NOT NULL,
    mint         TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    created_ts   REAL NOT NULL,
    seen_ts      REAL NOT NULL,
    status       TEXT NOT NULL,
    message_id   INTEGER,
    mcap_usd     REAL,
    price_usd    REAL,
    thesis       TEXT,
    milestone    REAL NOT NULL DEFAULT 0,
    max_multiple REAL,
    checked_ts   REAL,
    x2_ts        REAL,
    low_multiple REAL,
    odds_feat    TEXT,
    odds_p5      REAL,
    odds_p10     REAL,
    odds_p20     REAL
);
CREATE INDEX IF NOT EXISTS calls_created ON calls (created_ts);
CREATE TABLE IF NOT EXISTS callers (
    user_id         TEXT PRIMARY KEY,
    wallet          TEXT NOT NULL,
    name            TEXT NOT NULL,
    rank            INTEGER NOT NULL,
    paid_usd        REAL NOT NULL,
    good            INTEGER NOT NULL,
    reason          TEXT NOT NULL,
    calls           INTEGER,
    x2_pct          REAL,
    median_multiple REAL,
    checked_ts      REAL NOT NULL,
    changed_ts      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    mint       TEXT NOT NULL,
    source     TEXT NOT NULL,
    ts         REAL NOT NULL,
    status     TEXT NOT NULL,
    message_id INTEGER,
    symbol     TEXT,
    context    TEXT,
    author     TEXT
);
CREATE INDEX IF NOT EXISTS signals_mint ON signals (mint, ts);
CREATE TABLE IF NOT EXISTS tweets (
    tweet_id   TEXT PRIMARY KEY,
    author     TEXT NOT NULL,
    ts         REAL NOT NULL,
    status     TEXT NOT NULL,
    message_id INTEGER,
    text       TEXT
);
CREATE INDEX IF NOT EXISTS tweets_ts ON tweets (ts);
"""


@dataclass(frozen=True)
class CallerRow:
    user_id: str
    wallet: str
    name: str
    rank: int
    good: bool
    reason: str
    calls: int | None
    x2_pct: float | None
    median_multiple: float | None


@dataclass(frozen=True)
class TrackedCall:
    """Un call relayé dont le prix est encore suivi."""

    callout_id: str
    caller: str
    mint: str
    symbol: str
    created_ts: float
    message_id: int | None
    mcap_usd: float | None
    price_usd: float
    milestone: float  # plus haut multiple déjà annoncé (0 : aucun)


CALLER_COLUMNS = "user_id, wallet, name, rank, good, reason, calls, x2_pct, median_multiple"


def _caller_row(row) -> CallerRow:
    return CallerRow(row[0], row[1], row[2], row[3], bool(row[4]), row[5], row[6], row[7], row[8])


class Store:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)
        # Base créée avant l'ajout de x2_ts (heure du premier relevé à x2 ou plus) ou de low_multiple (plus bas
        # relevé avant ce x2) : la colonne est ajoutée. Les calls déjà là gardent low_multiple vide (« non mesuré »)
        # et ne comptent pas dans la baisse moyenne : leur début n'a pas été suivi.
        # Même chose pour les colonnes des chances de x5 / x10 / x20 (odds_*) : les critères du call (odds_feat, JSON : market cap,
        # stade, % de x2 du caller, détenteurs, liquidité) et les trois chances annoncées. Les calls relayés avant n'ont pas de critères :
        # ils ne comptent pas dans l'étalonnage (odds_history).
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(calls)")}
        for column, kind in (("x2_ts", "REAL"), ("low_multiple", "REAL"), ("odds_feat", "TEXT"),
                             ("odds_p5", "REAL"), ("odds_p10", "REAL"), ("odds_p20", "REAL")):
            if column not in columns:
                self.db.execute(f"ALTER TABLE calls ADD COLUMN {column} {kind}")
        self.db.commit()

    def close(self):
        self.db.close()

    # --- réglages internes -------------------------------------------------------------

    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))
        self.db.commit()

    # --- calls -------------------------------------------------------------------------

    def known(self, callout_ids: list[str]) -> set[str]:
        if not callout_ids:
            return set()
        marks = ",".join("?" * len(callout_ids))
        rows = self.db.execute(f"SELECT callout_id FROM calls WHERE callout_id IN ({marks})", callout_ids)
        return {row[0] for row in rows}

    def called(self, wallet: str, mint: str) -> bool:
        """
        Ce wallet a-t-il déjà un call noté sur ce token ? pump.fun n'accepte qu'un call par personne et par token
        (aucun doublon sur les 439 calls relayés au 10 octobre 2026) : un nouveau call sur ce token vient donc
        de quelqu'un d'autre.
        """
        row = self.db.execute("SELECT 1 FROM calls WHERE wallet = ? AND mint = ? LIMIT 1", (wallet, mint)).fetchone()
        return row is not None

    def record(self, callout: Callout, caller: str, status: str, now: float, message_id: int | None = None):
        # low_multiple part de 1 (le prix du call) : il ne peut que descendre ensuite (save_progress)
        self.db.execute(
            "INSERT OR REPLACE INTO calls (callout_id, user_id, caller, wallet, mint, symbol, created_ts, seen_ts,"
            " status, message_id, mcap_usd, price_usd, thesis, low_multiple) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1.0)",
            (
                callout.id, callout.user_id, caller, callout.wallet, callout.mint, callout.symbol,
                callout.created_ts, now, status, message_id, callout.mcap_usd, callout.price_usd, callout.thesis,
            ),
        )
        self.db.commit()

    def tracked_calls(self, since_ts: float, top_multiple: float) -> list[TrackedCall]:
        """Calls relayés depuis since_ts qui n'ont pas encore atteint le plus haut palier."""
        rows = self.db.execute(
            "SELECT callout_id, caller, mint, symbol, created_ts, message_id, mcap_usd, price_usd, milestone"
            " FROM calls WHERE status IN (?, ?) AND created_ts >= ? AND milestone < ? AND price_usd > 0"
            " ORDER BY created_ts",
            (SENT, SHOWN, since_ts, top_multiple),
        )
        return [TrackedCall(*row) for row in rows]

    def best_call(self) -> tuple[TrackedCall, float] | None:
        """Le call relayé qui est monté le plus haut, avec ce multiple."""
        row = self.db.execute(
            "SELECT callout_id, caller, mint, symbol, created_ts, message_id, mcap_usd, price_usd, milestone,"
            " max_multiple FROM calls WHERE status IN (?, ?) AND price_usd > 0 AND max_multiple > 0"
            " ORDER BY max_multiple DESC LIMIT 1",
            (SENT, SHOWN),
        ).fetchone()
        return (TrackedCall(*row[:9]), row[9]) if row else None

    def save_progress(self, callout_id: str, multiple: float, now: float, milestone: float | None = None):
        """
        Note le multiple relevé et, s'il vient d'être annoncé, le palier atteint. La première fois
        que le prix est relevé à x2 ou plus, l'heure est gardée (x2_ts) : elle donne le temps mis pour faire x2.

        Tant que le call n'a pas été relevé à x2, le plus bas multiple relevé est gardé aussi (low_multiple,
        0.8 = 20 % sous le prix du call) : il donne la baisse subie avant le x2. Il ne bouge plus ensuite.
        Un call dont low_multiple est vide (relayé avant que le bot ne garde ce plus bas) le reste : MIN avec
        une valeur vide donne une valeur vide dans SQLite, et c'est voulu.
        """
        self.db.execute(
            "UPDATE calls SET max_multiple = MAX(COALESCE(max_multiple, 0), ?), checked_ts = ?,"
            " milestone = MAX(milestone, ?),"
            " x2_ts = CASE WHEN x2_ts IS NULL AND ? >= 2 THEN ? ELSE x2_ts END,"
            " low_multiple = CASE WHEN x2_ts IS NULL THEN MIN(low_multiple, ?) ELSE low_multiple END"
            " WHERE callout_id = ?",
            (multiple, now, milestone or 0.0, multiple, now, multiple, callout_id),
        )
        self.db.commit()

    def x2_delays(self, user_id: str | None = None) -> list[float]:
        """
        Temps mis par les calls relayés pour faire x2, en secondes depuis leur publication.
        user_id : ceux d'un seul caller ; None : ceux de tous. Les calls restés sous x2 n'y sont pas.
        """
        query = "SELECT x2_ts - created_ts FROM calls WHERE status IN (?, ?) AND x2_ts IS NOT NULL AND x2_ts >= created_ts"
        params: tuple = (SENT, SHOWN)
        if user_id is not None:
            query, params = query + " AND user_id = ?", params + (user_id,)
        return [row[0] for row in self.db.execute(query, params)]

    def x2_dips(self, user_id: str | None = None) -> list[float]:
        """
        Baisse subie par les calls relayés avant leur x2, en % sous le prix du call (0 : jamais relevé sous
        ce prix ; 25 : relevé jusqu'à 25 % dessous). user_id : ceux d'un seul caller ; None : ceux de tous.
        Les calls restés sous x2 n'y sont pas, ni ceux dont le plus bas n'a pas été mesuré.
        """
        query = (
            "SELECT MAX(0.0, 1 - low_multiple) * 100 FROM calls"
            " WHERE status IN (?, ?) AND x2_ts IS NOT NULL AND low_multiple IS NOT NULL"
        )
        params: tuple = (SENT, SHOWN)
        if user_id is not None:
            query, params = query + " AND user_id = ?", params + (user_id,)
        return [row[0] for row in self.db.execute(query, params)]

    def save_odds(self, callout_id: str, feat_json: str, p5: float, p10: float, p20: float) -> None:
        """Garde avec le call ses critères (JSON) et les trois chances annoncées (callsbot/odds.py) : le bot s'étalonne avec, plus tard."""
        self.db.execute(
            "UPDATE calls SET odds_feat = ?, odds_p5 = ?, odds_p10 = ?, odds_p20 = ? WHERE callout_id = ?",
            (feat_json, p5, p10, p20, callout_id),
        )
        self.db.commit()

    def odds_history(self, mature_before_ts: float) -> list[tuple[str, float]]:
        """
        L'histoire propre du bot pour les chances : [(critères JSON, plus haut multiple atteint)] des calls relayés qui ont des critères,
        créés avant mature_before_ts (assez anciens pour que leur x5 / x10 / x20 ait eu le temps d'arriver : la plupart arrivent dans
        l'heure) et dont le prix a été relevé au moins une fois, du plus ancien au plus récent. UN SEUL call par token (le premier) :
        un token cité par plusieurs callers ne compte pas plusieurs fois, comme dans les chiffres de départ.
        """
        rows = self.db.execute(
            "SELECT odds_feat, COALESCE(max_multiple, 0) FROM calls c WHERE status IN (?, ?) AND odds_feat IS NOT NULL"
            " AND checked_ts IS NOT NULL AND created_ts < ?"
            " AND created_ts = (SELECT MIN(created_ts) FROM calls WHERE mint = c.mint AND odds_feat IS NOT NULL)"
            " ORDER BY created_ts",
            (SENT, SHOWN, mature_before_ts),
        )
        return [(row[0], row[1]) for row in rows]

    def count(self, status: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM calls WHERE status = ?", (status,)).fetchone()[0]

    # --- tokens repérés par l'extension Chrome -------------------------------------------

    def record_signal(
        self, mint: str, source: str, now: float, status: str, message_id: int | None, symbol: str, context: str,
        author: str = "",
    ):
        self.db.execute(
            "INSERT INTO signals (mint, source, ts, status, message_id, symbol, context, author)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (mint, source, now, status, message_id, symbol, context, author),
        )
        self.db.commit()

    def last_signal_ts(self, mint: str) -> float | None:
        """Quand ce token a été relayé pour la dernière fois à la demande de l'extension."""
        return self.db.execute("SELECT MAX(ts) FROM signals WHERE mint = ?", (mint,)).fetchone()[0]

    def count_signals(self, since_ts: float) -> int:
        return self.db.execute("SELECT COUNT(*) FROM signals WHERE ts >= ?", (since_ts,)).fetchone()[0]

    # --- messages des comptes suivis, lus par l'extension Chrome -------------------------

    def tweet_seen(self, tweet_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM tweets WHERE tweet_id = ?", (tweet_id,)).fetchone() is not None

    def record_tweet(self, tweet_id: str, author: str, now: float, status: str, message_id: int | None, text: str):
        self.db.execute(
            "INSERT OR REPLACE INTO tweets (tweet_id, author, ts, status, message_id, text) VALUES (?, ?, ?, ?, ?, ?)",
            (tweet_id, author, now, status, message_id, text),
        )
        self.db.commit()

    def count_tweets(self, since_ts: float) -> int:
        return self.db.execute("SELECT COUNT(*) FROM tweets WHERE ts >= ?", (since_ts,)).fetchone()[0]

    # --- callers -----------------------------------------------------------------------

    def caller(self, user_id: str) -> CallerRow | None:
        row = self.db.execute(f"SELECT {CALLER_COLUMNS} FROM callers WHERE user_id = ?", (user_id,)).fetchone()
        return _caller_row(row) if row else None

    def good_callers(self) -> list[CallerRow]:
        rows = self.db.execute(f"SELECT {CALLER_COLUMNS} FROM callers WHERE good = 1 ORDER BY rank")
        return [_caller_row(row) for row in rows]

    def save_verdict(self, caller: Caller, stats: CallerStats | None, verdict: Verdict, now: float) -> str | None:
        """Enregistre le verdict d'un caller. Renvoie ADDED ou REMOVED si la liste des bons callers change."""
        previous = self.caller(caller.user_id)
        was_good = bool(previous and previous.good)
        change = None
        if verdict.good and not was_good:
            change = ADDED
        elif was_good and not verdict.good:
            change = REMOVED
        changed_ts = now if change or previous is None else None
        self.db.execute(
            "INSERT INTO callers (user_id, wallet, name, rank, paid_usd, good, reason, calls, x2_pct,"
            " median_multiple, checked_ts, changed_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (user_id) DO UPDATE SET wallet = excluded.wallet, name = excluded.name,"
            " rank = excluded.rank, paid_usd = excluded.paid_usd, good = excluded.good, reason = excluded.reason,"
            " calls = excluded.calls, x2_pct = excluded.x2_pct, median_multiple = excluded.median_multiple,"
            " checked_ts = excluded.checked_ts, changed_ts = COALESCE(?, callers.changed_ts)",
            (
                caller.user_id, caller.wallet, caller.name, caller.rank, caller.paid_usd, int(verdict.good),
                verdict.reason, stats.calls if stats else None, stats.x2_pct if stats else None,
                stats.median_multiple if stats else None, now, now, changed_ts,
            ),
        )
        self.db.commit()
        return change

    def drop_missing(self, ranked_user_ids: set[str], now: float) -> list[CallerRow]:
        """Retire de la liste les bons callers qui ne figurent plus au classement. Renvoie ceux retirés."""
        dropped = [row for row in self.good_callers() if row.user_id not in ranked_user_ids]
        for row in dropped:
            self.db.execute(
                "UPDATE callers SET good = 0, reason = ?, checked_ts = ?, changed_ts = ? WHERE user_id = ?",
                (LEFT_RANKING, now, now, row.user_id),
            )
        self.db.commit()
        return dropped
