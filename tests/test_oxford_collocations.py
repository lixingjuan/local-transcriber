import sqlite3
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from collocation_service import CollocationService
from dictionary_registry import DictionaryRegistry
from mdict_reader import MdxFormatError, MdxReader
from oxford_collocations import (
    OxfordCollocationProvider, import_oxford_mdx, parse_oxford_collocation,
)
from vocabulary_store import VocabularyStore


def compressed(payload):
    return b"\x02\x00\x00\x00" + struct.pack(">I", zlib.adler32(payload) & 0xFFFFFFFF) + zlib.compress(payload)


def write_mdx(path, entries):
    header_text = (
        '<Dictionary GeneratedByEngineVersion="2.0" RequiredEngineVersion="2.0" '
        'Encrypted="No" Encoding="UTF-8" Format="Html" />'
    )
    header = header_text.encode("utf-16le") + b"\x00\x00"
    record_payload = b""
    key_payload = b""
    for key, value in entries:
        key_payload += struct.pack(">Q", len(record_payload)) + key.encode() + b"\x00"
        record_payload += value.encode()
    key_block = compressed(key_payload)
    first, last = entries[0][0].encode(), entries[-1][0].encode()
    key_info_payload = (
        struct.pack(">QH", len(entries), len(first)) + first + b"\x00"
        + struct.pack(">H", len(last)) + last + b"\x00"
        + struct.pack(">QQ", len(key_block), len(key_payload))
    )
    key_info = compressed(key_info_payload)
    key_header = struct.pack(
        ">QQQQQ", 1, len(entries), len(key_info_payload), len(key_info), len(key_block),
    )
    record_block = compressed(record_payload)
    record_header = struct.pack(">QQQQ", 1, len(entries), 16, len(record_block))
    path.write_bytes(
        struct.pack(">I", len(header)) + header + struct.pack("<I", zlib.adler32(header) & 0xFFFFFFFF)
        + key_header + struct.pack(">I", zlib.adler32(key_header) & 0xFFFFFFFF)
        + key_info + key_block
        + record_header + struct.pack(">QQ", len(record_block), len(record_payload)) + record_block
    )


CUSTOM = """<entry><h>{phrase}</h><d><chn1>{translation}</chn1></d>
<sl-g-blk sl="adj-custom"><sl-g-head>ADJECTIVE + <sl-g-hw>{headword}</sl-g-hw></sl-g-head>
<cl><a href="entry://{headword}">{headword}</a> noun¹</cl></sl-g-blk></entry>
<div class="entry-id">{record_id}</div>"""


class OxfordCollocationTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)

    def test_reads_unencrypted_zlib_mdx_two(self):
        path = self.root / "sample.mdx"
        entries = [("alpha", "first"), ("beta phrase", "second")]
        write_mdx(path, entries)

        reader = MdxReader(path)

        self.assertEqual(len(reader), 2)
        self.assertEqual(list(reader.items()), entries)

    def test_rejects_a_corrupt_mdx_header(self):
        path = self.root / "broken.mdx"
        write_mdx(path, [("alpha", "first")])
        payload = bytearray(path.read_bytes())
        payload[10] ^= 1
        path.write_bytes(payload)

        with self.assertRaisesRegex(MdxFormatError, "校验失败"):
            MdxReader(path)

    def test_parses_expanded_collocation_entry(self):
        source = CUSTOM.format(
            phrase="rigid structure", translation="坚固的结构", headword="structure", record_id="42",
        )

        item = parse_oxford_collocation("rigid structure", source)

        self.assertEqual(item.text, "rigid structure")
        self.assertEqual(item.translation, "坚固的结构")
        self.assertEqual(item.primary_headword, "structure")
        self.assertEqual(item.sense_label, "noun¹")
        self.assertEqual(item.pattern, "adj")
        self.assertEqual(item.pattern_label, "ADJECTIVE + structure")
        self.assertEqual(item.source_record_id, "42")

    def test_imports_atomically_and_supports_headword_exact_and_prefix_queries(self):
        mdx = self.root / "sample.mdx"
        destination = self.root / "dictionary.sqlite"
        rigid = CUSTOM.format(
            phrase="rigid structure", translation="坚固的结构", headword="structure", record_id="1",
        )
        stable = CUSTOM.format(
            phrase="stable structure", translation="稳定结构", headword="structure", record_id="2",
        )
        write_mdx(mdx, [
            ("rigid structure", rigid),
            ("rigid structure", rigid),
            ("stable structure", stable),
            ("structure", "<entry><h>structure</h><d>ordinary article</d></entry>"),
        ])

        report = import_oxford_mdx(mdx, destination, "测试搭配词典")
        provider = OxfordCollocationProvider(destination)

        self.assertEqual((report.records, report.collocations, report.skipped, report.duplicates), (4, 2, 1, 1))
        self.assertEqual(report.headwords, 1)
        self.assertEqual(provider.headwords(), {"structure"})
        self.assertEqual([item.text for item in provider.load("structure").items], [
            "rigid structure", "stable structure",
        ])
        exact, = provider.exact("RIGID   STRUCTURE")
        self.assertEqual((exact.primary_headword, exact.translation), ("structure", "坚固的结构"))
        self.assertEqual([item.text for item in provider.search("rigid").items], ["rigid structure"])
        with sqlite3.connect(destination) as db:
            self.assertEqual(dict(db.execute("SELECT key,value FROM metadata"))["kind"], "collocation")

    def test_registry_discovers_and_enables_or_hides_imported_provider(self):
        directory = self.root / "dictionaries"
        directory.mkdir()
        mdx = self.root / "sample.mdx"
        cache = directory / "sample.collocations.sqlite"
        entry = CUSTOM.format(
            phrase="rigid structure", translation="坚固的结构", headword="structure", record_id="1",
        )
        write_mdx(mdx, [("rigid structure", entry)])
        import_oxford_mdx(mdx, cache, "测试搭配词典")
        store = VocabularyStore(self.root / "vocabulary.sqlite3")
        service = CollocationService(store, [])

        registry = DictionaryRegistry(directory, service)

        descriptor, = registry.descriptors()
        self.assertEqual((descriptor.id, descriptor.title, descriptor.kind), (
            cache.name, "测试搭配词典", "collocation",
        ))
        self.assertEqual([item.text for item in service.for_word("structure").items], ["rigid structure"])
        registry.set_hidden({cache.name})
        self.assertEqual(service.for_word("structure").items, ())
        registry.set_hidden(set())
        self.assertEqual([item.text for item in service.for_word("structure").items], ["rigid structure"])


if __name__ == "__main__":
    unittest.main()
