import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from desktop_vocabulary import VocabularyWorkspace, WordDetail
from vocabulary_store import VocabularyStore


class VocabularyPaginationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")
        with closing(self.store.connect()) as db, db:
            dictionary_id = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES (?, ?)", ("分页测试", "csv")
            ).lastrowid
            db.executemany(
                "INSERT INTO entries(dictionary_id, word, phonetic, meaning, chapter) VALUES (?, ?, '', '', '')",
                ((dictionary_id, f"word-{index:04d}") for index in range(1_205)),
            )
        self.dictionary_id = dictionary_id

    def test_store_returns_previous_page_in_display_order(self):
        words = self.store.words_before(self.dictionary_id, "", "word-0610", 3)
        self.assertEqual(words, ["word-0607", "word-0608", "word-0609"])

    def test_workspace_pages_in_both_directions_without_a_button(self):
        show_word_patch = patch.object(WordDetail, "show_word")
        self.addCleanup(show_word_patch.stop)
        show_word = show_word_patch.start()
        workspace = VocabularyWorkspace(self.store)
        self.addCleanup(workspace.close)
        workspace._refresh_textbooks()
        self.assertFalse(hasattr(workspace, "more"))
        self.assertEqual(workspace.words.count(), 300)

        scrollbar = workspace.words.verticalScrollBar()
        workspace._load_words_near_edge(scrollbar.maximum())
        workspace._load_words_near_edge(scrollbar.maximum())
        detail_updates = show_word.call_count
        workspace._load_words_near_edge(scrollbar.maximum())
        self.assertEqual(workspace.words.count(), workspace.MAX_LOADED_WORDS)
        self.assertEqual(workspace.words.item(0).text(), "word-0300")
        self.assertTrue(workspace._has_previous_words)
        self.assertLessEqual(show_word.call_count - detail_updates, 1)

        workspace._load_words_near_edge(scrollbar.minimum())
        self.assertEqual(workspace.words.count(), workspace.MAX_LOADED_WORDS)
        self.assertEqual(workspace.words.item(0).text(), "word-0000")
        self.assertEqual(workspace.words.item(workspace.words.count() - 1).text(), "word-0899")
        self.assertTrue(workspace._has_next_words)

    def test_word_prefix_filter_is_debounced(self):
        show_word_patch = patch.object(WordDetail, "show_word")
        self.addCleanup(show_word_patch.stop)
        show_word_patch.start()
        workspace = VocabularyWorkspace(self.store)
        self.addCleanup(workspace.close)
        workspace._refresh_textbooks()

        with patch.object(self.store, "words", wraps=self.store.words) as words:
            workspace.search.setText("w")
            QTest.qWait(workspace.FILTER_DEBOUNCE_MS // 2)
            workspace.search.setText("wo")
            QTest.qWait(workspace.FILTER_DEBOUNCE_MS // 2)
            workspace.search.setText("wor")

            self.assertEqual(words.call_count, 0)
            QTest.qWait(workspace.FILTER_DEBOUNCE_MS + 30)

        self.assertEqual(words.call_count, 1)
        self.assertEqual(words.call_args.args[1], "wor")


if __name__ == "__main__":
    unittest.main()
