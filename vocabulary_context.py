"""Shared application context and navigation requests for vocabulary views."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QSettings, Signal

from dictionary_library import DictionaryLibrary
from dictionary_search import DictionarySearchService
from vocabulary_store import FavoriteSource, Textbook, VocabularyStore


@dataclass(frozen=True)
class WordDetailRequest:
    """Describe one word-detail navigation independently of its UI entry point."""

    word: str
    source: Textbook | int | None = None
    chapter: str | None = None
    source_entry: dict | None = None
    sense_id: str | None = None
    fallback_to_global: bool = False
    autoplay: bool = False
    sentence: str = ""
    favorite_source: FavoriteSource | None = None

    @property
    def is_lookup(self) -> bool:
        return bool(self.word) and (self.source is None or self.fallback_to_global)


class WordNoteEvents(QObject):
    changed = Signal()


@dataclass
class VocabularyContext:
    """Dependencies shared by textbook browsing and global dictionary lookup."""

    store: VocabularyStore
    settings: QSettings | None = None
    search: DictionarySearchService = field(init=False)
    primary_library: DictionaryLibrary | None = None
    libraries: tuple[DictionaryLibrary, ...] = field(init=False, default=())
    note_events: WordNoteEvents = field(init=False, default_factory=WordNoteEvents)

    def __post_init__(self):
        directory = self.store.path.parent / (self.store.path.name + ".dictionaries")
        libraries = []
        for path in sorted(directory.glob("*.library.sqlite")):
            try:
                libraries.append(DictionaryLibrary(path))
            except (OSError, ValueError, sqlite3.Error):
                continue
        if self.primary_library is not None and all(
            library.path != self.primary_library.path for library in libraries
        ):
            libraries.append(self.primary_library)
        preferred = (
            self.settings.value("vocabulary/primaryLibrary", "", type=str)
            if self.settings is not None else ""
        )
        if self.primary_library is None and libraries:
            self.primary_library = next(
                (library for library in libraries if library.id == preferred), libraries[0]
            )
        self.libraries = tuple(libraries)
        if self.primary_library is not None and self.settings is not None and not preferred:
            self.settings.setValue("vocabulary/primaryLibrary", self.primary_library.id)
        self.search = DictionarySearchService(self.store, primary_library=self.primary_library)

    def set_primary_library(self, library_id: str) -> None:
        library = next((item for item in self.libraries if item.id == library_id), None)
        if library is None:
            raise ValueError(f"找不到词库：{library_id}")
        self.primary_library = library
        self.search.primary_library = library
        if self.settings is not None:
            self.settings.setValue("vocabulary/primaryLibrary", library.id)
