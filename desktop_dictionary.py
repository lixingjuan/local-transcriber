"""Global dictionary lookup workspace."""

from __future__ import annotations

import sqlite3

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QSplitter, QVBoxLayout, QWidget,
)

from desktop_collocations import CollocationTranslation
from desktop_tree import SIDEBAR_LAYOUT_MARGINS, SIDEBAR_LAYOUT_SPACING
from desktop_vocabulary import VOCABULARY_STYLE, WordDetail
from dictionary_search import CollocationSearchResult, WordSearchResult
from vocabulary_context import VocabularyContext, WordDetailRequest


class DictionaryLookupWorkspace(QSplitter):
    """Search all active word and collocation sources from one entry point."""

    play_requested = Signal()
    SEARCH_DEBOUNCE_MS = 160
    RESULT_ROLE = Qt.ItemDataRole.UserRole

    def __init__(
        self, context: VocabularyContext, *, translator: CollocationTranslation | None = None,
    ):
        super().__init__(Qt.Orientation.Horizontal)
        self.context = context
        self.loaded = False
        self.setChildrenCollapsible(False)
        self.setStyleSheet(VOCABULARY_STYLE)

        sidebar = QWidget()
        sidebar.setObjectName("vocabSidebar")
        sidebar.setMinimumWidth(240)
        left = QVBoxLayout(sidebar)
        left.setContentsMargins(*SIDEBAR_LAYOUT_MARGINS)
        left.setSpacing(SIDEBAR_LAYOUT_SPACING)

        heading = QLabel("全局查词")
        heading.setObjectName("vocabSectionHeading")
        left.addWidget(heading)

        self.search = QLineEdit()
        self.search.setObjectName("vocabSearch")
        self.search.setAccessibleName("全局查词")
        self.search.setPlaceholderText("输入单词或词语搭配")
        self.search.setClearButtonEnabled(True)
        left.addWidget(self.search)

        self.status = QLabel("输入单词或词语搭配开始查询")
        self.status.setObjectName("vocabSecondary")
        self.status.setWordWrap(True)
        left.addWidget(self.status)

        self.results = QListWidget()
        self.results.setObjectName("vocabWords")
        self.results.setAccessibleName("查词结果")
        self.results.setWordWrap(True)
        left.addWidget(self.results, 1)
        self.addWidget(sidebar)

        self.detail = WordDetail(context, translator=translator)
        self.detail.play_requested.connect(self.play_requested)
        self.addWidget(self.detail)
        self.setStretchFactor(1, 1)
        self.setSizes([280, 700])

        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(self.SEARCH_DEBOUNCE_MS)
        self.search_timer.timeout.connect(self._search_now)
        self.search.textChanged.connect(self._schedule_search)
        self.search.returnPressed.connect(self._open_from_keyboard)
        self.results.currentItemChanged.connect(self._show_result)
        self.detail.show_request(WordDetailRequest(word=""))

    def ensure_loaded(self) -> None:
        if self.loaded:
            self.search.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        try:
            self.context.store.install_samples()
        except (OSError, sqlite3.Error) as error:
            self.status.setText(f"无法打开本地词典：{error}")
        else:
            self.loaded = True
        self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def _schedule_search(self, text: str) -> None:
        self.search_timer.stop()
        if not text.strip():
            self.results.clear()
            self.status.setText("输入单词或词语搭配开始查询")
            self.detail.show_request(WordDetailRequest(word=""))
            return
        self.search_timer.start()

    def _heading_item(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = QFont(item.font())
        font.setBold(True)
        item.setFont(font)
        self.results.addItem(item)

    def _result_item(self, text: str, result, sources: tuple[str, ...]) -> None:
        item = QListWidgetItem(text)
        item.setData(self.RESULT_ROLE, result)
        if sources:
            item.setToolTip(" · ".join(sources))
        self.results.addItem(item)

    def _search_now(self) -> None:
        query = self.search.text().strip()
        if not query:
            return
        results = self.context.search.search(query)
        self.results.blockSignals(True)
        self.results.clear()
        first = None
        if results.words:
            self._heading_item("单词")
            for result in results.words:
                self._result_item(result.word, result, result.sources)
                first = first or self.results.item(self.results.count() - 1)
        if results.collocations:
            self._heading_item("词语搭配")
            for result in results.collocations:
                label = result.text
                if result.translation:
                    label += f"\n{result.translation}"
                self._result_item(label, result, result.sources)
                first = first or self.results.item(self.results.count() - 1)
        self.results.blockSignals(False)
        count = len(results.words) + len(results.collocations)
        self.status.setText(f"找到 {count} 条结果" if count else "没有匹配结果；按回车可直接查询这个词")
        if first is not None:
            self.results.setCurrentItem(first)
            self._show_result(first)

    def _show_result(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None:
            return
        result = current.data(self.RESULT_ROLE)
        if isinstance(result, (WordSearchResult, CollocationSearchResult)):
            self.detail.show_request(result.detail_request())

    def _open_from_keyboard(self) -> None:
        self.search_timer.stop()
        self._search_now()
        current = self.results.currentItem()
        if current is not None and current.data(self.RESULT_ROLE) is not None:
            self._show_result(current)
            return
        word = self.search.text().strip()
        if word:
            self.detail.show_request(WordDetailRequest(word=word))

    def stop_playback(self) -> None:
        self.detail.stop_playback()
