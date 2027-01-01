import base64
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QSettings, Qt
from PySide6.QtGui import QContextMenuEvent, QImage, QTextCharFormat, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from desktop_epub import EPUBError, read_epub
from desktop_notes import NotesPreview, NotesWorkspace, _render_markdown
from desktop_vocabulary import VocabularyWorkspace, WordDetailDialog
from epub_excerpt_store import EPUBExcerptStore
from mac_translation import TranslationCache
from vocabulary_context import VocabularyContext
from vocabulary_store import VocabularyStore


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def write_epub(path: Path, *, repeated_excerpt: bool = False, cover: bytes = PNG) -> None:
    entries = {
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": """
            <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
              <rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles>
            </container>
        """,
        "OPS/book.opf": """
            <package xmlns="http://www.idpf.org/2007/opf" version="3.0">
              <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
                <dc:title>Continuous Reader</dc:title><dc:language>en</dc:language>
              </metadata>
              <manifest>
                <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
                <item id="one" href="text/one.xhtml" media-type="application/xhtml+xml"/>
                <item id="two" href="text/two.xhtml" media-type="application/xhtml+xml"/>
                <item id="cover" href="images/cover.png" media-type="image/png"/>
              </manifest>
              <spine><itemref idref="one"/><itemref idref="two"/></spine>
            </package>
        """,
        "OPS/nav.xhtml": """
            <html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
              <body><nav epub:type="toc"><ol>
                <li><a href="text/one.xhtml#opening">Opening</a></li>
                <li><a href="text/two.xhtml">Second chapter</a></li>
                <li><a href="text/two.xhtml#closing">Ending</a></li>
              </ol></nav></body>
            </html>
        """,
        "OPS/text/one.xhtml": """
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <h1 id="opening">Chapter One</h1><p>Hello <em>reader</em>.</p>
              <p><img src="../images/cover.png" alt="Cover"/></p><script>do not render</script>
            </body></html>
        """,
        "OPS/text/two.xhtml": """
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <div id="second-chapter"><h1 id="second-title">Chapter Two</h1><p id="closing">The end.</p></div>
            </body></html>
        """,
        "OPS/images/cover.png": cover,
    }
    if repeated_excerpt:
        entries["OPS/text/two.xhtml"] = entries["OPS/text/two.xhtml"].replace(
            '<p id="closing">', "<p>Read on.</p>" * 80 + "<p>Hello reader.</p>" + '<p id="closing">'
        )
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in entries.items():
            archive.writestr(name, value.encode() if isinstance(value, str) else value)


class DesktopEPUBTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_epub_reading_uses_original_blocks_in_chapter_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.epub"
            write_epub(path)
            book = read_epub(path)
            preview = NotesPreview(path.parent)
            expected = ["Chapter One", "Hello reader.", "Chapter Two", "The end."]
            for show_translations in (True, False):
                preview.set_epub(book, {"1": "读者你好。"}, show_translations=show_translations)
                blocks = preview.reading_blocks()
                self.assertEqual([text for _, text in blocks], expected)
                preview.show_reading_block(blocks[1][0], reveal=False)
                highlight, = preview.extraSelections()
                self.assertEqual(highlight.cursor.selectedText().strip(), "Hello reader.")

    def test_markdown_reading_uses_rendered_prose_and_resets_on_document_change(self):
        preview = NotesPreview(Path.cwd())
        preview.set_markdown(
            "---\ntitle: Metadata\n---\n# Heading\n\nRead **this**.\n\n"
            "```python\nprint(12)\n```\n\n| Word |\n| --- |\n| Cell |\n\n> Quoted.",
            Path("note.md"),
        )
        self.assertEqual([text for _, text in preview.reading_blocks()], ["Heading", "Read this.", "Quoted."])
        preview.set_message("请选择笔记")
        self.assertEqual(preview.reading_blocks(), [])

    def test_play_from_selection_starts_at_the_selected_text_and_continues(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_epub(root / "a.epub")
            (root / "b.md").write_text("前缀 😺 Before target follows.\n\nNext paragraph.", encoding="utf-8")
            workspace = NotesWorkspace(root, excerpt_store=EPUBExcerptStore(root / "excerpts.sqlite3"))
            self.addCleanup(workspace.close)
            workspace._reading_settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)

            with (
                patch("desktop_notes.sys.platform", "darwin"),
                patch.object(workspace.natural_narration, "prepare", return_value=""),
                patch.object(workspace.natural_narration, "play", return_value="") as play,
            ):
                workspace.show()
                workspace.refresh()
                workspace.reading_voice.setCurrentIndex(1)
                self.assertEqual(
                    [workspace.reading_rate.itemText(index) for index in range(workspace.reading_rate.count())],
                    ["0.75×", "1×", "1.25×", "1.5×"],
                )
                for row, selected, suffix, next_paragraph in (
                    (0, "reader", "reader.", "Chapter Two"),
                    (1, "target", "target follows.", "Next paragraph."),
                ):
                    with self.subTest(selected=selected):
                        workspace.list.setCurrentRow(row)
                        preview = workspace.preview
                        preview.setTextCursor(preview.document().find(selected))
                        event = QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(), QPoint())
                        preview.contextMenuEvent(event)
                        menu = QApplication.activePopupWidget()
                        self.assertIsInstance(menu, QMenu)
                        action = next(action for action in menu.actions() if action.text() == "从此处播放")
                        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())

                        texts, start, _ = play.call_args.args
                        self.assertEqual(texts[start:start + 2], [suffix, next_paragraph])
                        workspace._natural_paragraph_started(start)
                        highlight, = preview.extraSelections()
                        self.assertEqual(highlight.cursor.selectedText().strip(), suffix)

    def test_epub_word_source_identifies_the_open_book_and_chapter(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.epub"
            write_epub(path)
            workspace = NotesWorkspace(path.parent)
            self.addCleanup(workspace.close)
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            cursor = workspace.preview.document().find("reader", options=QTextDocument.FindFlag.FindCaseSensitively)
            workspace.preview.setTextCursor(cursor)
            self.assertEqual(workspace.lookup_source("reader"), {
                "kind": "epub", "title": "Continuous Reader", "path": str(path.resolve()),
                "chapter": "Chapter One", "sentence": "Hello reader.",
            })

    def test_book_excerpt_returns_to_the_saved_occurrence_after_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_epub(root / "a.epub", repeated_excerpt=True)
            write_epub(root / "b.epub")
            store_path = root / "state" / "excerpts.sqlite3"
            workspace = NotesWorkspace(root, excerpt_store=EPUBExcerptStore(store_path))
            self.addCleanup(workspace.close)
            workspace.resize(960, 520)
            workspace.show()
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            workspace._book_translations = {"1": "Hello reader.（译文）"}
            workspace._render_current_book()
            matches = workspace.preview.find_matches("Hello reader.")
            self.assertEqual(len(matches), 3)
            workspace.preview.setTextCursor(matches[1])
            self.assertIsNone(workspace.preview.selected_excerpt())
            workspace.preview.setTextCursor(matches[2])

            event = QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(), QPoint())
            for _ in range(2):
                workspace.preview.setTextCursor(matches[2])
                workspace.preview.contextMenuEvent(event)
                menu = QApplication.activePopupWidget()
                self.assertIsInstance(menu, QMenu)
                save = next(action for action in menu.actions() if action.text() == "收藏所选文字")
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(save).center())
            self.assertFalse(workspace.excerpts_button.isChecked())
            self.assertTrue(workspace.excerpts_panel.isHidden())
            workspace.excerpts_button.click()
            self.assertEqual(workspace.excerpts_list.count(), 1)
            item = workspace.excerpts_list.item(0)
            self.assertEqual(item.text(), "Hello reader.")
            self.assertIn("Chapter Two", item.toolTip())
            mark, = workspace.preview.extraSelections()
            self.assertEqual(mark.format.underlineStyle(), QTextCharFormat.UnderlineStyle.DashUnderline)
            self.assertEqual(mark.cursor.selectionStart(), matches[2].selectionStart())
            workspace.preview.setTextCursor(matches[0])
            workspace.preview.excerpt_requested.emit(workspace.preview.selected_excerpt())
            self.assertTrue(workspace.excerpts_panel.isVisible())
            self.assertEqual(workspace.excerpts_list.count(), 2)
            self.app.processEvents()
            first = workspace.excerpts_list.visualItemRect(workspace.excerpts_list.item(0))
            second = workspace.excerpts_list.visualItemRect(workspace.excerpts_list.item(1))
            self.assertGreaterEqual(second.top() - first.bottom(), 8)
            workspace.excerpts_list.setCurrentRow(0)
            workspace.remove_excerpt.click()
            workspace.list.setCurrentRow(1)
            workspace.excerpts_button.click()
            self.assertEqual(workspace.excerpts_list.count(), 0)
            self.assertEqual(workspace.preview.extraSelections(), [])
            workspace.close()

            reopened = NotesWorkspace(root, excerpt_store=EPUBExcerptStore(store_path))
            self.addCleanup(reopened.close)
            reopened.resize(960, 520)
            reopened.show()
            reopened.refresh()
            reopened.list.setCurrentRow(0)
            matches = reopened.preview.find_matches("Hello reader.")
            mark, = reopened.preview.extraSelections()
            self.assertEqual(mark.cursor.selectionStart(), matches[1].selectionStart())
            self.assertEqual(mark.format.underlineStyle(), QTextCharFormat.UnderlineStyle.DashUnderline)
            reopened._book_translations = {"1": "Hello reader.（译文）"}
            reopened._render_current_book()
            matches = reopened.preview.find_matches("Hello reader.")
            mark, = reopened.preview.extraSelections()
            self.assertEqual(mark.cursor.selectionStart(), matches[2].selectionStart())
            reopened.excerpts_button.click()
            item = reopened.excerpts_list.item(0)
            self.assertIsNotNone(item)
            self.app.processEvents()
            QTest.mouseClick(
                reopened.excerpts_list.viewport(), Qt.MouseButton.LeftButton,
                pos=reopened.excerpts_list.visualItemRect(item).center(),
            )
            mark, highlight = reopened.preview.extraSelections()
            self.assertEqual(mark.format.underlineStyle(), QTextCharFormat.UnderlineStyle.DashUnderline)
            self.assertEqual(highlight.cursor.selectionStart(), matches[2].selectionStart())
            self.assertNotEqual(highlight.format.background(), mark.format.background())
            self.assertGreater(reopened.preview.verticalScrollBar().value(), 0)

            reopened.remove_excerpt.click()
            self.assertEqual(reopened.excerpts_list.count(), 0)
            self.assertEqual(reopened.preview.extraSelections(), [])
            reopened.list.setCurrentRow(1)
            reopened.list.setCurrentRow(0)
            reopened.excerpts_button.click()
            self.assertEqual(reopened.excerpts_list.count(), 0)

    def test_reads_spine_toc_body_and_images_as_one_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.epub"
            write_epub(path)

            book = read_epub(path)

            self.assertEqual(book.title, "Continuous Reader")
            self.assertEqual(book.language, "en")
            self.assertEqual([entry.title for entry in book.toc], ["Opening", "Second chapter", "Ending"])
            self.assertEqual(book.toc[0].anchor, "chapter-0--opening")
            self.assertLess(book.html.index("Chapter One"), book.html.index("Chapter Two"))
            self.assertIn("Hello <em>reader</em>.", book.html)
            self.assertNotIn("do not render", book.html)
            self.assertEqual(len(book.resources), 1)
            self.assertIn('src="epub-resource:/0"', book.html)
            self.assertEqual([segment.text for segment in book.segments], [
                "Chapter One", "Hello reader.", "Chapter Two", "The end.",
            ])
            translated = book.render({"1": "你好，读者。"})
            self.assertIn("你好，读者。", translated)
            self.assertNotIn("shengji-translation", translated)

    def test_favorite_highlights_follow_reader_lookup_and_keep_scroll_position(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.md").write_text(
                "😀 Reader, reader, R**EA**DER, readers, eReader, Turn the page.\n\n" + "Read on.\n\n" * 80,
                encoding="utf-8",
            )
            write_epub(root / "b.epub")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            context = VocabularyContext(VocabularyStore(root / "vocabulary.sqlite3"), settings)
            context.store.set_favorite("turn the page", True)
            workspace = NotesWorkspace(root, vocabulary=context)
            study = VocabularyWorkspace(context)
            lookup = WordDetailDialog(context, study)
            self.addCleanup(workspace.close)
            self.addCleanup(study.close)
            self.addCleanup(lookup.close)
            self.enterContext(patch.object(lookup.detail, "play_pronunciations"))
            study.register_detail(lookup.detail)
            study.favorite_changed.connect(workspace.refresh_favorite_highlights)
            workspace.word_lookup_requested.connect(lambda word, _point: lookup.open_word(word, None, None, None))
            workspace.resize(960, 520)
            workspace.show()
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            self.app.processEvents()
            scroll = workspace.preview.verticalScrollBar()
            self.assertTrue(workspace.highlight_favorites.isVisible())
            self.assertTrue(workspace.highlight_favorites.isChecked())
            self.assertEqual(workspace.highlight_favorites.text(), "高亮生词")
            self.assertEqual([item.cursor.selectedText() for item in workspace.preview.extraSelections()],
                             ["Turn the page"])

            cursor = workspace.preview.document().find("Reader", options=QTextDocument.FindFlag.FindCaseSensitively)
            cursor.setPosition(cursor.selectionStart() + 1)
            QTest.mouseDClick(workspace.preview.viewport(), Qt.MouseButton.LeftButton,
                             pos=workspace.preview.cursorRect(cursor).center())
            self.assertEqual(lookup.detail.current_word, "Reader")
            self.assertTrue(context.store.is_favorite("Reader"))
            scroll.setValue(scroll.maximum() // 2)
            position = scroll.value()
            self.assertGreater(position, 0)

            self.assertFalse(workspace.preview.textCursor().hasSelection())
            self.assertEqual([item.cursor.selectedText() for item in workspace.preview.extraSelections()],
                             ["Reader", "reader", "READER", "Turn the page"])
            self.assertEqual(scroll.value(), position)
            workspace.highlight_favorites.trigger()
            self.assertEqual(workspace.preview.extraSelections(), [])
            self.assertFalse(workspace.highlight_favorites.isChecked())
            self.assertEqual(scroll.value(), position)
            self.assertFalse(settings.value(NotesWorkspace.HIGHLIGHT_FAVORITES_SETTING, type=bool))
            workspace.highlight_favorites.trigger()
            self.assertEqual(len(workspace.preview.extraSelections()), 4)
            self.assertTrue(workspace.highlight_favorites.isChecked())
            self.assertEqual(scroll.value(), position)

            lookup.detail.favorite_button.click()

            self.assertEqual([item.cursor.selectedText() for item in workspace.preview.extraSelections()],
                             ["Turn the page"])
            self.assertEqual(scroll.value(), position)
            workspace.resize(960, 240)
            workspace.list.setCurrentRow(1)
            self.app.processEvents()
            cursor = workspace.preview.document().find("reader")
            cursor.setPosition(cursor.selectionStart() + 1)
            QTest.mouseDClick(workspace.preview.viewport(), Qt.MouseButton.LeftButton,
                             pos=workspace.preview.cursorRect(cursor).center())
            self.assertEqual(lookup.detail.current_word, "reader")
            self.assertTrue(context.store.is_favorite("reader"))
            scroll.setValue(scroll.maximum() // 2)
            epub_position = scroll.value()
            self.assertGreater(epub_position, 0)
            self.assertFalse(workspace.preview.textCursor().hasSelection())
            self.assertEqual([item.cursor.selectedText() for item in workspace.preview.extraSelections()], ["reader"])
            self.assertEqual(scroll.value(), epub_position)
            workspace._toggle_translations()
            self.assertEqual([item.cursor.selectedText() for item in workspace.preview.extraSelections()], ["reader"])
            epub_position = scroll.value()
            lookup.detail.favorite_button.click()
            self.assertEqual(workspace.preview.extraSelections(), [])
            self.assertEqual(scroll.value(), epub_position)

            with patch.object(context.store, "favorite_words_by_recency",
                              wraps=context.store.favorite_words_by_recency) as read_favorites:
                lookup.detail.favorite_button.click()
                self.assertEqual([item.cursor.selectedText() for item in workspace.preview.extraSelections()],
                                 ["reader"])
                lookup.detail.favorite_button.click()
                self.assertEqual(workspace.preview.extraSelections(), [])
                self.assertEqual(read_favorites.call_count, 2)
            self.assertEqual(scroll.value(), epub_position)

    def test_double_clicking_an_english_word_requests_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            preview = NotesPreview(Path(directory))
            self.addCleanup(preview.close)
            preview.setPlainText("Hello reader.")
            preview.resize(400, 200)
            preview.show()
            self.app.processEvents()
            cursor = preview.document().find("reader")
            cursor.setPosition(cursor.selectionStart() + 2)
            position = preview.cursorRect(cursor).center()
            requests = []
            preview.word_lookup_requested.connect(lambda word, point: requests.append((word, point)))

            QTest.mouseDClick(preview.viewport(), Qt.MouseButton.LeftButton, pos=position)
            self.app.processEvents()

            self.assertEqual(requests[0][0], "reader")
            self.assertIsInstance(requests[0][1], QPoint)

    def test_markdown_double_click_requests_lookup_from_the_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "note.md").write_text("A **lucid** explanation.", encoding="utf-8")
            workspace = NotesWorkspace(root)
            self.addCleanup(workspace.close)
            workspace.resize(800, 500)
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            workspace.show()
            self.app.processEvents()

            preview = workspace.preview
            cursor = preview.document().find("lucid")
            cursor.setPosition(cursor.selectionStart() + 2)
            position = preview.cursorRect(cursor).center()
            requests = []
            workspace.word_lookup_requested.connect(lambda word, point: requests.append((word, point)))
            QTest.mouseDClick(preview.viewport(), Qt.MouseButton.LeftButton, pos=position)

            self.assertEqual(requests, [("lucid", preview.viewport().mapToGlobal(position))])

    def test_markdown_reader_renders_semantic_elements_and_hides_front_matter(self):
        rendered = _render_markdown("""---
title: Reading note
---
# Reading note

Text with `inline code`.

> A quotation.

| Word | Meaning |
| --- | --- |
| lucid | clear |
""")

        self.assertNotIn("title: Reading note", rendered)
        self.assertIn("<h1>Reading note</h1>", rendered)
        self.assertIn("<code>inline code</code>", rendered)
        self.assertIn("<blockquote>", rendered)
        self.assertIn("<table>", rendered)
        self.assertIn("font-size: 15px", rendered)

    def test_markdown_reader_limits_long_lines_without_affecting_epub(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            note = root / "note.md"
            preview = NotesPreview(root)
            self.addCleanup(preview.close)
            preview.setFrameShape(NotesPreview.Shape.NoFrame)
            preview.resize(1200, 700)
            preview.set_markdown("# Note\n\nReadable text.", note)
            preview.show()
            self.app.processEvents()

            self.assertEqual(preview.viewport().width(), 1000)
            preview.resize(1201, 700)
            self.app.processEvents()
            self.assertLessEqual(preview.viewport().width(), 1000)

            write_epub(root / "book.epub")
            preview.set_epub(read_epub(root / "book.epub"))
            self.app.processEvents()
            self.assertGreater(preview.viewport().width(), 1000)

    def test_epub_cover_fits_initial_viewport_and_refits_on_resize(self):
        image = QImage(900, 1200, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        buffer = QBuffer()
        self.assertTrue(buffer.open(QIODevice.OpenModeFlag.WriteOnly))
        self.assertTrue(image.save(buffer, "PNG"))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "book.epub"
            write_epub(path, cover=bytes(buffer.data()))
            preview = NotesPreview(root)
            self.addCleanup(preview.close)
            preview.resize(600, 500)
            preview.set_epub(read_epub(path))
            preview.show()

            def cover_width():
                self.app.processEvents()
                self.assertEqual(preview.horizontalScrollBar().maximum(), 0)
                block = preview.document().begin()
                while block.isValid():
                    if block.text().strip() == "\ufffc":
                        self.assertTrue(block.blockFormat().alignment() & Qt.AlignmentFlag.AlignHCenter)
                        return block.layout().lineAt(0).naturalTextWidth()
                    block = block.next()
                self.fail("Cover image was not rendered")

            initial_width = cover_width()
            self.assertGreater(initial_width, 200)
            preview.resize(430, 500)
            self.assertLess(cover_width(), initial_width)
            preview.resize(1300, 500)
            self.assertAlmostEqual(cover_width(), image.width(), delta=5)

    def test_workspace_hides_front_matter_and_duplicate_markdown_title(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "听写.md").write_text(
                "---\ntags: [English]\n---\n# 听写\n\n今天的例句。", encoding="utf-8",
            )
            workspace = NotesWorkspace(root)
            workspace.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.addCleanup(self.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)
            self.addCleanup(workspace.close)

            workspace.refresh()
            workspace.list.setCurrentRow(0)
            self.app.processEvents()

            self.assertNotIn("tags:", workspace.preview.toPlainText())
            self.assertIn("今天的例句。", workspace.preview.toPlainText())
            self.assertTrue(workspace.title.isHidden())

    def test_rejects_non_epub_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.epub"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("hello.txt", "not an epub")
            with self.assertRaisesRegex(EPUBError, "必要的内容文件"):
                read_epub(path)

    def test_notes_workspace_opens_epub_and_exposes_contents_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_epub(root / "book.epub")
            workspace = NotesWorkspace(root)
            workspace.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.addCleanup(self.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)
            self.addCleanup(workspace.close)

            workspace.resize(900, 240)
            workspace.show()
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            self.app.processEvents()

            self.assertEqual(workspace.title.text(), "Continuous Reader")
            self.assertIn("Chapter One", workspace.preview.toPlainText())
            self.assertIn("Chapter Two", workspace.preview.toPlainText())
            tree = workspace.contents_tree
            self.assertEqual(
                [tree.topLevelItem(row).text(0) for row in range(tree.topLevelItemCount())],
                ["Opening", "Second chapter", "Ending"],
            )
            self.assertTrue(workspace.contents.isVisible())
            scroll = workspace.preview.verticalScrollBar()
            for row in (1, 2):
                with self.subTest(target=tree.topLevelItem(row).text(0)):
                    scroll.setValue(0)
                    target = tree.topLevelItem(row)
                    QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=tree.visualItemRect(target).center())
                    self.assertGreater(scroll.value(), 0)
            requests = []
            workspace.word_lookup_requested.connect(lambda word, point: requests.append((word, point)))
            workspace.preview.word_lookup_requested.emit("reader", QPoint(10, 20))
            self.assertEqual(requests, [("reader", QPoint(10, 20))])

    def test_find_in_notes_navigates_rendered_text_without_clearing_favorites(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.md").write_text("# Reader\n\n你好 **reader**.\n\n" + "Line\n\n" * 60 + "Reader.", encoding="utf-8")
            write_epub(root / "book.epub")
            workspace = NotesWorkspace(root)
            workspace.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.addCleanup(self.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)
            self.addCleanup(workspace.close)
            workspace.resize(950, 350)
            workspace.show()
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            workspace.preview.set_favorite_highlights(["你好"])
            workspace.preview.setFocus()
            self.app.processEvents()

            QTest.keyClick(workspace.preview, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            self.assertTrue(workspace.find_input.hasFocus())
            workspace.find_input.setText("READER")
            QTest.keyClick(workspace.find_input, Qt.Key.Key_Return)
            self.assertEqual(workspace.find_count.text(), "1 / 3")
            self.assertEqual([selection.cursor.selectedText() for selection in workspace.preview.extraSelections()],
                             ["你好", "Reader"])
            QTest.keyClick(workspace.find_input, Qt.Key.Key_Return)
            self.assertEqual(workspace.find_count.text(), "2 / 3")
            selections = workspace.preview.extraSelections()
            self.assertEqual(selections[-1].cursor.selectedText(), "reader")
            for _ in range(2):
                QTest.keyClick(workspace.find_input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
            self.assertEqual(workspace.find_count.text(), "3 / 3")
            scroll = workspace.preview.verticalScrollBar()
            self.assertGreater(scroll.value(), 0)
            position = scroll.value()
            QTest.keyClick(workspace.find_input, Qt.Key.Key_Escape)
            self.assertTrue(workspace.find_bar.isHidden())
            self.assertEqual([selection.cursor.selectedText() for selection in workspace.preview.extraSelections()], ["你好"])
            self.assertEqual(scroll.value(), min(position, scroll.maximum()))

            workspace.list.setCurrentRow(1)
            workspace.find_button.click()
            workspace.find_input.setText("chapter")
            QTest.keyClick(workspace.find_input, Qt.Key.Key_Return)
            workspace.find_next.click()
            self.assertEqual(workspace.find_count.text(), "2 / 2")
            selections = workspace.preview.extraSelections()
            self.assertEqual(selections[-1].cursor.selectedText(), "Chapter")
            workspace.find_input.setText("not found")
            QTest.keyClick(workspace.find_input, Qt.Key.Key_Return)
            self.assertEqual(workspace.find_count.text(), "无匹配")
            self.assertFalse(workspace.find_next.isEnabled())
            workspace.list.setCurrentRow(0)
            self.assertTrue(workspace.find_bar.isHidden())
            self.assertEqual(workspace.find_input.text(), "")

    def test_markdown_outline_is_nested_clickable_and_collapsible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "note.md").write_text(
                "### *Start*\n\n"
                + "Paragraph.\n\n" * 55
                + "##### `Details`\n\n"
                + "Paragraph.\n\n" * 55
                + "## Finish\n\nParagraph.",
                encoding="utf-8",
            )
            (root / "plain.md").write_text("No headings here.", encoding="utf-8")
            workspace = NotesWorkspace(root)
            self.addCleanup(workspace.close)
            workspace.resize(900, 500)
            workspace.refresh()
            workspace.list.setCurrentRow(0)
            workspace.show()
            self.app.processEvents()

            tree = workspace.contents_tree
            self.assertTrue(tree.isVisible())
            self.assertEqual(tree.topLevelItemCount(), 2)
            start = tree.topLevelItem(0)
            self.assertEqual(start.text(0), "Start")
            self.assertEqual(start.child(0).text(0), "Details")
            self.assertTrue(start.isExpanded())
            position = tree.visualItemRect(start.child(0)).center()
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=position)
            scroll = workspace.preview.verticalScrollBar()
            self.assertGreater(scroll.value(), 0)
            self.assertLess(scroll.value(), scroll.maximum())

            workspace.more_button.click()
            self.assertTrue(workspace.more_menu.isVisible())
            self.assertEqual(workspace.contents.text(), "收起目录")
            QTest.mouseClick(workspace.more_menu, Qt.MouseButton.LeftButton,
                             pos=workspace.more_menu.actionGeometry(workspace.contents).center())
            self.assertTrue(tree.isHidden())
            self.assertEqual(workspace.contents.text(), "展开目录")
            workspace.contents.trigger()
            self.assertTrue(tree.isVisible())
            workspace.list.setCurrentRow(1)
            self.assertFalse(workspace.contents.isVisible())
            self.assertTrue(tree.isHidden())
            self.assertEqual([action.text() for action in workspace.more_menu.actions()
                              if action.isVisible() and not action.isSeparator()], ["用系统应用打开"])
            with patch("desktop_notes.QDesktopServices.openUrl", return_value=True) as open_url:
                workspace.open_file.trigger()
            self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), root / "plain.md")

    def test_book_translation_caches_batches_and_continues_missing_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_epub(root / "book.epub")
            workspace = NotesWorkspace(root)
            workspace.translation_cache = TranslationCache(root / "cache")
            workspace.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.addCleanup(self.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)
            self.addCleanup(workspace.close)

            with patch("desktop_notes.mac_translation_supported", return_value=True):
                workspace.refresh()
                workspace.list.setCurrentRow(0)
                with patch.object(workspace.mac_translation, "start") as start:
                    workspace.translate_book.click()
                request = start.call_args.args[0]
                self.assertEqual(len(request["segments"]), 4)
                self.assertEqual(workspace.translate_book.text(), "取消翻译")

                workspace._receive_translation_batch({"0": "第一章", "1": "你好，读者。"})
                cache_path = workspace._book_translation_path
                self.assertIsNotNone(cache_path)
                self.assertEqual(workspace.translation_cache.read(cache_path), {
                    "0": "第一章", "1": "你好，读者。",
                })
                self.assertIn("你好，读者。", workspace.preview.toPlainText())
                workspace._finish_translation("已取消翻译。")
                self.assertEqual(workspace.translate_book.text(), "继续翻译")
                self.assertEqual(workspace.translation_status.text(), "已取消翻译。")

                workspace._select(None)
                workspace._select(workspace.list.item(0))
                self.assertIn("你好，读者。", workspace.preview.toPlainText())
                self.assertTrue(workspace.toggle_translations.isVisible())
                workspace.toggle_translations.trigger()
                self.assertNotIn("你好，读者。", workspace.preview.toPlainText())
                self.assertEqual(workspace.toggle_translations.text(), "显示译文")
                workspace.toggle_translations.trigger()

                with patch.object(workspace.mac_translation, "start") as resume:
                    workspace.translate_book.click()
                remaining = resume.call_args.args[0]["segments"]
                self.assertEqual([item["index"] for item in remaining], [2, 3])

                with patch.object(workspace.mac_translation, "cancel") as cancel:
                    workspace.translate_book.click()
                cancel.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
