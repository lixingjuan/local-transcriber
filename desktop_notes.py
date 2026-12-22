"""Read the shared Shengji notes library from the desktop app."""

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSplitter, QTextBrowser,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop_epub import EPUBBook, EPUBError, read_epub
from desktop_tree import SidebarTree


class NotesPreview(QTextBrowser):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root.resolve()
        self._epub_resources: dict[str, QImage] = {}
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open_anchor)

    def set_epub(self, book: EPUBBook) -> None:
        self._epub_resources = {
            name: image for name, data in book.resources.items()
            if not (image := QImage.fromData(data)).isNull()
        }
        self.document().setBaseUrl(QUrl())
        self.setHtml(book.html)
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


class NotesWorkspace(QSplitter):
    FORMATS = {".md", ".markdown", ".pdf", ".epub"}

    def __init__(self, root: Path) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.root = root.resolve()
        self._paths: list[Path] | None = None
        self._selected: Path | None = None
        self.setChildrenCollapsible(False)

        sidebar = QWidget()
        sidebar.setMinimumWidth(180)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(10, 12, 8, 6)
        sidebar_layout.setSpacing(7)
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
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(self.contents, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        top.addWidget(self.open_file, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        detail_layout.addLayout(top)
        self.preview = NotesPreview(self.root)
        self.preview.setObjectName("notesPreview")
        detail_layout.addWidget(self.preview, 1)
        self.addWidget(self.detail)
        self.setStretchFactor(1, 1)
        self.setSizes([250, 750])
        self._select(None)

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
        self._selected = path
        self.open_file.setVisible(path is not None)
        self.contents.setVisible(False)
        self.contents_menu.clear()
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
        self.preview.set_epub(book)
        for entry in book.toc:
            label = f"{'　' * min(entry.depth, 6)}{entry.title}"
            action = self.contents_menu.addAction(label)
            action.triggered.connect(lambda _checked=False, anchor=entry.anchor: self.preview.scrollToAnchor(anchor))
        self.contents.setVisible(bool(book.toc))

    def _open_selected(self) -> None:
        if self._selected is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._selected))):
            self.status.setText("无法打开文件，请确认文件已下载并装有对应的阅读应用。")
