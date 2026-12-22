import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from dictionary_library import DictionaryLibrary, convert_ecdict_csv, convert_textbook_json


class DictionaryLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.source = self.root / "ecdict.csv"
        with self.source.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=(
                "word", "phonetic", "definition", "translation", "pos", "collins",
                "oxford", "tag", "bnc", "frq", "exchange", "detail", "audio",
            ))
            writer.writeheader()
            writer.writerows((
                {
                    "word": "Structure", "phonetic": "ˈstrʌktʃə", "definition": "a whole",
                    "translation": "结构\n构造", "pos": "n:90/v:10", "collins": "3",
                    "oxford": "1", "tag": "cet4 ielts", "bnc": "1234", "frq": "567",
                    "exchange": "s:structures", "detail": '{"source":"test"}',
                    "audio": "https://example.test/structure.mp3",
                },
                {
                    "word": "structured", "phonetic": "", "definition": "organized",
                    "translation": "有组织的", "pos": "", "collins": "", "oxford": "",
                    "tag": "", "bnc": "", "frq": "", "exchange": "0:structure",
                    "detail": "", "audio": "",
                },
            ))
        self.destination = self.root / "ecdict-basic.sqlite"

    def test_conversion_preserves_all_upstream_fields(self):
        metadata = convert_ecdict_csv(self.source, self.destination)
        library = DictionaryLibrary(self.destination)

        self.assertEqual(metadata["entry_count"], "2")
        self.assertEqual(library.title, "ECDICT 基础版")
        entry, = library.lookup("structure")
        self.assertEqual(entry.word, "Structure")
        self.assertEqual(entry.translation, "结构\n构造")
        self.assertEqual((entry.collins, entry.oxford, entry.bnc, entry.frq), (3, 1, 1234, 567))
        self.assertEqual(entry.exchange, "s:structures")
        self.assertEqual(entry.detail, '{"source":"test"}')
        self.assertEqual(entry.audio, "https://example.test/structure.mp3")

    def test_search_and_paged_words_use_normalized_prefixes(self):
        convert_ecdict_csv(self.source, self.destination)
        library = DictionaryLibrary(self.destination)

        self.assertEqual(library.search("STRUC"), ["Structure", "structured"])
        self.assertEqual(library.words("str", "", 1), ["Structure"])
        self.assertEqual(library.words("str", "Structure", 2), ["structured"])
        self.assertEqual(library.words_before("str", "structured", 2), ["Structure"])

    def test_failed_conversion_does_not_replace_existing_library(self):
        convert_ecdict_csv(self.source, self.destination)
        original = self.destination.read_bytes()
        self.source.write_text("wrong,columns\nvalue,row\n", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "字段不符合预期"):
            convert_ecdict_csv(self.source, self.destination)

        self.assertEqual(self.destination.read_bytes(), original)

    def test_database_is_a_standalone_read_only_library(self):
        convert_ecdict_csv(self.source, self.destination)
        with sqlite3.connect(self.destination) as db:
            tables = {name for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
        self.assertTrue({"chapters", "entries", "metadata"} <= tables)
        self.assertFalse(tables - {"chapters", "entries", "metadata", "sqlite_stat1", "sqlite_stat4"})

    def test_textbook_conversion_preserves_chapters_order_and_glosses(self):
        source = self.root / "textbook.json"
        source.write_text(json.dumps({
            "id": "study-book",
            "title": "学习课本",
            "chapters": [
                {"id": "one", "title": "第一章"},
                {"id": "two", "title": "第二章"},
            ],
            "entries": [
                {"chapterId": "one", "term": "Zebra", "phonetic": "z", "gloss": "斑马"},
                {"chapterId": "one", "term": "apple", "phonetic": "a", "gloss": "苹果"},
                {"chapterId": "two", "term": "core", "phonetic": "k", "gloss": "果核"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        target = self.root / "study-book.library.sqlite"

        metadata = convert_textbook_json(source, target)
        library = DictionaryLibrary(target)

        self.assertEqual(metadata["chapter_count"], "2")
        self.assertTrue(library.has_chapters)
        self.assertEqual(library.chapter_words(), {
            "第一章": ["Zebra", "apple"],
            "第二章": ["core"],
        })
        core, = library.lookup("CORE")
        self.assertEqual((core.phonetic, core.translation), ("k", "果核"))


if __name__ == "__main__":
    unittest.main()
