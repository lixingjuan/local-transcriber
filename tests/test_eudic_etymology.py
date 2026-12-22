import sqlite3
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from eudic_etymology import EtymologyDictionary, ROW


class EudicIndexTests(unittest.TestCase):
    def test_empty_index_record_shares_first_word_offset(self):
        article = b"<div>first word</div>"
        rows = ROW.pack(0, len(article), 0) + ROW.pack(0, 0, len(article))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "sample.eudic"
            source.write_bytes(zlib.compress(article) + rows + struct.pack("<Q", 1) + b"a")
            book = EtymologyDictionary.import_file(source, directory, "Sample")
            self.assertEqual(book.lookup("a"), article.decode())
            with sqlite3.connect(book.path) as db:
                self.assertEqual(db.execute("SELECT word FROM entries").fetchall(), [("a",)])
