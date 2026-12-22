"""Application-wide registry for imported vocabulary dictionaries."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from collocation_service import CollocationService
from oxford_collocations import OxfordCollocationProvider


@dataclass(frozen=True)
class DictionaryDescriptor:
    id: str
    title: str
    kind: str
    path: Path


class DictionaryRegistry(QObject):
    changed = Signal()

    def __init__(self, directory: Path, collocations: CollocationService):
        super().__init__()
        self.directory = Path(directory)
        self.collocations = collocations
        self._collocation_providers: dict[str, OxfordCollocationProvider] = {}
        self._hidden: set[str] = set()
        self._load()

    def _load(self) -> None:
        for path in sorted(self.directory.glob("*.collocations.sqlite")):
            try:
                self.register(OxfordCollocationProvider(path), notify=False)
            except (OSError, ValueError):
                continue

    def register(self, provider: OxfordCollocationProvider, *, notify: bool = True) -> None:
        identifier = provider.path.name
        previous = self._collocation_providers.get(identifier)
        if previous is not None:
            self.collocations.remove_provider(previous)
        self._collocation_providers[identifier] = provider
        if identifier not in self._hidden:
            self.collocations.add_provider(provider)
        if notify:
            self.changed.emit()

    def descriptors(self) -> list[DictionaryDescriptor]:
        return [
            DictionaryDescriptor(identifier, provider.title, "collocation", provider.path)
            for identifier, provider in self._collocation_providers.items()
        ]

    def set_hidden(self, hidden: set[str]) -> None:
        self._hidden = set(hidden)
        for identifier, provider in self._collocation_providers.items():
            if identifier in self._hidden:
                self.collocations.remove_provider(provider)
            else:
                self.collocations.add_provider(provider)

    def contains_path(self, path: Path) -> bool:
        return path.name in self._collocation_providers
