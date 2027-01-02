"""Global dictionary lookup workspace."""

from __future__ import annotations

import sqlite3

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel, QLineEdit, QListWidgetItem, QWidget

from desktop_tree import SidebarLayout, SidebarSplitter, StickySectionList
from desktop_vocabulary import VOCABULARY_STYLE, WordDetail
from dictionary_search import WordSearchResult
from vocabulary_context import VocabularyContext, WordDetailRequest
from word_utils import word_key


class DictionaryLookupWorkspace(SidebarSplitter):
    """Search the active primary dictionary from one entry point."""

    play_requested = Signal()
    SEARCH_DEBOUNCE_MS = 300
    RESULT_ROLE = Qt.ItemDataRole.UserRole

    def __init__(
        self, context: VocabularyContext,
    ):
        super().__init__(Qt.Orientation.Horizontal)
        self.context = context
        self.setChildrenCollapsible(False)
        self.setStyleSheet(VOCABULARY_STYLE)

        sidebar = QWidget()
        sidebar.setObjectName("vocabSidebar")
        sidebar.setMinimumWidth(240)
        left = SidebarLayout(sidebar)
        controls = left.add_controls()

        heading = QLabel("全局查词")
        heading.setObjectName("vocabSectionHeading")
        controls.addWidget(heading)

        self.search = QLineEdit()
        self.search.setObjectName("vocabSearch")
        self.search.setAccessibleName("全局查词")
        self.search.setPlaceholderText("输入单词或词语搭配")
        self.search.setClearButtonEnabled(True)
        controls.addWidget(self.search)

        self.status = QLabel()
        self.status.setObjectName("vocabSecondary")
        self.status.setWordWrap(True)
        self.status.hide()
        controls.addWidget(self.status)

        self.results = StickySectionList()
        self.results.setObjectName("vocabWords")
        self.results.setAccessibleName("生词本")
        self.results.setWordWrap(True)
        left.add_view(self.results)
        self.addWidget(sidebar)

        self.detail = WordDetail(context)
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
        self.results.itemClicked.connect(self._open_result)
        self.detail.favorite_changed.connect(self._favorite_changed)
        self.detail.show_request(WordDetailRequest(word=""))

    def ensure_loaded(self) -> None:
        if not self.search.text().strip():
            self._show_favorites()
        self.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _show_favorites(self) -> None:
        self.results.setAccessibleName("生词本")
        with QSignalBlocker(self.results):
            self.results.clear()
            try:
                words = self.context.store.favorite_words_by_recency()
            except (OSError, sqlite3.Error) as error:
                self._set_status(f"无法读取生词本：{error}")
                return
            for word in words:
                self._result_item(WordSearchResult(word, ()))
            matches = self.results.findItems(self.detail.current_word, Qt.MatchFlag.MatchExactly)
            if matches:
                self.results.setCurrentItem(matches[0])
        self._set_status("" if words else "生词本暂无单词")

    def _favorite_changed(self, _word: str, _favorite: bool) -> None:
        self.refresh_favorites()

    def refresh_favorites(self) -> None:
        if not self.search.text().strip():
            self._show_favorites()

    def _schedule_search(self, text: str) -> None:
        self.search_timer.stop()
        if not text.strip():
            self.detail.show_request(WordDetailRequest(word=""))
            self._show_favorites()
            return
        self.results.clear()
        self.results.setAccessibleName("查词结果")
        self._set_status("正在查词…")
        self.search_timer.start()

    def _heading_item(self, text: str) -> QListWidgetItem:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setData(StickySectionList.section_role, True)
        font = QFont(item.font())
        font.setBold(True)
        item.setFont(font)
        self.results.addItem(item)
        return item

    def _result_item(self, result: WordSearchResult) -> QListWidgetItem:
        item = QListWidgetItem(result.word)
        item.setData(self.RESULT_ROLE, result)
        if result.sources:
            item.setToolTip(" · ".join(result.sources))
        self.results.addItem(item)
        return item

    def _search_now(self) -> None:
        query = self.search.text().strip()
        if not query:
            return
        results = self.context.search.search(query)
        first = None
        with QSignalBlocker(self.results):
            self.results.clear()
            if results.words:
                heading = self._heading_item("单词")
                parent_row = self.results.row(heading)
                for result in results.words:
                    item = self._result_item(result)
                    item.setData(StickySectionList.parent_section_role, parent_row)
                    first = first or item
        count = len(results.words)
        if count:
            self._set_status(f"找到 {count} 条结果")
        elif self.context.primary_library is None:
            self._set_status("尚未安装主要词库")
        else:
            self._set_status("没有匹配结果；按回车可直接查询这个词")
        if first is not None:
            self.results.setCurrentItem(first)
            if word_key(results.words[0].word) == word_key(query):
                self.detail.add_to_favorites()

    def _show_result(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None:
            return
        result = current.data(self.RESULT_ROLE)
        if isinstance(result, WordSearchResult):
            self.detail.show_request(result.detail_request())

    def _open_result(self, item: QListWidgetItem) -> None:
        result = item.data(self.RESULT_ROLE)
        if isinstance(result, WordSearchResult):
            request = result.detail_request()
            if self.detail.current_request != request:
                self.detail.show_request(request)
            self.detail.play_pronunciations()

    def _open_from_keyboard(self) -> None:
        self.search_timer.stop()
        self._search_now()
        current = self.results.currentItem()
        if current is not None and current.data(self.RESULT_ROLE) is not None:
            self._open_result(current)
            return
        word = self.search.text().strip()
        if word:
            self.detail.show_request(WordDetailRequest(word=word, autoplay=True))

    def stop_playback(self) -> None:
        self.detail.stop_playback()
