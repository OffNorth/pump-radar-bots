"""
Lecture, EN LECTURE SEULE, de la mémoire du bot des calls (pumpfun-calls-bot/data/callers.db).

Sert aux commandes d'administration /callers, /stats et /etat : combien de callers sont suivis, combien de
calls ont été relayés, le bot des calls est-il en marche. Ce module n'écrit jamais dans cette base et n'importe
rien du bot des calls : les deux bots restent indépendants, seule la structure de la base les relie.

Les noms de tables et de colonnes lus ici sont ceux de pumpfun-calls-bot/callsbot/store.py (tables callers, calls,
meta). Si cette structure change, une erreur claire est renvoyée (CallsDbError) au lieu d'un plantage.
"""

from __future__ import annotations

import sqlite3
import tomllib
from dataclasses import dataclass
from pathlib import Path

DAY_S = 86400.0
# Statut d'un call relayé dans le channel (SENT dans callsbot/store.py)
SENT = "envoye"
# Un call est suivi 72 h par le bot des calls ([alerts] track_hours) : le taux de x2 n'est calculé que sur des
# calls dont le suivi est terminé, sinon il serait sous-estimé (les plus récents ont encore le temps de monter)
TRACK_S = 72 * 3600.0
# Taux de x2 : en dessous de ce nombre de calls, le pourcentage ne veut rien dire
MIN_CALLS_FOR_RATE = 10
# Valeurs du bot des calls quand son config.toml est illisible (ce sont les défauts de son code)
DEFAULT_MIN_X2_PCT = 60.0
DEFAULT_REFRESH_HOURS = 6.0
# Le fil de pump.fun reçoit des calls en continu : un dernier call vu plus vieux que ça = bot des calls arrêté ou bloqué
FEED_STALE_S = 300.0


class CallsDbError(Exception):
    """La mémoire du bot des calls est introuvable ou n'a pas le format attendu. Le message est lisible tel quel."""


@dataclass(frozen=True)
class CallsSettings:
    min_x2_pct: float  # seuil de x2 en dessous duquel le bot des calls NE RELAIE PLUS un caller
    refresh_hours: float  # délai entre deux sélections


@dataclass(frozen=True)
class FollowedCaller:
    name: str
    rank: int
    calls: int | None
    x2_pct: float | None


@dataclass(frozen=True)
class CallersOverview:
    followed: list[FollowedCaller]  # les callers dont le bot des calls relaie VRAIMENT les calls, les meilleurs d'abord
    below_threshold: int  # retenus à une ancienne sélection mais sous le seuil actuel : plus relayés, retirés à la prochaine
    judged: int  # callers jugés à la dernière sélection (retenus ou non)
    selection_ts: float | None  # fin de la dernière sélection complète


@dataclass(frozen=True)
class Activity:
    relayed_24h: int
    relayed_7d: int
    rate_calls: int  # calls relayés il y a 3 à 7 jours, suivi terminé
    rate_x2: int  # dont montés à x2 ou plus
    rate_x5: int  # dont montés à x5 ou plus


@dataclass(frozen=True)
class Health:
    feed_ts: float | None  # dernier call vu sur pump.fun par le bot des calls
    last_relayed_ts: float | None  # dernier call relayé dans le channel
    selection_ts: float | None
    followed: int

# Fichier de demande de scan manuel des callers, posé à côté de la base du bot des calls (même nom que SCAN_REQUEST
# dans pumpfun-calls-bot/callsbot/bot.py). C'est la SEULE chose qu'abo-bot écrit chez le bot des calls : un fichier
# à part, que le bot des calls supprime en le prenant. La base, elle, reste en lecture seule.
SCAN_REQUEST = "scan.request"
# Au-delà de cet âge (secondes), une demande encore là veut dire que le bot des calls ne l'a pas prise (arrêté ?)
SCAN_STUCK_S = 120.0


def request_scan(db_path: Path, now: float) -> float | None:
    """
    Demande au bot des calls de rescanner les callers. Renvoie None si la demande vient d'être posée, sinon l'âge en
    secondes de celle qui attend déjà. Dossier du bot des calls introuvable ou non inscriptible : CallsDbError.
    """
    path = db_path.resolve().parent / SCAN_REQUEST
    try:
        if path.exists():
            return max(0.0, now - float(path.read_text(encoding="utf-8").strip() or 0))
        path.write_text(f"{now:.0f}", encoding="utf-8")
    except (OSError, ValueError) as e:
        raise CallsDbError(
            f"Cannot leave the scan request for the calls bot ({type(e).__name__}): check the [calls_bot] db_path setting in config.toml."
        ) from None
    return None


def _open(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise CallsDbError(
            "I can't find the calls bot's memory. It has not run yet, or its folder is not "
            "next to this one ([calls_bot] db_path setting in config.toml).")
    try:
        # mode=ro : ouverture en lecture seule, impossible d'abîmer la base du bot des calls
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        raise CallsDbError(f"Cannot open the calls bot's memory ({type(e).__name__}).") from None


def _query(path: Path, work):
    """Ouvre la base, exécute work(connexion), la referme. Traduit toute erreur SQLite en CallsDbError."""
    db = _open(path)
    try:
        return work(db)
    except sqlite3.Error:
        raise CallsDbError(
            "The calls bot's memory does not have the expected format (was the calls bot updated?). "
            "See CLAUDE.md, abo-bot section.") from None
    finally:
        db.close()


def _meta_float(db: sqlite3.Connection, key: str) -> float | None:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    try:
        return float(row[0]) if row and float(row[0]) > 0 else None
    except (TypeError, ValueError):
        return None


def calls_settings(db_path: Path) -> CallsSettings:
    """
    Seuil de x2 et rythme de sélection du bot des calls, lus dans SON config.toml (le dossier au-dessus de data/).
    Illisible ou absent : les valeurs par défaut de son code. Sert à ne compter que les callers réellement relayés.
    """
    config = db_path.resolve().parent.parent / "config.toml"
    try:
        selection = tomllib.loads(config.read_text(encoding="utf-8-sig")).get("selection") or {}
        min_x2 = float(selection.get("min_x2_pct", DEFAULT_MIN_X2_PCT))
        hours = float(selection.get("refresh_hours", DEFAULT_REFRESH_HOURS))
    except (OSError, ValueError, TypeError, tomllib.TOMLDecodeError):
        return CallsSettings(DEFAULT_MIN_X2_PCT, DEFAULT_REFRESH_HOURS)
    return CallsSettings(min_x2, hours if hours > 0 else DEFAULT_REFRESH_HOURS)


def _relayed(rows, min_x2_pct: float):
    """Sépare les callers retenus en deux : relayés (au moins le seuil) et sous le seuil actuel. Même règle que le bot des calls."""
    relayed = [r for r in rows if r[3] is None or r[3] >= min_x2_pct]
    return relayed, len(rows) - len(relayed)


def callers_overview(path: Path, min_x2_pct: float = 0.0) -> CallersOverview:
    """
    min_x2_pct : le seuil du bot des calls. Le bot ne relaie QUE les callers retenus au-dessus de ce seuil, même si la base
    garde encore « retenu » pour d'anciens callers (jugés avec un seuil plus bas) jusqu'à la prochaine sélection.
    """
    def work(db):
        rows = db.execute(
            "SELECT name, rank, calls, x2_pct FROM callers WHERE good = 1 ORDER BY x2_pct DESC, calls DESC, rank"
        ).fetchall()
        judged = db.execute("SELECT COUNT(*) FROM callers").fetchone()[0]
        relayed, below = _relayed(rows, min_x2_pct)
        return CallersOverview(
            followed=[FollowedCaller(str(n), int(r or 0), c, p) for n, r, c, p in relayed],
            below_threshold=below,
            judged=int(judged),
            selection_ts=_meta_float(db, "selection_ts"),
        )

    return _query(path, work)


def activity(path: Path, now: float) -> Activity:
    def work(db):
        def count(since: float, until: float, extra: str = "") -> int:
            return db.execute(
                f"SELECT COUNT(*) FROM calls WHERE status = ? AND created_ts >= ? AND created_ts < ? {extra}",
                (SENT, since, until),
            ).fetchone()[0]

        # Taux de x2 : calls relayés il y a 3 à 7 jours (suivi de 72 h terminé), palier annoncé = plus haut multiple relevé
        old, new = now - 7 * DAY_S, now - TRACK_S
        return Activity(
            relayed_24h=count(now - DAY_S, now + 3600),
            relayed_7d=count(old, now + 3600),
            rate_calls=count(old, new),
            rate_x2=count(old, new, "AND milestone >= 2"),
            rate_x5=count(old, new, "AND milestone >= 5"),
        )

    return _query(path, work)


def health(path: Path, min_x2_pct: float = 0.0) -> Health:
    def work(db):
        last = db.execute("SELECT MAX(created_ts) FROM calls WHERE status = ?", (SENT,)).fetchone()[0]
        followed = len(_relayed(db.execute("SELECT 0, 0, 0, x2_pct FROM callers WHERE good = 1").fetchall(), min_x2_pct)[0])
        return Health(
            feed_ts=_meta_float(db, "feed_head"),
            last_relayed_ts=float(last) if last else None,
            selection_ts=_meta_float(db, "selection_ts"),
            followed=followed,
        )

    return _query(path, work)
