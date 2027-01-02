"""Local dictionary imports and lookups for the desktop vocabulary workspace."""

from __future__ import annotations

import csv
import gzip
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NotRequired, TypedDict
from urllib.parse import quote, unquote, urlsplit

from word_utils import word_key


DATA = Path(__file__).resolve().parent / "vocabulary_data"
AUDIO_COLLECTIONS_URL = "https://www.yojik.eu/audiocollections/audiocollections.html"
AUDIO_PACKS = {
    "eng-balm-judith": ("英音", "Judith Franck · Association Shtooka", "CC BY 3.0 US"),
    "eng-wcp-us": ("美音", "Wikimedia Commons", ""),
}
WIKTIONARY_AUDIO_DB = DATA / "local" / "pronunciation" / "wiktionary.sqlite3"


class FavoriteSource(TypedDict):
    kind: str
    title: NotRequired[str]
    path: NotRequired[str]
    url: NotRequired[str]
    chapter: NotRequired[str]
    sentence: NotRequired[str]
    timestamp_ms: NotRequired[int]


class Textbook:
    """Read-only bundled book. Lists preserve each occurrence in source order."""

    def __init__(self, path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        self.id = data["id"]
        self.title = data["title"]
        titles = {chapter["id"]: chapter["title"] for chapter in data.get("chapters", [])}
        self.by_chapter = {title: [] for title in titles.values()}
        self.by_word = {}
        for entry in data["entries"]:
            chapter = titles[entry["chapterId"]] if "chapterId" in entry else ""
            self.by_chapter.setdefault(chapter, []).append(entry)
            self.by_word.setdefault(entry["term"].casefold(), []).append(entry)


def curated_recordings():
    with (DATA / "recordings.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


# Broad UK and US transcriptions for the bundled practice words.
SAMPLE_IPA = {
    "air": ("/eə/", "/er/"),
    "airborne": ("/ˈeəbɔːn/", "/ˈerbɔːrn/"),
    "airway": ("/ˈeəweɪ/", "/ˈerweɪ/"),
    "blaze": ("/bleɪz/", "/bleɪz/"),
    "ember": ("/ˈembə/", "/ˈembɚ/"),
    "flame": ("/fleɪm/", "/fleɪm/"),
}


def sound_accent(tags):
    if {"UK", "British", "Received-Pronunciation", "Southern-England"}.intersection(tags):
        return "英音"
    if {"US", "General-American"}.intersection(tags):
        return "美音"
    return "真人"


def _recordings(sounds):
    for sound in sounds:
        filename = sound.get("audio", "").strip()
        if not filename:
            continue
        url = sound.get("ogg_url") or sound.get("mp3_url") or ""
        address = urlsplit(url)
        if address.scheme != "https" or address.netloc != "upload.wikimedia.org":
            continue
        tags = sound.get("tags", [])
        accent = sound_accent(tags)
        note = " · ".join(filter(None, (sound.get("ipa"), sound.get("note"), ", ".join(tags))))
        yield url, filename, accent, note


def _entries(path: Path):
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            fields = set(rows.fieldnames or ())
            if "word" not in fields or not {"definition", "translation", "meaning"} & fields:
                raise ValueError("CSV 需要 word 列，以及 definition、translation 或 meaning 列。")
            for row in rows:
                word = (row["word"] or "").strip()
                translation = (row.get("translation") or "").strip() or (row.get("meaning") or "")
                meaning = "\n\n".join(filter(None, (
                    translation.replace(r"\n", "\n").strip(),
                    (row.get("definition") or "").replace(r"\n", "\n").strip(),
                )))
                if word and meaning:
                    chapter = (row.get("chapter") or "").strip()
                    if not chapter and {"title", "sort"} <= fields:
                        chapter = (row.get("title") or "").strip()
                    yield (
                        word, (row.get("phonetic") or "").strip(), meaning, (),
                        (row.get("phonetic_uk"), row.get("phonetic_us")), chapter,
                    )
        return

    opener = gzip.open if path.suffix.lower() == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("JSONL 每行应为一个 Wiktionary 词条。")
            word = (row.get("word") or "").strip()
            if not word or row.get("lang_code") != "en":
                continue
            glosses = list(dict.fromkeys(
                gloss for sense in row.get("senses", []) for gloss in sense.get("glosses", []) if gloss
            ))
            sounds = row.get("sounds") or []
            phonetics = dict.fromkeys(sound["ipa"] for sound in sounds if sound.get("ipa"))
            if glosses or sounds:
                meaning = "\n".join(filter(None, (row.get("pos"), *glosses))) if glosses else ""
                regional = tuple(next((s["ipa"] for s in sounds if s.get("ipa")
                                       and sound_accent(s.get("tags", [])) == accent), "")
                                 for accent in ("英音", "美音"))
                yield word, "   ".join(phonetics), meaning, _recordings(sounds), regional, ""


class VocabularyStore:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS dictionaries (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS regional_ipa (
                    dictionary_id INTEGER, word TEXT, accent TEXT, ipa TEXT,
                    PRIMARY KEY (dictionary_id, word, accent, ipa)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS entries (
                    dictionary_id INTEGER NOT NULL, word TEXT NOT NULL,
                    phonetic TEXT NOT NULL, meaning TEXT NOT NULL,
                    chapter TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS entries_by_word ON entries(dictionary_id, word);
                CREATE TABLE IF NOT EXISTS recordings (
                    dictionary_id INTEGER NOT NULL, word TEXT NOT NULL,
                    url TEXT NOT NULL, filename TEXT NOT NULL,
                    accent TEXT NOT NULL, note TEXT NOT NULL,
                    PRIMARY KEY (word, dictionary_id, url, note)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS favorite_words (
                    word_key TEXT PRIMARY KEY,
                    word TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    source TEXT
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS browser_favorites (
                    id TEXT PRIMARY KEY,
                    word_key TEXT NOT NULL UNIQUE,
                    added_ms INTEGER NOT NULL,
                    sync_target TEXT
                ) WITHOUT ROWID;
                CREATE TRIGGER IF NOT EXISTS remove_browser_favorite
                    AFTER DELETE ON favorite_words
                    BEGIN
                        DELETE FROM browser_favorites WHERE word_key = OLD.word_key;
                    END;
                CREATE TABLE IF NOT EXISTS mastered_words (
                    word_key TEXT PRIMARY KEY
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS word_notes (
                    word_key TEXT PRIMARY KEY,
                    headword TEXT NOT NULL,
                    markdown TEXT NOT NULL
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS word_note_aliases (
                    alias_key TEXT PRIMARY KEY,
                    note_key TEXT NOT NULL
                ) WITHOUT ROWID;
            """)
            for table, column, declaration in (
                ("entries", "chapter", "TEXT NOT NULL DEFAULT ''"),
                ("favorite_words", "source", "TEXT"),
            ):
                column_exists = "SELECT 1 FROM pragma_table_info(?) WHERE name = ?"
                if not db.execute(column_exists, (table, column)).fetchone():
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        if not db.execute(column_exists, (table, column)).fetchone():
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def import_file(self, path: Path) -> int:
        name = path.name.removesuffix(".gz").rsplit(".", 1)[0]
        kind = "csv" if path.suffix.lower() == ".csv" else "wiktionary"
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode = WAL")
            with db:
                return self._import_entries(db, path, name, kind)

    @staticmethod
    def _import_entries(db, path, name, kind) -> int:
        dictionary_id = db.execute(
            "INSERT INTO dictionaries(name, kind) VALUES (?, ?)", (name, kind)
        ).lastrowid
        count = 0
        for word, phonetic, meaning, recordings, regional, chapter in _entries(path):
            db.executemany("INSERT OR IGNORE INTO regional_ipa VALUES (?, ?, ?, ?)",
                           ((dictionary_id, word, accent, ipa.strip())
                            for accent, ipa in zip(("英音", "美音"), regional) if ipa and ipa.strip()))
            if meaning:
                db.execute(
                    "INSERT INTO entries (dictionary_id, word, phonetic, meaning, chapter) VALUES (?, ?, ?, ?, ?)",
                    (dictionary_id, word, phonetic, meaning, chapter),
                )
                count += 1
            db.executemany(
                "INSERT OR IGNORE INTO recordings VALUES (?, ?, ?, ?, ?, ?)",
                ((dictionary_id, word, *recording) for recording in recordings),
            )
        if not count:
            raise ValueError("这个文件没有可导入的英文词条和释义。")
        return dictionary_id

    def dictionaries(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT id, name, kind FROM dictionaries ORDER BY id").fetchall()

    def favorite_count(self) -> int:
        with closing(self.connect()) as db:
            return int(db.execute("SELECT COUNT(*) FROM favorite_words").fetchone()[0])

    @staticmethod
    def _word_note(db, word: str) -> tuple[str, str] | None:
        key = word_key(word)
        return db.execute("""
            SELECT headword, markdown FROM word_notes
            WHERE word_key = COALESCE(
                (SELECT note_key FROM word_note_aliases WHERE alias_key = ?), ?
            )
        """, (key, key)).fetchone()

    def word_note(self, word: str) -> tuple[str, str] | None:
        with closing(self.connect()) as db:
            return self._word_note(db, word)

    def save_word_note(
        self, word: str, headword: str, markdown: str,
        previous: tuple[str, str] | None, target: tuple[str, str] | None,
    ) -> None:
        lookup_key, key = word_key(word), word_key(headword)
        if not lookup_key or not key:
            raise ValueError("请输入笔记所属的单词或短语。")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._word_note(db, word) != previous or self._word_note(db, headword) != target:
                raise ValueError("这篇笔记已在别处更新。请重新打开后编辑。")
            if previous is not None and word_key(previous[0]) != key:
                raise ValueError("已有笔记的所属词条不能更改。")
            if target is not None and word_key(target[0]) != key:
                raise ValueError(f"请输入笔记所属的原形「{target[0]}」。")
            if markdown:
                db.execute("""
                    INSERT INTO word_notes VALUES (?, ?, ?)
                    ON CONFLICT(word_key) DO UPDATE SET headword = excluded.headword,
                        markdown = excluded.markdown
                """, (key, headword, markdown))
                if lookup_key != key:
                    db.execute("INSERT INTO word_note_aliases VALUES (?, ?) ON CONFLICT DO NOTHING",
                               (lookup_key, key))
            elif previous is not None:
                db.execute("DELETE FROM word_note_aliases WHERE note_key = ?", (key,))
                db.execute("DELETE FROM word_notes WHERE word_key = ?", (key,))

    def is_favorite(self, word: str) -> bool:
        key = word_key(word)
        if not key:
            return False
        with closing(self.connect()) as db:
            return db.execute(
                "SELECT 1 FROM favorite_words WHERE word_key = ?", (key,)
            ).fetchone() is not None

    def favorite_source(self, word: str) -> FavoriteSource | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT source FROM favorite_words WHERE word_key = ?", (word_key(word),)
            ).fetchone()
        return json.loads(row[0]) if row and row[0] is not None else None

    def set_favorite(self, word: str, favorite: bool, *, source: FavoriteSource | None = None) -> bool:
        """Persist *word* as a favorite and return its resulting state."""
        display = " ".join(word.split())
        key = word_key(display)
        if not key:
            return False
        with closing(self.connect()) as db, db:
            if favorite:
                self._insert_favorite(db, key, display, source)
            else:
                db.execute("DELETE FROM favorite_words WHERE word_key = ?", (key,))
        return favorite

    @staticmethod
    def _insert_favorite(db: sqlite3.Connection, key: str, display: str, source: FavoriteSource | None) -> bool:
        return db.execute(
            """INSERT INTO favorite_words(word_key, word, created_at, source) VALUES (?, ?, ?, ?)
               ON CONFLICT(word_key) DO NOTHING""",
            (key, display, datetime.now().astimezone().isoformat(timespec="microseconds"),
             json.dumps(source, ensure_ascii=False) if source is not None else None),
        ).rowcount == 1

    def add_browser_favorite(self, word: str, source: FavoriteSource, entry_id: str, now_ms: int, undo_ms: int):
        key = word_key(word)
        with closing(self.connect()) as db, db:
            if self._insert_favorite(db, key, word, source):
                db.execute("INSERT INTO browser_favorites VALUES (?, ?, ?, NULL)", (entry_id, key, now_ms))
                return {"id": entry_id, "undoMs": undo_ms}
            entry = db.execute(
                "SELECT id, added_ms FROM browser_favorites WHERE word_key = ? AND sync_target IS NULL", (key,)
            ).fetchone()
            remaining = undo_ms - max(0, now_ms - entry[1]) if entry else 0
            return {"duplicate": True, **({"id": entry[0], "undoMs": remaining} if remaining > 0 else {})}

    def undo_browser_favorite(self, entry_id: str, now_ms: int, undo_ms: int) -> None:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            entry = db.execute(
                "SELECT word_key, added_ms, sync_target FROM browser_favorites WHERE id = ?", (entry_id,)
            ).fetchone()
            if entry is None:
                return
            word, added, target = entry
            if target or now_ms - added >= undo_ms:
                raise ValueError("撤销时间已过。")
            db.execute("DELETE FROM favorite_words WHERE word_key = ?", (word,))

    def browser_favorites(self):
        with closing(self.connect()) as db:
            return db.execute(
                """SELECT favorite_words.word, browser_favorites.id, added_ms, sync_target
                   FROM browser_favorites JOIN favorite_words USING(word_key)"""
            ).fetchall()

    def mark_browser_favorites_synced(self, ids: list[str], target: str) -> None:
        with closing(self.connect()) as db, db:
            db.executemany("UPDATE browser_favorites SET sync_target = ? WHERE id = ?", ((target, id_) for id_ in ids))

    def mastered_word_keys(self) -> set[str]:
        with closing(self.connect()) as db:
            return {key for (key,) in db.execute("SELECT word_key FROM mastered_words")}

    def set_mastered(self, word: str, mastered: bool) -> None:
        key = word_key(word)
        if not key:
            return
        with closing(self.connect()) as db, db:
            if mastered:
                db.execute("INSERT OR IGNORE INTO mastered_words VALUES (?)", (key,))
            else:
                db.execute("DELETE FROM mastered_words WHERE word_key = ?", (key,))

    def favorite_words(self, search: str, after: str, limit: int) -> list[str]:
        prefix = word_key(search).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            return [word for (word,) in db.execute(
                r"""SELECT word FROM favorite_words
                WHERE word_key > ? AND word_key LIKE ? ESCAPE '\'
                ORDER BY word_key, word LIMIT ?""",
                (word_key(after), prefix, limit),
            )]

    def favorite_words_before(self, search: str, before: str, limit: int) -> list[str]:
        prefix = word_key(search).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            rows = db.execute(
                r"""SELECT word FROM favorite_words
                WHERE word_key < ? AND word_key LIKE ? ESCAPE '\'
                ORDER BY word_key DESC, word DESC LIMIT ?""",
                (word_key(before), prefix, limit),
            ).fetchall()
        return [word for (word,) in reversed(rows)]

    def favorite_words_by_recency(self) -> list[str]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT word, created_at FROM favorite_words ORDER BY word_key").fetchall()
        rows.sort(key=lambda row: datetime.fromisoformat(row[1]), reverse=True)
        return [word for word, _ in rows]

    def global_details(self, word: str):
        """Return all locally imported definitions and recordings for one word."""
        with closing(self.connect()) as db:
            entries = db.execute(
                """SELECT DISTINCT d.name, e.phonetic, e.meaning
                   FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id
                   WHERE e.word = ? COLLATE NOCASE
                   ORDER BY d.id, e.rowid""",
                (word,),
            ).fetchall()
            recordings = db.execute(
                """SELECT DISTINCT r.url, r.filename, r.accent, r.note
                   FROM recordings r JOIN dictionaries d ON d.id = r.dictionary_id
                   WHERE r.word = ? COLLATE NOCASE
                   ORDER BY d.id, r.accent, r.note""",
                (word,),
            ).fetchall()
        local = local_recordings(word)
        filenames = {row[1].casefold() for row in local}
        return entries, local + [row for row in recordings if row[1].casefold() not in filenames]

    def dictionary_word_counts(self) -> dict[int, int]:
        with closing(self.connect()) as db:
            return dict(db.execute(
                "SELECT dictionary_id, COUNT(DISTINCT word) FROM entries GROUP BY dictionary_id"
            ))

    def distinct_words(self, dictionary_id: int) -> list[str]:
        with closing(self.connect()) as db:
            return [word for (word,) in db.execute(
                "SELECT DISTINCT word FROM entries WHERE dictionary_id = ?", (dictionary_id,)
            )]

    def search_dictionary_words(self, query: str, limit: int) -> list[tuple[str, tuple[str, ...]]]:
        prefix = word_key(query).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            rows = db.execute(
                r"""SELECT e.word, GROUP_CONCAT(DISTINCT d.name)
                    FROM entries e JOIN dictionaries d ON d.id = e.dictionary_id
                    WHERE e.word LIKE ? ESCAPE '\' COLLATE NOCASE
                    GROUP BY e.word COLLATE NOCASE
                    ORDER BY LOWER(e.word) = ? DESC, LOWER(e.word), e.word LIMIT ?""",
                (prefix, word_key(query), limit),
            ).fetchall()
        return [(word, tuple(filter(None, (sources or "").split(",")))) for word, sources in rows]

    def chapters(self, dictionary_id: int) -> list[str]:
        with closing(self.connect()) as db:
            return [chapter for (chapter,) in db.execute(
                """SELECT chapter FROM entries WHERE dictionary_id = ? AND chapter <> ''
                GROUP BY chapter ORDER BY MIN(rowid)""",
                (dictionary_id,),
            )]

    def chapter_words(self, dictionary_id: int) -> dict[str, list[str]]:
        """Return distinct words by chapter in first-appearance order."""
        chapters = {}
        with closing(self.connect()) as db:
            for chapter, word in db.execute(
                """SELECT chapter, word FROM entries WHERE dictionary_id = ?
                AND EXISTS (SELECT 1 FROM entries WHERE dictionary_id = ? AND chapter <> '')
                GROUP BY chapter, word ORDER BY MIN(rowid)""",
                (dictionary_id, dictionary_id),
            ):
                chapters.setdefault(chapter, []).append(word)
        if "" in chapters:
            unassigned = chapters.pop("")
            chapters[""] = unassigned
        return chapters

    def words(self, dictionary_id: int, search: str, after: str, limit: int, *, chapter: str | None = None):
        prefix = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            return [
                word for (word,) in db.execute(
                    r"""SELECT DISTINCT word FROM entries
                    WHERE dictionary_id = ? AND word > ? AND word LIKE ? ESCAPE '\'
                    AND (? IS NULL OR chapter = ?)
                    ORDER BY word LIMIT ?""",
                    (dictionary_id, after, prefix, chapter, chapter, limit),
                )
            ]

    def words_before(
        self, dictionary_id: int, search: str, before: str, limit: int, *, chapter: str | None = None
    ):
        """Return the words immediately before *before*, in display order."""
        prefix = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            rows = db.execute(
                r"""SELECT DISTINCT word FROM entries
                WHERE dictionary_id = ? AND word < ? AND word LIKE ? ESCAPE '\'
                AND (? IS NULL OR chapter = ?)
                ORDER BY word DESC LIMIT ?""",
                (dictionary_id, before, prefix, chapter, chapter, limit),
            ).fetchall()
        return [word for (word,) in reversed(rows)]

    def regional_ipa(self, dictionary_id, word):
        values = dict(zip(("英音", "美音"), SAMPLE_IPA.get(word, ())))
        with closing(self.connect()) as db:
            for accent, ipa in db.execute(
                "SELECT accent, GROUP_CONCAT(ipa, ' · ') FROM regional_ipa "
                "WHERE dictionary_id=? AND word=? GROUP BY accent", (dictionary_id, word)
            ):
                values[accent] = ipa
        return values

    def details(self, dictionary_id: int, word: str, *, chapter: str | None = None):
        with closing(self.connect()) as db:
            entries = db.execute(
                """SELECT DISTINCT phonetic, meaning FROM entries WHERE dictionary_id = ? AND word = ?
                AND (? IS NULL OR chapter = ?)""",
                (dictionary_id, word, chapter, chapter),
            ).fetchall()
            recordings = db.execute(
                "SELECT DISTINCT url, filename, accent, note FROM recordings WHERE word = ? AND dictionary_id = ? ORDER BY accent, note",
                (word, dictionary_id),
            ).fetchall()
        local = local_recordings(word) if entries else []
        names = {row[1].casefold() for row in local}
        return entries, local + [r for r in recordings if r[1].casefold() not in names]


def local_recordings(word):
    key = word_key(word)
    local = []
    for row in curated_recordings():
        if word_key(row["word"]) == key:
            file = DATA / "audio" / row["filename"]
            if file.is_file():
                local.append((file.as_uri(), file.name, row["accent"], row["credit"]))
    return local + [
        recording for path, recording in _pack_recordings(DATA / "local" / "pronunciation").get(key, ())
        if path.is_file()
    ]


@lru_cache(maxsize=1)
def _pack_recordings(directory: Path):
    recordings = {}
    if not directory.is_dir():
        return recordings

    import av

    for pack, (accent, default_author, default_license) in AUDIO_PACKS.items():
        for file in sorted((directory / pack).rglob("*")):
            if file.suffix.lower() not in {".flac", ".ogg"} or file.name.startswith("."):
                continue
            try:
                with av.open(str(file)) as audio:
                    stream = next(iter(audio.streams.audio), None)
                    if stream is None:
                        continue
                    tags = {key.casefold(): value.strip()
                            for key, value in (audio.metadata | stream.metadata).items()}
            except (OSError, av.error.FFmpegError):
                continue
            term = tags.get("swac_text") or tags.get("title")
            if not term and pack == "eng-wcp-us" and file.stem.casefold().startswith("en-us-"):
                term = file.stem[6:]
            if not term or not word_key(term):
                continue
            author = tags.get("swac_coll_authors") or tags.get("artist") or default_author
            license_name = tags.get("license") or tags.get("swac_coll_license") or default_license
            note = " · ".join(filter(None, (author, license_name)))
            recording = (file.as_uri(), file.name, accent, note)
            recordings.setdefault(word_key(term), []).append((file, recording))
    return recordings


def pronunciation_credit(filename: str, source: str = "") -> str:
    url = urlsplit(source)
    if url.scheme == "file":
        directory = DATA / "local" / "pronunciation"
        if Path(unquote(url.path)).is_relative_to(directory):
            return AUDIO_COLLECTIONS_URL
    return "https://commons.wikimedia.org/wiki/File:" + quote(filename.replace(" ", "_"), safe="")


def import_wiktionary_audio(directory: Path, index: Path = WIKTIONARY_AUDIO_DB) -> int:
    """Index a downloaded Hugging Face snapshot and keep the audio in place."""
    directory = directory.resolve()
    audio_root = directory / "audio"
    index.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=index.parent) as temporary:
        pending = Path(temporary) / index.name
        with closing(sqlite3.connect(pending)) as db, db:
            db.execute("""
                CREATE TABLE pronunciations (
                    word TEXT NOT NULL, path TEXT NOT NULL, filename TEXT NOT NULL,
                    accent TEXT NOT NULL, ipa TEXT NOT NULL, pos TEXT NOT NULL,
                    dialect_match INTEGER NOT NULL,
                    UNIQUE(word, path, accent, ipa, pos)
                )
            """)
            with (directory / "metadata.jsonl").open(encoding="utf-8-sig") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    word = word_key(row["word"])
                    path = (directory / row["file_name"]).resolve()
                    if not word or not path.is_relative_to(audio_root) or not path.is_file():
                        continue
                    tags = row.get("audio_tags") or []
                    accent = sound_accent(tags)
                    if not tags:
                        prefix = (row.get("audio_filename") or "").casefold()
                        if prefix.startswith("en-uk-"):
                            accent = "英音"
                        elif prefix.startswith("en-us-"):
                            accent = "美音"
                    ipa = row.get("ipa_raw") or row.get("ipa") or ""
                    url_path = unquote(urlsplit(row.get("audio_url") or "").path)
                    if "/transcoded/" in url_path:
                        url_path = url_path.rsplit("/", 1)[0]
                    filename = url_path.rsplit("/", 1)[-1] or row["audio_filename"]
                    db.execute(
                        "INSERT OR IGNORE INTO pronunciations VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (word, str(path), filename, accent, ipa, row.get("pos") or "",
                         row.get("ipa_audio_pairing") == "entry-level-dialect-tag-match"),
                    )
            count = db.execute("SELECT COUNT(*) FROM pronunciations").fetchone()[0]
            if not count:
                raise ValueError("录音包里没有找到与索引匹配的文件。")
        pending.replace(index)
    return count


def wiktionary_pronunciations(word: str, index: Path = WIKTIONARY_AUDIO_DB):
    if not index.is_file():
        return []
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT path, filename, accent, ipa, pos FROM pronunciations WHERE word = ?
               ORDER BY dialect_match DESC, rowid""",
            (word_key(word),),
        ).fetchall()
    pronunciations = []
    for path, filename, accent, ipa, pos in rows:
        file = Path(path)
        if file.is_file():
            note = " · ".join(filter(None, (ipa, pos, "Wiktionary")))
            pronunciations.append(((file.as_uri(), filename, accent, note), ipa))
    return pronunciations


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description="导入本地 Wiktionary 英语录音包")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(f"已索引 {import_wiktionary_audio(args.directory):,} 条录音与音标配对。")
