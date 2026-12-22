"""Unified local search for dictionary headwords and collocations."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from collocation_service import CollocationService
from vocabulary_store import DATA, Textbook, VocabularyStore
from wordnet_graph import WordNetGraph, word_key


@dataclass(frozen=True)
class WordSearchResult:
    word: str
    sources: tuple[str, ...]

    def detail_request(self):
        from vocabulary_context import WordDetailRequest
        return WordDetailRequest(word=self.word)


@dataclass(frozen=True)
class CollocationSearchResult:
    text: str
    translation: str
    primary_headword: str
    sources: tuple[str, ...]

    def detail_request(self):
        from vocabulary_context import WordDetailRequest
        return WordDetailRequest(
            word=self.primary_headword,
            focused_collocation=self.text,
        )


@dataclass(frozen=True)
class DictionarySearchResults:
    words: tuple[WordSearchResult, ...]
    collocations: tuple[CollocationSearchResult, ...]


class DictionarySearchService:
    def __init__(
        self, store: VocabularyStore, collocations: CollocationService,
        *, wordnet: WordNetGraph | None = None, textbooks: tuple[Textbook, ...] | None = None,
    ):
        self.store = store
        self.collocations = collocations
        self.wordnet = wordnet if wordnet is not None else WordNetGraph()
        self.textbooks = textbooks if textbooks is not None else (
            Textbook(DATA / "ielts-zhenjing.json"),
        )

    @staticmethod
    def _add_word(results, word, sources):
        key = word_key(word)
        if not key:
            return
        current = results.get(key)
        if current is None:
            results[key] = [word, list(sources)]
            return
        current[1].extend(source for source in sources if source not in current[1])

    def word_details(self, word: str):
        """Merge definitions from imported dictionaries and bundled word lists."""
        entries, recordings = self.store.global_details(word)
        combined = list(entries)
        key = word_key(word)
        for book in self.textbooks:
            for entry in book.by_word.get(key, ()):
                row = (
                    book.title,
                    str(entry.get("phonetic", "")),
                    str(entry.get("gloss", "")),
                )
                if row not in combined:
                    combined.append(row)
        return combined, recordings

    def search(self, query: str, limit: int = 50) -> DictionarySearchResults:
        key = word_key(query)
        if not key or limit <= 0:
            return DictionarySearchResults((), ())

        words = {}
        for book in self.textbooks:
            for lookup, entries in book.by_word.items():
                if lookup.startswith(key):
                    self._add_word(words, entries[0]["term"], (book.title,))
        try:
            stored_words = self.store.search_dictionary_words(key, limit)
        except (OSError, ValueError, sqlite3.Error):
            stored_words = []
        for word, sources in stored_words:
            self._add_word(words, word, sources)
        try:
            wordnet_words = self.wordnet.search_words(key, limit)
        except (OSError, ValueError, sqlite3.Error):
            wordnet_words = []
        for word in wordnet_words:
            self._add_word(words, word, ("Open English WordNet",))
        for headword in self.collocations.search_headwords(key, limit):
            self._add_word(words, headword.word, (headword.source_title,))

        word_results = [WordSearchResult(word, tuple(sources)) for word, sources in words.values()]
        word_results.sort(key=lambda result: (
            word_key(result.word) != key, len(result.word), result.word.casefold(),
        ))

        collocation_results = []
        for item in self.collocations.search(key, limit):
            if not item.primary_headword:
                continue
            sources = item.source_titles or ((item.source_title,) if item.source_title else ())
            collocation_results.append(CollocationSearchResult(
                item.text, item.translation, item.primary_headword, sources,
            ))
        collocation_results.sort(key=lambda result: (
            word_key(result.text) != key, len(result.text), result.text.casefold(),
        ))
        return DictionarySearchResults(
            tuple(word_results[:limit]), tuple(collocation_results[:limit]),
        )
