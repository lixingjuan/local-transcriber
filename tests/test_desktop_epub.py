import base64
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from desktop_epub import EPUBError, read_epub
from desktop_notes import NotesPreview, NotesWorkspace, _render_markdown
from mac_translation import TranslationCache


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def write_epub(path: Path) -> None:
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
                <li><a href="text/two.xhtml">Ending</a></li>
              </ol></nav></body>
            </html>
        """,
        "OPS/text/one.xhtml": """
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <h1 id="opening">Chapter One</h1><p>Hello <em>reader</em>.</p>
              <img src="../images/cover.png" alt="Cover"/><script>do not render</script>
            </body></html>
        """,
        "OPS/text/two.xhtml": """
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
              <h1>Chapter Two</h1><p>The end.</p>
            </body></html>
        """,
        "OPS/images/cover.png": PNG,
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, value in entries.items():
            archive.writestr(name, value.encode() if isinstance(value, str) else value)


class DesktopEPUBTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_reads_spine_toc_body_and_images_as_one_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.epub"
            write_epub(path)

            book = read_epub(path)

            self.assertEqual(book.title, "Continuous Reader")
            self.assertEqual(book.language, "en")
            self.assertEqual([entry.title for entry in book.toc], ["Opening", "Ending"])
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

            workspace.refresh()
            workspace.list.setCurrentRow(0)
            self.app.processEvents()

            self.assertEqual(workspace.title.text(), "Continuous Reader")
            self.assertIn("Chapter One", workspace.preview.toPlainText())
            self.assertIn("Chapter Two", workspace.preview.toPlainText())
            tree = workspace.contents_tree
            self.assertEqual(
                [tree.topLevelItem(row).text(0) for row in range(tree.topLevelItemCount())],
                ["Opening", "Ending"],
            )
            self.assertFalse(workspace.contents.isHidden())
            requests = []
            workspace.word_lookup_requested.connect(lambda word, point: requests.append((word, point)))
            workspace.preview.word_lookup_requested.emit("reader", QPoint(10, 20))
            self.assertEqual(requests, [("reader", QPoint(10, 20))])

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

            workspace.contents.click()
            self.assertTrue(tree.isHidden())
            workspace.contents.click()
            self.assertTrue(tree.isVisible())
            workspace.list.setCurrentRow(1)
            self.assertTrue(workspace.contents.isHidden())
            self.assertTrue(tree.isHidden())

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
                workspace.toggle_translations.click()
                self.assertNotIn("你好，读者。", workspace.preview.toPlainText())
                workspace.toggle_translations.click()

                with patch.object(workspace.mac_translation, "start") as resume:
                    workspace.translate_book.click()
                remaining = resume.call_args.args[0]["segments"]
                self.assertEqual([item["index"] for item in remaining], [2, 3])

                with patch.object(workspace.mac_translation, "cancel") as cancel:
                    workspace.translate_book.click()
                cancel.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
