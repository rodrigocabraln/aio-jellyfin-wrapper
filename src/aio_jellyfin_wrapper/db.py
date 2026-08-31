from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .ids import stable_id


class Database:
    def __init__(self, data_dir: Path, username: str):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.path = data_dir / "wrapper.sqlite3"
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init(username)

    def _init(self, username: str) -> None:
        with self._lock, self.conn:
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS identity (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tokens (
                    hash TEXT PRIMARY KEY, created REAL NOT NULL, device_id TEXT, device_name TEXT
                );
                CREATE TABLE IF NOT EXISTS item_refs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, upstream_id TEXT NOT NULL,
                    series_upstream_id TEXT, season_number INTEGER
                );
                CREATE TABLE IF NOT EXISTS user_state (
                    item_id TEXT PRIMARY KEY, played INTEGER NOT NULL DEFAULT 0,
                    favorite INTEGER NOT NULL DEFAULT 0, position_ticks INTEGER NOT NULL DEFAULT 0,
                    play_count INTEGER NOT NULL DEFAULT 0, last_played TEXT
                );
            """)
            if not self.conn.execute("SELECT 1 FROM identity WHERE key='server_id'").fetchone():
                self.conn.executemany("INSERT INTO identity(key,value) VALUES (?,?)", [
                    ("server_id", uuid.uuid4().hex), ("user_id", stable_id("user", username)),
                ])

    def identity(self, key: str) -> str:
        row = self.conn.execute("SELECT value FROM identity WHERE key=?", (key,)).fetchone()
        if row is None:
            raise KeyError(f"Identity value {key!r} is missing from the database")
        return row[0]

    @staticmethod
    def token_hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def issue_token(self, device_id: str | None = None, device_name: str | None = None) -> str:
        # Jellyfin clients commonly model AccessToken as a 32-character hex ID.
        token = secrets.token_hex(16)
        with self._lock, self.conn:
            self.conn.execute("INSERT INTO tokens VALUES (?,?,?,?)", (self.token_hash(token), time.time(), device_id, device_name))
        return token

    def valid_token(self, token: str | None) -> bool:
        if not token:
            return False
        return self.conn.execute("SELECT 1 FROM tokens WHERE hash=?", (self.token_hash(token),)).fetchone() is not None

    def revoke_token(self, token: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM tokens WHERE hash=?", (self.token_hash(token),))

    def put_item(self, item_id: str, kind: str, upstream_id: str, payload: dict) -> None:
        series_id = payload.get("series_id")
        season_number = payload.get("season", payload.get("IndexNumber"))
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO item_refs VALUES (?,?,?,?,?)",
                (item_id, kind, upstream_id, str(series_id) if series_id is not None else None, int(season_number) if season_number is not None else None),
            )

    def get_item(self, item_id: str) -> dict | None:
        row = self.conn.execute("SELECT kind,upstream_id,series_upstream_id,season_number FROM item_refs WHERE id=?", (item_id,)).fetchone()
        if not row:
            return None
        return {
            "id": item_id, "kind": row["kind"], "upstream_id": row["upstream_id"],
            "payload": {"series_id": row["series_upstream_id"], "season": row["season_number"]},
        }

    def find_item_by_upstream_id(self, upstream_id: str) -> dict | None:
        row = self.conn.execute("SELECT id FROM item_refs WHERE upstream_id=? ORDER BY kind LIMIT 1", (upstream_id,)).fetchone()
        return self.get_item(row["id"]) if row else None

    @staticmethod
    def _state_from_row(row: sqlite3.Row | None) -> dict:
        if not row:
            return {"Played": False, "IsFavorite": False, "PlaybackPositionTicks": 0, "PlayCount": 0}
        return {
            "Played": bool(row["played"]), "IsFavorite": bool(row["favorite"]),
            "PlaybackPositionTicks": row["position_ticks"], "PlayCount": row["play_count"],
            "LastPlayedDate": row["last_played"],
        }

    def state(self, item_id: str) -> dict:
        with self._lock:
            row = self.conn.execute("SELECT * FROM user_state WHERE item_id=?", (item_id,)).fetchone()
            return self._state_from_row(row)

    def update_state(self, item_id: str, *, played: bool | None = None, favorite: bool | None = None, position_ticks: int | None = None, stopped: bool = False) -> dict:
        with self._lock:
            row = self.conn.execute("SELECT * FROM user_state WHERE item_id=?", (item_id,)).fetchone()
            old = self._state_from_row(row)
            played_value = old["Played"] if played is None else played
            favorite_value = old["IsFavorite"] if favorite is None else favorite
            position = old["PlaybackPositionTicks"] if position_ticks is None else max(0, int(position_ticks))
            count = old["PlayCount"] + (1 if played is True and not old["Played"] else 0)
            last = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()) if stopped or played else old.get("LastPlayedDate")
            values = (int(played_value), int(favorite_value), position, count, last)
            previous = (
                int(old["Played"]), int(old["IsFavorite"]), old["PlaybackPositionTicks"],
                old["PlayCount"], old.get("LastPlayedDate"),
            )
            if row is not None and values == previous:
                return old
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO user_state(item_id,played,favorite,position_ticks,play_count,last_played)
                    VALUES (?,?,?,?,?,?)
                    ON CONFLICT(item_id) DO UPDATE SET
                        played=excluded.played,
                        favorite=excluded.favorite,
                        position_ticks=excluded.position_ticks,
                        play_count=excluded.play_count,
                        last_played=excluded.last_played
                    """,
                    (item_id, *values),
                )
            return {
                "Played": bool(played_value), "IsFavorite": bool(favorite_value),
                "PlaybackPositionTicks": position, "PlayCount": count, "LastPlayedDate": last,
            }

    def resumable_ids(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT item_id FROM user_state WHERE position_ticks>0 AND played=0 ORDER BY last_played DESC")]

    def favorite_ids(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT item_id FROM user_state WHERE favorite=1 ORDER BY last_played DESC")]

    def close(self) -> None:
        self.conn.close()
