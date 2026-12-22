"""Shared application context and navigation requests for vocabulary views."""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QSettings

from collocation_service import CollocationService
from dictionary_search import DictionarySearchService
from dictionary_registry import DictionaryRegistry
from vocabulary_store import Textbook, VocabularyStore


@dataclass(frozen=True)
class WordDetailRequest:
    """Describe one word-detail navigation independently of its UI entry point."""

    word: str
    source: Textbook | int | None = None
    chapter: str | None = None
    source_entry: dict | None = None
    sense_id: str | None = None
    focused_collocation: str | None = None
    fallback_to_global: bool = False
    autoplay: bool = False

    @property
    def is_lookup(self) -> bool:
        return bool(self.word) and (self.source is None or self.fallback_to_global)


@dataclass
class VocabularyContext:
    """Dependencies shared by textbook browsing and global dictionary lookup."""

    store: VocabularyStore
    settings: QSettings | None = None
    collocations: CollocationService = field(init=False)
    dictionaries: DictionaryRegistry = field(init=False)
    search: DictionarySearchService = field(init=False)

    def __post_init__(self):
        self.collocations = CollocationService(self.store)
        directory = self.store.path.parent / (self.store.path.name + ".dictionaries")
        self.dictionaries = DictionaryRegistry(directory, self.collocations)
        self.search = DictionarySearchService(self.store, self.collocations)
