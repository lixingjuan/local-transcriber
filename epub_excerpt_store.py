"""Local collections of excerpts from EPUB books."""

import sqlite3
from contextlib import closing
from dataclasses import astuple, dataclass
from pathlib import Path


@dataclass(frozen=True)
class EPUBExcerpt:
    start_block: int
    start_offset: int
    end_block: int
    end_offset: int
    text: str
    chapter: str


class EPUBExcerptStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(self.path)
        try:
            database.execute("""
                CREATE TABLE IF NOT EXISTS epub_excerpts (
                    book TEXT NOT NULL,
                    start_block INTEGER NOT NULL,
                    start_offset INTEGER NOT NULL,
                    end_block INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    PRIMARY KEY (book, start_block, start_offset, end_block, end_offset)
                )
            """)
        except sqlite3.Error:
            database.close()
            raise
        return database

    def list(self, book: str) -> list[EPUBExcerpt]:
        if not self.path.exists():
            return []
        with closing(self._connect()) as database:
            rows = database.execute("""
                SELECT start_block, start_offset, end_block, end_offset, text, chapter
                FROM epub_excerpts WHERE book = ?
                ORDER BY start_block, start_offset, end_block, end_offset
            """, (book,))
            return [EPUBExcerpt(*row) for row in rows]

    def save(self, book: str, excerpt: EPUBExcerpt) -> None:
        with closing(self._connect()) as database, database:
            database.execute(
                "INSERT INTO epub_excerpts VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (book, *astuple(excerpt)),
            )

    def remove(self, book: str, excerpt: EPUBExcerpt) -> None:
        with closing(self._connect()) as database, database:
            database.execute("""
                DELETE FROM epub_excerpts
                WHERE book = ? AND start_block = ? AND start_offset = ? AND end_block = ? AND end_offset = ?
            """, (book, excerpt.start_block, excerpt.start_offset, excerpt.end_block, excerpt.end_offset))
