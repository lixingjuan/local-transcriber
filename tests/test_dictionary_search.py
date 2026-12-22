import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from collocation_service import (
    CollocationHeadword, CollocationItem, CollocationService, ProviderResult,
)
from dictionary_search import DictionarySearchService
from vocabulary_context import WordDetailRequest
from vocabulary_store import VocabularyStore
from vocabulary_store import Textbook


class SearchProvider:
    def __init__(self, items, headwords):
        self.items = tuple(items)
        self.words = tuple(headwords)

    def load(self, word, sense_id=None):
        return ProviderResult(tuple(item for item in self.items if item.primary_headword == word))

    def headwords(self):
        return set(self.words)

    def search(self, query, limit):
        return ProviderResult(tuple(
            item for item in self.items if item.text.casefold().startswith(query)
        )[:limit])

    def search_headwords(self, query, limit):
        return [
            CollocationHeadword(word, "oxford", "牛津搭配测试")
            for word in self.words if word.startswith(query)
        ][:limit]


class DictionarySearchTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")
        with closing(self.store.connect()) as db, db:
            dictionary = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES ('导入课本', 'csv')"
            ).lastrowid
            db.executemany(
                "INSERT INTO entries VALUES (?, ?, '', '', '')",
                ((dictionary, "structure"), (dictionary, "structures")),
            )
        self.provider = SearchProvider([
            CollocationItem(
                "rigid structure", "坚固的结构", primary_headword="structure",
                source_id="oxford", source_title="牛津搭配测试",
                source_titles=("牛津搭配测试",),
            ),
            CollocationItem(
                "rigid system", "僵化的体系", primary_headword="system",
                source_id="oxford", source_title="牛津搭配测试",
                source_titles=("牛津搭配测试",),
            ),
        ], ["structure", "system"])
        self.collocations = CollocationService(self.store, [self.provider])
        self.wordnet = Mock()
        self.wordnet.search_words.return_value = ["structure", "structuralism"]
        self.search = DictionarySearchService(
            self.store, self.collocations, wordnet=self.wordnet, textbooks=(),
        )

    def test_merges_word_sources_and_ranks_exact_word_first(self):
        results = self.search.search("structure")

        self.assertEqual([result.word for result in results.words], ["structure", "structures", "structuralism"])
        exact = results.words[0]
        self.assertEqual(exact.sources, ("导入课本", "Open English WordNet", "牛津搭配测试"))
        self.assertEqual(exact.detail_request(), WordDetailRequest(word="structure"))

    def test_collocation_result_opens_primary_word_and_focuses_phrase(self):
        result, = self.search.search("rigid str").collocations

        self.assertEqual((result.text, result.translation), ("rigid structure", "坚固的结构"))
        self.assertEqual(result.sources, ("牛津搭配测试",))
        self.assertEqual(result.detail_request(), WordDetailRequest(
            word="structure", focused_collocation="rigid structure",
        ))

    def test_empty_query_does_not_call_providers(self):
        self.wordnet.reset_mock()

        results = self.search.search("   ")

        self.assertEqual((results.words, results.collocations), ((), ()))
        self.wordnet.search_words.assert_not_called()

    def test_result_limit_applies_independently_to_words_and_collocations(self):
        results = self.search.search("s", limit=1)

        self.assertEqual(len(results.words), 1)
        self.assertEqual(len(results.collocations), 0)

    def test_global_details_merge_imported_dictionary_entries(self):
        with closing(self.store.connect()) as db, db:
            dictionary = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES ('第二本词典', 'csv')"
            ).lastrowid
            db.execute(
                "INSERT INTO entries VALUES (?, 'Structure', 'ˈstrʌktʃə', '结构', '')",
                (dictionary,),
            )

        entries, recordings = self.store.global_details("structure")

        self.assertIn(("第二本词典", "ˈstrʌktʃə", "结构"), entries)
        self.assertEqual(recordings, [])

    def test_word_details_include_textbook_gloss_as_a_supplement(self):
        textbook = Mock(spec=Textbook)
        textbook.title = "词汇课本"
        textbook.by_word = {
            "structure": [{"term": "structure", "phonetic": "ˈstrʌktʃə", "gloss": "结构"}],
        }
        search = DictionarySearchService(
            self.store, self.collocations, wordnet=self.wordnet, textbooks=(textbook,),
        )

        entries, _recordings = search.word_details("Structure")

        self.assertIn(("词汇课本", "ˈstrʌktʃə", "结构"), entries)


if __name__ == "__main__":
    unittest.main()
