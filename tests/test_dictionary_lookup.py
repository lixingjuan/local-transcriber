import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtWidgets import QApplication

from desktop_dictionary import DictionaryLookupWorkspace
from dictionary_search import DictionarySearchResults, WordSearchResult
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import VocabularyStore
from word_detail_web import definition_html


class DictionaryLookupWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")
        self.context = VocabularyContext(self.store)
        self.context.search = Mock()
        self.context.search.word_details.side_effect = self.store.global_details
        self.workspace = DictionaryLookupWorkspace(self.context)
        self.workspace.detail._next_accent = Mock()
        self.addCleanup(self.workspace.close)

    def test_lists_words_and_opens_shared_detail(self):
        self.context.search.search.return_value = DictionarySearchResults(
            words=(WordSearchResult("structure", ("导入词典",)),),
        )
        self.workspace.search.setText("str")

        self.workspace._search_now()

        self.assertEqual(self.workspace.results.count(), 2)
        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="structure"))
        self.workspace.detail._next_accent.assert_not_called()

        result = self.workspace.results.currentItem()
        self.workspace.results.itemClicked.emit(result)
        self.workspace.results.itemClicked.emit(result)

        self.assertEqual(self.workspace.detail._next_accent.call_count, 2)
        self.assertEqual(self.workspace.detail.pending_accents, ["英音", "美音"])

    def test_empty_query_shows_recent_favorites_without_autoplay(self):
        self.store.set_favorite("atmosphere", True)
        self.store.set_favorite("structure", True)
        self.workspace.ensure_loaded()

        self.assertTrue(self.workspace.status.isHidden())
        self.assertEqual(self.workspace.results.accessibleName(), "生词本")
        self.assertEqual(self.workspace.results.item(0).text(), "structure")
        self.assertEqual(self.workspace.results.item(1).text(), "atmosphere")
        self.assertIsNone(self.workspace.results.currentItem())
        self.assertEqual(self.workspace.detail.current_word, "")
        self.context.search.search.assert_not_called()

        self.workspace.results.setCurrentRow(0)

        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="structure"))
        self.workspace.detail._next_accent.assert_not_called()

        self.workspace.results.itemClicked.emit(self.workspace.results.currentItem())

        self.workspace.detail._next_accent.assert_called_once()
        self.assertEqual(self.workspace.detail.pending_accents, ["英音", "美音"])

        self.workspace.detail.favorite_button.click()

        self.assertEqual(self.workspace.results.count(), 1)
        self.assertEqual(self.workspace.results.item(0).text(), "atmosphere")
        self.assertEqual(self.workspace.detail.current_word, "structure")
        self.workspace.detail._next_accent.assert_called_once()

    def test_clearing_search_shows_new_favorite(self):
        self.workspace.ensure_loaded()
        self.assertFalse(self.workspace.status.isHidden())
        self.assertEqual(self.workspace.status.text(), "生词本暂无单词")
        self.store.set_favorite("structure", True)
        self.workspace.ensure_loaded()
        self.context.search.search.return_value = DictionarySearchResults(
            words=(WordSearchResult("atmosphere", ("主要词库",)),),
        )

        self.workspace.search.setText("atm")
        self.assertEqual(self.workspace.results.count(), 0)
        self.assertFalse(self.workspace.status.isHidden())
        self.workspace.search.returnPressed.emit()
        self.workspace.detail.favorite_button.click()

        self.assertEqual(self.workspace.search.text(), "atm")
        self.assertEqual(self.workspace.detail.current_word, "atmosphere")
        self.assertEqual(self.workspace.results.item(0).text(), "单词")
        self.assertEqual(self.workspace.results.item(1).text(), "atmosphere")

        self.workspace.search.clear()

        self.assertTrue(self.workspace.status.isHidden())
        self.assertEqual(self.workspace.results.item(0).text(), "atmosphere")
        self.assertEqual(self.workspace.results.item(1).text(), "structure")
        self.assertEqual(self.workspace.detail.current_word, "")

    def test_return_can_directly_query_an_unindexed_word(self):
        self.context.search.search.return_value = DictionarySearchResults(())
        self.workspace.search.setText("unindexed")

        self.workspace._open_from_keyboard()

        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="unindexed", autoplay=True))
        self.workspace.detail._next_accent.assert_called_once()
        self.assertEqual(self.workspace.detail.pending_accents, ["英音", "美音"])

    def test_typing_debounces_search_but_return_searches_immediately(self):
        self.context.search.search.return_value = DictionarySearchResults(())

        self.workspace.search.setText("str")

        self.assertTrue(self.workspace.search_timer.isActive())
        self.context.search.search.assert_not_called()

        self.workspace.search.returnPressed.emit()

        self.assertFalse(self.workspace.search_timer.isActive())
        self.context.search.search.assert_called_once_with("str")

    def test_global_detail_displays_primary_definition(self):
        self.context.search.word_details.side_effect = None
        self.context.search.word_details.return_value = (
            [("主要词库", "ˈstrʌktʃə", "结构；构造")], [],
        )

        self.workspace.detail.show_request(WordDetailRequest(word="structure"))

        self.assertIn("主要词库", self.workspace.detail.meaning.text())
        self.assertIn("结构；构造", self.workspace.detail.meaning.text())
        markup = definition_html(self.workspace.detail.definition_entries)
        self.assertIn('<span class="chip">主要词库</span>', markup)
        self.assertIn("<p>结构；构造</p>", markup)


if __name__ == "__main__":
    unittest.main()
