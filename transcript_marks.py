"""Selectable subtitle rows and their text highlights."""

from __future__ import annotations

from collections import defaultdict
from math import ceil

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAbstractTextDocumentLayout, QColor, QFont, QPalette, QTextCharFormat,
    QTextCursor, QTextDocument, QTextLine,
)
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QMenu, QStyle, QStyledItemDelegate


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def subtitle_excerpt(text: str, start: int, end: int) -> str:
    # Qt document positions count UTF-16 code units.
    return text.encode("utf-16-le")[2 * start:2 * end].decode("utf-16-le", errors="replace")


class SubtitleDelegate(QStyledItemDelegate):
    source_length_role = Qt.ItemDataRole.UserRole + 1
    horizontal_padding = 14
    vertical_padding = 12

    def document(self, text: str, width: int) -> QTextDocument:
        font = QFont(self.parent().font())
        font.setPixelSize(14)
        document = QTextDocument()
        document.setDefaultFont(font)
        document.setDocumentMargin(0)
        document.setPlainText(text)
        document.setTextWidth(max(1, width - 2 * self.horizontal_padding))
        return document

    def sizeHint(self, option, index) -> QSize:
        document = self.document(index.data(), self.parent().viewport().width())
        return QSize(1, ceil(document.size().height()) + 2 * self.vertical_padding)

    def paint(self, painter, option, index) -> None:
        view = self.parent()
        row = index.row()
        rect = option.rect
        document = self.document(index.data(), rect.width())
        if ranges := view.favorite_ranges.get(row):
            underline = QTextCharFormat()
            underline.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DashUnderline)
            underline.setUnderlineColor(QColor("#518473"))
            cursor = QTextCursor(document)
            for start, end in ranges:
                cursor.setPosition(start)
                cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
                cursor.mergeCharFormat(underline)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        context = QAbstractTextDocumentLayout.PaintContext()
        color = QColor("#155d9c" if selected else "#25272a")
        context.palette.setColor(QPalette.ColorRole.Text, color)
        selections = []
        source_length = index.data(self.source_length_role)
        if source_length is not None:
            muted = QColor("#4d6984" if selected else "#616b76")
            source_start = view._text_start(view.item(row))
            selections.append(self.highlight(document, 0, source_start, None, muted))
            translation_start = source_start + source_length + 1
            text_end = document.characterCount() - 1
            if translation_start < text_end:
                selections.append(self.highlight(document, translation_start, text_end, None, muted))
        selections.extend(
            self.highlight(document, start, end, "#ffe6a1", color)
            for start, end in view.marked_ranges.get(row, ())
        )
        if row in view.selection:
            start, end = view.selection[row]
            selections.append(self.highlight(document, start, end, "#bddcff", color))
        context.selections = selections

        painter.save()
        painter.setClipRect(rect)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e3f1fc" if selected else "#f2f7fb"))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 9, 9)
        painter.translate(rect.x() + self.horizontal_padding, rect.y() + self.vertical_padding)
        document.documentLayout().draw(painter, context)
        painter.restore()

    @staticmethod
    def highlight(document, start, end, background, color):
        cursor = QTextCursor(document)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        text_format = QTextCharFormat()
        if background is not None:
            text_format.setBackground(QColor(background))
        text_format.setForeground(color)
        selection = QAbstractTextDocumentLayout.Selection()
        selection.cursor = cursor
        selection.format = text_format
        return selection


class SelectableSubtitles(QListWidget):
    text_clicked = Signal(QListWidgetItem, int)
    mark_requested = Signal(list)
    favorite_requested = Signal(list)
    word_lookup_requested = Signal(str, QPoint, str, int)
    selection_finished = Signal()
    manual_scroll = Signal()
    scroll_finished = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.marked_ranges = defaultdict(list)
        self.favorite_ranges = defaultdict(list)
        self.selection: dict[int, tuple[int, int]] = {}
        self._press = None
        self._anchor = None
        self._dragged = False
        self._wheel_scrolling = False
        self._menu = QMenu(self)
        self._menu.addAction("标记", self._save_selection)
        self._menu.addAction("查词", self._lookup_selection)
        self._menu.addAction("复制", self._copy_selection)
        self._menu.addAction("收藏所选文字", self._favorite_selection)
        self._menu.aboutToHide.connect(self._selection_menu_closed)
        self.setItemDelegate(SubtitleDelegate(self))
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        scrollbar = self.verticalScrollBar()
        scrollbar.actionTriggered.connect(self._scrollbar_action)
        scrollbar.sliderPressed.connect(self.manual_scroll)
        scrollbar.sliderReleased.connect(self.scroll_finished)
        self._playback_scroll = QPropertyAnimation(scrollbar, b"value", self)
        self._playback_scroll.setDuration(220)
        self._playback_scroll.setEasingCurve(QEasingCurve.Type.InOutCubic)

    def _scrollbar_action(self, _action: int) -> None:
        scrollbar = self.verticalScrollBar()
        if scrollbar.sliderPosition() != scrollbar.value():
            self.manual_scroll.emit()

    def wheelEvent(self, event) -> None:
        phase = event.phase()
        phased_scroll = phase not in (Qt.ScrollPhase.NoScrollPhase, Qt.ScrollPhase.ScrollEnd)
        if phased_scroll and not self._wheel_scrolling:
            self._wheel_scrolling = True
            self.manual_scroll.emit()
        super().wheelEvent(event)
        if phase == Qt.ScrollPhase.ScrollEnd:
            self._wheel_scrolling = False
            self.scroll_finished.emit()

    @property
    def browsing(self) -> bool:
        return self.holding_selection or self._wheel_scrolling or self.verticalScrollBar().isSliderDown()

    def set_playback_row(self, row: int) -> None:
        auto_scroll = self.hasAutoScroll()
        self.setAutoScroll(False)
        try:
            self.setCurrentRow(row)
        finally:
            self.setAutoScroll(auto_scroll)

    def playback_row_is_visible(self, row: int) -> bool:
        item = self.item(row)
        return item is not None and self.visualItemRect(item).intersects(self.viewport().rect())

    def cancel_playback_scroll(self) -> None:
        self._playback_scroll.stop()

    def center_playback_row(self, row: int, *, animated: bool = False) -> None:
        self.cancel_playback_scroll()
        rect = self.visualItemRect(self.item(row))
        offset = rect.center().y() - self.viewport().rect().center().y()
        if offset:
            scrollbar = self.verticalScrollBar()
            position = scrollbar.value() + offset
            if animated:
                self._playback_scroll.setStartValue(scrollbar.value())
                self._playback_scroll.setEndValue(max(scrollbar.minimum(), min(scrollbar.maximum(), position)))
                self._playback_scroll.start()
            else:
                scrollbar.setValue(position)

    @property
    def holding_selection(self) -> bool:
        return self._press is not None or bool(self.selection)

    def cancel_selection(self) -> None:
        held = self.holding_selection
        self._press = self._anchor = None
        self.selection = {}
        self._menu.hide()
        self.viewport().update()
        if held:
            self.selection_finished.emit()

    def _selection_menu_closed(self) -> None:
        selection = self.selection

        def finish():
            if self.selection is selection and not self._menu.isVisible():
                self.cancel_selection()

        # A menu may hide before its action is emitted.
        QTimer.singleShot(0, self, finish)

    def _copy_selection(self) -> None:
        if self.selection:
            text = "\n".join(
                subtitle_excerpt(self.item(row).text(), start, end)
                for row, (start, end) in self.selection.items()
            )
            QApplication.clipboard().setText(text)
        self.cancel_selection()

    def _selected_parts(self) -> list[dict]:
        parts = []
        for row, (start, end) in self.selection.items():
            item = self.item(row)
            text = item.text()
            excerpt = subtitle_excerpt(text, start, end)
            trimmed = excerpt.strip()
            if trimmed:
                start += utf16_length(excerpt) - utf16_length(excerpt.lstrip())
                parts.append({
                    "row": row,
                    "time": item.data(Qt.ItemDataRole.UserRole),
                    "start": start,
                    "text": trimmed,
                })
        return parts

    def _save_selection(self) -> None:
        if parts := self._selected_parts():
            self.mark_requested.emit(parts)
        self.cancel_selection()

    def _favorite_selection(self) -> None:
        if parts := self._selected_parts():
            self.favorite_requested.emit(parts)
        self.cancel_selection()

    def _lookup_selection(self) -> None:
        excerpts = [
            subtitle_excerpt(self.item(row).text(), start, end)
            for row, (start, end) in self.selection.items()
        ]
        word = " ".join(" ".join(excerpts).split())
        sentence = ""
        if len(excerpts) == 1 and "\n" not in excerpts[0]:
            row, (start, end) = next(iter(self.selection.items()))
            item = self.item(row)
            text = item.text()
            before = subtitle_excerpt(text, self._text_start(item), start).rsplit("\n", 1)[-1]
            after = subtitle_excerpt(text, end, utf16_length(text)).split("\n", 1)[0]
            context = (before + excerpts[0] + after).strip()
            if len(context) <= 1200:
                sentence = context
        position = self._menu.pos()
        timestamp = self.item(min(self.selection)).data(Qt.ItemDataRole.UserRole) if word else None
        self.cancel_selection()
        if word:
            self.word_lookup_requested.emit(word, position, sentence, timestamp if timestamp is not None else -1)

    def _text_position(self, point, *, exact: bool = False, character: bool = False):
        item = self.itemAt(point)
        if item is None:
            return None
        rect = self.visualItemRect(item)
        delegate = self.itemDelegate()
        document = delegate.document(item.text(), rect.width())
        document_point = QPointF(
            point.x() - rect.x() - delegate.horizontal_padding,
            point.y() - rect.y() - delegate.vertical_padding,
        )
        layout = document.documentLayout()
        start = self._text_start(item)
        if exact or character:
            hit = layout.hitTest(document_point, Qt.HitTestAccuracy.ExactHit)
            if hit < 0:
                return None
        if character:
            block = document.findBlock(hit)
            block_point = document_point - layout.blockBoundingRect(block).topLeft()
            for index in range(block.layout().lineCount()):
                line = block.layout().lineAt(index)
                if line.y() <= block_point.y() < line.y() + line.height():
                    position = block.position() + line.xToCursor(
                        block_point.x(), QTextLine.CursorPosition.CursorOnCharacter,
                    )
                    break
            else:
                return None
        else:
            position = layout.hitTest(document_point, Qt.HitTestAccuracy.FuzzyHit)
        if position < 0 or (exact and position < start):
            return None
        return self.row(item), max(start, min(position, document.characterCount() - 1))

    @staticmethod
    def _text_start(item) -> int:
        return item.text().index("    ") + 4

    def _update_selection(self, point) -> None:
        distance = (point - self._press).manhattanLength()
        if distance >= QApplication.startDragDistance():
            self._dragged = True
        if not distance or self._anchor is None:
            if self.selection and not distance:
                self.selection = {}
                self.viewport().update()
            return
        end = self._text_position(point)
        if end is None:
            return
        (first, start), (last, end) = sorted((self._anchor, end))
        if first != last or start != end:
            self._dragged = True
        selection = {}
        for row in range(first, last + 1):
            item = self.item(row)
            left = start if row == first else self._text_start(item)
            right = end if row == last else utf16_length(item.text())
            if left < right:
                selection[row] = (left, right)
        began_selection = bool(selection) and not self.selection
        self.selection = selection
        if began_selection:
            self.manual_scroll.emit()
        self.viewport().update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self.cancel_playback_scroll()
        self.cancel_selection()
        self._press = event.position().toPoint()
        self._anchor = self._text_position(self._press, exact=True)
        self._dragged = False
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press is None:
            super().mouseMoveEvent(event)
            return
        self._update_selection(event.position().toPoint())
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._press is None or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        point = event.position().toPoint()
        self._update_selection(point)
        if self.selection:
            self._press = self._anchor = None
            self._menu.popup(event.globalPosition().toPoint())
        else:
            item = self.itemAt(point)
            clicked = not self._dragged and item is not None and item is self.itemAt(self._press)
            if clicked:
                self._press = self._anchor = None
                hit = self._text_position(point, exact=True, character=True)
                if hit is None:
                    self.itemClicked.emit(item)
                else:
                    self.text_clicked.emit(item, hit[1] - self._text_start(item))
                self.selection_finished.emit()
            else:
                self.cancel_selection()
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        self.mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and self.holding_selection:
            self.cancel_selection()
            event.accept()
            return
        scrollbar = self.verticalScrollBar()
        position = scrollbar.value()
        super().keyPressEvent(event)
        if scrollbar.value() != position:
            self.manual_scroll.emit()

    def hideEvent(self, event) -> None:
        if self._wheel_scrolling:
            self._wheel_scrolling = False
            self.scroll_finished.emit()
        self.cancel_selection()
        super().hideEvent(event)
