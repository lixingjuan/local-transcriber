"""Collocation dictionary view for the desktop vocabulary workspace."""

import sqlite3

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from collocation_service import CollocationItem, CollocationService
from mac_translation import MacTranslation, supported as mac_translation_supported
from vocabulary_store import VocabularyStore
from wordnet_graph import word_key


FREQUENCY_LABELS = {"high": "高频", "medium": "常用", "low": "低频"}
REGISTER_LABELS = {
    "neutral": "中性",
    "formal": "正式",
    "informal": "口语",
    "academic": "学术",
}
PATTERN_LABELS = {
    "adjective_noun": "形容词 + 名词",
    "adverb_adjective": "副词 + 形容词",
    "fixed_phrase": "固定短语",
    "noun_noun": "名词 + 名词",
    "noun_preposition": "名词 + 介词",
    "prepositional_phrase": "介词短语",
    "verb_adverb": "动词 + 副词",
    "verb_noun": "动词 + 名词",
    "verb_noun_preposition": "动词 + 名词 + 介词",
    "verb_preposition": "动词 + 介词",
    "adj": "形容词 + 核心词",
    "adv": "副词搭配",
    "verbandhwd": "动词 + 核心词",
    "hwdandnoun": "核心词 + 名词",
    "hwdandverb": "核心词 + 动词",
    "prep": "介词搭配",
    "phrases": "固定短语",
    "quant": "数量结构",
    "verbs": "动词搭配",
    "other": "其他搭配",
}
PATTERN_ORDER = {
    pattern: index for index, pattern in enumerate((
        "adjective_noun", "adj", "verb_noun", "verbandhwd", "hwdandverb",
        "hwdandnoun", "noun_noun", "adverb_adjective", "adv", "verb_adverb",
        "verbs", "noun_preposition", "verb_preposition", "verb_noun_preposition",
        "prep", "prepositional_phrase", "quant", "fixed_phrase", "phrases", "other",
    ))
}


class CollocationGroup(QWidget):
    INITIAL_LIMIT = 10

    def __init__(self, title, entries, row_factory, focused, parent=None):
        super().__init__(parent)
        self.entries = entries
        self.row_factory = row_factory
        self.focused = focused
        self.expanded_all = False
        self.rows = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 3)
        layout.setSpacing(2)
        self.toggle = QPushButton()
        self.toggle.setObjectName("vocabCollocationGroupToggle")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.setFlat(True)
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.toggle.setMinimumWidth(0)
        self.title = f"{title}（{len(entries):,}）"
        self.toggle.setToolTip(self.title)
        self.toggle.toggled.connect(self._set_expanded)
        layout.addWidget(self.toggle)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(8, 0, 0, 0)
        self.body_layout.setSpacing(2)
        layout.addWidget(self.body)
        self.more = QPushButton()
        self.more.setObjectName("vocabSmallAction")
        self.more.clicked.connect(self._toggle_all)
        self.body_layout.addWidget(self.more, 0, Qt.AlignmentFlag.AlignLeft)
        self._render()
        self._set_expanded(True)

    def _visible_entries(self):
        if self.expanded_all or len(self.entries) <= self.INITIAL_LIMIT:
            return self.entries
        visible = list(self.entries[:self.INITIAL_LIMIT])
        focused = next((item for item in self.entries if word_key(item.text) == self.focused), None)
        if focused is not None and focused not in visible:
            visible.append(focused)
        return visible

    def _render(self):
        for row in self.rows:
            self.body_layout.removeWidget(row)
            row.deleteLater()
        visible = self._visible_entries()
        self.rows = [self.row_factory(entry, word_key(entry.text) == self.focused)
                     for entry in visible]
        for index, row in enumerate(self.rows):
            self.body_layout.insertWidget(index, row)
        has_more = len(self.entries) > self.INITIAL_LIMIT
        self.more.setVisible(has_more)
        remaining = len(self.entries) - len(visible)
        self.more.setText("收起到前 10 条" if self.expanded_all else f"显示其余 {remaining:,} 条")

    def _toggle_all(self):
        self.expanded_all = not self.expanded_all
        self._render()

    def _set_expanded(self, expanded):
        self.body.setVisible(expanded)
        self.toggle.setText(("▾ " if expanded else "▸ ") + self.title)
        self.toggle.setAccessibleName(f"{self.title}，点击{'收起' if expanded else '展开'}")

    def focused_row(self):
        return next((row for row in self.rows if row.objectName() == "vocabCollocationFocused"), None)


class CollocationTranslation(QObject):
    status_changed = Signal()
    finished = Signal()

    def __init__(self, store: VocabularyStore, parent: QObject):
        super().__init__(parent)
        self.store = store
        self.engine = MacTranslation(self)
        self.engine.status_changed.connect(self._set_status)
        self.engine.batch_ready.connect(self._save_batch)
        self.engine.finished.connect(self._finish)
        self.word = ""
        self.phrases = {}
        self.status = ""
        self.save_failed = False

    def start(self, word: str, phrases: list[str]) -> None:
        if self.phrases or not phrases or not mac_translation_supported():
            return
        self.word = word_key(word)
        self.phrases = {str(index): phrase for index, phrase in enumerate(dict.fromkeys(phrases))}
        self.save_failed = False
        self._set_status("正在准备系统翻译…")
        self.engine.start({
            "sourceLanguage": "en",
            "sample": " ".join(self.phrases.values()),
            "segments": [{"index": int(index), "text": text} for index, text in self.phrases.items()],
        })

    def _set_status(self, status: str):
        self.status = status
        self.status_changed.emit()

    def _save_batch(self, batch: dict):
        translations = {
            self.phrases[index]: text.strip()
            for index, text in batch.items()
            if index in self.phrases and isinstance(text, str) and text.strip()
        }
        if translations:
            try:
                self.store.save_collocation_translations(translations)
            except (OSError, sqlite3.Error):
                self.save_failed = True

    def _finish(self, error: str):
        self.phrases = {}
        self.status = "无法保存部分译文，可以重试。" if self.save_failed else error
        self.finished.emit()

    def close(self):
        self.engine.close()


class CollocationPane(QWidget):
    personal_changed = Signal()

    def __init__(
        self, service: CollocationService, *, translator: CollocationTranslation | None = None,
    ):
        super().__init__()
        self.service = service
        self.store = service.store
        self.translator = translator
        self.word = ""
        self.sense_id = None
        self.focused_collocation = ""
        self.missing_translations = []
        self.dirty = True
        self.setObjectName("vocabCollocations")
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 2, 0, 8)
        self.layout.setSpacing(8)
        self.message = QLabel()
        self.message.setObjectName("vocabSecondary")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.layout.addWidget(self.message)
        self.translation_button = QPushButton("翻译缺失搭配")
        self.translation_button.setObjectName("vocabSmallAction")
        self.translation_button.clicked.connect(self._translate_missing)
        self.layout.addWidget(self.translation_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.translation_status = self._row_label("", "vocabStatus")
        self.layout.addWidget(self.translation_status)
        if self.translator is not None:
            self.translator.status_changed.connect(self._sync_translation_controls)
            self.translator.finished.connect(self.refresh)
            self.translator.finished.connect(self._sync_translation_controls)
        self._sync_translation_controls()
        self.items = QVBoxLayout()
        self.items.setContentsMargins(0, 0, 0, 0)
        self.items.setSpacing(4)
        self.layout.addLayout(self.items)
        self.layout.addStretch()

    def set_word(
        self, word: str, sense_id: str | None = None, *, focused_collocation: str | None = None,
    ):
        focused = word_key(focused_collocation or "")
        if (self.word == word and self.sense_id == sense_id
                and self.focused_collocation == focused and not self.dirty):
            return
        self.word = word
        self.sense_id = sense_id
        self.focused_collocation = focused
        self.refresh()

    def refresh(self):
        self.dirty = True
        if self.isVisible():
            self._load()

    def showEvent(self, event):
        super().showEvent(event)
        if self.dirty:
            self._load()

    def _clear(self):
        while self.items.count():
            item = self.items.takeAt(0)
            if item.widget() is not None:
                widget = item.widget()
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _load(self):
        self.dirty = False
        self._clear()
        self.missing_translations = []
        if not self.word:
            self.message.setText("从左侧选择单词")
            self.message.show()
            self._sync_translation_controls()
            return
        result = self.service.for_word(self.word, self.sense_id)
        self.missing_translations = list(result.missing_translations)
        groups = {}
        source_order = {}
        for item in result.items:
            if item.personal_id is not None:
                key, title = ("personal", ""), "我的搭配"
                source_rank = -1
            else:
                source = item.source_title or "搭配词典"
                source_rank = source_order.setdefault(item.source_id or source, len(source_order))
                pattern = PATTERN_LABELS.get(item.pattern, item.pattern or "其他搭配")
                key, title = (item.source_id or source, item.pattern), f"{source} · {pattern}"
            pattern_rank = -1 if key[0] == "personal" else PATTERN_ORDER.get(item.pattern, 999)
            groups.setdefault(key, [title, [], source_rank, pattern_rank])[1].append(item)
        focused_row = None
        for title, entries, _, _ in sorted(groups.values(), key=lambda group: (group[2], group[3])):
            group = CollocationGroup(
                title, entries, self._row, self.focused_collocation, self,
            )
            self.items.addWidget(group)
            focused_row = focused_row or group.focused_row()
        self.message.setText("\n".join(result.errors))
        self.message.setVisible(bool(result.errors))
        self._sync_translation_controls()
        if focused_row is not None:
            QTimer.singleShot(0, lambda row=focused_row: self._scroll_to(row))

    def _scroll_to(self, row):
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent is not None:
            parent.ensureWidgetVisible(row, 0, 40)

    def _translate_missing(self):
        if self.translator is not None:
            self.translator.start(self.word, self.missing_translations)

    def _sync_translation_controls(self):
        translator = self.translator
        self.translation_button.setVisible(bool(
            translator is not None and self.missing_translations and mac_translation_supported()
        ))
        self.translation_button.setEnabled(translator is not None and not translator.phrases)
        status = translator.status if translator is not None and translator.word == word_key(self.word) else ""
        self.translation_status.setText(status)
        self.translation_status.setVisible(bool(status))

    def edit_personal(self, entry: CollocationItem | None = None):
        if not self.word:
            return
        headword = self.word
        dialog = QDialog(self)
        dialog.setWindowTitle("编辑搭配" if entry else "添加搭配")
        dialog.setMinimumWidth(360)
        form = QFormLayout(dialog)
        word_label = QLabel(headword)
        word_label.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow("单词", word_label)
        fields = {}
        for field, label in (
            ("text", "英文词组"), ("translation", "中文释义（选填）"),
            ("example", "例句（选填）"), ("source", "来源（选填）"),
        ):
            value = entry.personal_source if entry and field == "source" else getattr(entry, field) if entry else ""
            field_widget = QLineEdit(value)
            form.addRow(label, field_widget)
            fields[field] = field_widget
        error = QLabel()
        error.setTextFormat(Qt.TextFormat.PlainText)
        error.setWordWrap(True)
        error.hide()
        form.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        fields["text"].textChanged.connect(lambda text: save.setEnabled(bool(word_key(text))))
        save.setEnabled(entry is not None)
        form.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def persist():
            try:
                self.store.save_personal_collocation(
                    headword, **{field: widget.text() for field, widget in fields.items()},
                    entry_id=entry.personal_id if entry else None,
                )
            except (ValueError, OSError, sqlite3.Error) as failure:
                error.setText(str(failure) if isinstance(failure, ValueError) else "无法保存搭配，请重试。")
                error.show()
                return
            dialog.accept()

        buttons.accepted.connect(persist)
        fields["text"].setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            self.personal_changed.emit()
        dialog.deleteLater()

    def _delete_personal(self, entry: CollocationItem):
        headword = self.word
        if QMessageBox.question(self, "删除搭配", "确定删除这条手动添加的搭配？",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete_personal_collocation(headword, entry.personal_id)
        except (OSError, sqlite3.Error):
            QMessageBox.warning(self, "无法删除搭配", "请稍后重试。")
            return
        self.refresh()
        self.personal_changed.emit()

    @staticmethod
    def _row_label(text, style):
        label = QLabel(text)
        label.setObjectName(style)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        policy = label.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        label.setSizePolicy(policy)
        return label

    def _row(self, collocation: CollocationItem, focused=False):
        row = QFrame()
        row.setObjectName("vocabCollocationFocused" if focused else "vocabCollocationRow")
        row.setAccessibleName(collocation.text)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 9, 0, 9)
        layout.setSpacing(3)
        expression = self._row_label(collocation.text, "vocabCollocationExpression")
        expression.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        expression.setMinimumHeight(22)
        layout.addWidget(expression)
        meaning = collocation.translation or collocation.meaning_en
        if meaning:
            layout.addWidget(self._row_label(meaning, "vocabCollocationTranslation"))
        if collocation.example:
            layout.addWidget(self._row_label(collocation.example, "vocabCollocationExample"))
            if collocation.example_translation:
                layout.addWidget(self._row_label(collocation.example_translation, "vocabCollocationMeta"))
        tags = [
            label for label in (
                FREQUENCY_LABELS.get(collocation.frequency, collocation.frequency),
                REGISTER_LABELS.get(collocation.register, collocation.register),
            ) if label
        ]
        if collocation.personal_id is not None:
            tags.insert(0, "我的搭配")
        if tags:
            footer = QHBoxLayout()
            footer.setSpacing(6)
            footer.addWidget(self._row_label(" · ".join(tags), "vocabCollocationMeta"), 1)
            layout.addLayout(footer)
        if collocation.personal_id is not None:
            for label, action in (("编辑", self.edit_personal), ("删除", self._delete_personal)):
                button = QPushButton(label)
                button.setObjectName("vocabSmallAction")
                button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                button.setAccessibleName(f"{label}搭配：{collocation.text}")
                button.clicked.connect(lambda _checked=False, action=action: action(collocation))
                footer.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        return row
