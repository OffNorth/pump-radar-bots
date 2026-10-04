"""
Mémoire du bot (SQLite) : les membres et la fin de leur accès, les commandes en attente
de paiement, les paiements reçus. C'est elle qui évite de donner deux essais à la même
personne ou de compter deux fois le même paiement, même après un redémarrage.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .solana import Payment

# État d'une commande
PENDING = "attente"
PAID = "paye"
EXPIRED = "expire"
CANCELLED = "annule"  # remplacée par une autre formule
VOID = "perime"  # son prix déduisait un dépôt d'essai qui a servi depuis : la payer ne donne plus rien

# Nature d'une commande : un abonnement, ou le dépôt qui active l'essai
PLAN = "plan"
TRIAL = "essai"

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    first_seen  REAL NOT NULL,
    trial_used  INTEGER NOT NULL DEFAULT 0,
    until       REAL NOT NULL DEFAULT 0,
    paid        INTEGER NOT NULL DEFAULT 0,
    in_chat     INTEGER NOT NULL DEFAULT 0,
    reminded_h  REAL,
    invite_link TEXT,
    credit_lamports INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS orders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    label      TEXT NOT NULL,
    days       REAL NOT NULL,
    lamports   INTEGER NOT NULL,
    created_ts REAL NOT NULL,
    expires_ts REAL NOT NULL,
    status     TEXT NOT NULL,
    signature  TEXT,
    kind       TEXT NOT NULL DEFAULT 'plan'
);
CREATE INDEX IF NOT EXISTS orders_lamports ON orders (lamports);
CREATE TABLE IF NOT EXISTS payments (
    signature TEXT PRIMARY KEY,
    lamports  INTEGER NOT NULL,
    sender    TEXT NOT NULL,
    ts        REAL NOT NULL,
    order_id  INTEGER,
    user_id   INTEGER
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

MEMBER_FIELDS = {"trial_used", "until", "paid", "in_chat", "reminded_h", "invite_link", "credit_lamports"}


@dataclass
class Member:
    user_id: int
    username: str
    name: str
    first_seen: float
    trial_used: int
    until: float
    paid: int
    in_chat: int
    reminded_h: float | None
    invite_link: str | None
    credit_lamports: int = 0  # dépôt d'essai versé, à déduire du prochain abonnement

    @property
    def shown(self) -> str:
        """Comment désigner la personne dans un message à l'administrateur."""
        return f"@{self.username}" if self.username else (self.name or str(self.user_id))


@dataclass
class Order:
    id: int
    user_id: int
    label: str
    days: float
    lamports: int
    created_ts: float
    expires_ts: float
    status: str
    signature: str | None
    kind: str = PLAN


class Store:
    def __init__(self, path: Path | str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    def _migrate(self):
        """Ajoute les colonnes apparues depuis la première version à une base déjà existante."""
        for table, column, definition in (
            ("members", "credit_lamports", "INTEGER NOT NULL DEFAULT 0"),
            ("orders", "kind", "TEXT NOT NULL DEFAULT 'plan'"),
        ):
            columns = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def close(self):
        self.db.close()

    # --- réglages internes ---

    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set(self, key: str, value: str):
        with self.db:
            self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    # --- membres ---

    def member(self, user_id: int) -> Member | None:
        row = self.db.execute("SELECT * FROM members WHERE user_id = ?", (user_id,)).fetchone()
        return Member(**row) if row else None

    def by_username(self, username: str) -> Member | None:
        row = self.db.execute(
            "SELECT * FROM members WHERE username = ? COLLATE NOCASE", (username.lstrip("@"),)
        ).fetchone()
        return Member(**row) if row else None

    def touch(self, user: dict, now: float) -> Member:
        """Crée la fiche de la personne si elle n'existe pas et met à jour son nom."""
        name = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p)
        with self.db:
            self.db.execute(
                "INSERT INTO members (user_id, username, name, first_seen) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(user_id) DO UPDATE SET username = excluded.username, name = excluded.name",
                (user["id"], user.get("username") or "", name, now),
            )
        return self.member(user["id"])

    def update(self, user_id: int, **fields):
        unknown = set(fields) - MEMBER_FIELDS
        if unknown:
            raise ValueError(f"champs inconnus : {unknown}")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        with self.db:
            self.db.execute(f"UPDATE members SET {assignments} WHERE user_id = ?", (*fields.values(), user_id))

    def present(self) -> list[Member]:
        rows = self.db.execute("SELECT * FROM members WHERE in_chat = 1").fetchall()
        return [Member(**row) for row in rows]

    def all_members(self) -> list[Member]:
        return [Member(**row) for row in self.db.execute("SELECT * FROM members ORDER BY until").fetchall()]

    # --- commandes ---

    def pending_order(self, user_id: int) -> Order | None:
        row = self.db.execute(
            "SELECT * FROM orders WHERE user_id = ? AND status = ? ORDER BY id DESC", (user_id, PENDING)
        ).fetchone()
        return Order(**row) if row else None

    def unpaid_amounts(self, since: float) -> set[int]:
        """Montants déjà donnés à quelqu'un récemment : un nouveau montant doit les éviter."""
        rows = self.db.execute(
            "SELECT lamports FROM orders WHERE status != ? AND created_ts >= ?", (PAID, since)
        ).fetchall()
        return {row["lamports"] for row in rows}

    def create_order(
        self, user_id: int, label: str, days: float, lamports: int, now: float, expires_ts: float, kind: str = PLAN
    ) -> Order:
        with self.db:
            self.db.execute(
                "UPDATE orders SET status = ? WHERE user_id = ? AND status = ?", (CANCELLED, user_id, PENDING)
            )
            cursor = self.db.execute(
                "INSERT INTO orders (user_id, label, days, lamports, created_ts, expires_ts, status, kind)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, label, days, lamports, now, expires_ts, PENDING, kind),
            )
        return Order(**self.db.execute("SELECT * FROM orders WHERE id = ?", (cursor.lastrowid,)).fetchone())

    def extend_order(self, order_id: int, expires_ts: float):
        with self.db:
            self.db.execute("UPDATE orders SET expires_ts = ? WHERE id = ?", (expires_ts, order_id))

    def expire_orders(self, now: float):
        with self.db:
            self.db.execute(
                "UPDATE orders SET status = ? WHERE status = ? AND expires_ts <= ?", (EXPIRED, PENDING, now)
            )

    def match_order(self, lamports: int, since: float) -> Order | None:
        """
        La commande que ce montant exact désigne. Une commande expirée ou remplacée compte
        encore : celui qui paie un peu tard a quand même payé.
        """
        row = self.db.execute(
            "SELECT * FROM orders WHERE lamports = ? AND status NOT IN (?, ?) AND created_ts >= ?"
            " ORDER BY status = ? DESC, id DESC",
            (lamports, PAID, VOID, since, PENDING),
        ).fetchone()
        return Order(**row) if row else None

    # --- paiements ---

    def has_payment(self, signature: str) -> bool:
        return self.db.execute("SELECT 1 FROM payments WHERE signature = ?", (signature,)).fetchone() is not None

    def sender_has_trial(self, sender: str) -> bool:
        """Ce wallet a-t-il déjà payé le dépôt d'un essai ? Un wallet = un essai."""
        return self.db.execute(
            "SELECT 1 FROM payments p JOIN orders o ON o.id = p.order_id WHERE p.sender = ? AND o.kind = ?",
            (sender, TRIAL),
        ).fetchone() is not None

    def record_payment(
        self, payment: Payment, now: float, order: Order | None = None, until: float = 0.0, credit: int = 0
    ):
        """
        Note le paiement et, s'il règle une commande, prolonge l'accès : tout ou rien.
        Dépôt d'essai : l'essai démarre et `credit` est gardé pour le premier abonnement.
        Abonnement : l'accès est prolongé et le crédit de dépôt, consommé. Les autres commandes
        du membre, dont le prix déduisait ce même dépôt, sont périmées : il n'est déduit qu'une fois.
        """
        with self.db:
            self.db.execute(
                "INSERT INTO payments (signature, lamports, sender, ts, order_id, user_id) VALUES (?, ?, ?, ?, ?, ?)",
                (payment.signature, payment.lamports, payment.sender, now,
                 order.id if order else None, order.user_id if order else None),
            )
            if order:
                self.db.execute(
                    "UPDATE orders SET status = ?, signature = ? WHERE id = ?", (PAID, payment.signature, order.id)
                )
                if order.kind == TRIAL:
                    self.db.execute(
                        "UPDATE members SET until = ?, trial_used = 1, credit_lamports = credit_lamports + ?,"
                        " reminded_h = NULL WHERE user_id = ?",
                        (until, credit, order.user_id),
                    )
                else:
                    used = self.db.execute(
                        "SELECT credit_lamports FROM members WHERE user_id = ?", (order.user_id,)
                    ).fetchone()
                    if used and used["credit_lamports"]:
                        self.db.execute(
                            "UPDATE orders SET status = ? WHERE user_id = ? AND kind = ? AND status != ? AND id != ?",
                            (VOID, order.user_id, PLAN, PAID, order.id),
                        )
                    self.db.execute(
                        "UPDATE members SET until = ?, paid = 1, trial_used = 1, credit_lamports = 0,"
                        " reminded_h = NULL WHERE user_id = ?",
                        (until, order.user_id),
                    )

    def revenue(self) -> tuple[int, int]:
        """Nombre de paiements attribués à une commande et leur total en lamports."""
        row = self.db.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(lamports), 0) AS total FROM payments WHERE order_id IS NOT NULL"
        ).fetchone()
        return row["n"], row["total"]
