"""Search and render entries from the active primary dictionary."""

from __future__ import annotations

from dataclasses import dataclass

from dictionary_library import DictionaryLibrary, DictionaryLibraryEntry
from vocabulary_store import VocabularyStore
from word_utils import word_key


@dataclass(frozen=True)
class WordSearchResult:
    word: str
    sources: tuple[str, ...]

    def detail_request(self):
        from vocabulary_context import WordDetailRequest
        return WordDetailRequest(word=self.word)


@dataclass(frozen=True)
class DictionarySearchResults:
    words: tuple[WordSearchResult, ...]


class DictionarySearchService:
    def __init__(
        self, store: VocabularyStore, *, primary_library: DictionaryLibrary | None = None,
    ):
        self.store = store
        self.primary_library = primary_library

    @staticmethod
    def _library_meaning(entry: DictionaryLibraryEntry) -> str:
        sections = []
        translation = entry.translation.replace(r"\n", "\n").strip()
        definition = entry.definition.replace(r"\n", "\n").strip()
        if translation:
            sections.append(translation)
        if definition:
            sections.append(definition)
        labels = []
        if entry.pos:
            labels.append(f"词性分布：{entry.pos}")
        if entry.collins:
            labels.append(f"柯林斯：{entry.collins} 星")
        if entry.oxford:
            labels.append("牛津核心词")
        if entry.tag:
            labels.append(f"标签：{entry.tag}")
        if entry.bnc:
            labels.append(f"BNC 词频：{entry.bnc:,}")
        if entry.frq:
            labels.append(f"当代词频：{entry.frq:,}")
        if entry.exchange:
            labels.append(f"词形：{entry.exchange}")
        if labels:
            sections.append("\n".join(labels))
        return "\n\n".join(sections)

    def word_details(self, word: str):
        """Return details from the selected primary library only."""
        if self.primary_library is not None:
            entries = self.primary_library.lookup(word)
            return [
                (self.primary_library.title, entry.phonetic, self._library_meaning(entry))
                for entry in entries
            ], []
        return [], []

    def search(self, query: str, limit: int = 50) -> DictionarySearchResults:
        key = word_key(query)
        if not key or limit <= 0:
            return DictionarySearchResults(())

        if self.primary_library is not None:
            words = self.primary_library.search(key, limit)
            return DictionarySearchResults(tuple(
                WordSearchResult(word, (self.primary_library.title,)) for word in words
            ))
        return DictionarySearchResults(())
