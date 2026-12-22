import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from desktop_dictionary import DictionaryLookupWorkspace
from desktop_vocabulary import WordDetail
from dictionary_search import (
    CollocationSearchResult, DictionarySearchResults, WordSearchResult,
)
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

    def test_lists_words_and_collocations_and_opens_shared_detail(self):
        self.context.search.search.return_value = DictionarySearchResults(
            words=(WordSearchResult("structure", ("导入词典",)),),
            collocations=(CollocationSearchResult(
                "rigid structure", "坚固的结构", "structure", ("牛津搭配",),
            ),),
        )
        self.workspace.search.setText("str")

        self.workspace._search_now()

        self.assertEqual(self.workspace.results.count(), 4)
        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="structure"))
        self.workspace.results.setCurrentRow(3)
        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(
            word="structure", focused_collocation="rigid structure",
        ))

    def test_return_can_directly_query_an_unindexed_word(self):
        self.context.search.search.return_value = DictionarySearchResults((), ())
        self.workspace.search.setText("unindexed")

        self.workspace._open_from_keyboard()

        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="unindexed"))

    def test_typing_debounces_search_but_return_searches_immediately(self):
        self.context.search.search.return_value = DictionarySearchResults((), ())

        self.workspace.search.setText("str")

        self.assertTrue(self.workspace.search_timer.isActive())
        self.context.search.search.assert_not_called()

        self.workspace.search.returnPressed.emit()

        self.assertFalse(self.workspace.search_timer.isActive())
        self.context.search.search.assert_called_once_with("str")

    def test_global_detail_displays_imported_definition(self):
        with closing(self.store.connect()) as db, db:
            dictionary = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES ('我的词典', 'csv')"
            ).lastrowid
            db.execute(
                "INSERT INTO entries VALUES (?, 'structure', 'ˈstrʌktʃə', '结构；构造', '')",
                (dictionary,),
            )

        self.workspace.detail.show_request(WordDetailRequest(word="structure"))

        self.assertIn("我的词典", self.workspace.detail.meaning.text())
        self.assertIn("结构；构造", self.workspace.detail.meaning.text())


if __name__ == "__main__":
    unittest.main()
