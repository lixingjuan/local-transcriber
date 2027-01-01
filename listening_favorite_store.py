"""Local collections of favorite subtitle excerpts, grouped by recording."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path


class ListeningFavoriteStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(self.path)
        try:
            database.execute("""
                CREATE TABLE IF NOT EXISTS listening_favorites (
                    record TEXT NOT NULL,
                    parts TEXT NOT NULL,
                    PRIMARY KEY (record, parts)
                )
            """)
        except sqlite3.Error:
            database.close()
            raise
        return database

    def list(self, record: str) -> list[list[dict]]:
        if not self.path.exists():
            return []
        with closing(self._connect()) as database:
            rows = database.execute(
                "SELECT parts FROM listening_favorites WHERE record = ? ORDER BY rowid", (record,)
            )
            return [json.loads(parts) for (parts,) in rows]

    def save(self, record: str, parts: list[dict]) -> None:
        with closing(self._connect()) as database, database:
            database.execute(
                "INSERT INTO listening_favorites VALUES (?, ?) ON CONFLICT DO NOTHING",
                (record, json.dumps(parts, ensure_ascii=False, sort_keys=True)),
            )

    def list_all(self) -> list[tuple[str, list[dict]]]:
        if not self.path.exists():
            return []
        with closing(self._connect()) as database:
            rows = database.execute("SELECT record, parts FROM listening_favorites ORDER BY rowid DESC")
            return [(record, json.loads(parts)) for record, parts in rows]

    def relocate(self, previous: str, current: str) -> None:
        if previous == current:
            return
        with closing(self._connect()) as database, database:
            database.execute("""
                UPDATE OR IGNORE listening_favorites SET record = ? WHERE record = ?
            """, (current, previous))
            database.execute("DELETE FROM listening_favorites WHERE record = ?", (previous,))

    def remove(self, record: str, parts: list[dict]) -> None:
        with closing(self._connect()) as database, database:
            database.execute(
                "DELETE FROM listening_favorites WHERE record = ? AND parts = ?",
                (record, json.dumps(parts, ensure_ascii=False, sort_keys=True)),
            )
