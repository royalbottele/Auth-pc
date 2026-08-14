import os
import sqlite3
from datetime import datetime
from typing import Optional, List
from dataclasses import dataclass


@dataclass
class Key:
    key_value: str
    hwid: Optional[str]
    banned: bool
    expires_at: Optional[datetime]
    label: str
    created_at: datetime
    created_by: Optional[int]
    product: str


@dataclass
class Reseller:
    telegram_id: int
    username: str
    balance: float
    created_at: datetime


@dataclass
class Admin:
    telegram_id: int
    username: str
    created_at: datetime


class Database:
    def __init__(self):
        self.db_path = os.environ.get("DB_PATH", "keybot.db")

    def get_conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init(self, seed_admin_ids: List[int] = None):
        with self.get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS keys (
                    key_value TEXT PRIMARY KEY,
                    hwid TEXT,
                    banned INTEGER DEFAULT 0,
                    expires_at TEXT,
                    label TEXT DEFAULT '',
                    created_at TEXT DEFAULT (datetime('now')),
                    created_by INTEGER,
                    product TEXT DEFAULT 'Union Regedit'
                )
            """)
            # Add product column if upgrading from old DB
            try:
                conn.execute("ALTER TABLE keys ADD COLUMN product TEXT DEFAULT 'Union Regedit'")
            except Exception:
                pass
            conn.execute("""
                CREATE TABLE IF NOT EXISTS resellers (
                    telegram_id INTEGER PRIMARY KEY,
                    username TEXT DEFAULT '',
                    balance REAL DEFAULT 0.0,
                    created_at TEXT DEFAULT (datetime('now'))
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS admins (
                    telegram_id INTEGER PRIMARY KEY,
                    username TEXT DEFAULT '',
                    created_at TEXT DEFAULT (datetime('now'))
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT DEFAULT ''
                )
            """)
            conn.commit()
        if seed_admin_ids:
            for tid in seed_admin_ids:
                self.add_admin(tid)

    def _parse_dt(self, val) -> Optional[datetime]:
        if not val:
            return None
        for fmt in ["%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"]:
            try:
                return datetime.strptime(val, fmt)
            except ValueError:
                pass
        return None

    def _row_to_key(self, row) -> Optional["Key"]:
        if row is None:
            return None
        return Key(
            key_value=row["key_value"],
            hwid=row["hwid"],
            banned=bool(row["banned"]),
            expires_at=self._parse_dt(row["expires_at"]),
            label=row["label"] or "",
            created_at=self._parse_dt(row["created_at"]) or datetime.utcnow(),
            created_by=row["created_by"],
            product=row["product"] if "product" in row.keys() else "Union Regedit",
        )

    def _row_to_reseller(self, row) -> Optional[Reseller]:
        if row is None:
            return None
        return Reseller(
            telegram_id=row["telegram_id"],
            username=row["username"] or "",
            balance=float(row["balance"] or 0.0),
            created_at=self._parse_dt(row["created_at"]) or datetime.utcnow(),
        )

    def _row_to_admin(self, row) -> Optional[Admin]:
        if row is None:
            return None
        return Admin(
            telegram_id=row["telegram_id"],
            username=row["username"] or "",
            created_at=self._parse_dt(row["created_at"]) or datetime.utcnow(),
        )

    def create_key(self, key_value: str, expires_at: Optional[datetime],
                   label: str, created_by: Optional[int], product: str = "Union Regedit") -> "Key":
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO keys (key_value, expires_at, label, created_by, product) VALUES (?, ?, ?, ?, ?)",
                (key_value, str(expires_at) if expires_at else None, label, created_by, product)
            )
            conn.commit()
        return self.get_key(key_value)

    def get_key(self, key_value: str) -> Optional["Key"]:
        with self.get_conn() as conn:
            row = conn.execute("SELECT * FROM keys WHERE key_value = ?", (key_value,)).fetchone()
        return self._row_to_key(row)

    def ban_key(self, key_value: str):
        with self.get_conn() as conn:
            conn.execute("UPDATE keys SET banned = 1 WHERE key_value = ?", (key_value,))
            conn.commit()

    def unban_key(self, key_value: str):
        with self.get_conn() as conn:
            conn.execute("UPDATE keys SET banned = 0 WHERE key_value = ?", (key_value,))
            conn.commit()

    def reset_hwid(self, key_value: str):
        with self.get_conn() as conn:
            conn.execute("UPDATE keys SET hwid = NULL WHERE key_value = ?", (key_value,))
            conn.commit()

    def bind_hwid(self, key_value: str, hwid: str):
        with self.get_conn() as conn:
            conn.execute("UPDATE keys SET hwid = ? WHERE key_value = ?", (hwid, key_value))
            conn.commit()

    def delete_key(self, key_value: str):
        with self.get_conn() as conn:
            conn.execute("DELETE FROM keys WHERE key_value = ?", (key_value,))
            conn.commit()

    def list_keys_by_reseller(self, telegram_id: int, limit: int = 30) -> List["Key"]:
        with self.get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM keys WHERE created_by = ? ORDER BY created_at DESC LIMIT ?",
                (telegram_id, limit)
            ).fetchall()
        return [self._row_to_key(r) for r in rows]

    def list_all_keys(self, limit: int = 30) -> List["Key"]:
        with self.get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM keys ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_key(r) for r in rows]

    def get_stats(self) -> dict:
        with self.get_conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
            banned = conn.execute("SELECT COUNT(*) FROM keys WHERE banned = 1").fetchone()[0]
            expired = conn.execute(
                "SELECT COUNT(*) FROM keys WHERE expires_at IS NOT NULL AND expires_at < datetime('now') AND banned = 0"
            ).fetchone()[0]
            active = conn.execute(
                "SELECT COUNT(*) FROM keys WHERE banned = 0 AND (expires_at IS NULL OR expires_at > datetime('now'))"
            ).fetchone()[0]
            resellers = conn.execute("SELECT COUNT(*) FROM resellers").fetchone()[0]
            admins = conn.execute("SELECT COUNT(*) FROM admins").fetchone()[0]
        return {
            "total": total, "banned": banned, "expired": expired,
            "active": active, "resellers": resellers, "admins": admins,
        }

    def add_reseller(self, telegram_id: int, username: str = "") -> Reseller:
        with self.get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO resellers (telegram_id, username) VALUES (?, ?)",
                (telegram_id, username)
            )
            conn.commit()
        return self.get_reseller(telegram_id)

    def remove_reseller(self, telegram_id: int):
        with self.get_conn() as conn:
            conn.execute("DELETE FROM resellers WHERE telegram_id = ?", (telegram_id,))
            conn.commit()

    def get_reseller(self, telegram_id: int) -> Optional[Reseller]:
        with self.get_conn() as conn:
            row = conn.execute("SELECT * FROM resellers WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return self._row_to_reseller(row)

    def is_reseller(self, telegram_id: int) -> bool:
        return self.get_reseller(telegram_id) is not None

    def add_reseller_balance(self, telegram_id: int, amount: float) -> float:
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE resellers SET balance = balance + ? WHERE telegram_id = ?",
                (amount, telegram_id)
            )
            conn.commit()
            row = conn.execute("SELECT balance FROM resellers WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return float(row["balance"]) if row else 0.0

    def remove_reseller_balance(self, telegram_id: int, amount: float) -> float:
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE resellers SET balance = MAX(0, balance - ?) WHERE telegram_id = ?",
                (amount, telegram_id)
            )
            conn.commit()
            row = conn.execute("SELECT balance FROM resellers WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return float(row["balance"]) if row else 0.0

    def deduct_reseller_balance(self, telegram_id: int, amount: float) -> bool:
        reseller = self.get_reseller(telegram_id)
        if not reseller or reseller.balance < amount:
            return False
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE resellers SET balance = balance - ? WHERE telegram_id = ?",
                (amount, telegram_id)
            )
            conn.commit()
        return True

    def list_resellers(self) -> List[Reseller]:
        with self.get_conn() as conn:
            rows = conn.execute("SELECT * FROM resellers ORDER BY created_at DESC").fetchall()
        return [self._row_to_reseller(r) for r in rows]

    def update_reseller_username(self, telegram_id: int, username: str):
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE resellers SET username = ? WHERE telegram_id = ?",
                (username, telegram_id)
            )
            conn.commit()

    def add_admin(self, telegram_id: int, username: str = "") -> Admin:
        with self.get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO admins (telegram_id, username) VALUES (?, ?)",
                (telegram_id, username)
            )
            conn.commit()
        return self.get_admin(telegram_id)

    def remove_admin(self, telegram_id: int):
        with self.get_conn() as conn:
            conn.execute("DELETE FROM admins WHERE telegram_id = ?", (telegram_id,))
            conn.commit()

    def get_admin(self, telegram_id: int) -> Optional[Admin]:
        with self.get_conn() as conn:
            row = conn.execute("SELECT * FROM admins WHERE telegram_id = ?", (telegram_id,)).fetchone()
        return self._row_to_admin(row)

    def is_db_admin(self, telegram_id: int) -> bool:
        return self.get_admin(telegram_id) is not None

    def list_admins(self) -> List[Admin]:
        with self.get_conn() as conn:
            rows = conn.execute("SELECT * FROM admins ORDER BY created_at ASC").fetchall()
        return [self._row_to_admin(r) for r in rows]

    def update_admin_username(self, telegram_id: int, username: str):
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE admins SET username = ? WHERE telegram_id = ?",
                (username, telegram_id)
            )
            conn.commit()

    def ban_all_keys(self) -> int:
        """Ban every key in the database. Returns number of keys banned."""
        with self.get_conn() as conn:
            cur = conn.execute("UPDATE keys SET banned = 1 WHERE banned = 0")
            conn.commit()
            return cur.rowcount

    def delete_all_keys(self) -> int:
        """Delete all keys from the database. Returns number deleted."""
        with self.get_conn() as conn:
            cur = conn.execute("DELETE FROM keys")
            conn.commit()
            return cur.rowcount

    # ── Settings ──────────────────────────────────────────────────────────────

    def get_setting(self, key: str) -> Optional[str]:
        with self.get_conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str):
        with self.get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, value)
            )
            conn.commit()


db = Database()
