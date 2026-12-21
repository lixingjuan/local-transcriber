"""Read the shared Shengji notes library from the desktop app."""

from pathlib import Path

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QUrl, QVariantAnimation
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QTextBrowser,
    QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop_tree import (
    TEXT_PRIMARY, TREE_ANIMATION_MS, TREE_ROW_HEIGHT, draw_folder_icon, draw_tree_row_background,
)


class NotesPreview(QTextBrowser):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root.resolve()
        self.setOpenLinks(False)

    def loadResource(self, resource_type, url):  # type: ignore[no-untyped-def]
        resolved = self.document().baseUrl().resolved(url)
        if resolved.isLocalFile() and Path(resolved.toLocalFile()).resolve().is_relative_to(self.root):
            return super().loadResource(resource_type, resolved)
        return None


NOTES_ANIMATION_ROLE = Qt.ItemDataRole.UserRole + 10


class NotesTreeDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:
        progress = index.data(NOTES_ANIMATION_ROLE)
        height = TREE_ROW_HEIGHT if progress is None else round(TREE_ROW_HEIGHT * float(progress))
        return QSize(super().sizeHint(option, index).width(), max(0, height))


class NotesTree(QTreeWidget):
    """Keep row highlights continuous across the disclosure control and title."""

    animation_role = NOTES_ANIMATION_ROLE

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setItemDelegate(NotesTreeDelegate(self))
        self._animations: dict[int, QVariantAnimation] = {}
        self._target_expanded: dict[int, bool] = {}
        self._hovered_item: QTreeWidgetItem | None = None

    def drawRow(self, painter, option, index):
        row = option.rect.adjusted(3, 1, -5, -1)
        row.setLeft(3)
        row.setRight(self.viewport().width() - 5)
        selected = self.selectionModel().isSelected(index)
        item = self.itemFromIndex(index)
        painter.save()
        progress = index.data(self.animation_role)
        if progress is not None:
            painter.setOpacity(float(progress))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_tree_row_background(
            painter, row, selected=selected,
            hovered=item is self._hovered_item,
        )

        folder = self.model().hasChildren(index)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        depth = 0
        parent = index.parent()
        while parent.isValid():
            depth += 1
            parent = parent.parent()
        leading = row.left() + 8 + depth * self.indentation()
        if folder:
            icon_x = row.right() - 23 - depth * self.indentation() if rtl else leading
            expanded = self._target_expanded.get(id(item), self.isExpanded(index))
            draw_folder_icon(
                painter, QRectF(icon_x, row.center().y() - 8, 16, 16), expanded=expanded,
            )

        # Codex aligns a folder's immediate leaf children with the folder title.
        # Root leaves use that same title column; deeper levels add one indent.
        text_depth = depth if folder else max(0, depth - 1)
        text_leading = row.left() + 32 + text_depth * self.indentation()
        if rtl:
            label = QRectF(row.left() + 8, row.top(),
                           row.right() - 32 - text_depth * self.indentation() - row.left(), row.height())
        else:
            label = QRectF(text_leading, row.top(), row.right() - text_leading - 8, row.height())
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(TEXT_PRIMARY if selected or folder else QColor("#494949"))
        title = painter.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideRight, int(label.width()))
        alignment = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        painter.drawText(label, alignment | Qt.AlignmentFlag.AlignVCenter, title)
        painter.restore()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        item = self.itemAt(event.position().toPoint())
        if item is not self._hovered_item:
            self._hovered_item = item
            self.viewport().update()
        clickable = item is not None and (
            item.childCount() > 0 or item.data(0, Qt.ItemDataRole.UserRole) is not None
        )
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._hovered_item = None
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        self.viewport().update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        item = self.itemAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and item is not None and item.childCount():
            current = self._target_expanded.get(id(item), item.isExpanded())
            self.set_item_expanded(item, not current, animated=True)
            event.accept()
            return
        super().mousePressEvent(event)

    def stop_tree_animations(self) -> None:
        for animation in self._animations.values():
            animation.stop()
            animation.deleteLater()
        self._animations.clear()
        self._target_expanded.clear()

    def set_item_expanded(
        self, item: QTreeWidgetItem, expanded: bool, *, animated: bool = True,
    ) -> None:
        """Toggle a folder with Codex's simultaneous height/opacity transition."""
        key = id(item)
        previous = self._animations.pop(key, None)
        if previous is not None:
            previous.stop()
            previous.deleteLater()

        was_expanded = item.isExpanded()
        if expanded:
            item.setExpanded(True)
        descendants = self._visible_descendants(item)
        current = 1.0 if was_expanded else 0.0
        if descendants:
            stored = descendants[0].data(0, self.animation_role)
            if stored is not None:
                current = float(stored)
        target = 1.0 if expanded else 0.0
        self._target_expanded[key] = expanded
        self.viewport().update(self.visualItemRect(item))

        if not animated or not descendants or abs(target - current) < 0.001:
            item.setExpanded(expanded)
            for child in descendants:
                child.setData(0, self.animation_role, None)
                child.setSizeHint(0, QSize())
            self._target_expanded.pop(key, None)
            self.doItemsLayout()
            return

        animation = QVariantAnimation(self)
        animation.setStartValue(current)
        animation.setEndValue(target)
        animation.setDuration(max(1, round(TREE_ANIMATION_MS * abs(target - current))))
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animations[key] = animation

        def resize_rows(value: float) -> None:
            fraction = float(value)
            for child in descendants:
                child.setData(0, self.animation_role, fraction)
                child.setSizeHint(0, QSize(-1, max(0, round(TREE_ROW_HEIGHT * fraction))))
            self.doItemsLayout()
            self.viewport().update()

        def finish() -> None:
            if not expanded:
                item.setExpanded(False)
            for child in descendants:
                child.setData(0, self.animation_role, None)
                child.setSizeHint(0, QSize())
            self._animations.pop(key, None)
            self._target_expanded.pop(key, None)
            self.doItemsLayout()
            self.viewport().update()
            animation.deleteLater()

        animation.valueChanged.connect(resize_rows)
        animation.finished.connect(finish)
        resize_rows(current)
        animation.start()

    @staticmethod
    def _visible_descendants(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        result: list[QTreeWidgetItem] = []

        def collect(parent: QTreeWidgetItem) -> None:
            for index in range(parent.childCount()):
                child = parent.child(index)
                result.append(child)
                if child.isExpanded():
                    collect(child)

        collect(item)
        return result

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
        self.list.setHeaderHidden(True)
        self.list.setIndentation(16)
        self.list.setRootIsDecorated(False)
        self.list.setMouseTracking(True)
        self.list.setUniformRowHeights(False)
        self.list.setExpandsOnDoubleClick(False)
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
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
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
        self.title.setText(path.stem if path else "笔记")
        self.title.show()
        if path is None:
            self.preview.setPlainText("从左侧选择一份笔记开始阅读。")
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

    def _open_selected(self) -> None:
        if self._selected is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._selected))):
            self.status.setText("无法打开文件，请确认文件已下载并装有对应的阅读应用。")
