import csv
import io
import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dictionary_library import ECDICT_FIELDS, convert_ecdict_csv, convert_textbook_json
from vocabulary_store import VocabularyStore


CHROME_CAPTURE = Path(__file__).resolve().parents[1] / "chrome-capture"
with patch.object(sys, "path", [str(CHROME_CAPTURE), *sys.path]):
    import browser_vocabulary
    import host


class BrowserVocabularyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inbox = self.root / "待整理.md"
        self.database = self.root / "vocabulary.sqlite3"
        self.store = VocabularyStore(self.database)
        self.now = 1800000000
        for override in (
            patch.object(host.time, "time", side_effect=lambda: self.now),
            patch.object(browser_vocabulary, "PREFERENCES", self.root / "preferences.plist"),
            patch.object(browser_vocabulary, "wiktionary_pronunciations", return_value=[]),
        ):
            override.start()
            self.addCleanup(override.stop)

    def request(self, operation, **fields):
        data = json.dumps({"operation": operation, **fields}).encode()
        return host.capture(self.inbox, io.BytesIO(host.SIZE.pack(len(data)) + data), self.database)

    def test_lookup_uses_selected_library_and_saves_source_even_when_repeated(self):
        library_dir = self.root / "vocabulary.sqlite3.dictionaries"
        library_dir.mkdir()
        words = self.root / "words.csv"
        with words.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=ECDICT_FIELDS)
            writer.writeheader()
            writer.writerow({
                "word": "structured", "definition": "organized", "translation": "有组织的",
                "exchange": "0:structure",
            })
        convert_ecdict_csv(words, library_dir / "02-basic.library.sqlite")
        fallback = self.root / "fallback.json"
        fallback.write_text(json.dumps({
            "id": "fallback", "title": "备用词库", "chapters": [{"id": "one", "title": "第一章"}],
            "entries": [{"term": "structured", "chapterId": "one", "gloss": "备用结果"}],
        }))
        convert_textbook_json(fallback, library_dir / "01-fallback.library.sqlite")
        browser_vocabulary.PREFERENCES.write_bytes(plistlib.dumps({"vocabulary.primaryLibrary": "ecdict-basic"}))

        result = self.request("browser-lookup", word="structured", title="Example",
                              sentence="It is structured.", url="https://example.test/a?token=hidden#page")
        self.assertEqual(result["definitions"], ["有组织的", "organized"])
        self.assertEqual(result["lemmas"], ["structure"])
        self.assertTrue(result["favorite"])
        self.assertEqual(self.store.favorite_source("structured"), {
            "kind": "web", "title": "Example", "sentence": "It is structured.", "url": "https://example.test/a",
        })
        self.now += 3
        duplicate = self.request("browser-lookup", word="structured", title="Another page")
        self.assertEqual((duplicate["id"], duplicate["undoMs"]), (result["id"], 7000))
        self.assertEqual(self.store.favorite_source("structured")["title"], "Example")

    def test_undo_only_reverts_the_browser_insertion_that_issued_the_token(self):
        self.store.set_favorite("kept", True, source={"kind": "lookup"})
        self.assertNotIn("id", self.request("browser-add", word="kept"))
        old = self.request("browser-add", word="signal")
        self.assertFalse(self.request("browser-undo", word="signal", id=old["id"])["favorite"])
        new = self.request("browser-add", word="signal")
        self.assertNotEqual(old["id"], new["id"])
        self.assertTrue(self.request("browser-undo", word="signal", id=old["id"])["favorite"])
        self.now += 10
        self.assertFalse(self.request("browser-undo", word="signal", id=new["id"])["ok"])
        self.assertTrue(self.store.is_favorite("signal"))

    def test_sync_keeps_legacy_words_and_waits_until_undo_has_expired(self):
        self.request("word-add", word="legacy")
        self.request("browser-add", word="browsed")
        undone = self.request("browser-add", word="undone")
        self.request("browser-undo", word="undone", id=undone["id"])
        target = "a" * 32
        self.now += 11
        self.assertEqual(self.request("word-pending", target=target)["words"], [])
        self.now += 1
        pending = self.request("word-pending", target=target)
        self.assertEqual({item["word"] for item in pending["words"]}, {"legacy", "browsed"})
        self.assertEqual(pending["pending"], 2)
        ids = [id_ for item in pending["words"] for id_ in item["ids"]]
        self.assertTrue(self.request("word-synced", target=target, ids=ids)["ok"])
        self.assertEqual(self.request("word-pending", target=target)["pending"], 0)
        self.assertEqual(self.request("list-local", kind="words")["total"], 2)
        self.store.set_favorite("browsed", False)
        self.assertEqual(self.request("list-local", kind="words")["total"], 1)

    def test_sync_batches_a_legacy_and_browser_copy_of_the_same_word_once(self):
        legacy = self.request("word-add", word="shared")
        self.now += 20
        browser = self.request("browser-add", word="shared")
        target = "a" * 32
        self.assertEqual(self.request("word-pending", target=target)["words"], [])
        self.now += 12
        pending = self.request("word-pending", target=target)
        item, = pending["words"]
        self.assertEqual(pending["pending"], 1)
        self.assertEqual(item["ids"], [legacy["id"], browser["id"]])
