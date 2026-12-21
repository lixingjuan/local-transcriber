import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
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

    def test_textbook_picker_shows_distinct_word_count(self):
        with closing(self.store.connect()) as db, db:
            db.execute(
                "INSERT INTO entries(dictionary_id, word, phonetic, meaning, chapter) "
                "VALUES (?, ?, '', '另一条释义', '')",
                (self.dictionary_id, "word-0000"),
            )
        with patch.object(WordDetail, "show_word"):
            workspace = VocabularyWorkspace(self.store)
            self.addCleanup(workspace.close)
            workspace._refresh_textbooks()

        self.assertEqual(workspace.textbooks.currentText(), "分页测试（1,205 词）")

    def test_chapter_tree_toggles_and_filters_words_in_chapter_order(self):
        textbook = Path(self.temporary_directory.name) / "章节测试.csv"
        textbook.write_text(
            "word,meaning,chapter\nZebra,斑马,第一章\napple,苹果,第一章\n"
            "apple,第二条释义,第一章\napple,苹果公司,第二章\nloose,散开的,\n",
            encoding="utf-8",
        )
        textbook_id = self.store.import_file(textbook)
        with patch.object(WordDetail, "show_word") as show_word:
            workspace = VocabularyWorkspace(self.store)
            self.addCleanup(workspace.close)
            workspace.resize(960, 600)
            workspace.show()
            workspace._refresh_textbooks(textbook_id)
            self.app.processEvents()
            tree = workspace.chapter_tree
            first, second, unassigned = (tree.topLevelItem(index) for index in range(3))
            self.assertTrue(tree.isVisible())
            self.assertTrue(workspace.chapter_order.isVisible())
            self.assertTrue(workspace.words.isHidden())
            self.assertEqual((first.text(0), first.text(1)), ("第一章", "2 词"))
            self.assertEqual([first.child(index).text(0) for index in range(first.childCount())],
                             ["apple", "Zebra"])
            self.assertEqual((unassigned.text(0), unassigned.child(0).text(0)), ("未分章", "loose"))
            self.assertFalse(first.isExpanded())

            first_position = tree.visualItemRect(first).center()
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=first_position)
            self.assertTrue(first.isExpanded())
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=first_position)
            tree.finish_tree_animations()
            self.assertFalse(first.isExpanded())

            workspace.search.setText("APP")
            workspace._reset_words()
            self.assertTrue(first.isExpanded())
            self.assertTrue(first.child(1).isHidden())
            self.assertTrue(unassigned.isHidden())
            self.assertEqual(first.text(1), "2 词")
            tree.setCurrentItem(second.child(0))
            show_word.assert_called_with("apple", textbook_id, "第二章", sense_id=None)

            workspace.search.clear()
            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(self.dictionary_id))
            self.assertTrue(tree.isHidden())
            self.assertTrue(workspace.chapter_order.isHidden())
            self.assertTrue(workspace.words.isVisible())
            self.assertEqual(workspace.words.count(), workspace.BATCH_SIZE)

    def test_chapter_order_is_saved_by_textbook_and_keeps_filtered_selection(self):
        root = Path(self.temporary_directory.name)
        textbook = root / "课本顺序.csv"
        textbook.write_text(
            "word,meaning,chapter\napply,申请,第一章\nbook,书,第一章\n"
            "Apple,苹果,第一章\napply,另一条释义,第一章\n",
            encoding="utf-8",
        )
        textbook_id = self.store.import_file(textbook)
        other_id = self.store.import_file(textbook)
        settings_path = str(root / "settings.ini")
        settings = QSettings(settings_path, QSettings.Format.IniFormat)

        with patch.object(WordDetail, "show_word"):
            workspace = VocabularyWorkspace(self.store, settings=settings)
            self.addCleanup(workspace.close)
            workspace._refresh_textbooks(textbook_id)
            workspace.search.setText("app")
            workspace._reset_words()
            tree = workspace.chapter_tree
            chapter = tree.topLevelItem(0)
            selected = chapter.child(0)
            self.assertEqual(selected.text(0), "Apple")
            tree.setCurrentItem(selected)

            workspace.chapter_order.setCurrentIndex(workspace.chapter_order.findData("textbook"))
            self.assertEqual([chapter.child(row).text(0) for row in range(chapter.childCount())],
                             ["apply", "book", "Apple"])
            self.assertTrue(chapter.child(1).isHidden())
            self.assertTrue(chapter.isExpanded())
            self.assertIs(tree.currentItem(), selected)
            workspace.chapter_order.setCurrentIndex(workspace.chapter_order.findData("alphabetical"))
            self.assertIs(chapter.child(0), selected)
            self.assertTrue(chapter.child(2).isHidden())
            workspace.chapter_order.setCurrentIndex(workspace.chapter_order.findData("textbook"))
            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(other_id))
            self.assertEqual(workspace.chapter_order.currentData(), "alphabetical")

            settings.sync()
            reopened = VocabularyWorkspace(
                self.store, settings=QSettings(settings_path, QSettings.Format.IniFormat)
            )
            self.addCleanup(reopened.close)
            reopened._refresh_textbooks(textbook_id)
            self.assertEqual(reopened.chapter_order.currentData(), "textbook")
            self.assertEqual(reopened.chapter_tree.topLevelItem(0).child(0).text(0), "apply")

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
