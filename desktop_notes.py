"""Read the shared Shengji notes library from the desktop app."""

import re
from pathlib import Path

from PySide6.QtCore import QPoint, QStandardPaths, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QTextBrowser,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop_epub import EPUBBook, EPUBError, read_epub
from desktop_tree import SIDEBAR_LAYOUT_MARGINS, SIDEBAR_LAYOUT_SPACING, SidebarSplitter, SidebarTree
from mac_translation import MacTranslation, TranslationCache, supported as mac_translation_supported


class NotesPreview(QTextBrowser):
    word_lookup_requested = Signal(str, QPoint)
    LOOKUP_WORD = re.compile(r"[A-Za-z]+(?:['\N{RIGHT SINGLE QUOTATION MARK}-][A-Za-z]+)*")

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root.resolve()
        self._epub_resources: dict[str, QImage] = {}
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open_anchor)

    def set_epub(
        self, book: EPUBBook, translations: dict[str, str] | None = None, *, show_translations: bool = True,
    ) -> None:
        self._epub_resources = {
            name: image for name, data in book.resources.items()
            if not (image := QImage.fromData(data)).isNull()
        }
        self.document().setBaseUrl(QUrl())
        self.setHtml(book.render(translations or {}, show_translations=show_translations))
        self.moveCursor(QTextCursor.MoveOperation.Start)

    def clear_epub(self) -> None:
        self._epub_resources.clear()

    def loadResource(self, resource_type, url):  # type: ignore[no-untyped-def]
        if url.scheme() == "epub-resource":
            return self._epub_resources.get(url.toString())
        resolved = self.document().baseUrl().resolved(url)
        if resolved.isLocalFile() and Path(resolved.toLocalFile()).resolve().is_relative_to(self.root):
            return super().loadResource(resource_type, resolved)
        return None

    def _open_anchor(self, url: QUrl) -> None:
        if not url.scheme() and url.hasFragment():
            self.scrollToAnchor(url.fragment())

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().mouseDoubleClickEvent(event)
        word = self.textCursor().selectedText().strip()
        if self.LOOKUP_WORD.fullmatch(word):
            position = self.viewport().mapToGlobal(event.position().toPoint())
            self.word_lookup_requested.emit(word, position)


class NotesTree(SidebarTree):
    """Expose the notes list's file rows independently of its folders."""

    def count(self) -> int:
        return len(self._file_items())

    def item(self, row: int) -> QTreeWidgetItem | None:
        items = self._file_items()
        return items[row] if 0 <= row < len(items) else None

    def setCurrentRow(self, row: int) -> None:
        item = self.item(row)
        if item is not None:
            self.setCurrentItem(item)

    def _file_items(self) -> list[QTreeWidgetItem]:
        result: list[QTreeWidgetItem] = []
        root = self.invisibleRootItem()
        stack = [root.child(index) for index in reversed(range(root.childCount()))]
        while stack:
            item = stack.pop()
            if item.data(0, Qt.ItemDataRole.UserRole) is not None:
                result.append(item)
            stack.extend(item.child(index) for index in reversed(range(item.childCount())))
        return result


class NotesWorkspace(SidebarSplitter):
    word_lookup_requested = Signal(str, QPoint)
    FORMATS = {".md", ".markdown", ".pdf", ".epub"}

    def __init__(self, root: Path) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.root = root.resolve()
        self._paths: list[Path] | None = None
        self._selected: Path | None = None
        data_root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))
        self.translation_cache = TranslationCache(data_root / "Translations" / "EPUB")
        self.mac_translation = MacTranslation(self)
        self.mac_translation.status_changed.connect(self._set_translation_status)
        self.mac_translation.batch_ready.connect(self._receive_translation_batch)
        self.mac_translation.finished.connect(self._finish_translation)
        self._book: EPUBBook | None = None
        self._book_translation_path: Path | None = None
        self._book_translations: dict[str, str] = {}
        self._show_translations = True
        self._translation_path: Path | None = None
        self._translation_pending: set[str] = set()
        self._translation_total = 0
        self._translation_cache_failed = False
        self.setChildrenCollapsible(False)

        sidebar = QWidget()
        sidebar.setMinimumWidth(180)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(*SIDEBAR_LAYOUT_MARGINS)
        sidebar_layout.setSpacing(SIDEBAR_LAYOUT_SPACING)
        heading = QLabel("笔记")
        heading.setObjectName("notesHeading")
        refresh = QPushButton("刷新")
        refresh.setObjectName("notesRefresh")
        refresh.clicked.connect(self.refresh)
        toolbar = QHBoxLayout()
        toolbar.addWidget(heading, 1)
        toolbar.addWidget(refresh)
        sidebar_layout.addLayout(toolbar)
        self.search = QLineEdit(placeholderText="搜索笔记和电子书")
        self.search.setObjectName("notesSearch")
        self.search.textChanged.connect(self._show_matches)
        sidebar_layout.addWidget(self.search)
        self.list = NotesTree()
        self.list.setObjectName("notesList")
        self.list.currentItemChanged.connect(self._select)
        sidebar_layout.addWidget(self.list, 1)
        self.status = QLabel()
        self.status.setObjectName("secondaryText")
        self.status.setWordWrap(True)
        sidebar_layout.addWidget(self.status)
        self.addWidget(sidebar)

        self.detail = QWidget()
        detail_layout = QVBoxLayout(self.detail)
        detail_layout.setContentsMargins(20, 10, 4, 0)
        self.title = QLabel("笔记")
        self.title.setObjectName("workspaceHeading")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.open_file = QPushButton("用系统应用打开")
        self.open_file.setObjectName("historyNewButton")
        self.open_file.clicked.connect(self._open_selected)
        self.contents = QPushButton("目录")
        self.contents.setObjectName("historyNewButton")
        self.contents.setVisible(False)
        self.contents_menu = QMenu(self.contents)
        self.contents.setMenu(self.contents_menu)
        self.translate_book = QPushButton("翻译本书")
        self.translate_book.setObjectName("historyNewButton")
        self.translate_book.clicked.connect(self._translate_book)
        self.translate_book.setVisible(False)
        self.toggle_translations = QPushButton("隐藏译文")
        self.toggle_translations.setObjectName("historyNewButton")
        self.toggle_translations.clicked.connect(self._toggle_translations)
        self.toggle_translations.setVisible(False)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(self.contents, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        top.addWidget(self.translate_book, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        top.addWidget(self.toggle_translations, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        top.addWidget(self.open_file, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        detail_layout.addLayout(top)
        self.translation_status = QLabel()
        self.translation_status.setObjectName("secondaryText")
        self.translation_status.setWordWrap(True)
        self.translation_status.setVisible(False)
        detail_layout.addWidget(self.translation_status)
        self.preview = NotesPreview(self.root)
        self.preview.setObjectName("notesPreview")
        self.preview.word_lookup_requested.connect(self._request_word_lookup)
        detail_layout.addWidget(self.preview, 1)
        self.addWidget(self.detail)
        self.setStretchFactor(1, 1)
        self.setSizes([250, 750])
        self._select(None)

    def _request_word_lookup(self, word: str, position: QPoint) -> None:
        if self._book is not None:
            self.word_lookup_requested.emit(word, position)

    def ensure_loaded(self) -> None:
        if self._paths is None:
            self.refresh()

    def refresh(self) -> None:
        self._paths = []
        if self.root.is_dir():
            self._paths = sorted(
                (path for path in self.root.rglob("*") if path.suffix.casefold() in self.FORMATS
                 and not any(part.startswith(".") for part in path.relative_to(self.root).parts)
                 and path.is_file() and path.resolve().is_relative_to(self.root)),
                key=lambda path: (path.stem.casefold(), str(path).casefold()),
            )
        self._show_matches()

    def _show_matches(self) -> None:
        if self._paths is None:
            return
        query = self.search.text().strip().casefold()
        selected = self._selected
        selected_item = None
        expanded = self._expanded_directories()
        self.list.stop_tree_animations()
        self.list.blockSignals(True)
        try:
            self.list.clear()
            folders: dict[tuple[str, ...], QTreeWidgetItem] = {}
            for path in self._paths:
                relative = path.relative_to(self.root)
                if query not in str(relative).casefold():
                    continue
                parent = self.list.invisibleRootItem()
                parts = relative.parts[:-1]
                for depth in range(len(parts)):
                    key = parts[:depth + 1]
                    folder = folders.get(key)
                    if folder is None:
                        folder = QTreeWidgetItem(parent, [parts[depth]])
                        folder.setFlags(folder.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                        folder.setData(0, Qt.ItemDataRole.UserRole + 1, "/".join(key))
                        folder.setToolTip(0, "/".join(key))
                        folders[key] = folder
                    parent = folder
                suffix = path.suffix.casefold()
                name = path.stem if suffix in {".md", ".markdown"} else f"{path.stem} · {suffix[1:].upper()}"
                item = QTreeWidgetItem(parent, [name])
                item.setData(0, Qt.ItemDataRole.UserRole, path)
                item.setToolTip(0, str(relative))
                if path == selected:
                    selected_item = item
            for key, folder in folders.items():
                folder.setExpanded(bool(query) or "/".join(key) in expanded)
            self.list.setCurrentItem(selected_item)
        finally:
            self.list.blockSignals(False)
        if not self.root.is_dir():
            self.status.setText("找不到 iCloud 中的「英语笔记」文件夹。")
        elif not self._paths:
            self.status.setText("文件夹里还没有可阅读的笔记。")
        elif not self._matching_file_count():
            self.status.setText("没有匹配的笔记。")
        else:
            self.status.clear()
        self._select(selected_item)

    def _expanded_directories(self) -> set[str]:
        expanded: set[str] = set()
        root = self.list.invisibleRootItem()
        stack = [root.child(index) for index in range(root.childCount())]
        while stack:
            item = stack.pop()
            directory = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if directory and item.isExpanded():
                expanded.add(directory)
            stack.extend(item.child(index) for index in range(item.childCount()))
        return expanded

    def _matching_file_count(self) -> int:
        count = 0
        root = self.list.invisibleRootItem()
        stack = [root.child(index) for index in range(root.childCount())]
        while stack:
            item = stack.pop()
            if item.data(0, Qt.ItemDataRole.UserRole) is not None:
                count += 1
            stack.extend(item.child(index) for index in range(item.childCount()))
        return count

    def _select(self, item: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None = None) -> None:
        path = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if path is None and item is not None:
            return
        if path != self._selected and self._translation_path is not None:
            self.mac_translation.cancel()
        self._selected = path
        self.open_file.setVisible(path is not None)
        self.contents.setVisible(False)
        self.contents_menu.clear()
        self._book = None
        self._book_translation_path = None
        self._book_translations = {}
        self._show_translations = True
        self.translate_book.setVisible(False)
        self.toggle_translations.setVisible(False)
        self.translation_status.setVisible(False)
        self.preview.clear_epub()
        self.title.setText(path.stem if path else "笔记")
        self.title.show()
        if path is None:
            self.preview.setPlainText("从左侧选择一份笔记开始阅读。")
        elif path.suffix.casefold() == ".epub":
            self._show_epub(path)
        elif path.suffix.casefold() not in {".md", ".markdown"}:
            self.preview.setPlainText("点击「用系统应用打开」阅读这份电子书或 PDF。")
        else:
            try:
                content = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                self.preview.setPlainText("暂时无法读取这份笔记。请确认文件已从 iCloud 下载。")
                return
            self.preview.document().setBaseUrl(QUrl.fromLocalFile(str(path)))
            features = QTextDocument.MarkdownFeature
            self.preview.document().setMarkdown(content, features.MarkdownDialectGitHub | features.MarkdownNoHTML)
            self.preview.moveCursor(QTextCursor.MoveOperation.Start)
            first_line = content.lstrip().partition("\n")[0].strip()
            if first_line.removeprefix("# ") == path.stem and first_line.startswith("# "):
                self.title.hide()

    def _show_epub(self, path: Path) -> None:
        try:
            book = read_epub(path)
        except (EPUBError, OSError) as exc:
            self.preview.setPlainText(f"暂时无法读取这本 EPUB。\n\n{exc}")
            return
        self.title.setText(book.title)
        self._book = book
        items = [{"start": segment.index, "end": segment.index, "text": segment.text}
                 for segment in book.segments]
        self._book_translation_path = self.translation_cache.path_for(items)
        valid_keys = {str(segment.index) for segment in book.segments}
        self._book_translations = {
            key: text for key, text in self.translation_cache.read(self._book_translation_path).items()
            if key in valid_keys
        }
        self.preview.set_epub(book, self._book_translations)
        for entry in book.toc:
            label = f"{'　' * min(entry.depth, 6)}{entry.title}"
            action = self.contents_menu.addAction(label)
            action.triggered.connect(lambda _checked=False, anchor=entry.anchor: self.preview.scrollToAnchor(anchor))
        self.contents.setVisible(bool(book.toc))
        self._update_translation_controls()

    def _translate_book(self) -> None:
        book = self._book
        path = self._book_translation_path
        if book is None or path is None or not mac_translation_supported():
            return
        if self._translation_path is not None:
            if self._translation_path == path:
                self.mac_translation.cancel()
            return
        pending = [
            {"index": segment.index, "text": segment.text}
            for segment in book.segments if not self._book_translations.get(str(segment.index), "").strip()
        ]
        if not pending:
            return
        self._translation_path = path
        self._translation_pending = {str(item["index"]) for item in pending}
        self._translation_total = len(pending)
        self._translation_cache_failed = False
        self._set_translation_status("正在准备系统翻译…")
        self._update_translation_controls()
        self.mac_translation.start({
            "sourceLanguage": book.language,
            "sample": " ".join(segment.text for segment in book.segments[:24]),
            "segments": pending,
        })

    def _receive_translation_batch(self, translations: dict[str, str]) -> None:
        path = self._translation_path
        if path is None:
            return
        received = {
            key: text.strip() for key, text in translations.items()
            if key in self._translation_pending and isinstance(text, str) and text.strip()
        }
        if not received:
            return
        cached = self.translation_cache.read(path)
        new_entries = {key: text for key, text in received.items() if key not in cached}
        try:
            if new_entries:
                self.translation_cache.write(path, new_entries)
        except OSError:
            self._translation_cache_failed = True
        self._translation_pending.difference_update(received)
        if path == self._book_translation_path:
            self._book_translations.update(received)
            self._render_current_book()
        completed = self._translation_total - len(self._translation_pending)
        self._set_translation_status(f"正在翻译 {completed} / {self._translation_total} 段…")
        self._update_translation_controls()

    def _finish_translation(self, error: str) -> None:
        active_path = self._translation_path
        message = error or ("部分段落未返回译文，可以继续翻译。" if self._translation_pending else "已翻译为简体中文。")
        if self._translation_cache_failed:
            message += " 部分译文未能保存到本地。"
        self._translation_path = None
        self._translation_pending.clear()
        if active_path == self._book_translation_path:
            self.translation_status.setText(message)
            self.translation_status.setVisible(bool(message))
        self._update_translation_controls()

    def _set_translation_status(self, text: str) -> None:
        if self._translation_path == self._book_translation_path:
            self.translation_status.setText(text)
            self.translation_status.setVisible(bool(text))

    def _toggle_translations(self) -> None:
        self._show_translations = not self._show_translations
        self._render_current_book()
        self._update_translation_controls()

    def _render_current_book(self) -> None:
        if self._book is None:
            return
        bar = self.preview.verticalScrollBar()
        ratio = bar.value() / bar.maximum() if bar.maximum() else 0
        self.preview.set_epub(self._book, self._book_translations, show_translations=self._show_translations)
        bar.setValue(round(ratio * bar.maximum()))

    def _update_translation_controls(self) -> None:
        book = self._book
        path = self._book_translation_path
        supported = mac_translation_supported()
        available = supported and book is not None and bool(book.segments)
        matching_job = path is not None and path == self._translation_path
        missing = bool(book) and any(
            not self._book_translations.get(str(segment.index), "").strip() for segment in book.segments
        )
        self.translate_book.setVisible(available and (missing or matching_job))
        self.translate_book.setEnabled(self._translation_path is None or matching_job)
        if matching_job:
            self.translate_book.setText("取消翻译")
        elif self._book_translations and missing:
            self.translate_book.setText("继续翻译")
        else:
            self.translate_book.setText("翻译本书")
        has_translations = bool(self._book_translations)
        self.toggle_translations.setVisible(available and has_translations)
        self.toggle_translations.setText("隐藏译文" if self._show_translations else "显示译文")

    def _open_selected(self) -> None:
        if self._selected is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._selected))):
            self.status.setText("无法打开文件，请确认文件已下载并装有对应的阅读应用。")

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.mac_translation.close()
        super().closeEvent(event)
