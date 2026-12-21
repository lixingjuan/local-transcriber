"""Desktop vocabulary browser and pronunciation player."""

from pathlib import Path
import csv
import sqlite3

from PySide6.QtCore import QObject, QPointF, QProcess, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
    QVBoxLayout, QWidget,
)

from vocabulary_store import VocabularyStore, pronunciation_credit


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


class VocabularyWorkspace(QSplitter):
    play_requested = Signal()
    BATCH_SIZE = 300

    def __init__(self, store: VocabularyStore):
        super().__init__(Qt.Orientation.Horizontal)
        self.store = store
        self.loaded = False
        self._import = None
        self.setChildrenCollapsible(False)

        sidebar = QWidget()
        sidebar.setMinimumWidth(210)
        left = QVBoxLayout(sidebar)
        left.setContentsMargins(10, 12, 10, 6)
        self.dictionaries = QComboBox()
        self.dictionaries.setAccessibleName("词库")
        self.dictionaries.setPlaceholderText("选择词库")
        left.addWidget(self.dictionaries)
        self.chapters = QComboBox()
        self.chapters.setAccessibleName("章节")
        self.chapters.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.chapters.hide()
        left.addWidget(self.chapters)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按单词开头筛选")
        self.search.setClearButtonEnabled(True)
        left.addWidget(self.search)
        self.words = QListWidget()
        self.words.setAccessibleName("单词列表")
        self.words.setUniformItemSizes(True)
        left.addWidget(self.words, 1)
        self.more = QPushButton("加载更多")
        self.more.clicked.connect(self._append_words)
        left.addWidget(self.more)
        self.import_button = QPushButton("导入词典…")
        self.import_button.clicked.connect(self._choose_file)
        left.addWidget(self.import_button)
        self.addWidget(sidebar)

        self.detail = QWidget()
        right = QVBoxLayout(self.detail)
        right.setContentsMargins(26, 22, 24, 16)
        self.heading = QLabel("背单词")
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        font = self.heading.font()
        font.setPointSize(26)
        font.setBold(True)
        self.heading.setFont(font)
        right.addWidget(self.heading)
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
            button.setIcon(self.idle_speaker)
            button.clicked.connect(lambda checked=False, a=accent: self._play_accent(a))
            self.accent_buttons[accent] = button
            accents.addWidget(button)
        accents.addStretch()
        right.addLayout(accents)
        self.phonetic = QLabel()
        self.phonetic.setTextFormat(Qt.TextFormat.PlainText)
        self.phonetic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.phonetic.setWordWrap(True)
        right.addWidget(self.phonetic)
        playback = QHBoxLayout()
        self.recordings = QComboBox()
        self.recordings.setAccessibleName("真人录音")
        self.recordings.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recordings.setMinimumContentsLength(12)
        playback.addWidget(self.recordings, 1)
        self.play_button = QPushButton("播放发音")
        self.play_button.clicked.connect(self._play)
        self.credit = QPushButton("录音来源")
        self.credit.clicked.connect(self._open_credit)
        for control in (self.play_button, self.credit):
            playback.addWidget(control)
        right.addLayout(playback)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        right.addWidget(self.status)
        self.meaning = QPlainTextEdit()
        self.meaning.setReadOnly(True)
        self.meaning.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.meaning.setAccessibleName("单词释义")
        right.addWidget(self.meaning, 1)
        self.sources = QLabel(
            '<a href="https://github.com/skywind3000/ECDICT">ECDICT 英汉 CSV</a>'
            '　·　<a href="https://kaikki.org/dictionary/English/">Wiktionary 英语数据（Kaikki JSONL）</a>'
        )
        self.sources.setOpenExternalLinks(True)
        right.addWidget(self.sources)
        self.addWidget(self.detail)
        self.setStretchFactor(1, 1)
        self.setSizes([252, 700])

        self.output = QAudioOutput(self)
        self.player = None
        self.speech = None
        self.pending_accents = []
        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(180)
        self.filter_timer.timeout.connect(self._reset_words)
        self.search.textChanged.connect(lambda: self.filter_timer.start())
        self.dictionaries.currentIndexChanged.connect(self._refresh_chapters)
        self.chapters.currentIndexChanged.connect(self._reset_words)
        self.words.currentTextChanged.connect(self._show_word)
        self._show_word("")
        self.more.hide()

    def ensure_loaded(self):
        if self.loaded:
            return
        try:
            self.store.install_samples()
            self._refresh_dictionaries()
        except (OSError, sqlite3.Error) as error:
            self.status.setText(f"无法打开词库：{error}")
        else:
            self.loaded = True

    def _refresh_dictionaries(self, selected_id=None):
        dictionaries = self.store.dictionaries()
        self.dictionaries.blockSignals(True)
        self.dictionaries.clear()
        for dictionary_id, name, kind in dictionaries:
            source = "CSV" if kind == "csv" else "Wiktionary"
            self.dictionaries.addItem(f"{name} · {source}", dictionary_id)
        index = self.dictionaries.findData(selected_id)
        self.dictionaries.setCurrentIndex(max(0, index) if dictionaries else -1)
        self.dictionaries.blockSignals(False)
        self._refresh_chapters()

    def _refresh_chapters(self):
        dictionary_id = self.dictionaries.currentData()
        chapters = []
        error = None
        if dictionary_id is not None:
            try:
                chapters = self.store.chapters(dictionary_id)
            except (OSError, sqlite3.Error) as read_error:
                error = read_error
        self.chapters.blockSignals(True)
        self.chapters.clear()
        if chapters:
            self.chapters.addItem("全部章节")
            for chapter in chapters:
                self.chapters.addItem(chapter, chapter)
        self.chapters.blockSignals(False)
        self.chapters.setVisible(bool(chapters))
        self._reset_words()
        if error is not None:
            self.status.setText(f"无法读取章节：{error}")

    def _choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入词典", "", "英语词典 (*.csv *.jsonl *.jsonl.gz)"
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
        self.import_button.setText("导入词典…")
        if error:
            QMessageBox.warning(self, "词典导入失败", error)
            return
        self.search.clear()
        try:
            self._refresh_dictionaries(dictionary_id)
        except (OSError, sqlite3.Error) as read_error:
            self.status.setText(f"词典已导入，但无法刷新列表：{read_error}")

    def _reset_words(self):
        previous = self.words.currentItem()
        selected = previous.text() if previous else ""
        self.filter_timer.stop()
        self.words.clear()
        self._show_word("")
        self._append_words()
        matches = self.words.findItems(selected, Qt.MatchFlag.MatchExactly)
        if matches:
            self.words.setCurrentItem(matches[0])
        elif self.words.count():
            self.words.setCurrentRow(0)

    def _append_words(self):
        dictionary_id = self.dictionaries.currentData()
        self.more.hide()
        if dictionary_id is None:
            return
        last = self.words.item(self.words.count() - 1)
        try:
            words = self.store.words(
                dictionary_id, self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                chapter=self.chapters.currentData(),
            )
        except (OSError, sqlite3.Error) as error:
            self.status.setText(f"无法读取单词：{error}")
            return
        self.words.addItems(words[:self.BATCH_SIZE])
        self.more.setVisible(len(words) > self.BATCH_SIZE)
        if not self.words.count():
            self.status.setText("没有匹配的单词")

    def _show_word(self, word: str):
        self.stop_playback()
        self.recordings.clear()
        self.heading.setText(word or "背单词")
        self.accent_indices.clear()
        for button in self.accent_buttons.values():
            button.hide()
        self.phonetic.hide()
        self.phonetic.clear()
        self.meaning.clear()
        dictionary_id = self.dictionaries.currentData()
        self.status.setText("从左侧选择单词" if dictionary_id is not None else "导入词典后即可浏览单词")
        self.play_button.setEnabled(False)
        self.credit.setEnabled(False)
        self.recordings.setEnabled(False)
        if not word or dictionary_id is None:
            return
        try:
            regional = self.store.regional_ipa(dictionary_id, word)
            entries, recordings = self.store.details(dictionary_id, word, chapter=self.chapters.currentData())
        except (OSError, sqlite3.Error) as error:
            self.status.setText(f"无法读取词条：{error}")
            return
        self.phonetic.setText("   ".join(dict.fromkeys(ipa for ipa, _ in entries if ipa)))
        self.meaning.setPlainText("\n\n".join(dict.fromkeys(meaning for _, meaning in entries)))
        for url, filename, accent, note in recordings:
            self.recordings.addItem(" · ".join(filter(None, (accent, note))), (url, filename))
            self.recordings.setItemData(self.recordings.count() - 1, accent, Qt.ItemDataRole.UserRole + 1)
            self.accent_indices.setdefault(accent, self.recordings.count() - 1)
        for accent, button in self.accent_buttons.items():
            ipa = regional.get(accent, "暂无音标")
            source = "真人发音" if accent in self.accent_indices else "系统发音"
            button.setText(f"{accent[0]}  {ipa}  ·  {source}")
            button.setToolTip(f"播放{accent}（{source}）")
            button.show()
        self.phonetic.setVisible(not regional and bool(self.phonetic.text()))
        extra = any(r[2] not in self.accent_buttons for r in recordings) or len(recordings) > len(self.accent_indices)
        self.recordings.setVisible(extra)
        self.play_button.setVisible(extra)
        self.play_button.setEnabled(bool(recordings))
        self.credit.setEnabled(bool(recordings))
        self.recordings.setEnabled(bool(recordings))
        self.status.setText("" if recordings else "暂无真人录音")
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
                self.recordings.setCurrentIndex(index)
                self._start_recording(accent)

    def _play_accent(self, accent):
        self.stop_playback()
        self.pending_accents = [accent]
        self._next_accent()

    def _play(self):
        self.stop_playback()
        self._start_recording(None)

    def _start_recording(self, accent):
        recording = self.recordings.currentData()
        if not recording:
            return
        display_accent = accent or self.recordings.currentData(Qt.ItemDataRole.UserRole + 1)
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
                self.status.setText(f"{accent}录音无法播放，使用系统发音")
                self._speak(accent)
            else:
                if failed:
                    self.status.setText("无法播放录音")
                self._next_accent()

        def update_indicator(state):
            if self.player is player:
                playing = state == QMediaPlayer.PlaybackState.PlayingState
                self._indicate_playback(display_accent if playing else None)

        player.playbackStateChanged.connect(update_indicator)
        player.mediaStatusChanged.connect(lambda status: finish() if status == QMediaPlayer.MediaStatus.EndOfMedia else None)
        player.errorOccurred.connect(lambda error, message: finish(True))
        self.play_requested.emit()
        player.setSource(QUrl(recording[0]))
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
                self.status.setText(f"{accent}系统朗读失败，请检查 macOS 的英语语音")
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
        recording = self.recordings.currentData()
        if recording:
            QDesktopServices.openUrl(QUrl(pronunciation_credit(recording[1])))
