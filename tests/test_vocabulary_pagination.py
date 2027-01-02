import os
import csv
import ctypes
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QProcess, QSettings, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialogButtonBox, QLabel, QScrollArea, QStyle, QStyleOptionViewItem, QVBoxLayout, QWidget,
)
from PySide6.QtTest import QTest

from desktop_dictionary import DictionaryLookupWorkspace
from desktop_vocabulary import (
    FAVORITES_SOURCE, ExtensionDisplayDialog, VocabularyWorkspace, WordDetail, WordDetailDialog,
)
from dictionary_article import (
    DictionaryArticle, _NSPoint, _appkit_runtime, _transparent_article_view_class,
    article_document,
)
from dictionary_library import DictionaryLibrary, convert_ecdict_csv
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import VocabularyStore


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

    def test_favorite_source_migration_keeps_the_first_collection(self):
        legacy = VocabularyStore(self.store.path.with_name("legacy.sqlite3"))
        with closing(sqlite3.connect(legacy.path)) as db, db:
            db.execute("""
                CREATE TABLE favorite_words (
                    word_key TEXT PRIMARY KEY, word TEXT NOT NULL, created_at TEXT NOT NULL
                ) WITHOUT ROWID
            """)
            db.execute("INSERT INTO favorite_words VALUES (?, ?, ?)", ("old", "Old", "2025-01-01"))

        first = {"kind": "transcript", "title": "第一期", "timestamp_ms": 0, "sentence": "A first encounter."}
        second = {"kind": "epub", "title": "第二个来源"}
        legacy.set_favorite("Old", True, source=first)
        self.assertTrue(legacy.is_favorite("old"))
        self.assertIsNone(legacy.favorite_source("old"))
        legacy.set_favorite("New", True, source=first)
        legacy.set_favorite("new", True, source=second)
        self.assertEqual(legacy.favorite_source("NEW"), first)
        self.assertEqual(legacy.favorite_count(), 2)

    def test_dictionary_article_is_fully_expanded_without_nested_scrolling(self):
        source_style = b".nameBox { display:flex; transform:rotate(30deg) }"
        document = article_document(
            '<link rel="stylesheet" href="eures://source.css">'
            '<div class="sameRoot"><div class="nameBox">'
            '<img class="expandIcon" src="eures://open.png"><p class="name">derived</p>'
            '</div><div class="derivativeSent">example</div></div>'
            '<div class="treePart"><img class="treeIcon" src="eures://open.png"></div>',
            {"source.css": source_style, "open.png": b"not needed"},
        )
        self.assertIn("display:flex", document)
        self.assertIn("transform:rotate", document)
        self.assertIn("overflow:hidden!important", document)
        self.assertIn("classList.add", document)
        self.assertIn("new ResizeObserver(reportHeight)", document)
        self.assertIn('<img class="expandIcon"', document)
        self.assertNotIn(".etymologyTree .etymology_6", document)
        self.assertNotIn(".rootAffixLi {", document)

        with patch("dictionary_article.QWebView") as web_view:
            web = web_view.return_value
            book = Mock(assets=Mock(return_value={}))
            article = DictionaryArticle(book)
            self.addCleanup(article.close)
            article.set_content("<p>content</p>")
            self.assertTrue(article.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            self.assertTrue(article.container.testAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            ))
            web.setFlag.assert_called_once_with(Qt.WindowType.WindowTransparentForInput, True)
            web.loadHtml.assert_called_once()
            article._resize_article("240")
            self.assertEqual(article.height(), 240)
            article.container.move(0, 75)
            article._sync_web_clip_offset()
            script, callback = web.runJavaScript.call_args.args
            self.assertEqual(
                script,
                "document.body.style.transformOrigin = 'top left'; "
                "document.body.style.transform = 'translateY(-75px)'",
            )
            self.assertTrue(callable(callback))

    def test_native_dictionary_body_leaves_appkit_hit_testing_to_qt(self):
        if self.app.platformName() != "cocoa" or os.environ.get("QT_WEBVIEW_PLUGIN") != "native":
            self.skipTest("Requires macOS with the native Qt WebView backend")

        scroll = QScrollArea()
        self.addCleanup(scroll.close)
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        article = DictionaryArticle(Mock(assets=Mock(return_value={})))
        layout.addWidget(article)
        layout.addStretch()
        scroll.setWidget(content)
        scroll.resize(400, 280)
        scroll.show()
        article.set_content("<p>Dictionary body</p>")
        self.app.processEvents()

        objc = _appkit_runtime()
        pointer = ctypes.c_void_p
        message = ("objc_msgSend", objc)
        send = ctypes.CFUNCTYPE(pointer, pointer, pointer)(message)
        convert = ctypes.CFUNCTYPE(_NSPoint, pointer, pointer, _NSPoint, pointer)(message)
        hit_test = ctypes.CFUNCTYPE(pointer, pointer, pointer, _NSPoint)(message)
        is_descendant = ctypes.CFUNCTYPE(ctypes.c_bool, pointer, pointer, pointer)(message)
        root = int(scroll.winId())
        position = article.mapTo(scroll, QPoint(10, 10))
        superview = send(root, objc.sel_registerName(b"superview"))
        point = convert(root, objc.sel_registerName(b"convertPoint:toView:"),
                        _NSPoint(position.x(), position.y()), superview)
        hit = hit_test(root, objc.sel_registerName(b"hitTest:"), point)
        web_view = int(article.web.winId())
        self.assertTrue(hit)
        self.assertTrue(web_view)
        self.assertNotEqual(hit, web_view)
        self.assertFalse(is_descendant(hit, objc.sel_registerName(b"isDescendantOf:"), web_view))

        article.set_content("".join(f"<p>Dictionary row {row}</p>" for row in range(80)))
        QTest.qWait(100)
        article.setFixedHeight(1600)
        self.app.processEvents()
        article.container.geometry_changed.disconnect(article._queue_web_clip_sync)
        article.layout().removeWidget(article.container)
        article.container.setGeometry(0, 300, article.container.width(), 600)
        article.container._sync_geometry()
        article._sync_web_clip_offset()
        QTest.qWait(80)
        result = []
        article.web.runJavaScript(
            "JSON.stringify({y:window.scrollY,h:window.innerHeight,d:document.documentElement.scrollHeight,"
            "bodyTop:document.body.getBoundingClientRect().top})",
            result.append,
        )
        for _ in range(10):
            if result:
                break
            QTest.qWait(20)
        self.assertTrue(result)
        state = json.loads(result[-1])
        self.assertEqual(float(state["y"]), 0, msg=state)
        self.assertAlmostEqual(float(state["bodyTop"]), -292, delta=1, msg=state)

    def test_native_dictionary_host_overrides_contextual_hit_testing_when_available(self):
        if self.app.platformName() != "cocoa":
            self.skipTest("Requires AppKit")

        objc = _appkit_runtime()
        pointer = ctypes.c_void_p
        objc.method_getImplementation.restype = pointer
        objc.method_getImplementation.argtypes = [pointer]
        selector = objc.sel_registerName(b"hitTestForContext:")
        base = objc.objc_getClass(b"NSView")
        base_method = objc.class_getInstanceMethod(base, selector)
        if not base_method:
            self.skipTest("This macOS version does not use contextual hit testing")

        subclass_method = objc.class_getInstanceMethod(
            _transparent_article_view_class(), selector,
        )
        self.assertTrue(subclass_method)
        self.assertNotEqual(
            objc.method_getImplementation(base_method),
            objc.method_getImplementation(subclass_method),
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

    def test_ielts_textbook_is_default_and_uses_primary_dictionary_detail(self):
        source = Path(self.temporary_directory.name) / "ecdict.csv"
        fields = (
            "word", "phonetic", "definition", "translation", "pos", "collins", "oxford",
            "tag", "bnc", "frq", "exchange", "detail", "audio",
        )
        with source.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for word, translation in (("atmosphere", "大气"), ("structure", "结构")):
                writer.writerow({field: "" for field in fields} | {
                    "word": word, "translation": translation,
                })
        target = Path(self.temporary_directory.name) / "ecdict-basic.sqlite"
        convert_ecdict_csv(source, target)
        context = VocabularyContext(self.store, primary_library=DictionaryLibrary(target))
        workspace = VocabularyWorkspace(context)
        self.addCleanup(workspace.close)
        workspace.detail._next_accent = Mock()

        workspace.ensure_loaded()

        self.assertEqual(workspace.textbooks.currentData(), "ielts-zhenjing")
        first = workspace.chapter_tree.topLevelItem(0).child(0)
        workspace.chapter_tree.setCurrentItem(first)
        self.assertEqual(workspace.detail.current_request, WordDetailRequest(
            word="atmosphere", autoplay=True,
            favorite_source={"kind": "textbook", "title": "雅思词汇真经", "chapter": "Chapter 1 自然地理"},
        ))
        self.assertIn("ECDICT 基础版", workspace.detail.meaning.text())
        self.assertIn("大气", workspace.detail.meaning.text())

    def test_store_returns_previous_page_in_display_order(self):
        words = self.store.words_before(self.dictionary_id, "", "word-0610", 3)
        self.assertEqual(words, ["word-0607", "word-0608", "word-0609"])

    def test_favorites_are_normalized_persistent_and_pageable(self):
        self.assertFalse(self.store.is_favorite("Structure"))

        self.store.set_favorite("  Structure  ", True)
        self.store.set_favorite("structure", True)
        self.store.set_favorite("atmosphere", True)

        self.assertTrue(self.store.is_favorite("STRUCTURE"))
        self.assertEqual(self.store.favorite_count(), 2)
        self.assertEqual(self.store.favorite_words("", "", 10), ["atmosphere", "Structure"])
        self.assertEqual(self.store.favorite_words("str", "", 10), ["Structure"])
        self.store.set_favorite("structure", False)
        self.assertFalse(self.store.is_favorite("Structure"))

    def test_word_detail_toggles_favorite(self):
        detail = WordDetail(self.context)
        self.addCleanup(detail.close)
        detail.show_request(WordDetailRequest(word="structure"))

        self.assertEqual(detail.favorite_button.text(), "☆ 加入生词本")
        detail.favorite_button.click()
        self.assertTrue(self.store.is_favorite("structure"))
        self.assertEqual(detail.favorite_button.text(), "★ 已加入")
        detail.favorite_button.click()
        self.assertFalse(self.store.is_favorite("structure"))

    def test_favorites_collection_refreshes_when_detail_changes(self):
        self.store.set_favorite("structure", True)
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        workspace.ensure_loaded()

        favorites = workspace.textbooks.findData(FAVORITES_SOURCE)
        self.assertGreaterEqual(favorites, 0)
        workspace.textbooks.setCurrentIndex(favorites)
        self.assertEqual(workspace.words.count(), 1)
        self.assertEqual(workspace.words.item(0).text(), "structure")

        workspace.detail.favorite_button.click()

        self.assertEqual(workspace.words.count(), 0)
        self.assertEqual(workspace.textbooks.currentText(), "生词本（0 词）")

    def test_lookup_favorite_refreshes_study_list_without_autoplay(self):
        self.store.set_favorite("structure", True)
        workspace = VocabularyWorkspace(self.context)
        lookup = DictionaryLookupWorkspace(self.context)
        self.addCleanup(workspace.close)
        self.addCleanup(lookup.close)
        workspace.register_detail(lookup.detail)
        workspace.detail._next_accent = Mock()
        workspace._refresh_textbooks(FAVORITES_SOURCE)
        self.assertEqual(workspace.detail.current_word, "structure")
        workspace.detail._next_accent.assert_called_once()
        workspace.detail._next_accent.reset_mock()

        lookup.detail.show_request(WordDetailRequest(word="atmosphere"))
        lookup.detail.favorite_button.click()

        self.assertEqual(workspace.textbooks.currentText(), "生词本（2 词）")
        self.assertEqual(workspace.words.item(0).text(), "atmosphere")
        self.assertEqual(workspace.words.currentItem().text(), "structure")
        self.assertEqual(workspace.detail.current_word, "structure")
        workspace.detail._next_accent.assert_not_called()

        workspace.words.setCurrentRow(0)

        self.assertEqual(workspace.detail.current_word, "atmosphere")
        workspace.detail._next_accent.assert_called_once()
        workspace.detail._next_accent.reset_mock()

        lookup.detail.favorite_button.click()

        self.assertEqual(workspace.words.currentItem().text(), "structure")
        self.assertEqual(workspace.detail.current_word, "structure")
        workspace.detail._next_accent.assert_not_called()

    def test_lemma_opens_separate_dialog_from_study_and_dictionary(self):
        self.store.set_favorite("went", True)
        workspace = VocabularyWorkspace(self.context)
        lookup = DictionaryLookupWorkspace(self.context)
        self.addCleanup(workspace.close)
        self.addCleanup(lookup.close)
        workspace.register_detail(lookup.detail)

        with patch.object(WordDetail, "play_pronunciations", autospec=True) as play:
            workspace._refresh_textbooks(FAVORITES_SOURCE)
            lookup.ensure_loaded()
            lookup.results.setCurrentRow(0)
            play.reset_mock()

            for detail, words in ((workspace.detail, workspace.words), (lookup.detail, lookup.results)):
                with self.subTest(detail=detail):
                    self.assertEqual(detail.current_word, "went")
                    detail.body._receive_action(detail.body.token + '[1,"lemma","go"]')

                    dialog = workspace.word_dialog
                    self.addCleanup(dialog.close)
                    self.assertTrue(dialog.isVisible())
                    self.assertEqual(dialog.detail.current_word, "go")
                    self.assertEqual(dialog.detail.favorite_button.text(), "★ 已加入")
                    self.assertEqual(self.store.favorite_count(), 2)
                    self.assertEqual(workspace.textbooks.currentText(), "生词本（2 词）")
                    play.assert_called_once_with(dialog.detail)
                    play.reset_mock()
                    self.assertTrue(dialog.detail.back_button.isHidden())
                    self.assertEqual(detail.current_word, "went")
                    self.assertEqual(words.currentItem().text(), "went")
                    dialog.close()

    def test_extension_display_preferences_apply_to_both_views_and_persist(self):
        root = Path(self.temporary_directory.name)
        directory = root / "vocabulary.sqlite3.dictionaries"
        directory.mkdir()
        books = {}
        for name in ("a.sqlite", "b.sqlite"):
            path = directory / name
            path.touch()
            books[path] = Mock(path=path, title=name, lookup=Mock(return_value="<p>释义</p>"),
                               assets=Mock(return_value={}))

        def assert_display(detail):
            order = [key for key in detail.extension_order if key != "wordmap"]
            self.assertEqual(order, ["b.sqlite", "a.sqlite"])
            self.assertIn("a.sqlite", detail.hidden_extensions)
            with patch.object(detail.body, "show_content") as render:
                detail.show_request(WordDetailRequest(word="word-0001"))
            _, sections = render.call_args.args
            self.assertEqual([section[0] for section in sections if section[0] != "wordmap"], ["b.sqlite"])

        settings_path = str(root / "settings.ini")
        with (
            patch("desktop_vocabulary.EtymologyDictionary", side_effect=books.__getitem__),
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

    def test_auto_play_repeats_retargets_and_crosses_page_boundary(self):
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        with patch.object(WordDetail, "show_request"), patch.object(workspace.detail, "_speak") as speak:
            workspace.BATCH_SIZE = 3
            workspace.MAX_LOADED_WORDS = 4
            workspace._refresh_textbooks(self.dictionary_id)
            workspace.words.setCurrentRow(1)
            workspace.auto_button.click()
            speak.assert_called_once_with("英音")
            workspace.detail.accent_finished.emit(True)
            self.assertTrue(workspace.auto_timer.isActive())

            QTest.keyClick(workspace.words, Qt.Key.Key_Down)
            self.assertEqual(workspace.words.currentItem().text(), "word-0002")
            self.assertFalse(workspace.auto_timer.isActive())
            self.assertEqual(workspace.completed_repeats, 0)
            for accent in ("英音", "美音"):
                self.assertEqual(speak.call_args.args, (accent,))
                workspace.detail.accent_finished.emit(True)
                workspace.auto_timer.timeout.emit()
            self.assertEqual(workspace.words.currentItem().text(), "word-0003")
            self.assertEqual(speak.call_args.args, ("英音",))
            workspace.auto_button.click()
            self.assertFalse(workspace.auto_timer.isActive())
            workspace.detail.accent_finished.emit(True)
            self.assertFalse(workspace.auto_timer.isActive())

    def test_auto_play_filtered_chapters_from_first_match_to_end(self):
        textbook = Path(self.temporary_directory.name) / "chapters.csv"
        textbook.write_text("word,meaning,chapter\nant,蚂蚁,A\nbee,蜂,A\nape,猿,B\n")
        textbook_id = self.store.import_file(textbook)
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        with patch.object(WordDetail, "show_request"), patch.object(workspace.detail, "_speak"):
            workspace._refresh_textbooks(textbook_id)
            workspace.search.setText("a")
            workspace._reset_words()
            workspace.repeat_count.setValue(1)
            workspace.auto_button.click()
            for word in ("ant", "ape"):
                self.assertEqual(workspace.chapter_tree.currentItem().text(0), word)
                workspace.detail.accent_finished.emit(True)
                workspace.auto_timer.timeout.emit()
            self.assertFalse(workspace.auto_button.isChecked())
            self.assertEqual(workspace.chapter_tree.currentItem().text(0), "ape")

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

    def test_mastery_checkbox_shares_state_between_word_lists_and_chapters(self):
        textbook = Path(self.temporary_directory.name) / "掌握状态.csv"
        textbook.write_text(
            "word,meaning,chapter\nword-0001,释义,第一章\nWORD-0001,释义,第二章\n",
            encoding="utf-8",
        )
        textbook_id = self.store.import_file(textbook)

        def click_checkbox(view, index):
            option = QStyleOptionViewItem()
            view.initViewItemOption(option)
            view.itemDelegateForIndex(index).initStyleOption(option, index)
            option.rect = view.visualRect(index)
            indicator = view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, view)
            self.assertFalse(indicator.isEmpty())
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=indicator.center())

        with patch.object(WordDetail, "show_request"):
            workspace = VocabularyWorkspace(self.context)
            self.addCleanup(workspace.close)
            workspace.resize(960, 600)
            workspace.show()
            workspace._refresh_textbooks(self.dictionary_id)
            self.app.processEvents()
            words = workspace.words
            item = words.item(1)
            self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)
            click_checkbox(words, words.indexFromItem(item))
            self.assertEqual(item.checkState(), Qt.CheckState.Checked)
            self.assertEqual(words.currentRow(), 0)
            reopened_store = VocabularyStore(self.store.path)
            self.assertEqual(reopened_store.mastered_word_keys(), {"word-0001"})

            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(textbook_id))
            tree = workspace.chapter_tree
            tree.expandAll()
            first = tree.topLevelItem(0).child(0)
            second = tree.topLevelItem(1).child(0)
            self.assertEqual(first.checkState(0), Qt.CheckState.Checked)
            self.assertEqual(second.checkState(0), Qt.CheckState.Checked)
            click_checkbox(tree, tree.indexFromItem(first))
            self.assertEqual(first.checkState(0), Qt.CheckState.Unchecked)
            self.assertEqual(second.checkState(0), Qt.CheckState.Unchecked)
            self.assertEqual(reopened_store.mastered_word_keys(), set())

            workspace.textbooks.setCurrentIndex(workspace.textbooks.findData(self.dictionary_id))
            self.assertEqual(words.item(1).checkState(), Qt.CheckState.Unchecked)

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

    def test_inline_word_map_precedes_dictionary_and_opens_related_word(self):
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        detail = workspace.detail
        graph = Mock()
        graph.senses.return_value = [("original", "n", "义项"), ("alternate", "v", "另一义项")]
        graph.relations.return_value = {"synonym": [("related", "target", "关联词")]}
        graph.target_word.return_value = "related"
        workspace._set_wordmap(graph)
        detail.add_extension(Mock(path=Path("roots.sqlite"), title="词根词缀",
                                  assets=Mock(return_value={}), lookup=Mock(return_value="<p>词根</p>")))

        with patch.object(detail.body, "show_content") as render:
            detail.show_request(WordDetailRequest(word="word-0001"))
        _, sections = render.call_args.args
        self.assertEqual([section[0] for section in sections], ["wordmap", "roots.sqlite"])
        self.assertIn('data-value="target"', sections[0][3])

        detail._body_action("sense", "1")
        graph.relations.assert_called_with("alternate")
        with patch.object(WordDetail, "play_pronunciations", autospec=True) as play:
            detail.body._receive_action(detail.body.token + '[1,"related","target"]')
        self.addCleanup(workspace.word_dialog.close)
        self.assertTrue(workspace.word_dialog.isVisible())
        self.assertEqual(workspace.word_dialog.detail.current_word, "related")
        play.assert_called_once_with(workspace.word_dialog.detail)
        detail._body_action("toggle", ["wordmap", False])
        self.assertIn("wordmap", detail.collapsed_sections)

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

    def test_empty_detail_title_stays_on_one_line_after_clearing_selection(self):
        detail = WordDetail(self.context)
        self.addCleanup(detail.close)
        detail.resize(480, 360)
        detail.show()

        for word in ("", "monsoon", ""):
            detail.show_request(WordDetailRequest(word=word))
            QApplication.processEvents()
            self.assertEqual(detail.favorite_button.isVisible(), bool(word))
            if word:
                title_gap = detail.favorite_button.x() - detail.heading.geometry().right() - 1
                self.assertEqual(title_gap, detail.detail_layout.itemAt(0).layout().spacing())
            else:
                self.assertEqual(detail.heading.text(), "背单词")
                self.assertGreaterEqual(
                    detail.heading.width(), detail.heading.fontMetrics().horizontalAdvance(detail.heading.text())
                )

    def test_word_title_uses_available_width_before_wrapping(self):
        workspace = VocabularyWorkspace(self.context)
        self.addCleanup(workspace.close)
        workspace.resize(1100, 620)
        workspace.show()
        with patch("desktop_vocabulary.platform", "darwin"):
            workspace.detail.show_request(WordDetailRequest(word="electromagnetic radiation"))
        detail = workspace.detail
        QApplication.processEvents()
        self.assertEqual(detail.heading.height(), detail.heading.heightForWidth(detail.width()))

        workspace.moveSplitter(workspace.width() - workspace.handleWidth() - 280, 1)
        QApplication.processEvents()
        self.assertEqual(detail.width(), 280)
        self.assertGreater(detail.heading.height(), detail.heading.fontMetrics().height())
        right = detail.dictionary_button.mapTo(
            detail, detail.dictionary_button.rect().topRight()
        ).x()
        self.assertLess(right, detail.width())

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

if __name__ == "__main__":
    unittest.main()
