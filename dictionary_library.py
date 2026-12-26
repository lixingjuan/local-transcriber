"""Read-only dictionary libraries and reproducible ECDICT conversion."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from word_utils import word_key


SCHEMA_VERSION = "2"
ECDICT_FIELDS = (
    "word", "phonetic", "definition", "translation", "pos", "collins", "oxford",
    "tag", "bnc", "frq", "exchange", "detail", "audio",
)


@dataclass(frozen=True)
class DictionaryLibraryEntry:
    word: str
    phonetic: str
    definition: str
    translation: str
    pos: str
    collins: int | None
    oxford: int | None
    tag: str
    bnc: int | None
    frq: int | None
    exchange: str
    detail: str
    audio: str


def exchange_items(exchange: str):
    for item in exchange.split("/"):
        code, separator, form = item.partition(":")
        if not separator:
            code, form = "", item
        if form.strip():
            yield code.strip(), form.strip()


def _create_schema(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE chapters (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source_order INTEGER NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE entries (
            id INTEGER PRIMARY KEY,
            word TEXT NOT NULL,
            lookup TEXT NOT NULL,
            phonetic TEXT NOT NULL,
            definition TEXT NOT NULL,
            translation TEXT NOT NULL,
            pos TEXT NOT NULL,
            collins INTEGER,
            oxford INTEGER,
            tag TEXT NOT NULL,
            bnc INTEGER,
            frq INTEGER,
            exchange TEXT NOT NULL,
            detail TEXT NOT NULL,
            audio TEXT NOT NULL,
            chapter_id TEXT,
            source_order INTEGER NOT NULL
        );
    """)


def _finish_library(db: sqlite3.Connection, metadata: dict[str, str]) -> None:
    db.executescript("""
        CREATE INDEX entries_lookup ON entries(lookup, word COLLATE NOCASE);
        CREATE INDEX entries_frequency ON entries(frq, bnc);
        CREATE INDEX entries_chapter ON entries(chapter_id, source_order);
        ANALYZE;
    """)
    db.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
    db.commit()


def _integer(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError as error:
        raise ValueError(f"ECDICT 数字字段包含无效值：{value!r}") from error


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def convert_ecdict_csv(
    source: Path, destination: Path, *, title: str = "ECDICT 基础版",
) -> dict[str, str]:
    """Convert an upstream ECDICT CSV snapshot into an atomic read-only library."""
    source, destination = Path(source), Path(destination)
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, stage_name = tempfile.mkstemp(
        prefix=destination.name + ".", suffix=".tmp", dir=destination.parent,
    )
    os.close(handle)
    stage = Path(stage_name)
    count = 0
    try:
        with closing(sqlite3.connect(stage)) as db:
            db.execute("PRAGMA journal_mode = OFF")
            db.execute("PRAGMA synchronous = OFF")
            db.execute("PRAGMA temp_store = MEMORY")
            _create_schema(db)
            with source.open(encoding="utf-8-sig", newline="") as stream:
                rows = csv.DictReader(stream)
                if tuple(rows.fieldnames or ()) != ECDICT_FIELDS:
                    raise ValueError(
                        "ECDICT CSV 字段不符合预期："
                        f"需要 {', '.join(ECDICT_FIELDS)}"
                    )
                batch = []
                for row_number, row in enumerate(rows, 2):
                    word = (row["word"] or "").strip()
                    lookup = word_key(word)
                    if not lookup:
                        continue
                    try:
                        values = (
                            word, lookup, (row["phonetic"] or "").strip(),
                            row["definition"] or "", row["translation"] or "",
                            (row["pos"] or "").strip(), _integer(row["collins"] or ""),
                            _integer(row["oxford"] or ""), (row["tag"] or "").strip(),
                            _integer(row["bnc"] or ""), _integer(row["frq"] or ""),
                            (row["exchange"] or "").strip(), row["detail"] or "",
                            (row["audio"] or "").strip(), None, count + len(batch),
                        )
                    except ValueError as error:
                        raise ValueError(f"ECDICT CSV 第 {row_number:,} 行无效：{error}") from error
                    batch.append(values)
                    if len(batch) >= 5000:
                        db.executemany(
                            "INSERT INTO entries "
                            "(word,lookup,phonetic,definition,translation,pos,collins,oxford,tag,"
                            "bnc,frq,exchange,detail,audio,chapter_id,source_order) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            batch,
                        )
                        count += len(batch)
                        batch.clear()
                if batch:
                    db.executemany(
                        "INSERT INTO entries "
                        "(word,lookup,phonetic,definition,translation,pos,collins,oxford,tag,"
                        "bnc,frq,exchange,detail,audio,chapter_id,source_order) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        batch,
                    )
                    count += len(batch)
            if not count:
                raise ValueError("ECDICT CSV 没有可导入的词条。")
            distinct = db.execute("SELECT COUNT(DISTINCT lookup) FROM entries").fetchone()[0]
            metadata = {
                "schema_version": SCHEMA_VERSION,
                "id": "ecdict-basic",
                "title": title,
                "kind": "ecdict",
                "source_name": source.name,
                "source_sha256": _file_sha256(source),
                "entry_count": str(count),
                "distinct_word_count": str(distinct),
                "primary_capable": "1",
                "has_chapters": "0",
            }
            _finish_library(db, metadata)
        stage.replace(destination)
        return metadata
    finally:
        stage.unlink(missing_ok=True)


def convert_textbook_json(source: Path, destination: Path) -> dict[str, str]:
    """Convert the bundled textbook JSON into the shared immutable library format."""
    source, destination = Path(source), Path(destination)
    if not source.is_file():
        raise FileNotFoundError(source)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("课本 JSON 无法读取。") from error
    if not isinstance(data, dict) or not all(key in data for key in ("id", "title", "chapters", "entries")):
        raise ValueError("课本 JSON 缺少 id、title、chapters 或 entries。")
    chapters = data["chapters"]
    entries = data["entries"]
    if not isinstance(chapters, list) or not isinstance(entries, list):
        raise ValueError("课本 JSON 的 chapters 和 entries 必须是列表。")
    chapter_rows = []
    chapter_ids = set()
    for source_order, chapter in enumerate(chapters):
        if not isinstance(chapter, dict):
            raise ValueError("课本章节格式无效。")
        identifier = str(chapter.get("id", "")).strip()
        title = str(chapter.get("title", "")).strip()
        if not identifier or not title or identifier in chapter_ids:
            raise ValueError("课本章节 ID 或标题无效。")
        chapter_ids.add(identifier)
        chapter_rows.append((identifier, title, source_order))

    destination.parent.mkdir(parents=True, exist_ok=True)
    handle, stage_name = tempfile.mkstemp(
        prefix=destination.name + ".", suffix=".tmp", dir=destination.parent,
    )
    os.close(handle)
    stage = Path(stage_name)
    try:
        with closing(sqlite3.connect(stage)) as db:
            db.execute("PRAGMA journal_mode = OFF")
            db.execute("PRAGMA synchronous = OFF")
            _create_schema(db)
            db.executemany("INSERT INTO chapters VALUES (?, ?, ?)", chapter_rows)
            rows = []
            for source_order, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    raise ValueError(f"课本第 {source_order + 1:,} 个词条格式无效。")
                word = str(entry.get("term", "")).strip()
                chapter_id = str(entry.get("chapterId", "")).strip()
                if not word_key(word) or chapter_id not in chapter_ids:
                    raise ValueError(f"课本第 {source_order + 1:,} 个词条缺少单词或章节无效。")
                rows.append((
                    word, word_key(word), str(entry.get("phonetic", "")).strip(), "",
                    str(entry.get("gloss", "")), "", None, None, "", None, None,
                    "", "", "", chapter_id, source_order,
                ))
            db.executemany(
                """INSERT INTO entries
                   (word,lookup,phonetic,definition,translation,pos,collins,oxford,tag,
                    bnc,frq,exchange,detail,audio,chapter_id,source_order)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            metadata = {
                "schema_version": SCHEMA_VERSION,
                "id": str(data["id"]),
                "title": str(data["title"]),
                "kind": "textbook",
                "source_name": source.name,
                "source_sha256": _file_sha256(source),
                "entry_count": str(len(rows)),
                "distinct_word_count": str(len({word_key(row[0]) for row in rows})),
                "primary_capable": "0",
                "has_chapters": "1",
                "chapter_count": str(len(chapter_rows)),
            }
            _finish_library(db, metadata)
        stage.replace(destination)
        return metadata
    finally:
        stage.unlink(missing_ok=True)


class DictionaryLibrary:
    """Query one immutable dictionary library without copying it into user data."""

    def __init__(self, path: Path):
        self.path = Path(path)
        with self._connect() as db:
            self.metadata = dict(db.execute("SELECT key, value FROM metadata"))
        if self.metadata.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("不支持这个词库的数据格式。")
        self.id = self.metadata.get("id", self.path.stem)
        self.title = self.metadata.get("title", self.path.stem)

    def _connect(self):
        return closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True))

    def lookup(self, word: str) -> list[DictionaryLibraryEntry]:
        key = word_key(word)
        if not key:
            return []
        with self._connect() as db:
            rows = db.execute(
                """SELECT word,phonetic,definition,translation,pos,collins,oxford,tag,
                          bnc,frq,exchange,detail,audio
                   FROM entries WHERE lookup=? ORDER BY id""",
                (key,),
            ).fetchall()
        return [DictionaryLibraryEntry(*row) for row in rows]

    @property
    def has_chapters(self) -> bool:
        return self.metadata.get("has_chapters") == "1"

    def chapter_words(self) -> dict[str, list[str]]:
        if not self.has_chapters:
            return {}
        with self._connect() as db:
            chapters = {}
            for title, word in db.execute(
                """SELECT chapters.title, entries.word FROM chapters
                   JOIN entries ON entries.chapter_id = chapters.id
                   ORDER BY chapters.source_order, entries.source_order"""
            ):
                chapters.setdefault(title, []).append(word)
        return chapters

    def search(self, query: str, limit: int = 50) -> list[str]:
        key = word_key(query)
        if not key or limit <= 0:
            return []
        with self._connect() as db:
            return [word for (word,) in db.execute(
                """SELECT MIN(word) FROM entries
                   WHERE lookup >= ? AND lookup < ? GROUP BY lookup
                   ORDER BY lookup = ? DESC, lookup LIMIT ?""",
                (key, key + "\uffff", key, limit),
            )]

    def words(self, search: str, after: str, limit: int) -> list[str]:
        key, anchor = word_key(search), word_key(after)
        with self._connect() as db:
            return [word for (word,) in db.execute(
                """SELECT MIN(word) FROM entries
                   WHERE lookup > ? AND lookup >= ? AND lookup < ?
                   GROUP BY lookup ORDER BY lookup LIMIT ?""",
                (anchor, key, key + "\uffff", limit),
            )]

    def words_before(self, search: str, before: str, limit: int) -> list[str]:
        key, anchor = word_key(search), word_key(before)
        with self._connect() as db:
            rows = db.execute(
                """SELECT MIN(word), lookup FROM entries
                   WHERE lookup < ? AND lookup >= ? AND lookup < ?
                   GROUP BY lookup ORDER BY lookup DESC LIMIT ?""",
                (anchor, key, key + "\uffff", limit),
            ).fetchall()
        return [word for word, _lookup in reversed(rows)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="将 ECDICT CSV 转为声迹本地词库")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--title", default="ECDICT 基础版")
    parser.add_argument("--format", choices=("ecdict", "textbook"), default="ecdict")
    args = parser.parse_args(argv)
    metadata = (
        convert_textbook_json(args.source, args.destination)
        if args.format == "textbook"
        else convert_ecdict_csv(args.source, args.destination, title=args.title)
    )
    print(
        f"已生成 {args.destination}：{int(metadata['entry_count']):,} 条记录，"
        f"{int(metadata['distinct_word_count']):,} 个不同词条"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
