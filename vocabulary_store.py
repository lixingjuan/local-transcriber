"""Local dictionary imports and lookups for the desktop vocabulary workspace."""

from __future__ import annotations

import csv
import gzip
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

from wordnet_graph import word_key


DATA = Path(__file__).resolve().parent / "vocabulary_data"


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


@dataclass(frozen=True)
class PersonalCollocation:
    id: int
    text: str
    translation: str
    example: str
    source: str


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
                CREATE TABLE IF NOT EXISTS personal_collocations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    headword TEXT NOT NULL, normalized TEXT NOT NULL, text TEXT NOT NULL,
                    translation TEXT NOT NULL, example TEXT NOT NULL, source TEXT NOT NULL,
                    UNIQUE (headword, normalized)
                );
                CREATE TABLE IF NOT EXISTS collocation_translations (
                    text TEXT PRIMARY KEY, translation TEXT NOT NULL
                ) WITHOUT ROWID;
            """)
            chapter_column = "SELECT 1 FROM pragma_table_info('entries') WHERE name = 'chapter'"
            if not db.execute(chapter_column).fetchone():
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if not db.execute(chapter_column).fetchone():
                        db.execute("ALTER TABLE entries ADD COLUMN chapter TEXT NOT NULL DEFAULT ''")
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

    def install_samples(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS vocabulary_samples (name TEXT PRIMARY KEY)")
            for name in ("ECDICT", "Wiktionary"):
                if db.execute("SELECT 1 FROM vocabulary_samples WHERE name=?", (name,)).fetchone():
                    continue
                self._import_entries(db, DATA / f"{name}.csv", f"{name} 精选", "csv")
                db.execute("INSERT INTO vocabulary_samples VALUES (?)", (name,))

    def dictionaries(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT id, name, kind FROM dictionaries ORDER BY id").fetchall()

    def sample_definitions(self, word):
        with closing(self.connect()) as db:
            return db.execute(
                """SELECT DISTINCT d.name, e.phonetic, e.meaning FROM entries e
                   JOIN dictionaries d ON d.id = e.dictionary_id
                   WHERE d.name IN ('ECDICT 精选', 'Wiktionary 精选') AND e.word = ?
                   ORDER BY d.id""", (word,)
            ).fetchall()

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

    def personal_collocation_headwords(self) -> set[str]:
        with closing(self.connect()) as db:
            return {word for (word,) in db.execute("SELECT DISTINCT headword FROM personal_collocations")}

    def personal_collocations(self, word: str) -> list[PersonalCollocation]:
        with closing(self.connect()) as db:
            return [PersonalCollocation(*row) for row in db.execute(
                """SELECT id, text, translation, example, source
                   FROM personal_collocations WHERE headword = ? ORDER BY id""",
                (word_key(word),),
            )]

    def search_personal_collocations(self, query: str, limit: int) -> list[tuple[str, PersonalCollocation]]:
        prefix = word_key(query).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            return [
                (headword, PersonalCollocation(identifier, text, translation, example, source))
                for headword, identifier, text, translation, example, source in db.execute(
                    r"""SELECT headword, id, text, translation, example, source
                        FROM personal_collocations WHERE normalized LIKE ? ESCAPE '\'
                        ORDER BY normalized = ? DESC, normalized, id LIMIT ?""",
                    (prefix, word_key(query), limit),
                )
            ]

    def search_personal_collocation_headwords(self, query: str, limit: int) -> list[str]:
        prefix = word_key(query).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with closing(self.connect()) as db:
            return [word for (word,) in db.execute(
                r"""SELECT headword FROM personal_collocations
                    WHERE headword LIKE ? ESCAPE '\' GROUP BY headword
                    ORDER BY headword = ? DESC, headword LIMIT ?""",
                (prefix, word_key(query), limit),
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

    def save_personal_collocation(
        self, word: str, text: str, translation: str = "", example: str = "", source: str = "",
        *, entry_id: int | None = None,
    ) -> None:
        headword = word_key(word)
        text = " ".join(text.split())
        normalized = word_key(text)
        if not headword or not normalized:
            raise ValueError("请输入英文词组。")
        values = (normalized, text, translation.strip(), example.strip(), source.strip())
        with closing(self.connect()) as db, db:
            try:
                if entry_id is None:
                    db.execute(
                        """INSERT INTO personal_collocations
                           (headword, normalized, text, translation, example, source)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (headword, *values),
                    )
                else:
                    updated = db.execute(
                        """UPDATE personal_collocations SET normalized=?, text=?, translation=?, example=?, source=?
                           WHERE headword=? AND id=?""",
                        (*values, headword, entry_id),
                    )
                    if not updated.rowcount:
                        raise ValueError("这条搭配已被删除。")
            except sqlite3.IntegrityError as error:
                raise ValueError("这个单词下已经保存过这条搭配。") from error

    def delete_personal_collocation(self, word: str, entry_id: int) -> None:
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM personal_collocations WHERE headword = ? AND id = ?", (word_key(word), entry_id))

    def collocation_translations(self, phrases: list[str]) -> dict[str, str]:
        if not phrases:
            return {}
        translations = {}
        with closing(self.connect()) as db:
            for offset in range(0, len(phrases), 500):
                group = phrases[offset:offset + 500]
                placeholders = ", ".join("?" for _ in group)
                translations.update(db.execute(
                    f"SELECT text, translation FROM collocation_translations WHERE text IN ({placeholders})", group,
                ))
        return translations

    def save_collocation_translations(self, translations: dict[str, str]) -> None:
        with closing(self.connect()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO collocation_translations VALUES (?, ?)", translations.items(),
            )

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
    local = []
    for row in curated_recordings():
        if row["word"] == word:
            file = DATA / "audio" / row["filename"]
            if file.is_file():
                local.append((file.as_uri(), file.name, row["accent"], row["credit"]))
    return local


def pronunciation_credit(filename: str) -> str:
    return "https://commons.wikimedia.org/wiki/File:" + quote(filename.replace(" ", "_"), safe="")
