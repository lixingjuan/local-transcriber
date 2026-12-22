"""Import the indexed EuDic etymology layout into a local lookup database."""

from contextlib import closing
from hashlib import sha256
import mmap
import os
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import zlib

from eudic_wordmap import _read_block, _ZLIB_HEADER
from word_utils import word_key


BLOCK = 16384
ROW = struct.Struct("<IQI")
HTML_ENTRY = re.compile(rb"<(?:link|div|p|html|span|table)\b", re.I)
RESOURCE = struct.Struct("<QIQI")


def resources(data, db, lower_bound):
    """The trailing directory stores absolute ranges for resource names and data."""
    pos = len(data) - RESOURCE.size
    while pos >= lower_bound:
        name, length, start, size = RESOURCE.unpack_from(data, pos)
        if not (lower_bound <= start < start + size <= name < name + length <= pos):
            break
        filename = data[name:name + length].decode("utf8")
        if filename.lower().endswith((".css", ".png", ".jpg", ".jpeg", ".gif", ".webp")):
            db.execute("INSERT OR REPLACE INTO resources VALUES (?,?)", (filename, data[start:start + size]))
        pos -= RESOURCE.size


class EtymologyDictionary:
    def __init__(self, path):
        self.path = Path(path)
        with closing(sqlite3.connect(self.path)) as db:
            self.title, = db.execute("SELECT title FROM metadata").fetchone()

    @classmethod
    def import_file(cls, source, directory, title):
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (sha256(os.fsencode(source.resolve())).hexdigest() + ".sqlite")
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            stage = Path(tmp.name)
        try:
            with source.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                with closing(sqlite3.connect(stage)) as db, db:
                    cls._build(data, db, title)
            stage.replace(target)
        finally:
            stage.unlink(missing_ok=True)
        return cls(target)

    @staticmethod
    def _build(data, db, title):
        for match in _ZLIB_HEADER.finditer(data):
            block = _read_block(data, match.start())
            if block and HTML_ENTRY.search(block[0]):
                pos = match.start()
                break
        else:
            raise ValueError("未识别出支持的欧路 HTML 词典。")
        db.executescript("""
            CREATE TABLE blocks (id INTEGER PRIMARY KEY, payload BLOB);
            CREATE TABLE entries (word TEXT, start INTEGER, size INTEGER);
            CREATE TABLE resources (name TEXT PRIMARY KEY, payload BLOB);
            CREATE TABLE metadata (title TEXT);
        """)
        total = 0
        while block:
            body, end = block
            db.execute("INSERT INTO blocks VALUES (?, ?)", (total // BLOCK, data[pos:end]))
            total += len(body)
            pos = end
            block = _read_block(data, pos)
            if block and len(body) != BLOCK:
                raise ValueError("词典数据块大小不一致。")
        rows = []
        previous = -1
        while pos + ROW.size <= len(data):
            offset, start, size = ROW.unpack_from(data, pos)
            # Empty records may share a name offset with the next entry.
            if start + size > total or offset < previous:
                break
            if rows and offset == previous and rows[-1][2] != 0:
                break
            rows.append((offset, start, size))
            pos += ROW.size
            previous = offset
        if not rows or rows[0][0] != 0 or pos + 8 > len(data):
            raise ValueError("词典索引无法读取。")
        names_size, = struct.unpack_from("<Q", data, pos)
        pos += 8
        if names_size <= previous or pos + names_size > len(data):
            raise ValueError("词典索引不完整。")
        for index, (offset, start, size) in enumerate(rows):
            end = rows[index + 1][0] if index + 1 < len(rows) else names_size
            if size == 0:
                continue
            word = data[pos + offset:pos + end].decode("utf-8")
            db.execute("INSERT INTO entries VALUES (?, ?, ?)", (word_key(word), start, size))
        resources(data, db, pos + names_size)
        db.execute("CREATE INDEX lookup ON entries(word)")
        db.execute("INSERT INTO metadata VALUES (?)", (title,))

    def lookup(self, word):
        with closing(sqlite3.connect(self.path)) as db:
            sections = []
            for start, size in db.execute("SELECT start,size FROM entries WHERE word=?", (word_key(word),)):
                blocks = db.execute("SELECT payload FROM blocks WHERE id BETWEEN ? AND ? ORDER BY id",
                                    (start // BLOCK, (start + size - 1) // BLOCK))
                data = b"".join(zlib.decompress(payload) for payload, in blocks)
                offset = start % BLOCK
                sections.append(data[offset:offset + size].decode("utf-8", errors="replace"))
            return "<br>".join(sections)

    def assets(self):
        with closing(sqlite3.connect(self.path)) as db:
            return dict(db.execute("SELECT name,payload FROM resources"))
