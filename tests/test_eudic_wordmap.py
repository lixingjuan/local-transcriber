import json
import tempfile
import unittest
import zlib
from pathlib import Path

from eudic_wordmap import EudicWordMap


class EudicWordMapTests(unittest.TestCase):
    def test_reads_senses_and_nodes_across_a_split_utf8_sequence(self):
        record = {"w": "personality", "s": [
            {"p": "n.", "l": "性格", "n": [
                ["character", "性格", "near", "n.", "character"],
                ["personal", "个人的", "family", "adj.", "personal"],
                ["strong personality", "强烈的个性", "phrases", "phr.", "strong personality"],
            ]},
            {"p": "n.", "l": "名人", "n": []},
        ]}
        entry = b'<script type="application/json" class="wm-data">' + json.dumps(
            record, ensure_ascii=False
        ).encode() + b"</script>"
        cut = entry.index("性".encode()) + 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wordmap.eudic"
            path.write_bytes(b"test header" + zlib.compress(entry[:cut]) + zlib.compress(entry[cut:]))
            graph = EudicWordMap(path)
            self.assertEqual(graph.word_count(), 1)
            senses = graph.senses("Personality")
            self.assertEqual([sense[2] for sense in senses], ["性格", "名人"])
            relations = graph.relations(senses[0][0])
            self.assertEqual(set(relations), {"similar", "family", "collocation"})
            phrase, target, meaning = relations["collocation"][0]
            self.assertEqual((phrase, graph.target_word(target), meaning),
                             ("strong personality", "strong personality", "强烈的个性"))
            self.assertEqual(graph.senses("absent"), [])
