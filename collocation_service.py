"""Provider-based collocation queries shared by every vocabulary view."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from typing import Protocol

from vocabulary_store import VocabularyStore
from wordnet_graph import WordNetGraph, word_key


@dataclass(frozen=True)
class CollocationItem:
    text: str
    translation: str = ""
    pattern: str = ""
    register: str = ""
    frequency: str = ""
    example: str = ""
    example_translation: str = ""
    sources: tuple[str, ...] = ()
    meaning_en: str = ""
    primary_headword: str = ""
    targets: tuple[str, ...] = ()
    source_id: str = ""
    source_title: str = ""
    source_titles: tuple[str, ...] = ()
    source_order: int = 0
    personal_id: int | None = None
    personal_source: str = ""


@dataclass(frozen=True)
class ProviderResult:
    items: tuple[CollocationItem, ...] = ()
    error: str = ""
    unavailable: str = ""


@dataclass(frozen=True)
class CollocationHeadword:
    word: str
    source_id: str
    source_title: str


class CollocationProvider(Protocol):
    def load(self, word: str, sense_id: str | None = None) -> ProviderResult: ...

    def headwords(self) -> set[str] | None: ...

    def search(self, query: str, limit: int) -> ProviderResult: ...

    def search_headwords(self, query: str, limit: int) -> list[CollocationHeadword]: ...


class PersonalCollocationProvider:
    def __init__(self, store: VocabularyStore):
        self.store = store

    def load(self, word: str, sense_id: str | None = None) -> ProviderResult:
        del sense_id
        try:
            rows = self.store.personal_collocations(word)
        except (OSError, sqlite3.Error):
            return ProviderResult(error="无法读取我的搭配。")
        return ProviderResult(tuple(
            CollocationItem(
                text=row.text, translation=row.translation, example=row.example,
                primary_headword=word_key(word), targets=(word_key(word),),
                source_id="personal", source_title="我的搭配", source_titles=("我的搭配",),
                personal_id=row.id, personal_source=row.source,
            )
            for row in rows
        ))

    def headwords(self) -> set[str] | None:
        try:
            words = self.store.personal_collocation_headwords()
            return words or None
        except (OSError, sqlite3.Error):
            return None

    def search(self, query: str, limit: int) -> ProviderResult:
        try:
            rows = self.store.search_personal_collocations(query, limit)
        except (OSError, sqlite3.Error):
            return ProviderResult(error="无法搜索我的搭配。")
        return ProviderResult(tuple(CollocationItem(
            text=row.text, translation=row.translation, example=row.example,
            primary_headword=headword, targets=(headword,), source_id="personal",
            source_title="我的搭配", source_titles=("我的搭配",),
            personal_id=row.id, personal_source=row.source,
        ) for headword, row in rows))

    def search_headwords(self, query: str, limit: int) -> list[CollocationHeadword]:
        try:
            words = self.store.search_personal_collocation_headwords(query, limit)
        except (OSError, sqlite3.Error):
            return []
        return [CollocationHeadword(word, "personal", "我的搭配") for word in words]


class WordNetCollocationProvider:
    def __init__(self, dataset: WordNetGraph | None = None):
        self.dataset = dataset if dataset is not None else WordNetGraph()

    def load(self, word: str, sense_id: str | None = None) -> ProviderResult:
        if not self.dataset.path.is_file():
            return ProviderResult(unavailable="搭配词典需要本地词典索引。")
        try:
            rows = self.dataset.collocations(word, sense_id)
        except (OSError, sqlite3.Error):
            return ProviderResult(error="无法读取搭配词典。")
        return ProviderResult(tuple(CollocationItem(
            text=row.text, translation=row.translation, pattern=row.pattern,
            register=row.register, frequency=row.frequency, example=row.example,
            example_translation=row.example_translation, sources=row.sources,
            meaning_en=row.meaning_en, primary_headword=word_key(word),
            targets=(word_key(word),), source_id="builtin", source_title="内置搭配",
            source_titles=("内置搭配",),
        ) for row in rows))

    def headwords(self) -> set[str] | None:
        try:
            return self.dataset.collocation_headwords()
        except (OSError, sqlite3.Error):
            return None

    def search(self, query: str, limit: int) -> ProviderResult:
        try:
            rows = self.dataset.search_collocations(query, limit)
        except (OSError, sqlite3.Error):
            return ProviderResult(error="无法搜索内置搭配。")
        return ProviderResult(tuple(CollocationItem(
            text=row.text, translation=row.translation, pattern=row.pattern,
            register=row.register, frequency=row.frequency, example=row.example,
            example_translation=row.example_translation, sources=row.sources,
            meaning_en=row.meaning_en, primary_headword=word_key(headword),
            targets=(word_key(headword),), source_id="builtin", source_title="内置搭配",
            source_titles=("内置搭配",),
        ) for headword, row in rows))

    def search_headwords(self, query: str, limit: int) -> list[CollocationHeadword]:
        key = word_key(query)
        if not key:
            return []
        words = self.headwords()
        if words is None:
            return []
        matched = sorted((word for word in words if word.startswith(key)), key=lambda word: (word != key, word))
        return [CollocationHeadword(word, "builtin", "内置搭配") for word in matched[:limit]]


@dataclass(frozen=True)
class CollocationQueryResult:
    items: tuple[CollocationItem, ...]
    errors: tuple[str, ...]
    missing_translations: tuple[str, ...]


class CollocationService:
    def __init__(self, store: VocabularyStore, providers: list[CollocationProvider] | None = None):
        self.store = store
        self.providers = providers if providers is not None else [
            PersonalCollocationProvider(store), WordNetCollocationProvider(),
        ]

    def add_provider(self, provider: CollocationProvider) -> None:
        if provider not in self.providers:
            self.providers.append(provider)

    def remove_provider(self, provider: CollocationProvider) -> None:
        if provider in self.providers:
            self.providers.remove(provider)

    @staticmethod
    def _combine(results: list[ProviderResult]) -> list[CollocationItem]:
        personal = [item for result in results for item in result.items if item.personal_id is not None]
        shared = {}
        for result in results:
            for item in result.items:
                if item.personal_id is not None:
                    continue
                key = word_key(item.text)
                base = shared.get(key)
                if base is None:
                    shared[key] = item
                    continue
                shared[key] = replace(
                    base,
                    translation=base.translation or item.translation,
                    pattern=base.pattern or item.pattern,
                    register=base.register or item.register,
                    frequency=base.frequency or item.frequency,
                    example=base.example or item.example,
                    example_translation=base.example_translation or item.example_translation,
                    sources=tuple(dict.fromkeys((*base.sources, *item.sources))),
                    meaning_en=base.meaning_en or item.meaning_en,
                    targets=tuple(dict.fromkeys((*base.targets, *item.targets))),
                    source_titles=tuple(dict.fromkeys((
                        *(base.source_titles or ((base.source_title,) if base.source_title else ())),
                        *(item.source_titles or ((item.source_title,) if item.source_title else ())),
                    ))),
                )
        rows = []
        for item in personal:
            base = shared.pop(word_key(item.text), None)
            rows.append(replace(
                item,
                translation=item.translation or (base.translation if base else ""),
                example=item.example or (base.example if base else ""),
                example_translation=(base.example_translation if base and not item.example else ""),
                sources=base.sources if base else (),
                meaning_en=base.meaning_en if base else "",
                targets=tuple(dict.fromkeys((*item.targets, *(base.targets if base else ())))),
                source_titles=tuple(dict.fromkeys((
                    *(item.source_titles or ((item.source_title,) if item.source_title else ())),
                    *((base.source_titles or ((base.source_title,) if base.source_title else ())) if base else ()),
                ))),
            ))
        rows.extend(shared.values())
        return rows

    def _cached_translations(self, rows: list[CollocationItem]) -> tuple[list[CollocationItem], bool]:
        phrases = [row.text for row in rows if not row.translation]
        try:
            cached = self.store.collocation_translations(phrases)
        except (OSError, sqlite3.Error):
            return rows, False
        return [
            replace(row, translation=cached[row.text])
            if not row.translation and row.text in cached else row
            for row in rows
        ], True

    def for_word(self, word: str, sense_id: str | None = None) -> CollocationQueryResult:
        results = [provider.load(word, sense_id) for provider in self.providers]
        errors = [result.error for result in results if result.error]
        rows = self._combine(results)
        if not rows:
            unavailable = next((result.unavailable for result in results if result.unavailable), "")
            if unavailable:
                errors.append(unavailable)
            if not errors:
                errors.append(f"暂未收录「{word}」的搭配与例句")

        rows, cache_available = self._cached_translations(rows)
        if not cache_available:
            errors.append("无法读取已保存的搭配译文。")
        missing = tuple(row.text for row in rows if not row.translation)
        return CollocationQueryResult(tuple(rows), tuple(errors), missing)

    def search(self, query: str, limit: int = 50) -> list[CollocationItem]:
        key = word_key(query)
        if not key:
            return []
        results = [provider.search(key, limit) for provider in self.providers]
        rows, _ = self._cached_translations(self._combine(results))
        rows.sort(key=lambda item: (word_key(item.text) != key, len(item.text), item.text.casefold()))
        return rows[:limit]

    def search_headwords(self, query: str, limit: int = 50) -> list[CollocationHeadword]:
        key = word_key(query)
        if not key:
            return []
        rows = [row for provider in self.providers for row in provider.search_headwords(key, limit)]
        return rows[:limit]

    def headwords(self) -> set[str] | None:
        combined: set[str] = set()
        available = False
        for provider in self.providers:
            words = provider.headwords()
            if words is not None:
                available = True
                combined.update(words)
        return combined if available else None
