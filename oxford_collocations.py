"""Import the expanded Oxford collocations MDX into a local structured index."""

from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from collocation_service import CollocationHeadword, CollocationItem, ProviderResult
from mdict_reader import MdxReader
from wordnet_graph import word_key


_SENSE_LABEL = re.compile(r"</a>\s*([^<]+?)\s*</cl>", re.IGNORECASE | re.DOTALL)


def _clean(parts) -> str:
    text = " ".join("".join(parts).replace("➤", "").split())
    return re.sub(r"\s+([,.;:!?，。；：！？])", r"\1", text)


@dataclass(frozen=True)
class OxfordCollocation:
    text: str
    translation: str
    primary_headword: str
    sense_label: str
    pattern: str
    pattern_label: str
    source_record_id: str


class _OxfordEntryParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.heading = []
        self.translation = []
        self.pattern_label = []
        self.primary_headword = ""
        self.pattern = ""
        self.source_record_id = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.stack.append((tag, attributes))
        if tag == "a" and attributes.get("href", "").startswith("entry://"):
            self.primary_headword = unquote(attributes["href"].removeprefix("entry://"))
        if tag == "sl-g-blk" and attributes.get("sl", "").endswith("-custom"):
            self.pattern = attributes["sl"].removesuffix("-custom")

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        tags = [tag for tag, _ in self.stack]
        if tags and tags[-1] == "h":
            self.heading.append(data)
        if tags and tags[-1] == "chn1" and "d" in tags:
            self.translation.append(data)
        if "sl-g-head" in tags:
            self.pattern_label.append(data)
        if any(tag == "div" and attrs.get("class") == "entry-id" for tag, attrs in self.stack):
            self.source_record_id.append(data)


def parse_oxford_collocation(key: str, source: str) -> OxfordCollocation | None:
    if '-custom"' not in source:
        return None
    parser = _OxfordEntryParser()
    parser.feed(source)
    text = _clean(parser.heading) or " ".join(key.split())
    primary = " ".join(parser.primary_headword.split())
    if not text or not primary:
        return None
    label_match = _SENSE_LABEL.search(source)
    return OxfordCollocation(
        text=text,
        translation=_clean(parser.translation),
        primary_headword=primary,
        sense_label=_clean([label_match.group(1)]) if label_match else "",
        pattern=parser.pattern,
        pattern_label=_clean(parser.pattern_label),
        source_record_id=_clean(parser.source_record_id),
    )


@dataclass(frozen=True)
class OxfordImportReport:
    records: int
    collocations: int
    skipped: int
    duplicates: int
    headwords: int


def _create_schema(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE collocations (
            id INTEGER PRIMARY KEY,
            text TEXT NOT NULL,
            normalized TEXT NOT NULL,
            translation TEXT NOT NULL DEFAULT '',
            primary_headword TEXT NOT NULL,
            primary_lookup TEXT NOT NULL,
            sense_label TEXT NOT NULL DEFAULT '',
            pattern TEXT NOT NULL DEFAULT '',
            pattern_label TEXT NOT NULL DEFAULT '',
            source_record_id TEXT NOT NULL DEFAULT '',
            source_order INTEGER NOT NULL
        );
        CREATE UNIQUE INDEX collocation_identity ON collocations(
            normalized, primary_lookup, sense_label, translation, pattern
        );
        CREATE INDEX collocations_headword ON collocations(primary_lookup, source_order);
        CREATE INDEX collocations_exact ON collocations(normalized);
        CREATE VIRTUAL TABLE collocation_search USING fts5(
            text, translation, primary_headword, content='collocations', content_rowid='id',
            tokenize='unicode61'
        );
    """)


def import_oxford_mdx(source: Path, destination: Path, title: str) -> OxfordImportReport:
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    reader = MdxReader(source)
    handle, stage_name = tempfile.mkstemp(prefix=destination.name + ".", suffix=".tmp", dir=destination.parent)
    os.close(handle)
    stage = Path(stage_name)
    records = imported = skipped = duplicates = 0
    try:
        with closing(sqlite3.connect(stage)) as db, db:
            _create_schema(db)
            for source_order, (key, value) in enumerate(reader.items()):
                records += 1
                item = parse_oxford_collocation(key, value)
                if item is None:
                    skipped += 1
                    continue
                cursor = db.execute(
                    """INSERT OR IGNORE INTO collocations
                       (text, normalized, translation, primary_headword, primary_lookup,
                        sense_label, pattern, pattern_label, source_record_id, source_order)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (item.text, word_key(item.text), item.translation, item.primary_headword,
                     word_key(item.primary_headword), item.sense_label, item.pattern,
                     item.pattern_label, item.source_record_id, source_order),
                )
                if cursor.rowcount:
                    imported += 1
                else:
                    duplicates += 1
            db.execute("INSERT INTO collocation_search(collocation_search) VALUES ('rebuild')")
            headwords = db.execute("SELECT COUNT(DISTINCT primary_lookup) FROM collocations").fetchone()[0]
            metadata = {
                "kind": "collocation",
                "format": "oxford-expanded-mdx",
                "title": title.strip() or source.stem,
                "source_name": source.name,
                "record_count": str(records),
                "collocation_count": str(imported),
                "headword_count": str(headwords),
            }
            db.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
        stage.replace(destination)
    finally:
        stage.unlink(missing_ok=True)
    return OxfordImportReport(records, imported, skipped, duplicates, headwords)


class OxfordCollocationProvider:
    def __init__(self, path: Path):
        self.path = Path(path)
        with self._connect() as db:
            self.metadata = dict(db.execute("SELECT key, value FROM metadata"))
        self.title = self.metadata.get("title", self.path.stem)

    def _connect(self):
        return closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True))

    def _item(self, row) -> CollocationItem:
        text, translation, pattern, headword, source_order = row
        return CollocationItem(
            text=text, translation=translation, pattern=pattern,
            primary_headword=headword, targets=(word_key(headword),),
            source_id=self.path.name, source_title=self.title, source_titles=(self.title,),
            source_order=source_order,
        )

    def load(self, word: str, sense_id: str | None = None) -> ProviderResult:
        del sense_id
        try:
            with self._connect() as db:
                rows = db.execute(
                    """SELECT text, translation, pattern, primary_headword, source_order
                       FROM collocations WHERE primary_lookup = ? ORDER BY source_order""",
                    (word_key(word),),
                ).fetchall()
        except (OSError, sqlite3.Error):
            return ProviderResult(error=f"无法读取{self.title}。")
        return ProviderResult(tuple(self._item(row) for row in rows))

    def headwords(self) -> set[str] | None:
        try:
            with self._connect() as db:
                return {word for (word,) in db.execute("SELECT DISTINCT primary_lookup FROM collocations")}
        except (OSError, sqlite3.Error):
            return None

    def exact(self, phrase: str) -> list[CollocationItem]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT text, translation, pattern, primary_headword, source_order
                   FROM collocations WHERE normalized = ? ORDER BY source_order""",
                (word_key(phrase),),
            ).fetchall()
        return [self._item(row) for row in rows]

    def search(self, query: str, limit: int = 50) -> ProviderResult:
        term = word_key(query)
        if not term:
            return ProviderResult()
        try:
            with self._connect() as db:
                rows = db.execute(
                    """SELECT c.text, c.translation, c.pattern, c.primary_headword, c.source_order
                       FROM collocation_search s JOIN collocations c ON c.id = s.rowid
                       WHERE collocation_search MATCH ? ORDER BY rank, c.source_order LIMIT ?""",
                    ('"' + term.replace('"', '""') + '"*', limit),
                ).fetchall()
        except (OSError, sqlite3.Error):
            return ProviderResult(error=f"无法搜索{self.title}。")
        return ProviderResult(tuple(self._item(row) for row in rows))

    def search_headwords(self, query: str, limit: int = 50) -> list[CollocationHeadword]:
        key = word_key(query)
        if not key:
            return []
        prefix = key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        try:
            with self._connect() as db:
                words = [word for (word,) in db.execute(
                    r"""SELECT primary_lookup FROM collocations
                        WHERE primary_lookup LIKE ? ESCAPE '\'
                        GROUP BY primary_lookup
                        ORDER BY primary_lookup = ? DESC, primary_lookup LIMIT ?""",
                    (prefix, key, limit),
                )]
        except (OSError, sqlite3.Error):
            return []
        return [CollocationHeadword(word, self.path.name, self.title) for word in words]
