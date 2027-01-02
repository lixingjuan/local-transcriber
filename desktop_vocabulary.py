"""Desktop vocabulary browser and pronunciation player."""

from base64 import b64encode
from dataclasses import replace
from html import escape
from pathlib import Path
import csv
import sqlite3
from sys import platform
from urllib.parse import quote

from PySide6.QtCore import (
    QEvent, QObject, QPointF, QProcess, QRunnable, QSettings, QSignalBlocker, QSize, Qt,
    QThreadPool, QTimer, QUrl, Signal,
)
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHeaderView, QInputDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QSizeGrip, QSizePolicy, QSpinBox,
    QToolTip, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop_tree import SidebarLayout, SidebarSplitter, SidebarTree
from desktop_wordmap import VocabularyComboBox, WordMapPane
from desktop_word_notes import WordNoteDialog
from eudic_etymology import EtymologyDictionary
from eudic_wordmap import EudicWordMap
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import (
    DATA, FavoriteSource, Textbook, VocabularyStore, local_recordings, pronunciation_credit,
    wiktionary_pronunciations,
)
from word_detail_web import WordDetailWeb
from word_utils import word_key


def open_eudic(word, parent, on_failure):
    if platform != "darwin" or not word:
        return
    process = QProcess(parent)

    def finish(failed):
        if failed:
            on_failure("无法打开 EuDic 2，请确认已安装。")
        process.deleteLater()

    process.finished.connect(
        lambda code, status: finish(code != 0 or status != QProcess.ExitStatus.NormalExit)
    )
    process.errorOccurred.connect(
        lambda error: finish(True) if error == QProcess.ProcessError.FailedToStart else None
    )
    # Both installed editions register eudic://. Target the EuDic 2 bundle explicitly.
    process.start("/usr/bin/open", ["-b", "eusoft.eudic.ip", "eudic://dict/" + quote(word, safe="")])


VOCABULARY_STYLE = """
    QDialog#vocabWordDialog { background: #ffffff; }
    QWidget#vocabDetail { background: #ffffff; }
    QLabel#vocabTitle { color: #202124; }
    QLabel#vocabSecondary, QLabel#vocabStatus { color: #666871; font-size: 12px; }
    QComboBox#vocabPicker, QLineEdit#vocabSearch, QComboBox#vocabSensePicker {
        background: #ffffff; color: #303136; border: 1px solid #e5e5e8;
        border-radius: 8px; padding: 6px 9px;
    }
    QComboBox#vocabPicker, QComboBox#vocabSensePicker { padding-right: 24px; }
    QComboBox#vocabPicker::drop-down, QComboBox#vocabSensePicker::drop-down {
        width: 23px; border: none; background: transparent;
    }
    QComboBox#vocabPicker::down-arrow, QComboBox#vocabSensePicker::down-arrow { width: 0; height: 0; }
    QComboBox#vocabPicker:focus, QLineEdit#vocabSearch:focus,
    QComboBox#vocabSensePicker:focus { border-color: #9a9da6; }
    QListWidget#vocabWords {
        background: transparent; border: none; outline: none; color: #303136;
    }
    QListWidget#vocabWords::item { border-radius: 7px; padding: 6px 9px; }
    QListWidget#vocabWords::item:hover { background: #efeff1; }
    QListWidget#vocabWords::item:selected {
        background: #e8e8ec; color: #202124;
    }
    QTreeWidget#vocabChapterTree {
        background: transparent; border: none; outline: none;
        color: #292929; font-size: 13px;
    }
    QPushButton#vocabAccent, QPushButton#vocabSmallAction, QPushButton#vocabSideAction {
        background: #ffffff; color: #3c3d44; border: 1px solid #e5e5e8;
        border-radius: 8px; padding: 5px 10px;
    }
    QPushButton#vocabSmallAction { background: transparent; border-color: transparent; padding: 4px 7px; }
    QPushButton#vocabAccent:hover, QPushButton#vocabSmallAction:hover,
    QPushButton#vocabSideAction:hover { background: #f2f2f4; border-color: #dcdce1; }
    QPushButton#vocabAccent:focus, QPushButton#vocabSmallAction:focus,
    QPushButton#vocabSideAction:focus { border-color: #9a9da6; }
    QPushButton#vocabSmallAction:disabled { color: #8c8d95; }
"""


def speaker_icon(color, waves):
    pixmap = QPixmap(48, 48)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, 1.8)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in (
        (2, 9), (6, 9), (11, 5), (11, 19), (6, 15), (2, 15)
    )]))
    for radius in (4, 7, 10)[:waves]:
        painter.drawArc(11 - radius, 12 - radius, radius * 2, radius * 2, -45 * 16, 90 * 16)
    painter.end()
    return QIcon(pixmap)


class ImportSignals(QObject):
    finished = Signal(object, str)


class DictionaryImport(QRunnable):
    def __init__(self, store: VocabularyStore, path: Path):
        super().__init__()
        self.store = store
        self.path = path
        self.signals = ImportSignals()

    def run(self):
        try:
            dictionary_id = self.store.import_file(self.path)
        except (csv.Error, OSError, EOFError, ValueError, TypeError, AttributeError, sqlite3.Error) as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(dictionary_id, "")


class ExtensionImport(QRunnable):
    def __init__(self, path, directory, title):
        super().__init__()
        self.path = path
        self.directory = directory
        self.title = title
        self.signals = ImportSignals()

    def run(self):
        try:
            graph = EudicWordMap(self.path)
            try:
                graph.word_count()
            except ValueError:
                result = EtymologyDictionary.import_file(self.path, self.directory, self.title)
            else:
                result = graph
        except (ValueError, OSError, sqlite3.Error) as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(result, "")


class WordTitle(QLabel):
    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        # Let long titles wrap in a narrow detail pane.
        self.setMinimumWidth(1)
        self.set_word("")

    def set_word(self, word: str):
        self.word = word
        self.setWordWrap(bool(word))
        self.setText(word or "背单词")
        self.setToolTip("双击复制" if word else "")
        self.setCursor(Qt.CursorShape.PointingHandCursor if word else Qt.CursorShape.ArrowCursor)

    def sizeHint(self):
        hint = super().sizeHint()
        if self.wordWrap():
            # Prefer the full title before the layout assigns space to the stretch.
            text_width = self.fontMetrics().size(Qt.TextFlag.TextExpandTabs.value, self.text()).width()
            margins = self.contentsMargins()
            hint.setWidth(text_width + margins.left() + margins.right())
            hint.setHeight(self.heightForWidth(hint.width()))
        return hint

    def mouseDoubleClickEvent(self, event):
        if self.word and event.button() == Qt.MouseButton.LeftButton:
            QApplication.clipboard().setText(self.word)
            QToolTip.showText(event.globalPosition().toPoint(), "已复制", self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


WORDMAP_EXTENSION = "wordmap"
FAVORITES_SOURCE = "favorites"


class ExtensionDisplayDialog(QDialog):
    def __init__(self, rows, hidden, parent):
        super().__init__(parent)
        self.setWindowTitle("扩充词典")
        self.resize(420, 290)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("勾选要展示的词典，并调整它们的顺序。"))
        self.items = QListWidget()
        self.items.setAccessibleName("扩充词典展示顺序")
        for key, title in rows:
            item = QListWidgetItem(title, self.items)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Unchecked if key in hidden else Qt.CheckState.Checked)
        if not rows:
            layout.addWidget(QLabel("暂无扩充词典。"))
        layout.addWidget(self.items, 1)
        controls = QHBoxLayout()
        self.up = QPushButton("上移")
        self.down = QPushButton("下移")
        for button, step in ((self.up, -1), (self.down, 1)):
            controls.addWidget(button)
            button.clicked.connect(lambda checked=False, delta=step: self._move(delta))
        controls.addStretch()
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.items.currentRowChanged.connect(self._update_moves)
        self.items.setCurrentRow(0)
        self._update_moves(self.items.currentRow())

    def _update_moves(self, row):
        self.up.setEnabled(row > 0)
        self.down.setEnabled(0 <= row < self.items.count() - 1)

    def _move(self, step):
        row = self.items.currentRow()
        item = self.items.takeItem(row)
        self.items.insertItem(row + step, item)
        self.items.setCurrentItem(item)

    def preferences(self):
        order, hidden = [], []
        for row in range(self.items.count()):
            item = self.items.item(row)
            key = item.data(Qt.ItemDataRole.UserRole)
            order.append(key)
            if item.checkState() == Qt.CheckState.Unchecked:
                hidden.append(key)
        return order, hidden


class WordDetail(QWidget):
    manual_pronunciation = Signal()
    accent_finished = Signal(bool)
    play_requested = Signal()
    favorite_changed = Signal(str, bool)
    lemma_requested = Signal(str)

    def __init__(self, context: VocabularyContext):
        super().__init__()
        self.context = context
        self.store = context.store
        self.setObjectName("vocabDetail")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QWidget(self)
        right = self.detail_layout = QVBoxLayout(header)
        right.setContentsMargins(30, 24, 30, 10)
        right.setSpacing(11)
        layout.addWidget(header)
        self.heading = WordTitle()
        self.heading.setObjectName("vocabTitle")
        font = self.heading.font()
        font.setPointSize(26)
        font.setBold(True)
        self.heading.setFont(font)
        heading_row = QHBoxLayout()
        heading_row.addWidget(self.heading)
        self.favorite_button = QPushButton("☆ 加入生词本")
        self.favorite_button.setObjectName("vocabSmallAction")
        self.favorite_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.favorite_button.setAccessibleName("加入生词本")
        self.favorite_button.clicked.connect(self._toggle_favorite)
        self.favorite_button.hide()
        heading_row.addWidget(self.favorite_button, 0, Qt.AlignmentFlag.AlignVCenter)
        heading_row.addStretch()
        self.dictionary_button = QPushButton("查词")
        self.dictionary_button.setObjectName("vocabSmallAction")
        self.dictionary_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.dictionary_button.setToolTip("在 EuDic 2 中查看")
        self.dictionary_button.setAccessibleName("在 EuDic 2 中查看")
        self.dictionary_button.clicked.connect(self._open_eudic)
        self.dictionary_button.hide()
        heading_row.addWidget(self.dictionary_button, 0, Qt.AlignmentFlag.AlignTop)
        self.extension_button = QPushButton("扩充词典")
        self.extension_button.setObjectName("vocabSmallAction")
        heading_row.addWidget(self.extension_button, 0, Qt.AlignmentFlag.AlignTop)
        right.addLayout(heading_row)
        accents = QHBoxLayout()
        self.accent_buttons = {}
        self.accent_indices = {}
        self.idle_speaker = speaker_icon(self.palette().buttonText().color(), 2)
        self.speaker_frames = [speaker_icon(QColor("#a3a3a3"), n) for n in (1, 2, 3)]
        self.speaker_timer = QTimer(self)
        self.speaker_timer.setInterval(140)
        self.speaker_timer.timeout.connect(self._advance_speaker)
        self.active_speaker = None
        self.speaker_frame = 0
        for accent in ("英音", "美音"):
            button = QPushButton()
            button.setObjectName("vocabAccent")
            button.setIcon(self.idle_speaker)
            button.clicked.connect(lambda checked=False, a=accent: self._play_accent(a))
            self.accent_buttons[accent] = button
            accents.addWidget(button)
        self.phonetic = QLabel()
        self.phonetic.setObjectName("vocabSecondary")
        self.phonetic.setTextFormat(Qt.TextFormat.PlainText)
        self.phonetic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.phonetic.setWordWrap(True)
        accents.addWidget(self.phonetic)
        right.addLayout(accents)
        self.back_button = QPushButton("‹ 返回上一词")
        self.back_button.setObjectName("vocabSmallAction")
        self.back_button.hide()
        right.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.meaning = QLabel(self)
        self.meaning.setTextFormat(Qt.TextFormat.PlainText)
        self.meaning.setAccessibleName("单词释义")
        self.meaning.hide()
        self.recordings = []
        self.selected_recording = None
        self.more_pronunciations = QPushButton("更多发音")
        self.more_pronunciations.setObjectName("vocabSmallAction")
        self.pronunciation_menu = QMenu(self.more_pronunciations)
        self.more_pronunciations.setMenu(self.pronunciation_menu)
        self.more_pronunciations.hide()
        self.credit = QPushButton("录音来源")
        self.credit.setObjectName("vocabSmallAction")
        self.credit.clicked.connect(self._open_credit)
        accents.addStretch()
        accents.addWidget(self.more_pronunciations)
        accents.addWidget(self.credit)
        self.status = QLabel()
        self.status.setObjectName("vocabStatus")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        self.body = WordDetailWeb(self)
        self.body.action_requested.connect(self._body_action)
        layout.addWidget(self.body, 1)
        self.extensions = {}
        self.extension_order = []
        self.hidden_extensions = set()
        self.collapsed_sections = set()
        self.current_word = ""
        self.current_favorite_source = None
        self.is_current_favorite = False
        self.current_note = None
        self.context.note_events.changed.connect(self._refresh_word_note)
        self.definition_entries = []
        self.graph_title = "联想图谱"
        self.word_map = WordMapPane(show_heading=False)
        self.word_map.setParent(self)
        self.word_map.hide()
        self.graph_resize_timer = QTimer(self, singleShot=True, interval=80)
        self.graph_resize_timer.timeout.connect(self._update_web_graph)
        self.output = QAudioOutput(self)
        self.player = None
        self.speech = None
        self.pending_accents = []

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Reclaim horizontal space instead of letting the content push past the viewport.
        padding = 12 if event.size().width() < 340 else 30
        if self.detail_layout.contentsMargins().left() != padding:
            self.detail_layout.setContentsMargins(padding, 24, padding, 10)
        if event.oldSize().width() != event.size().width() and self.word_map.groups:
            self.graph_resize_timer.start()

    def _set_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _open_eudic(self):
        open_eudic(self.current_word, self, self._set_status)

    def _toggle_favorite(self):
        self._update_favorite(toggle=True)

    def add_to_favorites(self) -> None:
        self._update_favorite(toggle=False)

    def _update_favorite(self, *, toggle: bool) -> None:
        word = self.current_word
        if not word_key(word):
            return
        try:
            favorite = self.store.is_favorite(word)
            if favorite and not toggle:
                return
            source = self._collection_source() if not favorite else None
            favorite = self.store.set_favorite(word, not favorite, source=source)
        except (OSError, sqlite3.Error) as error:
            self._set_status(f"无法更新生词本：{error}")
            return
        self.set_favorite_state(word, favorite)
        self.favorite_changed.emit(word, favorite)

    def _collection_source(self) -> FavoriteSource:
        request = self.current_request
        if request.favorite_source is not None:
            source = request.favorite_source.copy()
        elif isinstance(request.source, Textbook):
            source = {"kind": "textbook", "title": request.source.title}
        elif isinstance(request.source, int):
            names = {key: title for key, title, _ in self.store.dictionaries()}
            source = {"kind": "dictionary"}
            if title := names.get(request.source):
                source["title"] = title
        else:
            source = {"kind": "lookup"}
        if request.chapter and source["kind"] in {"textbook", "dictionary"}:
            source["chapter"] = request.chapter
        if request.sentence:
            source["sentence"] = request.sentence
        return source

    def set_favorite_state(self, word: str, favorite: bool, *, render: bool = True) -> None:
        if word_key(word) != word_key(self.current_word):
            return
        self.favorite_button.setText("★ 已加入" if favorite else "☆ 加入生词本")
        self.favorite_button.setToolTip("移出生词本" if favorite else "加入生词本")
        self.favorite_button.setAccessibleName("移出生词本" if favorite else "加入生词本")
        try:
            source = self.store.favorite_source(word) if favorite else None
        except (OSError, sqlite3.Error, ValueError):
            source = None
        changed = favorite != self.is_current_favorite or source != self.current_favorite_source
        self.current_favorite_source = source
        self.is_current_favorite = favorite
        if changed and render:
            self._render_body()

    def add_extension(self, book):
        self.extensions[book.path] = book, book.assets()
        self._render_body()

    def set_extension_display(self, order, hidden):
        self.extension_order = list(order)
        self.hidden_extensions = set(hidden)
        self._render_body()

    def set_wordmap(self, wordmap, title):
        self.word_map.eudic_wordmap = wordmap
        self.graph_title = title
        self.word_map.set_word(self.current_word, self.word_map.sense_id)
        self._render_body()

    def _graph_drawing(self):
        width = self.width() - 2 * self.detail_layout.contentsMargins().left()
        svg, links = self.word_map.render_graph(width)
        result = []
        definition = self.word_map.definition
        if not definition.isHidden():
            result.append(f'<p class="graph-definition">{escape(definition.text())}</p>')
        if svg:
            data = b64encode(svg).decode("ascii")
            result.append(f'<div class="graph" style="max-width:{self.word_map.scene.width():g}px">'
                          f'<img src="data:image/svg+xml;base64,{data}" alt="词汇关系图">')
            for target, label, tooltip, x, y, w, h in links:
                result.append(
                    f'<button type="button" data-action="related" data-value="{escape(target)}"'
                    f' aria-label="{escape(label)}" title="{escape(tooltip)}"'
                    f' style="left:{x:.2%};top:{y:.2%};width:{w:.2%};height:{h:.2%}"></button>'
                )
            result.append("</div>")
        return "".join(result)

    def _graph_section(self):
        self.word_map.ensure_senses()
        senses = self.word_map.senses
        if not senses.count() and self.word_map.definition.text().startswith("欧路联想图谱暂未收录"):
            return ""
        controls = []
        if senses.count() > 1:
            options = []
            for index in range(senses.count()):
                selected = " selected" if index == senses.currentIndex() else ""
                options.append(f'<option value="{index}"{selected}>{escape(senses.itemText(index))}</option>')
            controls.append(f'<select id="graph-sense" aria-label="单词义项">{"".join(options)}</select>')
        options = f'<div class="graph-options">{"".join(controls)}</div>' if controls else ""
        return f'{options}<div id="graph-drawing">{self._graph_drawing()}</div>'

    def _render_body(self):
        sections = {}
        if self.current_word:
            if self.word_map.eudic_wordmap is not None and WORDMAP_EXTENSION not in self.hidden_extensions:
                graph = self._graph_section()
                if graph:
                    sections[WORDMAP_EXTENSION] = self.graph_title, graph, None
            for book, assets in reversed(tuple(self.extensions.values())):
                key = book.path.name
                content = book.lookup(self.current_word) if key not in self.hidden_extensions else ""
                if content:
                    sections[key] = book.title, content, assets
        ordered_sections = []
        for key in dict.fromkeys([*self.extension_order, *sections]):
            if key in sections:
                title, content, assets = sections[key]
                ordered_sections.append((key, title, key not in self.collapsed_sections, content, assets))
        self.body.show_content(
            self.definition_entries, ordered_sections, word=self.current_word, note=self.current_note,
            favorite=self.is_current_favorite, favorite_source=self.current_favorite_source,
        )

    def _read_word_note(self):
        return self.store.word_note(self.current_word) if self.current_word else None

    def _refresh_word_note(self):
        try:
            note = self._read_word_note()
        except (OSError, sqlite3.Error) as error:
            self._set_status(f"无法读取用法笔记：{error}")
            return
        if note != self.current_note:
            self.current_note = note
            self._render_body()

    def _edit_word_note(self):
        if not self.current_word:
            return
        try:
            note = self._read_word_note()
        except (OSError, sqlite3.Error) as error:
            self._set_status(f"无法读取用法笔记：{error}")
            return
        dialog = WordNoteDialog(self.context, self.current_request, note, self.window())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _update_web_graph(self):
        if self.word_map.senses.count() and WORDMAP_EXTENSION not in self.hidden_extensions:
            self.body.update_graph(self._graph_drawing())

    def _body_action(self, action, value):
        if action == "related" and isinstance(value, str):
            self.word_map._follow(value)
        elif action == "sense" and isinstance(value, str) and value.isascii() and value.isdecimal():
            index = int(value)
            if 0 <= index < self.word_map.senses.count():
                self.word_map.senses.setCurrentIndex(index)
                self._update_web_graph()
        elif action == "lemma" and isinstance(value, str):
            if word_key(value) and word_key(value) != word_key(self.current_word):
                self.lemma_requested.emit(value)
        elif action == "toggle" and isinstance(value, list) and len(value) == 2:
            key, expanded = value
            if isinstance(key, str):
                if expanded:
                    self.collapsed_sections.discard(key)
                else:
                    self.collapsed_sections.add(key)
        elif action == "edit-note":
            self._edit_word_note()
        elif action == "open-favorite-source" and self.current_favorite_source:
            url = QUrl(self.current_favorite_source.get("url", ""))
            if url.scheme() in {"http", "https"} and url.host():
                QDesktopServices.openUrl(url)

    def show_request(self, request: WordDetailRequest):
        self.current_request = request
        word = request.word
        source = request.source
        self.stop_playback()
        self.recordings.clear()
        self.selected_recording = None
        self.pronunciation_menu.clear()
        self.more_pronunciations.hide()
        self.current_word = word
        self.current_note = None
        self.definition_entries = []
        self.graph_resize_timer.stop()
        self.word_map.set_word(word, request.sense_id)
        self.heading.set_word(word)
        self.favorite_button.setVisible(bool(word))
        try:
            favorite = self.store.is_favorite(word) if word else False
        except (OSError, sqlite3.Error):
            favorite = False
        self.set_favorite_state(word, favorite, render=False)
        self.dictionary_button.setVisible(bool(word) and platform == "darwin")
        self.accent_indices.clear()
        for button in self.accent_buttons.values():
            button.hide()
        self.phonetic.hide()
        self.phonetic.clear()
        self.meaning.clear()
        self._set_status("从左侧选择单词" if source is not None else "输入单词开始查询")
        self.credit.setEnabled(False)
        self.credit.hide()
        if not word:
            self._render_body()
            return
        regional, entries, recordings, display_entries = {}, [], [], []
        note_error = ""
        try:
            self.current_note = self._read_word_note()
        except (OSError, sqlite3.Error) as error:
            note_error = f"无法读取用法笔记：{error}"
        try:
            if isinstance(source, Textbook):
                book = source
                matches = ([request.source_entry] if request.source_entry is not None
                           else book.by_word.get(word.casefold(), []))
                entries = [(item.get("phonetic", ""), item.get("gloss", "")) for item in matches]
                display_entries = [("", meaning) for _, meaning in entries if meaning]
                recordings = local_recordings(word)
            elif source is not None:
                regional = self.store.regional_ipa(source, word)
                entries, recordings = self.store.details(source, word, chapter=request.chapter)
                if request.fallback_to_global and not entries and request.chapter is not None:
                    entries, recordings = self.store.details(source, word)
                display_entries = [("", meaning) for _, meaning in entries if meaning]
            else:
                global_entries, recordings = self.context.search.word_details(word)
                recordings = local_recordings(word) + recordings
                entries = [
                    (phonetic, "\n".join(filter(None, (name, meaning))))
                    for name, phonetic, meaning in global_entries
                ]
                display_entries = [(name, meaning) for name, _, meaning in global_entries if meaning]
            wiktionary = wiktionary_pronunciations(word)
        except (OSError, sqlite3.Error) as error:
            self._set_status(f"无法读取词条：{error}")
            self._render_body()
            return
        phonetics = dict.fromkeys(
            ipa if "/" in ipa or ipa.startswith("[") else f"/{ipa}/"
            for phonetic, _ in entries
            if (ipa := phonetic.strip())
        )
        self.phonetic.setText("   ".join(phonetics))
        self.meaning.setText("\n\n".join(dict.fromkeys(meaning for _, meaning in entries)))
        self.definition_entries = display_entries
        self._render_body()
        recording_ipas = {}
        for recording, ipa in wiktionary:
            recording_ipas.setdefault(recording[2], ipa)
        self.recordings = [recording for recording, _ in wiktionary] + recordings
        for index, (_, _, accent, note) in enumerate(self.recordings):
            if accent in self.accent_buttons and accent not in self.accent_indices:
                self.accent_indices[accent] = index
            else:
                action = self.pronunciation_menu.addAction(" · ".join(filter(None, (accent, note))))
                action.triggered.connect(lambda checked=False, index=index: self._play_extra_recording(index))
        accent_ipas = {
            accent: recording_ipas.get(accent) or regional.get(accent, "")
            for accent in self.accent_buttons
        }
        for accent, button in self.accent_buttons.items():
            ipa = accent_ipas[accent]
            source = "真人发音" if accent in self.accent_indices else "系统发音"
            button.setText(f"{accent}  {ipa}" if ipa else accent)
            index = self.accent_indices.get(accent)
            note = self.recordings[index][3] if index is not None else ""
            button.setToolTip("\n".join(filter(None, (f"播放{accent}（{source}）", note))))
            button.setAccessibleName(f"播放{accent}（{source}）")
            button.show()
        self.phonetic.setVisible(bool(self.phonetic.text()) and not all(accent_ipas.values()))
        self.more_pronunciations.setVisible(not self.pronunciation_menu.isEmpty())
        if self.recordings:
            self.selected_recording = 0
            self.credit.setEnabled(True)
            self.credit.show()
        if note_error:
            self._set_status(note_error)
        elif self.context.primary_library is not None and not entries:
            self._set_status(f"{self.context.primary_library.title}暂未收录「{word}」")
        else:
            self._set_status("")
        if request.autoplay:
            self.play_pronunciations()

    def play_pronunciations(self) -> None:
        self.stop_playback()
        self.pending_accents = ["英音", "美音"]
        self._next_accent()

    def _advance_speaker(self):
        if self.active_speaker is not None:
            self.speaker_frame = (self.speaker_frame + 1) % len(self.speaker_frames)
            self.active_speaker.setIcon(self.speaker_frames[self.speaker_frame])

    def _indicate_playback(self, accent=None):
        self.speaker_timer.stop()
        self.active_speaker = self.accent_buttons.get(accent)
        self.speaker_frame = 0
        if self.active_speaker is not None:
            self.speaker_timer.start()
        for name, button in self.accent_buttons.items():
            active = name == accent
            button.setIcon(self.speaker_frames[0] if active else self.idle_speaker)

    def _next_accent(self):
        if self.pending_accents:
            accent = self.pending_accents.pop(0)
            index = self.accent_indices.get(accent)
            if index is None:
                self._speak(accent)
            else:
                self._start_recording(index, accent)

    def _play_accent(self, accent):
        self.manual_pronunciation.emit()
        self.play_accent(accent)

    def play_accent(self, accent):
        self.stop_playback()
        self.pending_accents = [accent]
        self._next_accent()

    def _play_extra_recording(self, index):
        self.manual_pronunciation.emit()
        self.stop_playback()
        self._start_recording(index)

    def _start_recording(self, index, accent=None):
        self.selected_recording = index
        url, _, recording_accent, _ = self.recordings[index]
        display_accent = accent or recording_accent
        player = QMediaPlayer(self)
        self.player = player
        player.setAudioOutput(self.output)

        def finish(failed=False):
            if self.player is not player:
                return
            self.player = None
            self._indicate_playback()
            player.stop()
            player.setAudioOutput(None)
            player.deleteLater()
            if failed and accent:
                self.accent_indices.pop(accent, None)
                button = self.accent_buttons[accent]
                button.setText(button.text().replace("真人发音", "系统发音"))
                button.setToolTip(f"播放{accent}（系统发音）")
                button.setAccessibleName(f"播放{accent}（系统发音）")
                self._set_status(f"{accent}录音无法播放，使用系统发音")
                self._speak(accent)
            else:
                if failed:
                    self._set_status("无法播放录音")
                self.accent_finished.emit(not failed)
                self._next_accent()

        def update_indicator(state):
            if self.player is player:
                playing = state == QMediaPlayer.PlaybackState.PlayingState
                self._indicate_playback(display_accent if playing else None)

        player.playbackStateChanged.connect(update_indicator)
        player.mediaStatusChanged.connect(lambda status: finish() if status == QMediaPlayer.MediaStatus.EndOfMedia else None)
        player.errorOccurred.connect(lambda error, message: finish(True))
        self.play_requested.emit()
        player.setSource(QUrl(url))
        if self.player is player:
            player.play()

    def _speak(self, accent):
        voice = "Daniel" if accent == "英音" else "Samantha"
        process = QProcess(self)
        self.speech = process

        def finish(failed):
            if self.speech is not process:
                return
            self.speech = None
            self._indicate_playback()
            process.deleteLater()
            if failed:
                self._set_status(f"{accent}系统朗读失败，请检查 macOS 的英语语音")
            self.accent_finished.emit(not failed)
            self._next_accent()

        process.started.connect(lambda: self._indicate_playback(accent) if self.speech is process else None)
        process.finished.connect(lambda code, status: finish(code != 0))
        process.errorOccurred.connect(lambda err: finish(True) if err == QProcess.ProcessError.FailedToStart else None)
        self.play_requested.emit()
        process.start("/usr/bin/say", ["-v", voice, "--", self.heading.text()])

    def stop_playback(self):
        self._indicate_playback()
        self.pending_accents.clear()
        if self.player is not None:
            player, self.player = self.player, None
            player.stop()
            player.setAudioOutput(None)
            player.deleteLater()
        if self.speech is not None:
            process, self.speech = self.speech, None
            process.finished.connect(process.deleteLater)
            process.kill()

    def _open_credit(self):
        if self.selected_recording is not None:
            url, filename, _, _ = self.recordings[self.selected_recording]
            QDesktopServices.openUrl(QUrl(pronunciation_credit(filename, url)))


class WordDetailDialog(QDialog):
    def __init__(self, context: VocabularyContext, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("vocabWordDialog")
        self.setStyleSheet(VOCABULARY_STYLE)
        self.setWindowTitle("单词详情")
        self.setMinimumSize(380, 300)
        self.resize(630, 600)
        self.context = context
        self.detail = WordDetail(context)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 3)
        layout.setSpacing(0)
        layout.addWidget(self.detail, 1)
        grip = QSizeGrip(self)
        grip.setAccessibleName("调整单词详情窗口大小")
        layout.addWidget(grip, 0, Qt.AlignmentFlag.AlignRight)
        self.detail.word_map.related_word_requested.connect(self._follow)
        self.detail.word_map.back_requested.connect(self._go_back)
        self.detail.lemma_requested.connect(self._follow_lemma)
        self.detail.back_button.clicked.connect(self._go_back)
        self.finished.connect(self.detail.stop_playback)
        self.history = []

    def open_word(
        self, word: str, sense_id: str, source, chapter, *,
        sentence="", favorite_source: FavoriteSource | None = None,
    ):
        self.history.clear()
        self._show_request(WordDetailRequest(
            word=word, source=source, chapter=chapter, sense_id=sense_id,
            fallback_to_global=True, autoplay=True, sentence=sentence, favorite_source=favorite_source,
        ), save_to_favorites=True)
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_request(self, request: WordDetailRequest, *, save_to_favorites: bool = False):
        self.detail.back_button.setVisible(bool(self.history))
        self.detail.show_request(request)
        if save_to_favorites:
            self.detail.add_to_favorites()

    def _follow(self, word: str, sense_id: str):
        current = self.detail.current_request
        self._navigate(WordDetailRequest(
            word=word, source=current.source, chapter=current.chapter, sense_id=sense_id,
            fallback_to_global=True,
            favorite_source={"kind": "wordmap", "title": current.word},
        ))

    def _follow_lemma(self, word: str):
        self._navigate(WordDetailRequest(
            word=word, autoplay=True,
            favorite_source={"kind": "lemma", "title": self.detail.current_word},
        ))

    def _navigate(self, request: WordDetailRequest):
        current = self.detail.current_request
        sense = self.detail.word_map.senses.currentData()
        self.history.append(replace(
            current, sense_id=sense[0] if sense else current.sense_id, autoplay=False,
        ))
        self._show_request(request, save_to_favorites=word_key(request.word) != word_key(current.word))

    def _go_back(self):
        if self.history:
            self._show_request(self.history.pop())


class VocabularyWorkspace(SidebarSplitter):
    play_requested = Signal()
    lookup_mode_changed = Signal()
    favorite_changed = Signal(str, bool)
    BATCH_SIZE = 300
    MAX_LOADED_WORDS = BATCH_SIZE * 3
    FILTER_DEBOUNCE_MS = 180
    BOOK_POSITION_ROLE = Qt.ItemDataRole.UserRole + 1
    MASTERY_KEY_ROLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self, context: VocabularyContext):
        super().__init__(Qt.Orientation.Horizontal)
        self.context = context
        self.store = context.store
        self.settings = context.settings
        self.book = None
        self.loaded = False
        self._import = None
        self._loading_words = False
        self._has_previous_words = False
        self._has_next_words = False
        self.word_dialog = None
        self.additional_details = []
        self.setChildrenCollapsible(False)
        self.setStyleSheet(VOCABULARY_STYLE)

        sidebar = QWidget()
        sidebar.setObjectName("vocabSidebar")
        sidebar.setMinimumWidth(210)
        left = SidebarLayout(sidebar)
        controls = left.add_controls()
        textbooks_heading = QLabel("词库")
        textbooks_heading.setObjectName("vocabSectionHeading")
        controls.addWidget(textbooks_heading)
        self.textbooks = VocabularyComboBox()
        self.textbooks.setObjectName("vocabPicker")
        self.textbooks.setAccessibleName("词库")
        self.textbooks.setPlaceholderText("选择词库")
        self.textbooks.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        controls.addWidget(self.textbooks)
        self.external_lookup = QCheckBox("用 EuDic 2 查词")
        self.external_lookup.setVisible(platform == "darwin")
        self.external_lookup.setChecked(
            platform == "darwin" and self.settings is not None
            and self.settings.value("vocabulary/externalLookup", False, type=bool)
        )
        self.external_lookup.setToolTip("勾选后，点击单词或按回车可在 EuDic 2 中查词")
        controls.addWidget(self.external_lookup)
        self.lookup_status = QLabel()
        self.lookup_status.setObjectName("vocabStatus")
        self.lookup_status.setWordWrap(True)
        self.lookup_status.hide()
        controls.addWidget(self.lookup_status)
        self.search = QLineEdit()
        self.search.setObjectName("vocabSearch")
        self.search.setPlaceholderText("按单词开头筛选")
        self.search.setClearButtonEnabled(True)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        self.chapter_order = VocabularyComboBox()
        self.chapter_order.setObjectName("vocabPicker")
        self.chapter_order.setAccessibleName("章内单词排序")
        self.chapter_order.addItem("字母顺序", "alphabetical")
        self.chapter_order.addItem("课本顺序", "textbook")
        self.chapter_order.hide()
        search_row.addWidget(self.chapter_order)
        controls.addLayout(search_row)
        playback_row = QHBoxLayout()
        self.auto_button = QPushButton("自动播放")
        self.auto_button.setCheckable(True)
        self.auto_button.clicked.connect(self._toggle_auto_play)
        playback_row.addWidget(self.auto_button)
        self.repeat_count = QSpinBox()
        self.repeat_count.setRange(1, 99)
        self.repeat_count.setPrefix("每词 ")
        self.repeat_count.setSuffix(" 遍")
        self.repeat_count.setAccessibleName("每词播放次数")
        self.repeat_count.setToolTip("英音、美音交替，每次发音算一遍")
        self.repeat_count.setValue(2)
        playback_row.addWidget(self.repeat_count)
        controls.addLayout(playback_row)
        self.completed_repeats = 0
        self.auto_timer = QTimer(self, singleShot=True)
        self.auto_timer.timeout.connect(self._continue_auto_play)
        self.words = QListWidget()
        self.words.setObjectName("vocabWords")
        self.words.setAccessibleName("单词列表")
        self.words.setUniformItemSizes(True)
        left.add_view(self.words)
        self.chapter_tree = SidebarTree()
        self.chapter_tree.setObjectName("vocabChapterTree")
        self.chapter_tree.setAccessibleName("章节单词列表")
        self.chapter_tree.setColumnCount(2)
        header = self.chapter_tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.chapter_tree.hide()
        left.add_view(self.chapter_tree)
        self.import_button = QPushButton("导入课本…")
        self.import_button.setObjectName("vocabSideAction")
        self.import_button.clicked.connect(self._choose_file)
        left.add_controls().addWidget(self.import_button)
        self.addWidget(sidebar)

        self.detail = WordDetail(context)
        self.detail.manual_pronunciation.connect(self._end_auto_play)
        self.detail.accent_finished.connect(self._accent_finished)
        self.extension_directory = self.store.path.parent / (self.store.path.name + ".dictionaries")
        self.extension_settings = self.settings if self.settings is not None else QSettings(
            str(self.extension_directory.with_suffix(".extensions.ini")), QSettings.Format.IniFormat
        )
        self.extension_order = self.extension_settings.value("vocabulary/extensionOrder", [], type=list)
        self.hidden_extensions = self.extension_settings.value("vocabulary/hiddenExtensions", [], type=list)
        self.extension_import = None
        self._attach_extension_menu(self.detail)
        for cache in sorted(self.extension_directory.glob("*.sqlite")):
            if cache.name.endswith(".library.sqlite"):
                continue
            self.detail.add_extension(EtymologyDictionary(cache))
        self.detail.play_requested.connect(self.play_requested)
        self.detail.favorite_changed.connect(self._favorite_changed)
        self.detail.word_map.related_word_requested.connect(self._open_related_word)
        self.detail.lemma_requested.connect(lambda word: self._open_lemma(word, self.detail))
        self.addWidget(self.detail)
        self.detail.setHidden(self.uses_external_lookup())
        self.setStretchFactor(1, 1)
        self.detail_split_sizes = [252, 700]
        self.setSizes(self.detail_split_sizes)

        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(self.FILTER_DEBOUNCE_MS)
        self.filter_timer.timeout.connect(self._reset_words)
        self.search.textChanged.connect(self._schedule_filter)
        self.textbooks.currentIndexChanged.connect(self._refresh_chapters)
        self.chapter_order.currentIndexChanged.connect(self._change_chapter_order)
        self.chapter_tree.currentItemChanged.connect(self._show_tree_word)
        self.chapter_tree.itemClicked.connect(lambda item, _column: self._lookup_tree_word(item))
        self.words.currentTextChanged.connect(self._show_word)
        self.words.itemClicked.connect(lambda item: self._lookup_word(item.text()))
        for view in (self.words, self.chapter_tree):
            view.model().dataChanged.connect(
                lambda index, _last, roles, view=view: self._mastery_changed(view, index, roles)
            )
        self.words.installEventFilter(self)
        self.chapter_tree.installEventFilter(self)
        self.external_lookup.toggled.connect(self._change_lookup_mode)
        self.words.verticalScrollBar().valueChanged.connect(self._load_words_near_edge)
        saved_path = self.settings.value("vocabulary/wordmapPath", "", type=str) if self.settings is not None else ""
        project = Path(__file__).resolve().parent
        old_path = project.parent / "en_wordmap.eudic"
        candidates = [
            project / "vocabulary_data" / "local" / "en_wordmap.eudic",
            project / "downloads" / "en_wordmap.eudic",
            old_path,
        ]
        if saved_path and Path(saved_path).expanduser().resolve() != old_path:
            candidates.insert(0, Path(saved_path).expanduser())
        self.graph_title = self.settings.value("vocabulary/wordmapTitle", "欧路联想图谱", type=str) if self.settings is not None else "欧路联想图谱"
        for path in candidates:
            if path.is_file():
                self._set_wordmap(EudicWordMap(path))
                break
        self._apply_extension_display()
        self._show_word("")

    def _set_wordmap(self, wordmap):
        for detail in self._details():
            detail.set_wordmap(wordmap, self.graph_title)

    def _details(self):
        yield self.detail
        if self.word_dialog is not None:
            yield self.word_dialog.detail
        yield from self.additional_details

    def register_detail(self, detail: WordDetail) -> None:
        """Keep another workspace's shared detail component in dictionary sync."""
        if detail in self.additional_details:
            return
        self.additional_details.append(detail)
        self._attach_extension_menu(detail)
        for book, _ in self.detail.extensions.values():
            detail.add_extension(book)
        detail.set_wordmap(self.detail.word_map.eudic_wordmap, self.graph_title)
        if not isinstance(detail.parentWidget(), WordDetailDialog):
            detail.word_map.related_word_requested.connect(
                lambda word, sense: self._open_related_word(word, sense, detail.current_request)
            )
            detail.lemma_requested.connect(lambda word: self._open_lemma(word, detail))
        detail.set_extension_display(self.extension_order, self.hidden_extensions)
        detail.play_requested.connect(self._stop_study_playback)
        self.detail.play_requested.connect(detail.stop_playback)
        detail.favorite_changed.connect(self._favorite_changed)

    def _attach_extension_menu(self, detail):
        menu = QMenu(detail.extension_button)
        manage = menu.addAction("管理展示…")
        manage.triggered.connect(lambda: self._manage_extensions(detail.window()))
        detail.import_extension_action = menu.addAction("导入词典…")
        detail.import_extension_action.setEnabled(self.extension_import is None)
        detail.import_extension_action.triggered.connect(self._choose_extension)
        detail.extension_button.setMenu(menu)

    def _extension_rows(self):
        titles = {}
        if self.detail.word_map.eudic_wordmap is not None:
            titles[WORDMAP_EXTENSION] = self.graph_title
        titles.update((book.path.name, book.title) for book, _ in self.detail.extensions.values())
        # Retain saved positions and append newly discovered dictionaries.
        order = dict.fromkeys([*self.extension_order, *titles])
        return [(key, titles[key]) for key in order if key in titles]

    def _apply_extension_display(self):
        order = [key for key, _ in self._extension_rows()]
        for detail in self._details():
            detail.set_extension_display(order, self.hidden_extensions)

    def _manage_extensions(self, parent):
        dialog = ExtensionDisplayDialog(self._extension_rows(), self.hidden_extensions, parent)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.extension_order, self.hidden_extensions = dialog.preferences()
                self.extension_settings.setValue("vocabulary/extensionOrder", self.extension_order)
                self.extension_settings.setValue("vocabulary/hiddenExtensions", self.hidden_extensions)
                self._apply_extension_display()
        finally:
            dialog.deleteLater()

    def _choose_extension(self):
        if self.extension_import is not None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入扩充词典", "", "欧路词典 (*.eudic)"
        )
        if not path:
            return
        source = Path(path)
        default = (
            "欧路联想图谱" if source.stem == "en_wordmap"
            else {"cigen_en_new": "英语词根词缀记忆词典"}.get(source.stem, source.stem)
        )
        title, ok = QInputDialog.getText(self, "导入扩充词典", "词典名称", text=default)
        if not ok:
            return
        self.extension_import = ExtensionImport(source, self.extension_directory, title.strip() or default)
        for detail in self._details():
            detail.import_extension_action.setEnabled(False)
            detail.import_extension_action.setText("正在导入…")
        self.extension_import.signals.finished.connect(self._extension_finished, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(self.extension_import)

    def _extension_finished(self, result, error):
        title = self.extension_import.title
        self.extension_import = None
        for detail in self._details():
            detail.import_extension_action.setEnabled(True)
            detail.import_extension_action.setText("导入词典…")
        if error:
            QMessageBox.warning(self, "扩充词典导入失败", error)
        elif isinstance(result, EudicWordMap):
            self.graph_title = title
            if self.settings is not None:
                self.settings.setValue("vocabulary/wordmapPath", str(result.path))
                self.settings.setValue("vocabulary/wordmapTitle", title)
            self._set_wordmap(result)
        else:
            for detail in self._details():
                detail.add_extension(result)
        if not error:
            self._apply_extension_display()

    def uses_external_lookup(self):
        return platform == "darwin" and self.external_lookup.isChecked()

    def _change_lookup_mode(self, _checked):
        self._end_auto_play()
        external = self.uses_external_lookup()
        if self.settings is not None:
            self.settings.setValue("vocabulary/externalLookup", external)
        self.lookup_status.hide()
        if external:
            self.detail_split_sizes = self.sizes()
        self.detail.setHidden(external)
        if external:
            self.stop_playback()
            if self.word_dialog is not None:
                self.word_dialog.close()
        else:
            item = self.chapter_tree.currentItem() if not self.chapter_tree.isHidden() else self.words.currentItem()
            if not self.chapter_tree.isHidden():
                self._show_tree_word(item, None)
            else:
                self._show_word(item.text() if item is not None else "")
        self.lookup_mode_changed.emit()
        if not external:
            self.setSizes(self.detail_split_sizes)

    def _lookup_word(self, word):
        if self.uses_external_lookup() and word:
            self.lookup_status.hide()
            open_eudic(word, self, self._lookup_failed)

    def _lookup_failed(self, message):
        if self.uses_external_lookup():
            self.lookup_status.setText(message)
            self.lookup_status.show()

    def _lookup_tree_word(self, item):
        if item is not None and item.parent() is not None:
            self._lookup_word(item.text(0))

    def eventFilter(self, watched, event):
        if (
            self.uses_external_lookup()
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not event.isAutoRepeat()
        ):
            item = watched.currentItem()
            if watched is self.chapter_tree:
                self._lookup_tree_word(item)
            elif watched is self.words and item is not None:
                self._lookup_word(item.text())
            return True
        return super().eventFilter(watched, event)

    def _schedule_filter(self, _text):
        self.filter_timer.start()

    def ensure_loaded(self):
        if self.loaded:
            return
        try:
            if not any(library.id == "ielts-zhenjing" for library in self.context.libraries):
                self.book = Textbook(DATA / "ielts-zhenjing.json")
            self._refresh_textbooks()
        except (OSError, sqlite3.Error) as error:
            self.detail._set_status(f"无法打开课本：{error}")
        else:
            self.loaded = True

    def _refresh_textbooks(self, selected_id=None):
        textbooks = self.store.dictionaries()
        word_counts = self.store.dictionary_word_counts()
        textbooks = [
            row for row in textbooks
            if row[1] not in {"ECDICT 精选", "Wiktionary 精选", "雅思词汇真经-刘洪波"}
        ]
        self.textbooks.blockSignals(True)
        self.textbooks.clear()
        self.textbooks.addItem(f"生词本（{self.store.favorite_count():,} 词）", FAVORITES_SOURCE)
        libraries = sorted(
            self.context.libraries,
            key=lambda library: (library is not self.context.primary_library, library.title.casefold()),
        )
        for library in libraries:
            count = int(library.metadata.get("distinct_word_count", "0"))
            self.textbooks.addItem(f"{library.title}（{count:,} 词）", f"library:{library.id}")
            if library is self.context.primary_library:
                self.textbooks.setItemData(
                    self.textbooks.count() - 1, "主要词库", Qt.ItemDataRole.ToolTipRole,
                )
        if self.book is not None:
            self.textbooks.addItem(f"《{self.book.title}》（{len(self.book.by_word):,} 词）", self.book.id)
        for dictionary_id, name, _ in textbooks:
            title = name
            self.textbooks.addItem(f"{title}（{word_counts.get(dictionary_id, 0):,} 词）", dictionary_id)
            self.textbooks.setItemData(self.textbooks.count() - 1, name, Qt.ItemDataRole.ToolTipRole)
        if selected_id is None:
            ielts_library = next(
                (library for library in libraries if library.id == "ielts-zhenjing"), None,
            )
            if ielts_library is not None:
                selected_id = f"library:{ielts_library.id}"
            elif self.book is not None:
                selected_id = self.book.id
            elif libraries:
                selected_id = f"library:{libraries[0].id}"
            elif textbooks:
                selected_id = textbooks[0][0]
            else:
                selected_id = FAVORITES_SOURCE
        index = self.textbooks.findData(selected_id)
        self.textbooks.setCurrentIndex(max(0, index) if self.textbooks.count() else -1)
        self.textbooks.blockSignals(False)
        self._refresh_chapters()

    def _selected_book(self):
        if self.book is not None and self.textbooks.currentData() == self.book.id:
            return self.book
        return None

    def _selected_library(self):
        selected = self.textbooks.currentData()
        return next(
            (library for library in self.context.libraries if selected == f"library:{library.id}"),
            None,
        )

    def _refresh_chapters(self):
        dictionary_id = self.textbooks.currentData()
        chapters = {}
        error = None
        book = self._selected_book()
        library = self._selected_library()
        if library is not None:
            try:
                chapters = library.chapter_words()
            except (OSError, sqlite3.Error) as read_error:
                error = read_error
        elif book:
            chapters = {title: [entry["term"] for entry in entries]
                        for title, entries in book.by_chapter.items()}
        elif dictionary_id is not None and dictionary_id != FAVORITES_SOURCE:
            try:
                chapters = self.store.chapter_words(dictionary_id)
            except (OSError, sqlite3.Error) as read_error:
                error = read_error
        mastered = None
        if chapters:
            try:
                mastered = self.store.mastered_word_keys()
            except (OSError, sqlite3.Error) as read_error:
                self._show_mastery_error(f"无法读取掌握状态：{read_error}")
        order = "textbook" if book or (library is not None and library.has_chapters) else "alphabetical"
        if self.settings is not None:
            order = self.settings.value(self._chapter_order_key(), order)
        self.chapter_order.blockSignals(True)
        self.chapter_order.setCurrentIndex(max(0, self.chapter_order.findData(order)))
        self.chapter_order.blockSignals(False)
        self.chapter_order.setVisible(bool(chapters))
        self.chapter_tree.stop_tree_animations()
        self.chapter_tree.blockSignals(True)
        self.chapter_tree.clear()
        for chapter, words in chapters.items():
            title = chapter or "未分章"
            group = QTreeWidgetItem(self.chapter_tree, [title, f"{len(words):,} 词"])
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            group.setData(0, Qt.ItemDataRole.UserRole, chapter)
            group.setToolTip(0, f"{title}（{len(words):,} 词）")
            word_positions = enumerate(words)
            if self.chapter_order.currentData() == "alphabetical":
                word_positions = sorted(word_positions, key=lambda entry: entry[1].casefold())
            for position, word in word_positions:
                item = QTreeWidgetItem(group, [word])
                if mastered is not None:
                    key = word_key(word)
                    item.setData(0, self.MASTERY_KEY_ROLE, key)
                    item.setCheckState(0, Qt.CheckState.Checked if key in mastered else Qt.CheckState.Unchecked)
                    item.setToolTip(0, "勾选或取消掌握状态")
                item.setData(0, Qt.ItemDataRole.UserRole, word)
                item.setData(0, self.BOOK_POSITION_ROLE, position)
        self.chapter_tree.blockSignals(False)
        self.chapter_tree.setVisible(bool(chapters))
        self.words.setVisible(not chapters)
        self._reset_words()
        if error is not None:
            self.detail._set_status(f"无法读取章节：{error}")

    def _chapter_order_key(self):
        return f"vocabulary/chapterOrder/{self.textbooks.currentData()}"

    def _change_chapter_order(self):
        order = self.chapter_order.currentData()
        if self.settings is not None:
            self.settings.setValue(self._chapter_order_key(), order)
        tree = self.chapter_tree
        tree.finish_tree_animations()
        current = tree.currentItem()
        tree.blockSignals(True)
        for index in range(tree.topLevelItemCount()):
            group = tree.topLevelItem(index)
            expanded = group.isExpanded()
            hidden = [group.child(row) for row in range(group.childCount()) if group.child(row).isHidden()]
            items = group.takeChildren()
            if order == "alphabetical":
                items.sort(key=lambda item: (item.text(0).casefold(), item.data(0, self.BOOK_POSITION_ROLE)))
            else:
                items.sort(key=lambda item: item.data(0, self.BOOK_POSITION_ROLE))
            group.addChildren(items)
            for item in hidden:
                item.setHidden(True)
            group.setExpanded(expanded)
        tree.setCurrentItem(current)
        tree.blockSignals(False)

    def _choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入课本", "", "英语词表 (*.csv *.jsonl *.jsonl.gz)"
        )
        if path:
            self.import_file(Path(path))

    def import_file(self, path: Path):
        if self._import is not None:
            return
        self.import_button.setEnabled(False)
        self.import_button.setText("正在导入…")
        self._import = DictionaryImport(self.store, path)
        self._import.signals.finished.connect(self._import_finished, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(self._import)

    def _import_finished(self, dictionary_id, error):
        self._import = None
        self.import_button.setEnabled(True)
        self.import_button.setText("导入课本…")
        if error:
            QMessageBox.warning(self, "课本导入失败", error)
            return
        self.search.clear()
        try:
            self._refresh_textbooks(dictionary_id)
        except (OSError, sqlite3.Error) as read_error:
            self.detail._set_status(f"课本已导入，但无法刷新列表：{read_error}")

    def _reset_words(self, *, autoplay: bool = True):
        self.filter_timer.stop()
        if self.auto_button.isChecked():
            self._stop_study_playback()
        if self.chapter_tree.topLevelItemCount():
            self._filter_chapter_tree()
            return
        previous = self.words.currentItem()
        selected = previous.text() if previous else ""
        with QSignalBlocker(self.words):
            self.words.clear()
            self._has_previous_words = False
            self._has_next_words = False
            self._show_word("")
            self._append_words()
            matches = self.words.findItems(selected, Qt.MatchFlag.MatchExactly)
            if matches:
                self.words.setCurrentItem(matches[0])
            elif self.words.count():
                self.words.setCurrentRow(0)
        current = self.words.currentItem()
        if current is not None:
            self._show_word(current.text(), autoplay=autoplay)

    def _filter_chapter_tree(self):
        self.chapter_tree.finish_tree_animations()
        prefix = self.search.text().strip().casefold()
        current = self.chapter_tree.currentItem()
        any_matches = False
        for index in range(self.chapter_tree.topLevelItemCount()):
            group = self.chapter_tree.topLevelItem(index)
            has_matches = False
            for row in range(group.childCount()):
                item = group.child(row)
                matches = item.text(0).casefold().startswith(prefix)
                item.setHidden(not matches)
                has_matches |= matches
            group.setHidden(not has_matches)
            if prefix and has_matches:
                group.setExpanded(True)
            any_matches |= has_matches
        if current is not None and current.isHidden():
            self.chapter_tree.setCurrentItem(None)
        if self.chapter_tree.currentItem() is None:
            self._show_word("")
        if not any_matches:
            self.detail._set_status("没有匹配的单词")

    def _show_tree_word(self, item, _previous):
        self._show_word(item.text(0) if item is not None and item.parent() is not None else "")

    def _insert_word_rows(self, row, words):
        if not words:
            return
        mastered = self.store.mastered_word_keys()
        for position, word in enumerate(words, row):
            item = QListWidgetItem(word)
            key = word_key(word)
            item.setData(self.MASTERY_KEY_ROLE, key)
            item.setCheckState(Qt.CheckState.Checked if key in mastered else Qt.CheckState.Unchecked)
            item.setToolTip("勾选或取消掌握状态")
            self.words.insertItem(position, item)

    def _mastery_changed(self, view, index, roles):
        role = Qt.ItemDataRole.CheckStateRole
        if view.signalsBlocked() or role not in roles:
            return
        key = index.data(self.MASTERY_KEY_ROLE)
        if not key:
            return
        model = view.model()
        checked = index.data(role) == Qt.CheckState.Checked.value
        with QSignalBlocker(view):
            try:
                self.store.set_mastered(key, checked)
            except (OSError, sqlite3.Error) as error:
                previous = Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
                model.setData(index, previous.value, role)
                self._show_mastery_error(f"无法保存掌握状态：{error}")
                return
            matches = model.match(
                model.index(0, 0), self.MASTERY_KEY_ROLE, key, -1,
                Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive,
            )
            for match in matches:
                if match != index:
                    model.setData(match, index.data(role), role)

    def _show_mastery_error(self, message):
        self.lookup_status.setText(message)
        self.lookup_status.show()

    def _append_words(self):
        dictionary_id = self.textbooks.currentData()
        if self._loading_words or dictionary_id is None or (self.words.count() and not self._has_next_words):
            return
        last = self.words.item(self.words.count() - 1)
        anchor = self._visible_anchor()
        selected = self.words.currentItem()
        selected_word = selected.text() if selected is not None else None
        self._loading_words = True
        signals_were_blocked = self.words.blockSignals(True)
        try:
            library = self._selected_library()
            if dictionary_id == FAVORITES_SOURCE:
                words = self.store.favorite_words(
                    self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                )
            elif library is not None:
                words = library.words(
                    self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                )
            else:
                words = self.store.words(
                    dictionary_id, self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                )
            self._insert_word_rows(self.words.count(), words[:self.BATCH_SIZE])
            self._has_next_words = len(words) > self.BATCH_SIZE
            overflow = self.words.count() - self.MAX_LOADED_WORDS
            if overflow > 0:
                for _ in range(overflow):
                    self.words.takeItem(0)
                self._has_previous_words = True
                self._restore_anchor(anchor)
        except (OSError, sqlite3.Error) as error:
            self.detail._set_status(f"无法读取单词：{error}")
            return
        finally:
            self.words.blockSignals(signals_were_blocked)
            self._loading_words = False
        self._refresh_removed_selection(selected_word, signals_were_blocked)
        if not self.words.count():
            self.detail._set_status("没有匹配的单词")

    def _prepend_words(self):
        dictionary_id = self.textbooks.currentData()
        if self._loading_words or dictionary_id is None or not self._has_previous_words or not self.words.count():
            return
        first = self.words.item(0)
        anchor = self._visible_anchor() or first.text()
        selected = self.words.currentItem()
        selected_word = selected.text() if selected is not None else None
        self._loading_words = True
        signals_were_blocked = self.words.blockSignals(True)
        try:
            library = self._selected_library()
            if dictionary_id == FAVORITES_SOURCE:
                words = self.store.favorite_words_before(
                    self.search.text().strip(), first.text(), self.BATCH_SIZE + 1,
                )
            elif library is not None:
                words = library.words_before(
                    self.search.text().strip(), first.text(), self.BATCH_SIZE + 1,
                )
            else:
                words = self.store.words_before(
                    dictionary_id, self.search.text().strip(), first.text(), self.BATCH_SIZE + 1,
                )
            self._insert_word_rows(0, words[-self.BATCH_SIZE:])
            self._has_previous_words = len(words) > self.BATCH_SIZE
            overflow = self.words.count() - self.MAX_LOADED_WORDS
            if overflow > 0:
                for _ in range(overflow):
                    self.words.takeItem(self.words.count() - 1)
                self._has_next_words = True
            self._restore_anchor(anchor)
        except (OSError, sqlite3.Error) as error:
            self.detail._set_status(f"无法读取单词：{error}")
            return
        finally:
            self.words.blockSignals(signals_were_blocked)
            self._loading_words = False
        self._refresh_removed_selection(selected_word, signals_were_blocked)

    def _visible_anchor(self):
        item = self.words.itemAt(self.words.viewport().rect().topLeft())
        return item.text() if item is not None else None

    def _restore_anchor(self, word):
        if not word:
            return
        matches = self.words.findItems(word, Qt.MatchFlag.MatchExactly)
        if matches:
            self.words.scrollToItem(matches[0], QListWidget.ScrollHint.PositionAtTop)

    def _refresh_removed_selection(self, selected_word, signals_were_blocked):
        if signals_were_blocked or not selected_word:
            return
        if self.words.findItems(selected_word, Qt.MatchFlag.MatchExactly):
            return
        current = self.words.currentItem()
        if current is None and self.words.count():
            self.words.setCurrentRow(0)
        elif current is not None:
            self._show_word(current.text())

    def _load_words_near_edge(self, value):
        if self._loading_words or self.words.isHidden() or not self.words.count():
            return
        scrollbar = self.words.verticalScrollBar()
        margin = max(scrollbar.pageStep() // 3, scrollbar.singleStep() * 3)
        if value <= scrollbar.minimum() + margin and self._has_previous_words:
            self._prepend_words()
        elif value >= scrollbar.maximum() - margin and self._has_next_words:
            self._append_words()

    def _end_auto_play(self):
        self.auto_timer.stop()
        self.auto_button.setChecked(False)
        self.auto_button.setText("自动播放")
        self.repeat_count.setEnabled(True)

    def _toggle_auto_play(self, checked):
        if not checked:
            self._stop_study_playback()
            return
        self.auto_button.setText("停止播放")
        self.repeat_count.setEnabled(False)
        tree_mode = not self.chapter_tree.isHidden()
        view = self.chapter_tree if tree_mode else self.words
        item = view.currentItem()
        if item is None or (tree_mode and (item.parent() is None or item.isHidden())):
            self._select_next_auto_word()
        else:
            self._show_word(item.text(0) if tree_mode else item.text())
        view.setFocus()

    def _select_next_auto_word(self):
        tree = self.chapter_tree
        if not tree.isHidden():
            current = tree.currentItem()
            group = current.parent() if current is not None else None
            first_group = tree.indexOfTopLevelItem(group) if group is not None else 0
            row = group.indexOfChild(current) + 1 if group is not None else 0
            for index in range(first_group, tree.topLevelItemCount()):
                group = tree.topLevelItem(index)
                if not group.isHidden():
                    for child in range(row, group.childCount()):
                        item = group.child(child)
                        if not item.isHidden():
                            group.setExpanded(True)
                            tree.setCurrentItem(item)
                            tree.scrollToItem(item)
                            return
                row = 0
        else:
            if self.words.currentRow() == self.words.count() - 1 and self._has_next_words:
                self._append_words()
            row = self.words.currentRow() + 1
            if row < self.words.count():
                self.words.setCurrentRow(row)
                return
        self._end_auto_play()

    def _accent_finished(self, success):
        if not self.auto_button.isChecked():
            return
        if not success:
            self._end_auto_play()
            return
        self.completed_repeats += 1
        self.auto_timer.start(800 if self.completed_repeats >= self.repeat_count.value() else 400)

    def _continue_auto_play(self):
        if not self.auto_button.isChecked():
            return
        if self.completed_repeats >= self.repeat_count.value():
            self._select_next_auto_word()
        else:
            self.detail.play_accent(("英音", "美音")[self.completed_repeats % 2])

    def _show_word(self, word: str, *, autoplay: bool = True):
        if self.auto_button.isChecked():
            self.auto_timer.stop()
            self.completed_repeats = 0
            if word:
                self._display_word(word, autoplay=False)
                self._continue_auto_play()
                return
            self._stop_study_playback()
        if not self.uses_external_lookup():
            self._display_word(word, autoplay=autoplay)

    def _display_word(self, word, *, autoplay):
        selected = self.textbooks.currentData()
        book = self._selected_book()
        chapter = self._selected_chapter()
        if self.context.primary_library is not None:
            source: FavoriteSource | None = None
            library = self._selected_library()
            if book is not None:
                source = {"kind": "textbook", "title": book.title}
            elif library is not None:
                source = {"kind": "dictionary", "title": library.title}
            elif isinstance(selected, int):
                source = {"kind": "dictionary", "title": self.textbooks.currentData(Qt.ItemDataRole.ToolTipRole)}
            if source is not None and chapter:
                source["chapter"] = chapter
            self.detail.show_request(WordDetailRequest(
                word=word, autoplay=autoplay, favorite_source=source,
            ))
            return
        if selected == FAVORITES_SOURCE:
            self.detail.show_request(WordDetailRequest(word=word, autoplay=autoplay))
            return
        sense_id = None
        if book:
            item = self.chapter_tree.currentItem()
            entry = None
            if word and chapter is not None and item is not None:
                entry = book.by_chapter[chapter][item.data(0, self.BOOK_POSITION_ROLE)]
            self.detail.show_request(WordDetailRequest(
                word=word, source=book, chapter=chapter, source_entry=entry,
                sense_id=sense_id, autoplay=autoplay,
            ))
        else:
            self.detail.show_request(WordDetailRequest(
                word=word, source=selected, chapter=chapter,
                sense_id=sense_id, autoplay=autoplay,
            ))

    def _favorite_changed(self, word: str, favorite: bool) -> None:
        for detail in self._details():
            detail.set_favorite_state(word, favorite)
        self._refresh_favorite_list()
        self.favorite_changed.emit(word, favorite)

    def refresh_external_favorites(self, changed: dict[str, bool]) -> None:
        for detail in self._details():
            if (key := word_key(detail.current_word)) in changed:
                detail.set_favorite_state(detail.current_word, changed[key])
        self._refresh_favorite_list()

    def _refresh_favorite_list(self) -> None:
        index = self.textbooks.findData(FAVORITES_SOURCE)
        if index >= 0:
            self.textbooks.setItemText(index, f"生词本（{self.store.favorite_count():,} 词）")
        if self.textbooks.currentData() == FAVORITES_SOURCE:
            self._reset_words(autoplay=False)

    def _selected_chapter(self):
        item = self.chapter_tree.currentItem()
        if item is not None and item.parent() is not None:
            return item.parent().data(0, Qt.ItemDataRole.UserRole)
        return None

    def _open_related_word(self, word: str, sense_id: str, request=None):
        self._stop_study_playback()
        source = request.source if request is not None else self._selected_book() or self.textbooks.currentData()
        chapter = request.chapter if request is not None else self._selected_chapter()
        self._open_word_dialog(
            word, sense_id, None if source == FAVORITES_SOURCE else source, chapter,
            favorite_source={"kind": "wordmap", "title": request.word if request else self.detail.current_word},
        )

    def _open_lemma(self, word: str, origin: WordDetail):
        origin.stop_playback()
        self._open_word_dialog(word, None, None, None, favorite_source={"kind": "lemma", "title": origin.current_word})

    def _open_word_dialog(self, word, sense_id, source, chapter, *, favorite_source=None):
        if self.word_dialog is None:
            self.word_dialog = WordDetailDialog(self.context, self.window())
            self._attach_extension_menu(self.word_dialog.detail)
            for book, _ in self.detail.extensions.values():
                self.word_dialog.detail.add_extension(book)
            if self.detail.word_map.eudic_wordmap is not None:
                self._set_wordmap(self.detail.word_map.eudic_wordmap)
            self._apply_extension_display()
            self.word_dialog.detail.play_requested.connect(self.play_requested)
            self.word_dialog.detail.play_requested.connect(self._stop_study_playback)
            self.detail.play_requested.connect(self.word_dialog.detail.stop_playback)
            self.word_dialog.detail.favorite_changed.connect(self._favorite_changed)
        self.word_dialog.open_word(word, sense_id, source, chapter, favorite_source=favorite_source)

    def _stop_study_playback(self):
        self._end_auto_play()
        self.detail.stop_playback()

    def stop_playback(self):
        self._end_auto_play()
        for detail in self._details():
            detail.stop_playback()

    def hideEvent(self, event):
        if self.auto_button.isChecked():
            self._stop_study_playback()
        super().hideEvent(event)
        if self.word_dialog is not None:
            self.word_dialog.close()
