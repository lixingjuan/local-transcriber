import base64
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from desktop_epub import EPUBError, read_epub
from desktop_notes import NotesWorkspace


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
                <dc:title>Continuous Reader</dc:title>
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
            self.assertEqual([entry.title for entry in book.toc], ["Opening", "Ending"])
            self.assertEqual(book.toc[0].anchor, "chapter-0--opening")
            self.assertLess(book.html.index("Chapter One"), book.html.index("Chapter Two"))
            self.assertIn("Hello <em>reader</em>.", book.html)
            self.assertNotIn("do not render", book.html)
            self.assertEqual(len(book.resources), 1)
            self.assertIn('src="epub-resource:/0"', book.html)

    def test_rejects_non_epub_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.epub"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("hello.txt", "not an epub")
            with self.assertRaisesRegex(EPUBError, "必要的内容文件"):
                read_epub(path)

    def test_notes_workspace_opens_epub_and_exposes_contents_menu(self):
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
            self.assertEqual([action.text() for action in workspace.contents_menu.actions()], ["Opening", "Ending"])
            self.assertFalse(workspace.contents.isHidden())


if __name__ == "__main__":
    unittest.main()
