import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QProcess, QSettings, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialogButtonBox, QFrame, QLabel, QLineEdit, QMessageBox, QPushButton,
)
from PySide6.QtTest import QTest

from collocation_service import (
    CollocationItem, CollocationService, PersonalCollocationProvider, ProviderResult,
    WordNetCollocationProvider,
)
from desktop_collocations import CollocationGroup, CollocationPane, CollocationTranslation
from desktop_vocabulary import ExtensionDisplayDialog, VocabularyWorkspace, WordDetail, WordDetailDialog
from dictionary_article import DictionaryArticle, article_document
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import VocabularyStore
from wordnet_graph import Collocation, WordNetGraph


class VocabularyPaginationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")
        self.context = VocabularyContext(self.store)
        with closing(self.store.connect()) as db, db:
            dictionary_id = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES (?, ?)", ("分页测试", "csv")
            ).lastrowid
            db.executemany(
                "INSERT INTO entries(dictionary_id, word, phonetic, meaning, chapter) VALUES (?, ?, '', '', '')",
                ((dictionary_id, f"word-{index:04d}") for index in range(1_205)),
            )
        self.dictionary_id = dictionary_id

    def test_dictionary_article_is_fully_expanded_without_nested_scrolling(self):
        document = article_document(
            '<div class="sameRoot"><div class="derivativeSent">example</div></div>', {}
        )
        self.assertIn(".derivativeSent,.sameRootSent{display:block!important", document)
        self.assertNotIn("<script", document)

        book = Mock(assets=Mock(return_value={}))
        article = DictionaryArticle(book)
        self.addCleanup(article.close)
        article.resize(400, 40)
        article.show()
        article.set_content("".join(f"<p>line {index}</p>" for index in range(30)))
        QApplication.processEvents()
        QApplication.processEvents()
        self.assertGreater(article.article.height(), 180)
        self.assertTrue(article.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertTrue(article.article.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(
            article.article.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )

    def test_builtin_book_keeps_chapter_occurrences_outside_sqlite(self):
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        workspace.ensure_loaded()
        tree = workspace.chapter_tree
        chapters = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        self.assertEqual(len(chapters), 22)
        self.assertEqual(sum(group.childCount() for group in chapters), 3632)
        self.assertEqual(chapters[0].child(0).text(0), "atmosphere")
        self.assertFalse(any("雅思" in name for _, name, _ in self.store.dictionaries()))
        with patch.object(WordDetail, "_next_accent"):
            for group in (chapters[0], chapters[11]):
                items = (group.child(i) for i in range(group.childCount()))
                tree.setCurrentItem(next(item for item in items if item.text(0) == "core"))
                self.assertEqual(workspace.detail.meaning.text(), "n.果核")
                self.assertEqual(workspace.detail.phonetic.text(), "/kɔː(r)/")
                self.assertNotIn(
                    f"《{workspace.book.title}》",
                    {label.text() for label in workspace.detail.findChildren(QLabel)},
                )

    def test_store_returns_previous_page_in_display_order(self):
        words = self.store.words_before(self.dictionary_id, "", "word-0610", 3)
        self.assertEqual(words, ["word-0607", "word-0608", "word-0609"])

    def test_extension_display_preferences_apply_to_both_views_and_persist(self):
        root = Path(self.temporary_directory.name)
        directory = root / "vocabulary.sqlite3.dictionaries"
        directory.mkdir()
        books = {}
        for name in ("a.sqlite", "b.sqlite"):
            path = directory / name
            path.touch()
            books[path] = Mock(path=path, title=name, lookup=Mock(return_value="<p>释义</p>"))

        def article(_book):
            widget = QFrame()
            widget.set_content = Mock()
            return widget

        def assert_display(detail):
            _, first, first_body = detail.extensions[directory / "a.sqlite"]
            _, second, second_body = detail.extensions[directory / "b.sqlite"]
            layout = detail.dictionary_sections.layout()
            self.assertLess(layout.indexOf(second), layout.indexOf(first))
            self.assertEqual(layout.indexOf(second_body), layout.indexOf(second) + 1)
            self.assertTrue(first.isHidden())
            self.assertTrue(first_body.isHidden())
            self.assertFalse(second.isHidden())
            self.assertFalse(second_body.isHidden())

        settings_path = str(root / "settings.ini")
        with (
            patch("desktop_vocabulary.EtymologyDictionary", side_effect=books.__getitem__),
            patch("desktop_vocabulary.DictionaryArticle", side_effect=article),
            patch.object(WordDetail, "_next_accent"),
        ):
            settings = QSettings(settings_path, QSettings.Format.IniFormat)
            workspace = VocabularyWorkspace(VocabularyContext(self.store, settings))
            self.addCleanup(workspace.close)
            workspace._refresh_textbooks()
            workspace._open_related_word("word-0001", None)

            def save():
                dialog = self.app.activeModalWidget()
                if isinstance(dialog, ExtensionDisplayDialog):
                    for row in range(dialog.items.count()):
                        if dialog.items.item(row).text() == "b.sqlite":
                            dialog.items.setCurrentRow(row)
                            dialog.up.click()
                            dialog.items.item(row).setCheckState(Qt.CheckState.Unchecked)
                            break
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()

            QTimer.singleShot(0, save)
            workspace.detail.extension_button.menu().actions()[0].trigger()
            assert_display(workspace.detail)
            assert_display(workspace.word_dialog.detail)
            settings.sync()
            reopened = VocabularyWorkspace(VocabularyContext(
                self.store, QSettings(settings_path, QSettings.Format.IniFormat)
            ))
            self.addCleanup(reopened.close)
            reopened._refresh_textbooks()
            assert_display(reopened.detail)

    def test_textbook_picker_shows_distinct_word_count(self):
        with closing(self.store.connect()) as db, db:
            db.execute(
                "INSERT INTO entries(dictionary_id, word, phonetic, meaning, chapter) "
                "VALUES (?, ?, '', '另一条释义', '')",
                (self.dictionary_id, "word-0000"),
            )
        with patch.object(WordDetail, "show_request"):
            workspace = VocabularyWorkspace(self.context)
            self.addCleanup(workspace.close)
            workspace._refresh_textbooks()

        self.assertEqual(workspace.textbooks.currentText(), "分页测试（1,205 词）")

    def test_chapter_tree_toggles_and_filters_words_in_chapter_order(self):
        textbook = Path(self.temporary_directory.name) / "章节测试.csv"
        textbook.write_text(
            "word,meaning,chapter\nZebra,斑马,第一章\napple,苹果,第一章\n"
            "apple,第二条释义,第一章\napple,苹果公司,第二章\nloose,散开的,\n",
            encoding="utf-8",
        )
        textbook_id = self.store.import_file(textbook)
        with patch.object(WordDetail, "show_request") as show_word:
            workspace = VocabularyWorkspace(self.context)
            self.addCleanup(workspace.close)
            workspace.resize(960, 600)
            workspace.show()
            workspace._refresh_textbooks(textbook_id)
            self.app.processEvents()
            tree = workspace.chapter_tree
            first, second, unassigned = (tree.topLevelItem(index) for index in range(3))
            self.assertTrue(tree.isVisible())
            self.assertTrue(workspace.chapter_order.isVisible())
            self.assertTrue(workspace.words.isHidden())
            self.assertEqual((first.text(0), first.text(1)), ("第一章", "2 词"))
            self.assertEqual([first.child(index).text(0) for index in range(first.childCount())],
                             ["apple", "Zebra"])
            self.assertEqual((unassigned.text(0), unassigned.child(0).text(0)), ("未分章", "loose"))
            self.assertFalse(first.isExpanded())

            first_position = tree.visualItemRect(first).center()
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=first_position)
            self.assertTrue(first.isExpanded())
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=first_position)
            tree.finish_tree_animations()
            self.assertFalse(first.isExpanded())

            workspace.search.setText("APP")
            workspace._reset_words()
            self.assertTrue(first.isExpanded())
            self.assertTrue(first.child(1).isHidden())
            self.assertTrue(unassigned.isHidden())
            self.assertEqual(first.text(1), "2 词")
            tree.setCurrentItem(second.child(0))
            self.assertEqual(show_word.call_args.args[0], WordDetailRequest(
                word="apple", source=textbook_id, chapter="第二章", autoplay=True,
            ))

            workspace.search.clear()
            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(self.dictionary_id))
            self.assertTrue(tree.isHidden())
            self.assertTrue(workspace.chapter_order.isHidden())
            self.assertTrue(workspace.words.isVisible())
            self.assertEqual(workspace.words.count(), workspace.BATCH_SIZE)

    def test_chapter_order_is_saved_by_textbook_and_keeps_filtered_selection(self):
        root = Path(self.temporary_directory.name)
        textbook = root / "课本顺序.csv"
        textbook.write_text(
            "word,meaning,chapter\napply,申请,第一章\nbook,书,第一章\n"
            "Apple,苹果,第一章\napply,另一条释义,第一章\n",
            encoding="utf-8",
        )
        textbook_id = self.store.import_file(textbook)
        other_id = self.store.import_file(textbook)
        settings_path = str(root / "settings.ini")
        settings = QSettings(settings_path, QSettings.Format.IniFormat)

        with patch.object(WordDetail, "show_request"):
            workspace = VocabularyWorkspace(VocabularyContext(self.store, settings))
            self.addCleanup(workspace.close)
            workspace._refresh_textbooks(textbook_id)
            workspace.search.setText("app")
            workspace._reset_words()
            tree = workspace.chapter_tree
            chapter = tree.topLevelItem(0)
            selected = chapter.child(0)
            self.assertEqual(selected.text(0), "Apple")
            tree.setCurrentItem(selected)

            workspace.chapter_order.setCurrentIndex(workspace.chapter_order.findData("textbook"))
            self.assertEqual([chapter.child(row).text(0) for row in range(chapter.childCount())],
                             ["apply", "book", "Apple"])
            self.assertTrue(chapter.child(1).isHidden())
            self.assertTrue(chapter.isExpanded())
            self.assertIs(tree.currentItem(), selected)
            workspace.chapter_order.setCurrentIndex(workspace.chapter_order.findData("alphabetical"))
            self.assertIs(chapter.child(0), selected)
            self.assertTrue(chapter.child(2).isHidden())
            workspace.chapter_order.setCurrentIndex(workspace.chapter_order.findData("textbook"))
            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(other_id))
            self.assertEqual(workspace.chapter_order.currentData(), "alphabetical")

            settings.sync()
            reopened = VocabularyWorkspace(VocabularyContext(
                self.store, QSettings(settings_path, QSettings.Format.IniFormat)
            ))
            self.addCleanup(reopened.close)
            reopened._refresh_textbooks(textbook_id)
            self.assertEqual(reopened.chapter_order.currentData(), "textbook")
            self.assertEqual(reopened.chapter_tree.topLevelItem(0).child(0).text(0), "apply")

    def test_workspace_pages_in_both_directions_without_a_button(self):
        show_word_patch = patch.object(WordDetail, "show_request")
        self.addCleanup(show_word_patch.stop)
        show_word = show_word_patch.start()
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        workspace._refresh_textbooks()
        self.assertFalse(hasattr(workspace, "more"))
        self.assertEqual(workspace.words.count(), 300)

        scrollbar = workspace.words.verticalScrollBar()
        workspace._load_words_near_edge(scrollbar.maximum())
        workspace._load_words_near_edge(scrollbar.maximum())
        detail_updates = show_word.call_count
        workspace._load_words_near_edge(scrollbar.maximum())
        self.assertEqual(workspace.words.count(), workspace.MAX_LOADED_WORDS)
        self.assertEqual(workspace.words.item(0).text(), "word-0300")
        self.assertTrue(workspace._has_previous_words)
        self.assertLessEqual(show_word.call_count - detail_updates, 1)

        workspace._load_words_near_edge(scrollbar.minimum())
        self.assertEqual(workspace.words.count(), workspace.MAX_LOADED_WORDS)
        self.assertEqual(workspace.words.item(0).text(), "word-0000")
        self.assertEqual(workspace.words.item(workspace.words.count() - 1).text(), "word-0899")
        self.assertTrue(workspace._has_next_words)

    def test_word_prefix_filter_is_debounced(self):
        show_word_patch = patch.object(WordDetail, "show_request")
        self.addCleanup(show_word_patch.stop)
        show_word_patch.start()
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        workspace._refresh_textbooks()

        with patch.object(self.store, "words", wraps=self.store.words) as words:
            workspace.search.setText("w")
            QTest.qWait(workspace.FILTER_DEBOUNCE_MS // 2)
            workspace.search.setText("wo")
            QTest.qWait(workspace.FILTER_DEBOUNCE_MS // 2)
            workspace.search.setText("wor")

            self.assertEqual(words.call_count, 0)
            QTest.qWait(workspace.FILTER_DEBOUNCE_MS + 30)

        self.assertEqual(words.call_count, 1)
        self.assertEqual(words.call_args.args[1], "wor")

    def test_collocation_dictionary_is_a_separate_view(self):
        path = Path(self.temporary_directory.name) / "dictionary.sqlite3"
        path.touch()
        dataset = Mock()
        dataset.path = path
        dataset.collocations.return_value = [Collocation(
            "make a decision", "作出决定", "verb_noun", "neutral", "high",
            "We need to make a decision.", "我们需要作出决定。",
            ("https://github.com/ciwga/Oxford3000_Vocab",),
        )]
        service = CollocationService(self.store, [WordNetCollocationProvider(dataset)])
        pane = CollocationPane(service)
        self.addCleanup(pane.close)
        pane.show()
        pane.set_word("decision", "decision-sense")
        QApplication.processEvents()
        pane.set_word("decision", "alternate-sense")
        pane.set_word("decision", "decision-sense")
        QApplication.processEvents()

        dataset.collocations.assert_called_with("decision", "decision-sense")
        texts = {label.text() for label in pane.findChildren(QLabel)}
        self.assertFalse(any(label.objectName() == "vocabCollocationGroup" for label in pane.findChildren(QLabel)))
        self.assertIn("make a decision", texts)
        self.assertIn("作出决定", texts)
        self.assertIn("We need to make a decision.", texts)
        self.assertIn("我们需要作出决定。", texts)
        rows = [frame for frame in pane.findChildren(QFrame) if frame.objectName() == "vocabCollocationRow"]
        self.assertEqual(len(rows), 1)
        self.assertFalse(any(frame.objectName() == "vocabCollocationCard" for frame in pane.findChildren(QFrame)))
        self.assertFalse(any("Oxford3000_Vocab" in text for text in texts))

        detail = WordDetail(self.context)
        self.addCleanup(detail.close)
        self.assertFalse(hasattr(detail, "dictionary_tabs"))
        dictionary_layout = detail.dictionary_sections.layout()
        self.assertLess(dictionary_layout.indexOf(detail.word_map), dictionary_layout.indexOf(detail.collocations))
        self.assertEqual(detail.graph_toggle.text(), "联想图谱")
        self.assertEqual(detail.collocation_toggle.text(), "搭配与例句")
        self.assertLessEqual(detail.graph_toggle.sizeHint().height(), 40)
        self.assertTrue(detail.graph_toggle.isChecked())
        detail.graph_toggle.click()
        self.assertTrue(detail.word_map.isHidden())
        self.assertFalse(detail.graph_toggle.isChecked())
        detail.graph_toggle.click()
        self.assertFalse(detail.word_map.isHidden())
        self.assertNotIn("释义", {label.text() for label in detail.findChildren(QLabel)})
        pronunciation_layout = detail.pronunciation_details.layout()
        self.assertEqual(
            pronunciation_layout.indexOf(detail.definition_card),
            pronunciation_layout.indexOf(detail.phonetic) + 1,
        )
        detail.collocation_toggle.click()
        self.assertTrue(detail.collocations.isHidden())
        self.assertIs(dictionary_layout.parentWidget(), detail.dictionary_sections)

    def test_graph_sense_selection_does_not_filter_collocations(self):
        detail = WordDetail(self.context)
        self.addCleanup(detail.close)
        with patch.object(detail.collocations, "set_word") as set_collocation_word:
            detail.show_request(WordDetailRequest(
                word="decision", sense_id="decision-sense",
                focused_collocation="make a decision",
            ))
            set_collocation_word.assert_called_with(
                "decision", focused_collocation="make a decision",
            )
            set_collocation_word.reset_mock()

            detail.word_map.sense_changed.emit()

            set_collocation_word.assert_not_called()

    def test_collocation_groups_limit_rows_and_keep_a_focused_phrase_visible(self):
        provider = Mock()
        provider.load.return_value = ProviderResult(tuple(
            CollocationItem(
                f"sample phrase {index:02d}", pattern="adj", source_id="oxford",
                source_title="测试搭配词典", source_order=index,
            )
            for index in range(15)
        ))
        provider.headwords.return_value = {"sample"}
        pane = CollocationPane(CollocationService(self.store, [provider]))
        self.addCleanup(pane.close)
        pane.show()

        pane.set_word("sample", focused_collocation="sample phrase 14")
        QApplication.processEvents()

        group, = pane.findChildren(CollocationGroup)
        self.assertEqual(len(group.rows), 11)
        self.assertIsNotNone(group.focused_row())
        self.assertEqual(group.more.text(), "显示其余 4 条")
        group.more.click()
        self.assertEqual(len(group.rows), 15)
        self.assertEqual(group.more.text(), "收起到前 10 条")
        group.more.click()
        self.assertEqual(len(group.rows), 11)
        group.toggle.click()
        self.assertTrue(group.body.isHidden())

    def test_personal_collocation_can_be_saved_edited_and_deleted_without_graph_index(self):
        with closing(self.store.connect()) as db, db:
            other_book = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES (?, ?)", ("另一本课本", "csv")
            ).lastrowid
            db.execute(
                "INSERT INTO entries(dictionary_id, word, phonetic, meaning) VALUES (?, 'WORD-0000', '', '')",
                (other_book,),
            )
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        pane = workspace.detail.collocations
        pane.service.providers = [
            PersonalCollocationProvider(self.store),
            WordNetCollocationProvider(WordNetGraph(Path(self.temporary_directory.name) / "missing.sqlite3")),
        ]
        workspace.show()
        with patch.object(workspace.detail, "_next_accent"):
            workspace._refresh_textbooks()
        self.assertEqual(pane.word, "word-0000")

        def save_dialog(text, translation=""):
            dialog = QApplication.activeModalWidget()
            fields = dialog.findChildren(QLineEdit)
            fields[0].setText(text)
            fields[1].setText(translation)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()

        QTimer.singleShot(0, lambda: save_dialog("  sample   phrase "))
        workspace.detail.add_collocation_button.click()
        saved, = self.store.personal_collocations(" WORD-0000 ")
        self.assertEqual(saved.text, "sample phrase")
        self.assertIn("1/1,205", workspace.collocation_coverage.text())
        self.assertIn("我的搭配", {label.text() for label in pane.findChildren(QLabel)})
        with self.assertRaises(ValueError):
            self.store.save_personal_collocation("word-0000", "Sample Phrase")

        with patch.object(workspace.detail, "_next_accent"):
            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(other_book))
        self.assertIn("1/1", workspace.collocation_coverage.text())
        self.assertIn("我的搭配", {label.text() for label in pane.findChildren(QLabel)})

        QTimer.singleShot(0, lambda: save_dialog("updated phrase", "更新"))
        next(button for button in pane.findChildren(QPushButton) if button.text() == "编辑").click()
        updated, = VocabularyStore(self.store.path).personal_collocations("word-0000")
        self.assertEqual((updated.text, updated.translation), ("updated phrase", "更新"))

        with patch("desktop_collocations.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            next(button for button in pane.findChildren(QPushButton) if button.text() == "删除").click()
        self.assertEqual(self.store.personal_collocations("word-0000"), [])
        self.assertTrue(workspace.collocation_coverage.isHidden())

    def test_lookup_button_opens_eudic_with_the_current_phrase(self):
        detail = WordDetail(self.context)
        self.addCleanup(detail.close)
        with patch("desktop_vocabulary.platform", "darwin"):
            detail.show_request(WordDetailRequest(word="carbon dioxide"))
            self.assertFalse(detail.dictionary_button.isHidden())
            self.assertIsNone(detail.dictionary_button.menu())
            process = Mock()
            with patch("desktop_vocabulary.QProcess", wraps=QProcess, return_value=process):
                detail.dictionary_button.click()
                process.start.assert_called_once_with(
                    "/usr/bin/open", ["-b", "eusoft.eudic.ip", "eudic://dict/carbon%20dioxide"],
                )
                process.finished.connect.call_args.args[0](1, QProcess.ExitStatus.NormalExit)
                self.assertIn("无法打开 EuDic 2", detail.status.text())
            detail.show_request(WordDetailRequest(word=""))
            self.assertTrue(detail.dictionary_button.isHidden())

    def test_double_click_copies_word_title_in_main_detail_and_popup(self):
        detail = WordDetail(self.context)
        popup = WordDetailDialog(self.context, detail)
        self.addCleanup(detail.close)
        self.addCleanup(popup.close)
        clipboard = QApplication.clipboard()
        original = clipboard.text()
        self.addCleanup(clipboard.setText, original)
        clipboard.setText("unchanged")
        QTest.mouseDClick(detail.heading, Qt.MouseButton.LeftButton)
        self.assertEqual(clipboard.text(), "unchanged")

        detail.show_request(WordDetailRequest(word="monsoon"))
        QTest.mouseDClick(detail.heading, Qt.MouseButton.LeftButton)
        self.assertEqual(clipboard.text(), "monsoon")
        popup.open_word("carbon dioxide", None, None, None)
        QTest.mouseDClick(popup.detail.heading, Qt.MouseButton.LeftButton)
        self.assertEqual(clipboard.text(), "carbon dioxide")

    def test_long_personal_collocation_wraps_without_clipping_actions(self):
        phrase = "A rigid education system may limit students' creativity and independent thinking."
        meaning = "僵化的教育体系可能限制学生的创造力和独立思考能力。"
        self.store.save_personal_collocation("rigid", phrase, meaning)
        popup = WordDetailDialog(self.context, None)
        self.addCleanup(popup.close)
        pane = popup.detail.collocations
        pane.service.providers = [
            PersonalCollocationProvider(self.store),
            WordNetCollocationProvider(WordNetGraph(Path(self.temporary_directory.name) / "missing.sqlite3")),
        ]
        popup.open_word("rigid", None, None, None)
        for width in (380, 660):
            with self.subTest(width=width):
                popup.resize(width, 420)
                QApplication.processEvents()
                row = pane.findChild(QFrame, "vocabCollocationRow")
                expression = row.findChild(QLabel, "vocabCollocationExpression")
                translation = row.findChild(QLabel, "vocabCollocationTranslation")
                self.assertEqual(popup.detail.horizontalScrollBar().maximum(), 0)
                self.assertEqual(expression.width(), translation.width())
                self.assertGreaterEqual(translation.y(), expression.geometry().bottom())
                self.assertGreater(expression.height(), expression.fontMetrics().height())
                self.assertLessEqual(translation.height(), 3 * translation.fontMetrics().height())
                for button in [popup.detail.add_collocation_button, *row.findChildren(QPushButton)]:
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())
                    right = button.mapTo(popup.detail.viewport(), button.rect().bottomRight()).x()
                    self.assertLess(right, popup.detail.viewport().width())

    def test_right_detail_can_shrink_with_a_long_word_title(self):
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        workspace.resize(900, 620)
        workspace.show()
        with patch("desktop_vocabulary.platform", "darwin"):
            workspace.detail.show_request(WordDetailRequest(word="electromagnetic radiation"))
        workspace.moveSplitter(workspace.width() - workspace.handleWidth() - 280, 1)
        QApplication.processEvents()
        detail = workspace.detail
        self.assertEqual(detail.width(), 280)
        self.assertGreater(detail.heading.height(), detail.heading.fontMetrics().height())
        self.assertEqual(detail.horizontalScrollBar().maximum(), 0)
        for button in (detail.dictionary_button, detail.add_collocation_button):
            right = button.mapTo(detail.viewport(), button.rect().topRight()).x()
            self.assertLess(right, detail.viewport().width())

    def test_external_lookup_requires_click_or_enter_and_remembers_mode(self):
        settings = QSettings(str(Path(self.temporary_directory.name) / "mode.ini"), QSettings.Format.IniFormat)
        with closing(self.store.connect()) as db, db:
            chapter_book = db.execute(
                "INSERT INTO dictionaries(name, kind) VALUES (?, ?)", ("分章课本", "csv")
            ).lastrowid
            db.execute(
                """INSERT INTO entries(dictionary_id, word, phonetic, meaning, chapter)
                   VALUES (?, 'carbon dioxide', '', '', '第一章')""", (chapter_book,),
            )
        with (
            patch("desktop_vocabulary.platform", "darwin"),
            patch("desktop_vocabulary.open_eudic") as lookup,
            patch.object(WordDetail, "_next_accent"),
        ):
            workspace = VocabularyWorkspace(VocabularyContext(self.store, settings))
            self.addCleanup(workspace.close)
            workspace.resize(380, 620)
            workspace.show()
            workspace.external_lookup.click()
            workspace._refresh_textbooks(self.dictionary_id)
            self.assertTrue(workspace.detail.isHidden())
            QTest.keyClick(workspace.words, Qt.Key.Key_Down)
            lookup.assert_not_called()
            current = workspace.words.currentItem()
            QTest.keyClick(workspace.words, Qt.Key.Key_Return)
            self.assertEqual(lookup.call_args.args[0], current.text())
            lookup.reset_mock()
            QTest.mouseClick(
                workspace.words.viewport(), Qt.MouseButton.LeftButton,
                pos=workspace.words.visualItemRect(current).center(),
            )
            self.assertEqual(lookup.call_args.args[0], current.text())
            lookup.reset_mock()
            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(chapter_book))
            chapter = workspace.chapter_tree.topLevelItem(0)
            chapter.setExpanded(True)
            workspace.chapter_tree.setCurrentItem(chapter.child(0))
            lookup.assert_not_called()
            QTest.keyClick(workspace.chapter_tree, Qt.Key.Key_Return)
            self.assertEqual(lookup.call_args.args[0], "carbon dioxide")
            reopened = VocabularyWorkspace(VocabularyContext(self.store, settings))
            self.addCleanup(reopened.close)
            self.assertTrue(reopened.uses_external_lookup())
            workspace.external_lookup.click()
            self.assertFalse(workspace.detail.isHidden())
            self.assertEqual(workspace.detail.heading.text(), "carbon dioxide")

    def test_system_translation_only_fills_missing_chinese_and_reuses_local_results(self):
        self.store.save_personal_collocation("rigid", "rigid plastic", "硬质塑料", source="我的记录来源")
        self.store.save_personal_collocation("rigid", "a rigid structure")
        self.store.save_personal_collocation("structure", "a rigid structure")
        path = Path(self.temporary_directory.name) / "missing.sqlite3"
        detail = WordDetail(self.context)
        self.addCleanup(detail.close)
        translator = CollocationTranslation(self.store, detail)
        service = CollocationService(self.store, [
            PersonalCollocationProvider(self.store), WordNetCollocationProvider(WordNetGraph(path)),
        ])
        pane = CollocationPane(service, translator=translator)
        self.addCleanup(pane.close)
        with (
            patch("desktop_collocations.mac_translation_supported", return_value=True),
            patch.object(translator.engine, "start") as start,
        ):
            pane.show()
            pane.set_word("rigid")
            self.assertFalse(pane.translation_button.isHidden())
            texts = {label.text() for label in pane.findChildren(QLabel)}
            self.assertFalse(any("我的记录来源" in text for text in texts))
            pane.translation_button.click()
            start.assert_called_once_with({
                "sourceLanguage": "en", "sample": "a rigid structure",
                "segments": [{"index": 0, "text": "a rigid structure"}],
            })
            self.assertFalse(pane.translation_button.isEnabled())
            pane.set_word("structure")
            translator.engine.batch_ready.emit({"0": "刚性结构", "7": "忽略"})
            translator.engine.finished.emit("")
            self.assertTrue(pane.translation_button.isHidden())
            self.assertIn("刚性结构", {label.text() for label in pane.findChildren(QLabel)})
            self.assertEqual(self.store.collocation_translations(["a rigid structure"]), {
                "a rigid structure": "刚性结构",
            })
            pane.set_word("rigid")
            texts = {label.text() for label in pane.findChildren(QLabel)}
            self.assertTrue({"硬质塑料", "刚性结构"} <= texts)
            self.assertFalse(any("系统翻译" in text for text in texts))


if __name__ == "__main__":
    unittest.main()
