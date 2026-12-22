import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from dictionary_library import DictionaryLibraryEntry
from dictionary_search import DictionarySearchService
from vocabulary_context import WordDetailRequest
from vocabulary_store import VocabularyStore


class DictionarySearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")

    def test_primary_library_is_the_only_global_search_source(self):
        library = Mock()
        library.title = "ECDICT 基础版"
        library.search.return_value = ["structure", "structured"]
        search = DictionarySearchService(self.store, primary_library=library)

        results = search.search("str")

        self.assertEqual([row.word for row in results.words], ["structure", "structured"])
        self.assertEqual(results.words[0].sources, ("ECDICT 基础版",))
        self.assertEqual(results.words[0].detail_request(), WordDetailRequest(word="structure"))

    def test_empty_query_does_not_call_library(self):
        library = Mock()
        search = DictionarySearchService(self.store, primary_library=library)

        results = search.search("   ")

        self.assertEqual(results.words, ())
        library.search.assert_not_called()

    def test_missing_primary_library_has_no_fallback_sources(self):
        search = DictionarySearchService(self.store)

        self.assertEqual(search.search("structure").words, ())
        self.assertEqual(search.word_details("structure"), ([], []))

    def test_primary_library_supplies_full_dictionary_detail(self):
        library = Mock()
        library.title = "ECDICT 基础版"
        library.lookup.return_value = [DictionaryLibraryEntry(
            "structure", "ˈstrʌktʃə", "a whole made of parts", "结构", "n:90/v:10",
            3, 1, "cet4 ielts", 1234, 567, "s:structures", "", "",
        )]
        search = DictionarySearchService(self.store, primary_library=library)

        entries, recordings = search.word_details("structure")

        self.assertEqual(recordings, [])
        self.assertEqual(entries[0][0:2], ("ECDICT 基础版", "ˈstrʌktʃə"))
        self.assertIn("结构", entries[0][2])
        self.assertIn("柯林斯：3 星", entries[0][2])
        self.assertIn("词形：s:structures", entries[0][2])


if __name__ == "__main__":
    unittest.main()
