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
# Le fil de pump.fun reçoit des calls en continu : un dernier call vu plus vieux que ça = bot des calls arrêté ou bloqué
FEED_STALE_S = 300.0


class CallsDbError(Exception):
    """La mémoire du bot des calls est introuvable ou n'a pas le format attendu. Le message est lisible tel quel."""


@dataclass(frozen=True)
class FollowedCaller:
    name: str
    rank: int
    calls: int | None
    x2_pct: float | None


@dataclass(frozen=True)
class CallersOverview:
    followed: list[FollowedCaller]  # les callers retenus, les meilleurs d'abord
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


def _open(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise CallsDbError(
            "Je ne trouve pas la mémoire du bot des calls. Il n'a pas encore tourné, ou son dossier n'est pas "
            "à côté de celui-ci (réglage [calls_bot] db_path de config.toml).")
    try:
        # mode=ro : ouverture en lecture seule, impossible d'abîmer la base du bot des calls
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        raise CallsDbError(f"Impossible d'ouvrir la mémoire du bot des calls ({type(e).__name__}).") from None


def _query(path: Path, work):
    """Ouvre la base, exécute work(connexion), la referme. Traduit toute erreur SQLite en CallsDbError."""
    db = _open(path)
    try:
        return work(db)
    except sqlite3.Error:
        raise CallsDbError(
            "La mémoire du bot des calls n'a pas le format attendu (le bot des calls a-t-il été mis à jour ?). "
            "Voir CLAUDE.md, section sur abo-bot.") from None
    finally:
        db.close()


def _meta_float(db: sqlite3.Connection, key: str) -> float | None:
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    try:
        return float(row[0]) if row and float(row[0]) > 0 else None
    except (TypeError, ValueError):
        return None


def callers_overview(path: Path) -> CallersOverview:
    def work(db):
        rows = db.execute(
            "SELECT name, rank, calls, x2_pct FROM callers WHERE good = 1 ORDER BY x2_pct DESC, calls DESC, rank"
        ).fetchall()
        judged = db.execute("SELECT COUNT(*) FROM callers").fetchone()[0]
        return CallersOverview(
            followed=[FollowedCaller(str(n), int(r or 0), c, p) for n, r, c, p in rows],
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


def health(path: Path) -> Health:
    def work(db):
        last = db.execute("SELECT MAX(created_ts) FROM calls WHERE status = ?", (SENT,)).fetchone()[0]
        followed = db.execute("SELECT COUNT(*) FROM callers WHERE good = 1").fetchone()[0]
        return Health(
            feed_ts=_meta_float(db, "feed_head"),
            last_relayed_ts=float(last) if last else None,
            selection_ts=_meta_float(db, "selection_ts"),
            followed=int(followed),
        )

    return _query(path, work)
