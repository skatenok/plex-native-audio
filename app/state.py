"""Small SQLite state store: TMDB cache, applied decisions, subtitle cooldowns."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class StateError(RuntimeError):
    """Raised when the SQLite state file cannot be opened."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS tmdb_cache (
    media_type TEXT NOT NULL,
    tmdb_id    TEXT NOT NULL,
    payload    TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY (media_type, tmdb_id)
);

CREATE TABLE IF NOT EXISTS decisions (
    rating_key        TEXT NOT NULL,
    part_id           TEXT NOT NULL,
    title             TEXT,
    target_lang       TEXT,
    audio_stream_id   TEXT,
    subtitle_stream_id TEXT,
    status            TEXT,
    detail            TEXT,
    updated_at        INTEGER NOT NULL,
    PRIMARY KEY (rating_key, part_id)
);

CREATE TABLE IF NOT EXISTS subtitle_attempts (
    rating_key   TEXT PRIMARY KEY,
    attempted_at INTEGER NOT NULL,
    result       TEXT
);

CREATE TABLE IF NOT EXISTS processed_items (
    rating_key  TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    status      TEXT,
    updated_at  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS excluded_items (
    rating_key TEXT PRIMARY KEY,
    title      TEXT,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS subtitle_checks (
    rating_key TEXT PRIMARY KEY,
    title      TEXT,
    result     TEXT NOT NULL,
    cues       INTEGER,
    bytes      INTEGER,
    source     TEXT,
    detail     TEXT,
    checked_at INTEGER NOT NULL
);
"""


class State:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
            self._db.row_factory = sqlite3.Row
            try:
                self._db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                # Network filesystems may not support WAL; the default journal works.
                pass
            self._db.executescript(SCHEMA)
            # Older versions stored exclusions in processed_items with a
            # settings-dependent fingerprint, so changing settings brought
            # them back. Move them to the persistent table.
            self._db.execute(
                "INSERT OR IGNORE INTO excluded_items(rating_key, title, updated_at)"
                " SELECT rating_key, NULL, updated_at FROM processed_items"
                " WHERE fingerprint LIKE '%:ignored' OR fingerprint='ignored'"
            )
            self._db.execute(
                "DELETE FROM processed_items"
                " WHERE fingerprint LIKE '%:ignored' OR fingerprint='ignored'"
            )
            check_columns = {
                row["name"]
                for row in self._db.execute("PRAGMA table_info(subtitle_checks)")
            }
            if "title" not in check_columns:
                self._db.execute("ALTER TABLE subtitle_checks ADD COLUMN title TEXT")
            self._db.commit()
        except (OSError, sqlite3.Error) as exc:
            db = getattr(self, "_db", None)
            if db is not None:
                try:
                    db.close()
                except sqlite3.Error:
                    pass
            uid = getattr(os, "getuid", lambda: "?")()
            gid = getattr(os, "getgid", lambda: "?")()
            raise StateError(
                f"Cannot open state database {self.path}: {exc}. "
                f"Process uid={uid}, gid={gid}. Make sure the parent directory is writable: "
                f"'chown -R {uid}:{gid} <host config dir>' or set PUID/PGID in .env."
            ) from exc

    # -- TMDB cache -----------------------------------------------------
    def get_tmdb(self, media_type: str, tmdb_id: str, max_age_days: int) -> dict | None:
        cutoff = int(time.time()) - max_age_days * 86400
        with self._lock:
            row = self._db.execute(
                "SELECT payload, fetched_at FROM tmdb_cache WHERE media_type=? AND tmdb_id=?",
                (media_type, str(tmdb_id)),
            ).fetchone()
        if not row or row["fetched_at"] < cutoff:
            return None
        try:
            return json.loads(row["payload"])
        except json.JSONDecodeError:
            return None

    def put_tmdb(self, media_type: str, tmdb_id: str, payload: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO tmdb_cache(media_type, tmdb_id, payload, fetched_at)"
                " VALUES (?, ?, ?, ?)",
                (media_type, str(tmdb_id), json.dumps(payload, ensure_ascii=False), int(time.time())),
            )
            self._db.commit()

    # -- Applied decisions ---------------------------------------------
    def record_decision(
        self,
        rating_key: str,
        part_id: str,
        title: str,
        target_lang: str | None,
        audio_stream_id: str | None,
        subtitle_stream_id: str | None,
        status: str,
        detail: str = "",
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO decisions(rating_key, part_id, title, target_lang,"
                " audio_stream_id, subtitle_stream_id, status, detail, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(rating_key),
                    str(part_id),
                    title,
                    target_lang,
                    None if audio_stream_id is None else str(audio_stream_id),
                    None if subtitle_stream_id is None else str(subtitle_stream_id),
                    status,
                    detail,
                    int(time.time()),
                ),
            )
            self._db.commit()

    def decisions(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM decisions ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    # -- Already processed items ---------------------------------------
    def is_processed(self, rating_key: str, fingerprint: str) -> bool:
        return self.is_processed_any(rating_key, {fingerprint})

    def is_processed_any(self, rating_key: str, fingerprints: set[str]) -> bool:
        if not fingerprints:
            return False
        placeholders = ",".join("?" for _ in fingerprints)
        params = (str(rating_key), *fingerprints)
        with self._lock:
            row = self._db.execute(
                f"SELECT fingerprint FROM processed_items"
                f" WHERE rating_key=? AND fingerprint IN ({placeholders})",
                params,
            ).fetchone()
        return row is not None

    def mark_processed(self, rating_key: str, fingerprint: str, status: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO processed_items(rating_key, fingerprint, status, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (str(rating_key), fingerprint, status, int(time.time())),
            )
            self._db.commit()

    def clear_processed(self) -> int:
        with self._lock:
            cursor = self._db.execute("DELETE FROM processed_items")
            self._db.commit()
        return cursor.rowcount

    # -- Persistent exclusions -----------------------------------------
    def is_excluded(self, rating_key: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM excluded_items WHERE rating_key=?",
                (str(rating_key),),
            ).fetchone()
        return row is not None

    def mark_excluded(self, rating_key: str, title: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO excluded_items(rating_key, title, updated_at)"
                " VALUES (?, ?, ?)",
                (str(rating_key), title, int(time.time())),
            )
            self._db.commit()

    def clear_excluded(self) -> int:
        with self._lock:
            cursor = self._db.execute("DELETE FROM excluded_items")
            self._db.commit()
        return cursor.rowcount

    def excluded_count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) AS n FROM excluded_items").fetchone()
        return int(row["n"]) if row else 0

    def excluded_items(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM excluded_items ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def remove_excluded(self, rating_key: str) -> bool:
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM excluded_items WHERE rating_key=?",
                (str(rating_key),),
            )
            self._db.commit()
        return cursor.rowcount > 0

    def set_excluded_title(self, rating_key: str, title: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE excluded_items SET title=? WHERE rating_key=?",
                (title, str(rating_key)),
            )
            self._db.commit()

    # -- Subtitle checks (forced / mislabelled forced) ------------------
    def get_subtitle_check(self, rating_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM subtitle_checks WHERE rating_key=?",
                (str(rating_key),),
            ).fetchone()
        return dict(row) if row else None

    def set_subtitle_check(
        self,
        rating_key: str,
        result: str,
        cues: int | None = None,
        size: int | None = None,
        source: str | None = None,
        detail: str = "",
        title: str | None = None,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO subtitle_checks"
                "(rating_key, title, result, cues, bytes, source, detail, checked_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(rating_key),
                    title,
                    str(result),
                    cues,
                    size,
                    source,
                    detail,
                    int(time.time()),
                ),
            )
            self._db.commit()

    def clear_subtitle_checks(self) -> int:
        with self._lock:
            rows = self._db.execute("SELECT rating_key FROM subtitle_checks").fetchall()
            keys = [row["rating_key"] for row in rows]
            cursor = self._db.execute("DELETE FROM subtitle_checks")
            if keys:
                placeholders = ",".join("?" for _ in keys)
                self._db.execute(
                    f"DELETE FROM processed_items WHERE rating_key IN ({placeholders})",
                    keys,
                )
            self._db.commit()
        return cursor.rowcount

    def subtitle_checks_count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) AS n FROM subtitle_checks").fetchone()
        return int(row["n"]) if row else 0

    def subtitle_checks(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM subtitle_checks ORDER BY checked_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def set_subtitle_check_title(self, rating_key: str, title: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE subtitle_checks SET title=? WHERE rating_key=?",
                (title, str(rating_key)),
            )
            self._db.commit()

    def remove_subtitle_check(self, rating_key: str) -> bool:
        with self._lock:
            cursor = self._db.execute(
                "DELETE FROM subtitle_checks WHERE rating_key=?",
                (str(rating_key),),
            )
            self._db.execute(
                "DELETE FROM processed_items WHERE rating_key=?",
                (str(rating_key),),
            )
            self._db.commit()
        return cursor.rowcount > 0

    # -- Subtitle download cooldown ------------------------------------
    def subtitle_allowed(self, rating_key: str, cooldown_days: int) -> bool:
        return self.subtitle_cooldown_remaining(rating_key, cooldown_days) <= 0

    def subtitle_cooldown_remaining(self, rating_key: str, cooldown_days: int) -> int:
        """Seconds until the next OpenSubtitles attempt; 0 when allowed."""
        if cooldown_days <= 0:
            return 0
        with self._lock:
            row = self._db.execute(
                "SELECT attempted_at FROM subtitle_attempts WHERE rating_key=?",
                (str(rating_key),),
            ).fetchone()
        if not row:
            return 0
        remaining = row["attempted_at"] + cooldown_days * 86400 - int(time.time())
        return max(0, remaining)

    def mark_subtitle_attempt(self, rating_key: str, result: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO subtitle_attempts(rating_key, attempted_at, result)"
                " VALUES (?, ?, ?)",
                (str(rating_key), int(time.time()), result),
            )
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()
