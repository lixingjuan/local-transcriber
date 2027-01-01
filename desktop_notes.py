"""Read the shared Shengji notes library from the desktop app."""

import html
import re
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token
from PySide6.QtCore import QLocale, QPoint, QProcess, QRectF, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QDesktopServices, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut,
    QTextBlock, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextFrame, QTextLength, QTextTable,
)
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton, QStackedWidget,
    QTextBrowser, QTextEdit, QToolButton, QToolTip, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop_epub import EPUBBook, EPUBError, read_epub
from desktop_pdf import PDFPreview
from desktop_tree import SidebarLayout, SidebarSplitter, SidebarTree
from epub_excerpt_store import EPUBExcerpt, EPUBExcerptStore
from mac_translation import MacTranslation, TranslationCache, supported as mac_translation_supported
from notes_narration import NaturalNarration
from transcript_marks import utf16_length
from vocabulary_context import VocabularyContext
from vocabulary_store import FavoriteSource


MARKDOWN_READER_WIDTH = 1000
QUOTE_FRAME_PADDING = 8
QUOTE_FRAME_MARGIN = 10
QUOTE_BOTTOM_PADDING_TRIM = 5
MARKDOWN_STYLESHEET = """
body {
    color: #35383d;
    font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif;
    font-size: 14px;
    line-height: 140%;
    margin: 28px 32px 64px;
}
h1 { color: #1d2329; font-size: 28px; font-weight: 700; margin: 0 0 22px; }
h2 { color: #20262c; font-size: 22px; font-weight: 650; margin: 34px 0 14px; }
h3 { color: #252b31; font-size: 18px; font-weight: 650; margin: 28px 0 11px; }
h4, h5, h6 { color: #2b3035; font-size: 16px; font-weight: 650; margin: 24px 0 9px; }
p { margin: 0 0 10px; }
a { color: #176b9b; text-decoration: none; }
strong { color: #202428; font-weight: 650; }
ul, ol { margin: 3px 0 9px; padding-left: 26px; }
li, li p { margin: 0 0 2px; line-height: 125%; }
li p { margin-bottom: 5px; }
blockquote { margin: 0 4px; }
blockquote p { margin: 0; line-height: 125%; }
code {
    color: #ad3b3b;
    background-color: #f2f3f4;
    font-family: Menlo, Monaco, monospace;
    font-size: 13px;
    padding: 2px 5px;
}
pre {
    color: #2c3338;
    margin: 0;
    white-space: pre-wrap;
}
pre code { color: #2c3338; background-color: transparent; padding: 0; }
table { border-collapse: collapse; margin: 18px 0 22px; }
th, td { border: 1px solid #d9dee2; padding: 8px 11px; }
th { color: #252b30; background-color: #f2f4f5; font-weight: 650; }
tr:nth-child(even) td { background-color: #fafafa; }
.quote-frame > tr > td { background-color: transparent; border: 0; padding: 0; }
.code-block { background-color: #f3f5f6; border: 1px solid #e1e5e8; margin: 12px 0; }
hr { background-color: #dfe3e6; border: 0; height: 1px; margin: 30px 0; }
"""

_MARKDOWN = MarkdownIt("commonmark", {"breaks": True, "html": False})
_MARKDOWN.enable("table").enable("strikethrough")
# QTextDocument imports this wrapper as a frame, keeping the quote's blocks together.
_MARKDOWN.renderer.rules["blockquote_open"] = lambda *_: (
    '<table class="quote-frame" style="-qt-table-type: frame"><tr><td><blockquote>\n'
)
_MARKDOWN.renderer.rules["blockquote_close"] = lambda *_: "</blockquote></td></tr></table>\n"


def _render_code_block(tokens, index, options, env):
    # Qt imports each preformatted line as a separate text block.
    render = getattr(_MARKDOWN.renderer, tokens[index].type)
    code = render(tokens, index, options, env).replace("\n</code></pre>", "</code></pre>")
    return (
        '<table class="code-block" width="100%" cellspacing="0" cellpadding="12"><tr>'
        '<td style="background-color: #f3f5f6; border: 0">'
        + code
        + "</td></tr></table>\n"
    )


_MARKDOWN.renderer.rules["fence"] = _render_code_block
_MARKDOWN.renderer.rules["code_block"] = _render_code_block
ContentsEntry = tuple[str, int, str | tuple[int, ...] | None]


def _markdown_body(source: str) -> str:
    """Hide a leading YAML front matter block from the reading view."""
    lines = source.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return source
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return "".join(lines[index + 1:]).lstrip("\r\n")
    return source


def _heading_text(tokens: list[Token]) -> str:
    parts = []
    for token in tokens:
        if token.children:
            parts.append(_heading_text(token.children))
        elif token.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
        else:
            parts.append(token.content)
    return "".join(parts)


def _render_markdown(source: str, contents: list[ContentsEntry] | None = None) -> str:
    env = {}
    tokens = _MARKDOWN.parse(_markdown_body(source), env)
    if contents is not None:
        for heading, inline in zip(tokens, tokens[1:]):
            if heading.type != "heading_open":
                continue
            title = " ".join(_heading_text(inline.children or []).split())
            if title:
                anchor = f"note-heading-{len(contents)}"
                marker = Token("html_inline", "", 0, content=f'<a name="{anchor}"></a>')
                inline.children = [marker, *(inline.children or [])]
                contents.append((title, int(heading.tag[1:]), anchor))
    body = _MARKDOWN.renderer.render(tokens, _MARKDOWN.options, env)
    return (
        '<!doctype html><html><head><meta charset="utf-8"><style>'
        + MARKDOWN_STYLESHEET + "</style></head><body>" + body + "</body></html>"
    )


def _quote_frames(parent: QTextFrame) -> Iterable[QTextFrame]:
    for frame in parent.childFrames():
        # Qt also exposes inline images as frames with an empty text range.
        if frame.firstPosition() > frame.lastPosition():
            continue
        if not isinstance(frame, QTextTable):
            yield frame
        yield from _quote_frames(frame)


def _find_icon(*strokes: tuple[tuple[int, int], ...]) -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#454545"), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    for points in strokes:
        path = QPainterPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        painter.drawPath(path)
    painter.end()
    return QIcon(pixmap)


class NotesPreview(QTextBrowser):
    word_lookup_requested = Signal(str, QPoint)
    excerpt_requested = Signal(object)
    reading_requested = Signal(int, int)
    LOOKUP_WORD = re.compile(r"[A-Za-z]+(?:['\N{RIGHT SINGLE QUOTATION MARK}-][A-Za-z]+)*")

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root.resolve()
        self._epub_resources: dict[str, QImage] = {}
        self._markdown_layout = False
        self._image_fit_width = None
        self._lookup_enabled = True
        self._favorite_selections: list[QTextEdit.ExtraSelection] = []
        self._find_selection: QTextEdit.ExtraSelection | None = None
        self._reading_selection: QTextEdit.ExtraSelection | None = None
        self._reading_blocks: list[tuple[QTextBlock, str]] | None = None
        self._excerpt_marks: list[QTextEdit.ExtraSelection] = []
        self._excerpt_selections: list[QTextEdit.ExtraSelection] = []
        self._epub: EPUBBook | None = None
        self._epub_blocks: list[tuple[QTextBlock, str]] | None = None
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open_anchor)

    def set_markdown(self, source: str, path: Path) -> list[ContentsEntry]:
        self.clear_epub()
        self._markdown_layout = False
        self._lookup_enabled = True
        self.document().setBaseUrl(QUrl.fromLocalFile(str(path)))
        contents: list[ContentsEntry] = []
        self.setHtml(_render_markdown(source, contents))
        self._image_fit_width = None
        for frame in _quote_frames(self.document().rootFrame()):
            frame_format = frame.frameFormat()
            frame_format.setPadding(QUOTE_FRAME_PADDING)
            frame_format.setTopMargin(QUOTE_FRAME_MARGIN)
            frame_format.setBottomMargin(QUOTE_FRAME_MARGIN)
            frame.setFrameFormat(frame_format)
        self._markdown_layout = True
        self._update_reader_width()
        self._fit_reader_images()
        self.moveCursor(QTextCursor.MoveOperation.Start)
        return contents

    def set_message(self, message: str) -> None:
        self.clear_epub()
        self._markdown_layout = False
        self._lookup_enabled = False
        self.setViewportMargins(0, 0, 0, 0)
        self.setPlainText(message)
        self._favorite_selections = []
        self.show_find_match(None)

    def set_epub(
        self, book: EPUBBook, translations: dict[str, str] | None = None, *, show_translations: bool = True,
    ) -> None:
        self._markdown_layout = False
        self._lookup_enabled = True
        self._epub = book
        self._image_fit_width = None
        self._epub_blocks = None
        self._reading_blocks = None
        self._reading_selection = None
        self._excerpt_marks = []
        self._excerpt_selections = []
        self.setViewportMargins(0, 0, 0, 0)
        self._epub_resources = {
            name: image for name, data in book.resources.items()
            if not (image := QImage.fromData(data)).isNull()
        }
        self.document().setBaseUrl(QUrl())
        self.setHtml(book.render(translations or {}, show_translations=show_translations))
        self._fit_reader_images()
        self.moveCursor(QTextCursor.MoveOperation.Start)

    def clear_epub(self) -> None:
        self._epub_resources.clear()
        self._epub = None
        self._epub_blocks = None
        self._reading_blocks = None
        self._reading_selection = None
        self._excerpt_marks = []
        self._excerpt_selections = []
        self._update_text_highlights()

    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        book = self._epub
        excerpt = self.selected_excerpt()
        reading_start = self._selected_reading_start() if sys.platform == "darwin" else None
        if excerpt is None and reading_start is None:
            super().contextMenuEvent(event)
            return
        menu = self.createStandardContextMenu(event.pos())
        first = menu.actions()[0] if menu.actions() else None

        if reading_start is not None:
            revision = self.document().revision()

            def read_from_selection() -> None:
                if self.document().revision() == revision:
                    self.reading_requested.emit(*reading_start)

            action = menu.addAction("从此处播放", read_from_selection)
            if first is not None:
                menu.insertAction(first, action)

        if excerpt is not None:
            def save_excerpt() -> None:
                if self._epub is book:
                    self.excerpt_requested.emit(excerpt)

            action = menu.addAction("收藏所选文字", save_excerpt)
            if first is not None:
                menu.insertAction(first, action)
        if first is not None:
            menu.insertSeparator(first)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(event.globalPos())

    def _source_blocks(self) -> list[tuple[QTextBlock, str]]:
        if self._epub_blocks is not None:
            return self._epub_blocks
        chapters = {entry.anchor: entry.title for entry in self._epub.chapters} if self._epub else {}
        blocks = []
        chapter = ""
        block = self.document().begin()
        while block.isValid():
            anchors = [name for item in block for name in item.fragment().charFormat().anchorNames()]
            chapter = next((chapters[name] for name in anchors if name in chapters), chapter)
            # Translation blocks appear and disappear as the translation view changes.
            if not any(name.startswith("epub-translation-") for name in anchors):
                blocks.append((block, chapter))
            block = block.next()
        self._epub_blocks = blocks
        return blocks

    def reading_blocks(self) -> list[tuple[QTextBlock, str]]:
        if self._reading_blocks is None:
            self._reading_blocks = []
            if self._epub is not None or self._markdown_layout:
                for block, _ in self._source_blocks():
                    if self._markdown_layout and QTextCursor(block).currentTable() is not None:
                        continue
                    text = self._spoken_text(block.text())
                    if text:
                        self._reading_blocks.append((block, text))
        return self._reading_blocks

    @staticmethod
    def _spoken_text(text: str) -> str:
        return " ".join(text.replace("\ufffc", "").split())

    def _selected_reading_start(self) -> tuple[int, int] | None:
        selection = self.textCursor()
        if not selection.hasSelection():
            return None
        for index, (block, _) in enumerate(self.reading_blocks()):
            position = block.position()
            if position >= selection.selectionEnd():
                break
            start = max(0, selection.selectionStart() - position)
            end = min(block.length() - 1, selection.selectionEnd() - position)
            if start < end and self._spoken_text(self._block_range(block, start, end).selectedText()):
                return index, start
        return None

    def reading_block_suffix(self, block: QTextBlock, start: int) -> str:
        return self._spoken_text(self._block_range(block, start, block.length() - 1).selectedText())

    def show_reading_block(self, block: QTextBlock | None, *, start: int = 0, reveal: bool = True) -> None:
        self._reading_selection = None
        if block is not None:
            cursor = self._block_range(block, start, block.length() - 1)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            selection.format.setBackground(QColor("#cfe8ff"))
            selection.format.setForeground(QColor("#1d2329"))
            self._reading_selection = selection
            if reveal:
                self._reveal_range(cursor)
        self._update_text_highlights()

    def selected_excerpt(self) -> EPUBExcerpt | None:
        selection = self.textCursor()
        if self._epub is None or not selection.hasSelection():
            return None
        ranges = []
        for index, (block, chapter) in enumerate(self._source_blocks()):
            position = block.position()
            if position >= selection.selectionEnd():
                break
            start = max(0, selection.selectionStart() - position)
            end = min(block.length() - 1, selection.selectionEnd() - position)
            if start < end:
                ranges.append((index, start, end, chapter, self._block_range(block, start, end).selectedText()))
        if not ranges:
            return None
        text = "\n".join(part[4] for part in ranges).replace("\u2028", "\n").strip()
        if not text.strip("\ufffc \n\t"):
            return None
        first, last = ranges[0], ranges[-1]
        return EPUBExcerpt(first[0], first[1], last[0], last[2], text, first[3])

    def _block_range(self, block: QTextBlock, start: int, end: int) -> QTextCursor:
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + start)
        cursor.setPosition(block.position() + end, QTextCursor.MoveMode.KeepAnchor)
        return cursor

    def _excerpt_ranges(self, excerpt: EPUBExcerpt) -> list[QTextCursor]:
        blocks = self._source_blocks()
        if not 0 <= excerpt.start_block <= excerpt.end_block < len(blocks):
            return []
        matches = []
        for index in range(excerpt.start_block, excerpt.end_block + 1):
            block, _ = blocks[index]
            start = excerpt.start_offset if index == excerpt.start_block else 0
            end = excerpt.end_offset if index == excerpt.end_block else block.length() - 1
            if not 0 <= start <= end < block.length():
                return []
            if start < end:
                matches.append(self._block_range(block, start, end))
        text = "\n".join(match.selectedText() for match in matches).replace("\u2028", "\n").strip()
        return matches if text == excerpt.text else []

    def set_excerpt_marks(self, excerpts: Iterable[EPUBExcerpt]) -> None:
        underline = QTextCharFormat()
        underline.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DashUnderline)
        underline.setUnderlineColor(QColor("#66829b"))
        marks = []
        for excerpt in excerpts:
            for match in self._excerpt_ranges(excerpt):
                mark = QTextEdit.ExtraSelection()
                mark.cursor = match
                mark.format = underline
                marks.append(mark)
        self._excerpt_marks = marks
        self._update_text_highlights()

    def show_excerpt(self, excerpt: EPUBExcerpt, *, reveal: bool = True) -> bool:
        matches = self._excerpt_ranges(excerpt)
        if not matches:
            return False
        self._excerpt_selections = [self._highlight_range(match) for match in matches]
        if reveal:
            cursor = QTextCursor(matches[0])
            cursor.setPosition(cursor.selectionStart())
            self._reveal_range(cursor)
        self._update_text_highlights()
        return True

    def clear_excerpt(self) -> None:
        self._excerpt_selections = []
        self._update_text_highlights()

    def find_matches(self, query: str) -> list[QTextCursor]:
        document = self.document()
        matches = []
        match = document.find(query)
        while not match.isNull():
            matches.append(match)
            match = document.find(query, match)
        return matches

    def show_find_match(self, match: QTextCursor | None, *, reveal: bool = True) -> None:
        self._find_selection = self._highlight_range(match) if match is not None else None
        if match is not None and reveal:
            self._reveal_range(match)
        self._update_text_highlights()

    @staticmethod
    def _highlight_range(match: QTextCursor) -> QTextEdit.ExtraSelection:
        selection = QTextEdit.ExtraSelection()
        selection.cursor = match
        selection.format.setBackground(QColor("#ffb85c"))
        selection.format.setForeground(QColor("#292929"))
        return selection

    def _reveal_range(self, match: QTextCursor) -> None:
        cursor = QTextCursor(match)
        cursor.clearSelection()
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def _update_text_highlights(self) -> None:
        selections = [self._reading_selection] if self._reading_selection is not None else []
        selections += self._favorite_selections + self._excerpt_marks + self._excerpt_selections
        if self._find_selection is not None:
            selections.append(self._find_selection)
        self.setExtraSelections(selections)

    def set_favorite_highlights(self, words: Iterable[str], *, reveal_word: str | None = None) -> None:
        terms = {" ".join(word.split()) for word in words if word.strip()}
        if not self._lookup_enabled or not terms:
            self._favorite_selections = []
            self._update_text_highlights()
            return
        pattern = re.compile(r"\w+")
        single_words = {term for term in terms if pattern.fullmatch(term)}
        word_keys = {term.casefold() for term in single_words}
        other_terms = sorted(terms - single_words, key=lambda term: (-len(term), term))
        if other_terms:
            alternatives = [r"\s+".join(re.escape(part) for part in term.split()) for term in other_terms]
            pattern = re.compile(r"(?<!\w)(?:(?P<term>" + "|".join(alternatives) + r")|\w+)(?!\w)", re.IGNORECASE)
        highlight = QTextCharFormat()
        highlight.setBackground(QColor("#f9e6a2"))
        selections = []
        document = self.document()
        block = document.begin()
        while block.isValid():
            text = block.text()
            position = block.position()
            previous_end = 0
            for match in pattern.finditer(text):
                if match.lastgroup is None and match.group().casefold() not in word_keys:
                    continue
                # QTextCursor positions count UTF-16 code units.
                position += utf16_length(text[previous_end:match.start()])
                cursor = QTextCursor(document)
                cursor.setPosition(position)
                position += utf16_length(match.group())
                cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
                selection = QTextEdit.ExtraSelection()
                selection.cursor = cursor
                selection.format = highlight
                selections.append(selection)
                previous_end = match.end()
            block = block.next()
        self._favorite_selections = selections
        self._update_text_highlights()
        if reveal_word is None:
            return
        cursor = self.textCursor()
        if cursor.selectedText().strip().casefold() != reveal_word.casefold():
            return
        if not any(cursor.selectionStart() <= selection.cursor.selectionStart()
                   and selection.cursor.selectionEnd() <= cursor.selectionEnd() for selection in selections):
            return
        # The lookup selection is painted above the vocabulary highlight.
        horizontal = self.horizontalScrollBar()
        vertical = self.verticalScrollBar()
        x, y = horizontal.value(), vertical.value()
        cursor.clearSelection()
        self.setTextCursor(cursor)
        horizontal.setValue(x)
        vertical.setValue(y)

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        self._update_reader_width()
        self._fit_reader_images()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        if self._epub is not None:
            self._fit_reader_images()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._markdown_layout:
            document = self.document()
            layout = document.documentLayout()
            scroll_x = self.horizontalScrollBar().value()
            scroll_y = self.verticalScrollBar().value()
            with QPainter(self.viewport()) as painter:
                painter.setClipRegion(event.region())
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                for frame in _quote_frames(document.rootFrame()):
                    frame_format = frame.frameFormat()
                    rect = layout.frameBoundingRect(frame).translated(-scroll_x, -scroll_y)
                    rect.adjust(
                        frame_format.leftMargin(), frame_format.topMargin(),
                        -frame_format.rightMargin(), -frame_format.bottomMargin() - QUOTE_BOTTOM_PADDING_TRIM,
                    )
                    if not rect.intersects(event.rect()):
                        continue
                    radius = min(6, rect.width(), rect.height() / 2)
                    outline = QPainterPath()
                    outline.moveTo(rect.topLeft())
                    outline.lineTo(rect.right() - radius, rect.top())
                    outline.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + radius)
                    outline.lineTo(rect.right(), rect.bottom() - radius)
                    outline.quadTo(rect.right(), rect.bottom(), rect.right() - radius, rect.bottom())
                    outline.lineTo(rect.bottomLeft())
                    outline.closeSubpath()
                    painter.fillPath(outline, QColor("#f8f9fa"))
                    rule = QRectF(rect.left(), rect.top(), 3, rect.height())
                    painter.fillRect(rule, QColor("#c5d2df"))
        super().paintEvent(event)

    def _update_reader_width(self) -> None:
        if not self._markdown_layout:
            return
        margin = max(0, (self.width() - MARKDOWN_READER_WIDTH + 1) // 2)
        self.setViewportMargins(margin, 0, margin, 0)

    def _fit_reader_images(self) -> None:
        if not self._markdown_layout and (not self._epub_resources or not self.isVisible()):
            return
        # Reserve space for the scrollbar even when the images are still being laid out.
        width = max(1, self.maximumViewportSize().width() - self.verticalScrollBar().sizeHint().width())
        if width == self._image_fit_width:
            return
        self._image_fit_width = width

        document = self.document()
        images = []
        image_blocks = []
        tables = set()
        block = document.begin()
        while block.isValid():
            has_image = False
            for item in block:
                fragment = item.fragment()
                if fragment.charFormat().isImageFormat():
                    has_image = True
                    cursor = QTextCursor(document)
                    cursor.setPosition(fragment.position())
                    cursor.setPosition(fragment.position() + fragment.length(), QTextCursor.MoveMode.KeepAnchor)
                    images.append((cursor, fragment.charFormat().toImageFormat()))
                    if (table := cursor.currentTable()) is not None:
                        tables.add(table)
            if has_image:
                image_blocks.append(block)
            block = block.next()
        if not images:
            return

        edit = QTextCursor(document)
        edit.beginEditBlock()
        for table in tables:
            table_format = table.format()
            table_format.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
            table.setFormat(table_format)
        for block in image_blocks:
            block_format = block.blockFormat()
            # Proportional text leading otherwise adds a fraction of the image height.
            block_format.setLineHeight(100, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            if self._epub is not None and block.text().strip() == "\ufffc":
                block_format.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            QTextCursor(block).setBlockFormat(block_format)

        # Measure each text block without the image forcing the document wider.
        for cursor, image_format in images:
            image_format.setMaximumWidth(QTextLength(QTextLength.Type.FixedLength, 1))
            cursor.setCharFormat(image_format)
        edit.endEditBlock()
        document.markContentsDirty(0, document.characterCount())
        layout = document.documentLayout()
        reserve = max(0, self.viewport().width() - width)
        limits = [layout.blockBoundingRect(cursor.block()).width() - reserve for cursor, _ in images]
        edit.beginEditBlock()
        for (cursor, image_format), limit in zip(images, limits):
            image_format.setMaximumWidth(QTextLength(QTextLength.Type.FixedLength, max(1, int(limit))))
            cursor.setCharFormat(image_format)
        edit.endEditBlock()
        # Image size changes also move surrounding frames. Qt can retain zero-height
        # text blocks after an incremental layout, so invalidate the full document.
        document.markContentsDirty(0, document.characterCount())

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
        if self._lookup_enabled and self.LOOKUP_WORD.fullmatch(word):
            position = self.viewport().mapToGlobal(event.position().toPoint())
            self.word_lookup_requested.emit(word, position)

    def lookup_sentence(self, word: str) -> str:
        cursor = self.textCursor()
        if cursor.selectedText() != word:
            return ""
        # Use Qt cursors for offsets so supplementary Unicode characters count correctly.
        left, right = QTextCursor(cursor), QTextCursor(cursor)
        left.setPosition(cursor.selectionStart())
        right.setPosition(cursor.selectionEnd())
        left.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
        right.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        boundary = r"(?<=[.!?])\s+(?=[A-Z“‘\"'])|(?<=[。！？])\s*"
        before = re.split(boundary, left.selectedText() + word)[-1]
        after = re.split(boundary, word + right.selectedText(), maxsplit=1)[0]
        sentence = before[:-len(word)] + after
        return sentence.strip() if len(sentence) <= 1200 else ""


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
    DIRECTORY_ROLE = Qt.ItemDataRole.UserRole + 1
    HIGHLIGHT_FAVORITES_SETTING = "notes/highlightFavorites"
    READING_VOICE_SETTING = "notes/readingVoice"

    def __init__(
        self, root: Path, *, vocabulary: VocabularyContext | None = None,
        excerpt_store: EPUBExcerptStore | None = None,
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.root = root.resolve()
        self.vocabulary = vocabulary
        self._paths: list[Path] | None = None
        self._selected: Path | None = None
        data_root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))
        self.translation_cache = TranslationCache(data_root / "Translations" / "EPUB")
        self.excerpt_store = excerpt_store or EPUBExcerptStore(data_root / "epub-excerpts.sqlite3")
        self._book_excerpts: list[EPUBExcerpt] = []
        self._revealed_excerpt: EPUBExcerpt | None = None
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
        self._speech: QTextToSpeech | None = None
        self._speech_index: int | None = None
        self._speech_start: tuple[int, int] | None = None
        self.natural_narration = NaturalNarration(data_root, self)
        self.natural_narration.ready.connect(self._natural_reading_ready)
        self.natural_narration.paragraph_started.connect(self._natural_paragraph_started)
        self.natural_narration.finished.connect(self._stop_reading)
        self.natural_narration.failed.connect(self._natural_reading_failed)
        self._next_reading_block = QTimer(self, singleShot=True)
        self._next_reading_block.timeout.connect(self._read_current_block)
        self.setChildrenCollapsible(False)

        sidebar = QWidget()
        sidebar.setMinimumWidth(180)
        sidebar_layout = SidebarLayout(sidebar)
        controls = sidebar_layout.add_controls()
        heading = QLabel("笔记")
        heading.setObjectName("notesHeading")
        refresh = QPushButton("刷新")
        refresh.setObjectName("notesRefresh")
        refresh.clicked.connect(self.refresh)
        toolbar = QHBoxLayout()
        toolbar.addWidget(heading, 1)
        toolbar.addWidget(refresh)
        controls.addLayout(toolbar)
        self.search = QLineEdit(placeholderText="搜索笔记和电子书")
        self.search.setObjectName("notesSearch")
        self.search.textChanged.connect(self._show_matches)
        controls.addWidget(self.search)
        self.list = NotesTree()
        self.list.setObjectName("notesList")
        self.list.currentItemChanged.connect(self._select)
        if sys.platform == "darwin":
            self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.list.customContextMenuRequested.connect(self._show_note_menu)
        sidebar_layout.add_view(self.list)
        self.status = QLabel()
        self.status.setObjectName("secondaryText")
        self.status.setWordWrap(True)
        sidebar_layout.add_controls().addWidget(self.status)
        self.addWidget(sidebar)

        self.detail = QWidget()
        detail_layout = QVBoxLayout(self.detail)
        detail_layout.setContentsMargins(20, 10, 0, 0)
        header_layout = QVBoxLayout()
        header_layout.setContentsMargins(0, 0, 20, 0)
        detail_layout.addLayout(header_layout)
        self.title = QLabel("笔记")
        self.title.setObjectName("workspaceHeading")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.more_button = QPushButton("…", accessibleName="更多笔记操作", toolTip="更多笔记操作")
        self.more_button.setObjectName("historyNewButton")
        self.more_button.setMinimumWidth(28)
        self.more_menu = QMenu(self.more_button)
        self.more_button.clicked.connect(self._show_more_menu)
        self._contents_expanded = True
        self.contents = self.more_menu.addAction("收起目录", self._toggle_contents)
        self.highlight_favorites = self.more_menu.addAction("高亮生词")
        self.highlight_favorites.setCheckable(True)
        settings = vocabulary.settings if vocabulary is not None else None
        self._reading_settings = settings or QSettings("LocalTranscriber", "LocalTranscriber")
        self.highlight_favorites.setChecked(
            settings.value(self.HIGHLIGHT_FAVORITES_SETTING, True, type=bool) if settings is not None else True
        )
        self.highlight_favorites.toggled.connect(self._toggle_favorite_highlights)
        self.toggle_translations = self.more_menu.addAction("隐藏译文", self._toggle_translations)
        self.more_menu.addSeparator()
        self.open_file = self.more_menu.addAction("用系统应用打开", self._open_selected)
        self.translate_book = QPushButton("翻译本书")
        self.translate_book.setObjectName("historyNewButton")
        self.translate_book.clicked.connect(self._translate_book)
        self.translate_book.setVisible(False)
        self.find_button = QPushButton("查找")
        self.find_button.setObjectName("historyNewButton")
        self.find_button.setEnabled(False)
        find_key = QKeySequence(QKeySequence.StandardKey.Find)
        self.find_button.setToolTip(f"在当前文档中查找（{find_key.toString(QKeySequence.SequenceFormat.NativeText)}）")
        self.find_button.clicked.connect(self._open_find)
        self.excerpts_button = QPushButton("本书收藏", checkable=True)
        self.excerpts_button.setObjectName("historyNewButton")
        self.excerpts_button.toggled.connect(self._toggle_excerpts)
        actions = QWidget()
        action_row = QHBoxLayout(actions)
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.addWidget(self.translate_book)
        action_row.addWidget(self.find_button)
        action_row.addWidget(self.excerpts_button)
        action_row.addWidget(self.more_button)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(actions, alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        header_layout.addLayout(top)
        self.translation_status = QLabel()
        self.translation_status.setObjectName("secondaryText")
        self.translation_status.setWordWrap(True)
        self.translation_status.setVisible(False)
        header_layout.addWidget(self.translation_status)
        self.reading_toolbar = QWidget()
        reading_row = QHBoxLayout(self.reading_toolbar)
        reading_row.setContentsMargins(0, 0, 0, 0)
        self.read_button = QPushButton("朗读")
        self.read_button.setToolTip("从所选文字所在段落或当前可见段落开始朗读")
        self.read_button.clicked.connect(self._toggle_reading)
        self.stop_reading_button = QPushButton("停止")
        self.stop_reading_button.setEnabled(False)
        self.stop_reading_button.clicked.connect(self._stop_reading)
        self.reading_voice = QComboBox(accessibleName="朗读语音")
        self.reading_voice.addItem("系统语音", "system")
        self.reading_voice.addItem("自然朗读（离线）", "natural")
        if self._reading_settings.value(self.READING_VOICE_SETTING) == "natural":
            self.reading_voice.setCurrentIndex(1)
        self.reading_voice.currentIndexChanged.connect(self._reading_voice_changed)
        self.reading_rate = QComboBox(accessibleName="朗读语速", toolTip="语速对尚未生成的段落生效")
        for rate in (0.75, 1.0, 1.25, 1.5):
            self.reading_rate.addItem(f"{rate:g}×", rate)
        self.reading_rate.setCurrentIndex(1)
        self.reading_rate.currentIndexChanged.connect(self._reading_rate_changed)
        self.reading_status = QLabel()
        self.reading_status.setObjectName("secondaryText")
        self.reading_status.setWordWrap(True)
        reading_row.addWidget(self.read_button)
        reading_row.addWidget(self.stop_reading_button)
        reading_row.addWidget(self.reading_voice)
        reading_row.addWidget(self.reading_rate)
        reading_row.addWidget(self.reading_status, 1)
        header_layout.addWidget(self.reading_toolbar)
        self.preview = NotesPreview(self.root)
        self.preview.setObjectName("notesPreview")
        self.preview.word_lookup_requested.connect(self.word_lookup_requested)
        self.preview.excerpt_requested.connect(self._save_excerpt)
        self.preview.reading_requested.connect(self._start_reading)
        self._pdf_preview: PDFPreview | None = None
        self._readers = QStackedWidget()
        self._readers.addWidget(self.preview)
        self.find_bar = self._create_find_bar()
        header_layout.addWidget(self.find_bar, alignment=Qt.AlignmentFlag.AlignRight)
        QShortcut(find_key, self, self._open_find, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.contents_tree = QTreeWidget()
        self.contents_tree.setObjectName("notesContents")
        self.contents_tree.setAccessibleName("目录")
        self.contents_tree.setHeaderHidden(True)
        self.contents_tree.setIndentation(16)
        self.contents_tree.setUniformRowHeights(True)
        self.contents_tree.setMinimumWidth(140)
        self.contents_tree.itemClicked.connect(self._jump_to_contents)
        self.contents_tree.itemActivated.connect(self._jump_to_contents)
        reading_splitter = SidebarSplitter(Qt.Orientation.Horizontal)
        reading_splitter.setChildrenCollapsible(False)
        reading_splitter.addWidget(self.contents_tree)
        reading_splitter.addWidget(self._readers)
        self.excerpts_panel = self._create_excerpts_panel()
        reading_splitter.addWidget(self.excerpts_panel)
        reading_splitter.setStretchFactor(1, 1)
        reading_splitter.setSizes([190, 560])
        detail_layout.addWidget(reading_splitter, 1)
        self.addWidget(self.detail)
        self.setStretchFactor(1, 1)
        self.setSizes([250, 750])
        self._select(None)

    def _toggle_reading(self) -> None:
        if self._speech_index is not None:
            if self.reading_voice.currentData() == "natural":
                paused = self.natural_narration.toggle_pause()
                self.read_button.setText("继续" if paused else "暂停")
            elif self._speech is not None and self._speech.state() == QTextToSpeech.State.Paused:
                self._speech.resume()
            elif self._speech is not None and self._speech.state() == QTextToSpeech.State.Speaking:
                self._speech.pause(QTextToSpeech.BoundaryHint.Immediate)
            return

        blocks = self.preview.reading_blocks()
        if not blocks:
            return
        cursor = self.preview.textCursor()
        if cursor.hasSelection():
            block_number = self.preview.document().findBlock(cursor.selectionStart()).blockNumber()
        else:
            block_number = self.preview.cursorForPosition(QPoint(self.preview.viewport().width() // 2, 0)).blockNumber()
        index = next(
            (index for index, (block, _) in enumerate(blocks) if block.blockNumber() >= block_number),
            len(blocks) - 1,
        )
        self._start_reading(index)

    def _start_reading(self, index: int, offset: int = 0) -> None:
        blocks = self.preview.reading_blocks()
        if not 0 <= index < len(blocks):
            return
        self._stop_reading()
        self._speech_index = index
        self._speech_start = index, offset
        self.stop_reading_button.setEnabled(True)
        language = self._book.language if self._book else None
        if self.reading_voice.currentData() == "natural":
            self.read_button.setEnabled(False)
            self.reading_status.setText("正在准备朗读…")
            texts = [text for _, text in blocks]
            if offset:
                texts[index] = self.preview.reading_block_suffix(blocks[index][0], offset)
            error = self.natural_narration.play(texts, index, language)
            if error:
                self._natural_reading_failed(error)
            return

        self._speech = QTextToSpeech("darwin", parent=self)
        if self._speech.state() == QTextToSpeech.State.Error:
            self._reading_failed()
            return

        preferred = QLocale(language) if language else QLocale.system()
        locales = self._speech.availableLocales()
        locale = preferred if preferred in locales else next(
            (locale for locale in locales if locale.language() == preferred.language()), QLocale.system()
        )
        if self._speech.locale() != locale:
            self._speech.setLocale(locale)
        self._speech.stateChanged.connect(self._speech_state_changed)
        self._speech.errorOccurred.connect(self._reading_failed)

        self._read_current_block()

    def _reading_offset(self, index: int) -> int:
        if self._speech_start is not None and self._speech_start[0] == index:
            return self._speech_start[1]
        return 0

    def _reading_voice_changed(self) -> None:
        self._stop_reading()
        self._reading_settings.setValue(self.READING_VOICE_SETTING, self.reading_voice.currentData())
        self._prepare_natural_reading()

    def _reading_rate_changed(self) -> None:
        self.natural_narration.rate = self.reading_rate.currentData()

    def _prepare_natural_reading(self) -> None:
        if self.reading_toolbar.isVisible() and self.reading_voice.currentData() == "natural":
            error = self.natural_narration.prepare()
            if error:
                self.reading_status.setText(error)
            elif not self.natural_narration.prepared:
                self.reading_status.setText("正在加载本地语音模型…")

    def _natural_reading_ready(self) -> None:
        if self._speech_index is None and self.reading_voice.currentData() == "natural":
            self.reading_status.clear()

    def _natural_paragraph_started(self, index: int) -> None:
        if self._speech_index is None:
            return
        self._speech_index = index
        self.preview.show_reading_block(self.preview.reading_blocks()[index][0], start=self._reading_offset(index))
        self.reading_status.clear()
        self.read_button.setText("暂停")
        self.read_button.setEnabled(True)

    def _natural_reading_failed(self, error: str) -> None:
        self._stop_reading()
        if self.reading_voice.currentData() == "natural":
            self.reading_status.setText(error)

    def _read_current_block(self) -> None:
        if self._speech is None or self._speech_index is None:
            return
        blocks = self.preview.reading_blocks()
        if self._speech_index >= len(blocks):
            self._stop_reading()
            return
        block, text = blocks[self._speech_index]
        offset = self._reading_offset(self._speech_index)
        if offset:
            text = self.preview.reading_block_suffix(block, offset)
        self.read_button.setEnabled(False)
        self.preview.show_reading_block(block, start=offset)
        self._speech.setRate(self.reading_rate.currentData() - 1.0)
        self._speech.say(text)

    def _speech_state_changed(self, state: QTextToSpeech.State) -> None:
        if self._speech_index is None:
            return
        if state == QTextToSpeech.State.Speaking:
            self.read_button.setText("暂停")
            self.read_button.setEnabled(True)
        elif state == QTextToSpeech.State.Paused:
            self.read_button.setText("继续")
            self.read_button.setEnabled(True)
        elif state == QTextToSpeech.State.Ready:
            self._speech_index += 1
            self.read_button.setEnabled(False)
            self._next_reading_block.start(0)

    def _reading_failed(self, *_error: object) -> None:
        self._stop_reading()
        self.reading_status.setText("无法朗读，请检查 macOS 的系统语音设置。")

    def _stop_reading(self) -> None:
        self.natural_narration.stop()
        speech, self._speech = self._speech, None
        self._speech_index = None
        self._speech_start = None
        self._next_reading_block.stop()
        if speech is not None:
            speech.blockSignals(True)
            if speech.state() in (QTextToSpeech.State.Speaking, QTextToSpeech.State.Paused):
                speech.stop(QTextToSpeech.BoundaryHint.Immediate)
            speech.deleteLater()
        self.preview.show_reading_block(None)
        self.read_button.setText("朗读")
        self.read_button.setEnabled(True)
        self.stop_reading_button.setEnabled(False)
        self.reading_status.clear()

    def _show_reading_controls(self) -> None:
        self.reading_toolbar.setVisible(
            sys.platform == "darwin" and bool(self.preview.reading_blocks())
        )
        self._prepare_natural_reading()

    def _create_excerpts_panel(self) -> QWidget:
        panel = QWidget()
        panel.setMinimumWidth(210)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 0, 0, 0)
        self.excerpts_status = QLabel()
        self.excerpts_status.setObjectName("secondaryText")
        self.excerpts_status.setWordWrap(True)
        layout.addWidget(self.excerpts_status)
        self.excerpts_list = QListWidget()
        self.excerpts_list.setAccessibleName("本书收藏")
        self.excerpts_list.setWordWrap(True)
        self.excerpts_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.excerpts_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.excerpts_list.setSpacing(4)
        self.excerpts_list.itemClicked.connect(self._jump_to_excerpt)
        self.excerpts_list.itemActivated.connect(self._jump_to_excerpt)
        layout.addWidget(self.excerpts_list, 1)
        self.remove_excerpt = QPushButton("取消收藏")
        self.remove_excerpt.setEnabled(False)
        self.remove_excerpt.clicked.connect(self._remove_excerpt)
        self.excerpts_list.currentItemChanged.connect(
            lambda item, _previous: self.remove_excerpt.setEnabled(item is not None)
        )
        layout.addWidget(self.remove_excerpt, alignment=Qt.AlignmentFlag.AlignRight)
        return panel

    def _toggle_excerpts(self, visible: bool) -> None:
        self.excerpts_panel.setVisible(visible)
        if visible:
            self._refresh_excerpts()

    def _refresh_excerpts(self) -> None:
        self.excerpts_list.clear()
        try:
            excerpts = self.excerpt_store.list(self._book.source_id) if self._book is not None else []
        except (OSError, sqlite3.Error):
            self.excerpts_status.setText("暂时无法读取本书收藏。")
            self.excerpts_status.show()
            return
        self._book_excerpts = excerpts
        self.preview.set_excerpt_marks(excerpts)
        for excerpt in excerpts:
            item = QListWidgetItem(excerpt.text)
            item.setData(Qt.ItemDataRole.UserRole, excerpt)
            if excerpt.chapter:
                item.setToolTip("<p>" + html.escape(excerpt.chapter) + "</p>")
            self.excerpts_list.addItem(item)
        self.excerpts_status.setText("" if excerpts else "还没有收藏。选中正文中的文字，右键选择「收藏所选文字」。")
        self.excerpts_status.setVisible(bool(self.excerpts_status.text()))

    def _save_excerpt(self, excerpt: EPUBExcerpt) -> None:
        if self._book is None:
            return
        try:
            self.excerpt_store.save(self._book.source_id, excerpt)
        except (OSError, sqlite3.Error):
            message = "收藏未能保存，请重试。"
            if self.excerpts_button.isChecked():
                self.excerpts_status.setText(message)
                self.excerpts_status.show()
            else:
                QToolTip.showText(
                    self.excerpts_button.mapToGlobal(self.excerpts_button.rect().bottomLeft()),
                    message, self.excerpts_button,
                )
            return
        self._refresh_excerpts()

    def _jump_to_excerpt(self, item: QListWidgetItem) -> None:
        excerpt = item.data(Qt.ItemDataRole.UserRole)
        if self.preview.show_excerpt(excerpt):
            self._revealed_excerpt = excerpt
            self.excerpts_status.hide()
        else:
            self._revealed_excerpt = None
            self.preview.clear_excerpt()
            self.excerpts_status.setText("暂时无法定位这条收藏的原文。")
            self.excerpts_status.show()

    def _remove_excerpt(self) -> None:
        item = self.excerpts_list.currentItem()
        if item is None or self._book is None:
            return
        excerpt = item.data(Qt.ItemDataRole.UserRole)
        try:
            self.excerpt_store.remove(self._book.source_id, excerpt)
        except (OSError, sqlite3.Error):
            self.excerpts_status.setText("未能取消收藏，请重试。")
            self.excerpts_status.show()
            return
        if excerpt == self._revealed_excerpt:
            self._revealed_excerpt = None
            self.preview.clear_excerpt()
        self._refresh_excerpts()

    def _show_more_menu(self) -> None:
        width = self.more_menu.sizeHint().width()
        button = self.more_button
        self.more_menu.popup(button.mapToGlobal(QPoint(button.width() - width, button.height() + 4)))

    def _create_find_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("notesFindBar")
        bar.setMaximumWidth(360)
        bar.setStyleSheet("""
            QWidget#notesFindBar { background: #fff; border: 1px solid #dedede; border-radius: 12px; }
            QLineEdit { background: transparent; color: #202020; border: 1px solid transparent;
                        placeholder-text-color: #626262; border-radius: 7px; padding: 4px 7px; font-size: 13px; }
            QLineEdit:focus { border-color: #8f8f8f; }
            QLabel { color: #626262; font-size: 12px; }
            QToolButton { background: transparent; border: 1px solid transparent; border-radius: 7px; }
            QToolButton:hover { background: #f0f0f0; }
            QToolButton:focus { border-color: #8f8f8f; }
        """)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(5, 4, 5, 4)
        layout.setSpacing(4)
        self.find_input = QLineEdit(placeholderText="在文档中查找")
        self.find_input.setAccessibleName("在当前文档中查找")
        layout.addWidget(self.find_input, 1)
        self.find_count = QLabel()
        self.find_count.setMinimumWidth(52)
        self.find_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.find_count)
        self.find_previous = QToolButton(icon=_find_icon(((4, 10), (8, 6), (12, 10))),
                                         accessibleName="上一处匹配", toolTip="上一处（Shift + Enter）")
        self.find_next = QToolButton(icon=_find_icon(((4, 6), (8, 10), (12, 6))),
                                     accessibleName="下一处匹配", toolTip="下一处（Enter）")
        close = QToolButton(icon=_find_icon(((5, 5), (11, 11)), ((11, 5), (5, 11))),
                            accessibleName="关闭查找", toolTip="关闭查找（Esc）")
        for button in (self.find_previous, self.find_next, close):
            button.setFixedSize(28, 28)
            button.setIconSize(QSize(16, 16))
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            layout.addWidget(button)
        self.find_previous.clicked.connect(lambda: self._step_find(-1))
        self.find_next.clicked.connect(lambda: self._step_find(1))
        close.clicked.connect(self._close_find)
        self.find_input.returnPressed.connect(lambda: self._step_find(1))
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QShortcut(QKeySequence(Qt.Modifier.SHIFT | key), self.find_input, lambda: self._step_find(-1),
                      context=Qt.ShortcutContext.WidgetShortcut)
        self._find_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._close_find,
                                      context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_escape.setEnabled(False)
        self._find_timer = QTimer(bar, singleShot=True, interval=160)
        self._find_timer.timeout.connect(self._run_find)
        self.find_input.textChanged.connect(self._schedule_find)
        self._find_matches: list[QTextCursor] = []
        self._find_total = 0
        self._find_index = 0
        self._update_find_count()
        bar.hide()
        return bar

    def _open_find(self) -> None:
        if not self.find_button.isEnabled():
            return
        self.find_bar.show()
        self._find_escape.setEnabled(True)
        self.find_input.setFocus()
        self.find_input.selectAll()

    def _close_find(self) -> None:
        if self.find_bar.isHidden():
            return
        self._reset_find()
        self._readers.currentWidget().setFocus()

    def _reset_find(self) -> None:
        if self.find_bar.isHidden():
            return
        self.find_bar.hide()
        self._find_escape.setEnabled(False)
        self.find_input.clear()

    def _schedule_find(self, query: str) -> None:
        self._find_timer.stop()
        self._find_matches = []
        self._find_total = self._find_index = 0
        if self._readers.currentWidget() is self.preview:
            self.preview.show_find_match(None)
        elif self._pdf_preview is not None:
            self._pdf_preview.clear_find()
        self.find_count.clear()
        self.find_previous.setEnabled(False)
        self.find_next.setEnabled(False)
        if query.strip():
            self._find_timer.start()

    def _run_find(self, *, reveal: bool = True) -> None:
        self._find_timer.stop()
        query = self.find_input.text().strip()
        if not query:
            return
        if self._readers.currentWidget() is self.preview:
            self._find_matches = self.preview.find_matches(query)
            self._find_total = len(self._find_matches)
        elif self._pdf_preview is not None:
            self._find_total = self._pdf_preview.find_matches(query)
        self._find_index = min(self._find_index, max(0, self._find_total - 1))
        self._show_find_match(reveal=reveal)

    def _step_find(self, step: int) -> None:
        if self._find_timer.isActive():
            self._run_find()
        elif self._find_total:
            self._find_index = (self._find_index + step) % self._find_total
            self._show_find_match()

    def _show_find_match(self, *, reveal: bool = True) -> None:
        if self._readers.currentWidget() is self.preview:
            match = self._find_matches[self._find_index] if self._find_total else None
            self.preview.show_find_match(match, reveal=reveal)
        elif self._find_total and self._pdf_preview is not None:
            self._pdf_preview.show_find_match(self._find_index)
        self._update_find_count()

    def _update_find_count(self) -> None:
        self.find_previous.setEnabled(self._find_total > 1)
        self.find_next.setEnabled(self._find_total > 1)
        if self._find_total:
            self.find_count.setText(f"{self._find_index + 1} / {self._find_total}")
        else:
            self.find_count.setText("无匹配" if self.find_input.text().strip() else "")

    def _request_pdf_word_lookup(self, word: str, position: QPoint) -> None:
        if self._readers.currentWidget() is self._pdf_preview and self.preview.LOOKUP_WORD.fullmatch(word):
            self.word_lookup_requested.emit(word, position)

    def lookup_sentence(self, word: str) -> str:
        if self._readers.currentWidget() is self.preview:
            return self.preview.lookup_sentence(word)
        return ""

    def lookup_source(self, word: str) -> FavoriteSource | None:
        path = self._selected
        if path is None:
            return None
        source: FavoriteSource = {
            "kind": path.suffix.casefold().lstrip("."), "title": self.title.text(), "path": str(path),
        }
        if sentence := self.lookup_sentence(word):
            source["sentence"] = sentence
        if self._book is not None and self._readers.currentWidget() is self.preview:
            cursor = self.preview.textCursor()
            if cursor.selectedText() == word:
                cursor.setPosition(cursor.selectionStart())
                for block, chapter in self.preview._source_blocks():
                    if block == cursor.block():
                        if chapter:
                            source["chapter"] = chapter
                        break
        return source

    def _toggle_favorite_highlights(self, enabled: bool) -> None:
        if self.vocabulary is not None and self.vocabulary.settings is not None:
            self.vocabulary.settings.setValue(self.HIGHLIGHT_FAVORITES_SETTING, enabled)
        self.refresh_favorite_highlights()

    def refresh_favorite_highlights(self, word: str | None = None, favorite: bool = False) -> None:
        words = []
        if (self.vocabulary is not None and self.highlight_favorites.isVisible()
                and self.highlight_favorites.isChecked()):
            try:
                words = self.vocabulary.store.favorite_words_by_recency()
            except (OSError, sqlite3.Error):
                pass
        self.preview.set_favorite_highlights(words, reveal_word=word if favorite else None)

    def _set_contents(self, entries: Iterable[ContentsEntry]) -> None:
        self.contents_tree.clear()
        parents: list[tuple[int, QTreeWidgetItem]] = []
        for title, depth, target in entries:
            while parents and parents[-1][0] >= depth:
                parents.pop()
            parent = parents[-1][1] if parents else self.contents_tree.invisibleRootItem()
            item = QTreeWidgetItem(parent, [title])
            item.setToolTip(0, title)
            item.setData(0, Qt.ItemDataRole.UserRole, target)
            parents.append((depth, item))
        self.contents_tree.expandToDepth(0)
        has_contents = self.contents_tree.topLevelItemCount() > 0
        self.contents.setVisible(has_contents)
        self.contents_tree.setVisible(has_contents and self._contents_expanded)

    def _toggle_contents(self) -> None:
        self._contents_expanded = not self._contents_expanded
        self.contents.setText("收起目录" if self._contents_expanded else "展开目录")
        self.contents_tree.setVisible(self.contents.isVisible() and self._contents_expanded)

    def _jump_to_contents(self, item: QTreeWidgetItem, _column: int) -> None:
        target = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(target, str):
            self.preview.scrollToAnchor(target)
        elif isinstance(target, tuple) and self._pdf_preview is not None:
            self._pdf_preview.jump_to_outline(target)

    def ensure_loaded(self) -> None:
        if self._paths is None:
            self.refresh()

    def refresh(self) -> None:
        def tree_order(path: Path) -> tuple[tuple[bool, str, str], ...]:
            parts = path.relative_to(self.root).parts
            # Compare siblings by type before comparing their names.
            return tuple(
                (index == len(parts) - 1, name.casefold(), name)
                for index, name in enumerate(parts)
            )

        self._paths = []
        if self.root.is_dir():
            self._paths = sorted(
                (path for path in self.root.rglob("*") if path.suffix.casefold() in self.FORMATS
                 and not any(part.startswith(".") for part in path.relative_to(self.root).parts)
                 and path.is_file() and path.resolve().is_relative_to(self.root)),
                key=tree_order,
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
                        folder.setData(0, self.DIRECTORY_ROLE, "/".join(key))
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
            directory = item.data(0, self.DIRECTORY_ROLE)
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
        self._stop_reading()
        self.reading_toolbar.hide()
        self.reading_status.clear()
        self._reset_find()
        self.find_button.setEnabled(False)
        if path != self._selected and self._translation_path is not None:
            self.mac_translation.cancel()
        self._selected = path
        self._book_excerpts = []
        self._revealed_excerpt = None
        self.excerpts_button.setChecked(False)
        self.excerpts_button.hide()
        self.excerpts_panel.hide()
        self.excerpts_list.clear()
        self.more_button.setVisible(path is not None)
        self.highlight_favorites.setVisible(False)
        self._set_contents(())
        self._book = None
        self._book_translation_path = None
        self._book_translations = {}
        self._show_translations = True
        self.translate_book.setVisible(False)
        self.toggle_translations.setVisible(False)
        self.translation_status.setVisible(False)
        self.preview.clear_epub()
        if self._pdf_preview is not None and self._readers.currentWidget() is self._pdf_preview:
            self._pdf_preview.clear()
            self._readers.setCurrentWidget(self.preview)
        self.title.setText(path.stem if path else "笔记")
        self.title.show()
        if path is None:
            self.preview.set_message("从左侧选择一份笔记开始阅读。")
        elif path.suffix.casefold() == ".epub":
            self._show_epub(path)
        elif path.suffix.casefold() == ".pdf":
            self._show_pdf(path)
        else:
            try:
                content = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                self.preview.set_message("暂时无法读取这份笔记。请确认文件已从 iCloud 下载。")
                return
            rendered_content = _markdown_body(content)
            self._set_contents(self.preview.set_markdown(content, path))
            self.find_button.setEnabled(True)
            self.highlight_favorites.setVisible(self.vocabulary is not None)
            self.refresh_favorite_highlights()
            first_line = rendered_content.lstrip().partition("\n")[0].strip()
            if first_line.removeprefix("# ") == path.stem and first_line.startswith("# "):
                self.title.hide()
        self._show_reading_controls()

    def _show_pdf(self, path: Path) -> None:
        if QApplication.platformName() != "cocoa":
            self.preview.set_message("在「更多笔记操作」中选择「用系统应用打开」，即可阅读这份 PDF。")
            return
        if self._pdf_preview is None:
            try:
                self._pdf_preview = PDFPreview(self._readers)
            except (OSError, RuntimeError):
                self.preview.set_message("无法启动 PDF 预览。请用系统应用打开。")
                return
            self._pdf_preview.word_lookup_requested.connect(
                self._request_pdf_word_lookup, Qt.ConnectionType.QueuedConnection
            )
            self._pdf_preview.find_requested.connect(self._open_find, Qt.ConnectionType.QueuedConnection)
            self._readers.addWidget(self._pdf_preview)
        error = self._pdf_preview.load(path)
        if error:
            self.preview.set_message(error)
        else:
            self.preview.set_message("")
            self._readers.setCurrentWidget(self._pdf_preview)
            self.find_button.setEnabled(True)
            self._set_contents(self._pdf_preview.outline())

    def _show_epub(self, path: Path) -> None:
        try:
            book = read_epub(path)
        except (EPUBError, OSError) as exc:
            self.preview.set_message(f"暂时无法读取这本 EPUB。\n\n{exc}")
            return
        self.title.setText(book.title)
        self._book = book
        self.excerpts_button.show()
        items = [{"start": segment.index, "end": segment.index, "text": segment.text}
                 for segment in book.segments]
        self._book_translation_path = self.translation_cache.path_for(items)
        valid_keys = {str(segment.index) for segment in book.segments}
        self._book_translations = {
            key: text for key, text in self.translation_cache.read(self._book_translation_path).items()
            if key in valid_keys
        }
        self.preview.set_epub(book, self._book_translations)
        self._refresh_excerpts()
        self.find_button.setEnabled(True)
        self.highlight_favorites.setVisible(self.vocabulary is not None)
        self.refresh_favorite_highlights()
        self._set_contents((entry.title, entry.depth, entry.anchor) for entry in book.toc)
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
        self.preview.set_excerpt_marks(self._book_excerpts)
        self.refresh_favorite_highlights()
        if self._revealed_excerpt is not None:
            self.preview.show_excerpt(self._revealed_excerpt, reveal=False)
        bar.setValue(round(ratio * bar.maximum()))
        if not self.find_bar.isHidden():
            self._run_find(reveal=False)
        if self._speech_index is not None and (
            self.reading_voice.currentData() == "system" or self.read_button.isEnabled()
        ):
            blocks = self.preview.reading_blocks()
            if self._speech_index < len(blocks):
                self.preview.show_reading_block(
                    blocks[self._speech_index][0], start=self._reading_offset(self._speech_index), reveal=False,
                )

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

    def _show_note_menu(self, position: QPoint) -> None:
        item = self.list.itemAt(position)
        if item is None:
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path is None:
            directory = item.data(0, self.DIRECTORY_ROLE)
            if directory is None:
                return
            path = self.root / directory
        menu = QMenu(self.list)
        reveal = menu.addAction("在 Finder 中显示")
        action = menu.exec(self.list.viewport().mapToGlobal(position))
        menu.deleteLater()
        if action != reveal:
            return
        if not path.exists():
            self.status.setText("找不到该文件或文件夹。请刷新笔记列表。")
            return
        started, _ = QProcess.startDetached("/usr/bin/open", ["-R", str(path)])
        if not started:
            self.status.setText("无法在 Finder 中显示该项目。")

    def _open_selected(self) -> None:
        if self._selected is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._selected))):
            self.status.setText("无法打开文件，请确认文件已下载并装有对应的阅读应用。")

    def hideEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._stop_reading()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        self._prepare_natural_reading()

    def close_reading(self) -> None:
        self._stop_reading()
        self.natural_narration.close()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.close_reading()
        self.mac_translation.close()
        super().closeEvent(event)
