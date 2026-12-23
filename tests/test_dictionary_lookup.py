import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QLabel

from desktop_dictionary import DictionaryLookupWorkspace
from desktop_vocabulary import WordDetail
from dictionary_search import DictionarySearchResults, WordSearchResult
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import VocabularyStore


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
        with patch.object(WordDetail, "_next_accent"):
            self.workspace = DictionaryLookupWorkspace(self.context)
        self.addCleanup(self.workspace.close)

    def test_lists_words_and_opens_shared_detail(self):
        self.context.search.search.return_value = DictionarySearchResults(
            words=(WordSearchResult("structure", ("导入词典",)),),
        )
        self.workspace.search.setText("str")

        self.workspace._search_now()

        self.assertEqual(self.workspace.results.count(), 2)
        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="structure"))

    def test_return_can_directly_query_an_unindexed_word(self):
        self.context.search.search.return_value = DictionarySearchResults(())
        self.workspace.search.setText("unindexed")

        self.workspace._open_from_keyboard()

        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="unindexed"))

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
        visible_parts = {
            label.objectName(): label.text()
            for label in self.workspace.detail.definition_card.findChildren(QLabel)
        }
        self.assertEqual(visible_parts["vocabDefinitionSource"], "主要词库")
        self.assertEqual(visible_parts["vocabDefinitionTranslation"], "结构；构造")


if __name__ == "__main__":
    unittest.main()
