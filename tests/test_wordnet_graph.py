import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree.ElementTree import ParseError

from wordnet_graph import WordNetGraph, _study_index, build_index


FIXTURE = b"""<LexicalResource><Lexicon>
<LexicalEntry id="bank"><Lemma writtenForm="bank" partOfSpeech="n"/>
  <Sense id="bank-river" synset="shore"/>
  <Sense id="bank-finance" synset="finance">
    <SenseRelation relType="derivation" target="banking-sense"/>
  </Sense>
</LexicalEntry>
<LexicalEntry id="riverbank"><Lemma writtenForm="riverbank" partOfSpeech="n"/>
  <Sense id="riverbank-sense" synset="shore"/>
</LexicalEntry>
<LexicalEntry id="banking"><Lemma writtenForm="banking" partOfSpeech="n"/>
  <Sense id="banking-sense" synset="activity"/>
</LexicalEntry>
<LexicalEntry id="financial-institution"><Lemma writtenForm="financial institution" partOfSpeech="n"/>
  <Sense id="financial-institution-sense" synset="finance"/>
</LexicalEntry>
<LexicalEntry id="rich"><Lemma writtenForm="rich" partOfSpeech="a"/>
  <Sense id="rich-sense" synset="wealthy">
    <SenseRelation relType="antonym" target="poor-sense"/>
  </Sense>
</LexicalEntry>
<LexicalEntry id="poor"><Lemma writtenForm="poor" partOfSpeech="a"/>
  <Sense id="poor-sense" synset="impoverished"/>
</LexicalEntry>
<LexicalEntry id="affluent"><Lemma writtenForm="affluent" partOfSpeech="a"/>
  <Sense id="affluent-sense" synset="well-off"/>
</LexicalEntry>
<Synset id="shore" ili="i300"><Definition>sloping land beside water</Definition></Synset>
<Synset id="finance" ili="i400"><Definition>a financial institution</Definition></Synset>
<Synset id="activity"><Definition>conducting business with a bank</Definition></Synset>
<Synset id="wealthy"><Definition>having considerable wealth</Definition>
  <SynsetRelation relType="similar" target="well-off"/>
</Synset>
<Synset id="impoverished"><Definition>having little money</Definition></Synset>
<Synset id="well-off"><Definition>in fortunate circumstances financially</Definition></Synset>
</Lexicon></LexicalResource>"""

CHINESE_FIXTURE = """<LexicalResource><Lexicon>
<LexicalEntry id="shore-lemma"><Lemma writtenForm="河岸" partOfSpeech="n"/>
  <Sense id="shore-sense" synset="cmn-shore"/>
</LexicalEntry>
<Synset id="cmn-shore" ili="i300"/>
<Synset id="cmn-finance" ili="i400"><Definition>办理存款和贷款的金融机构</Definition></Synset>
</Lexicon></LexicalResource>"""


class WordNetGraphTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.source = Path(temp) / "wordnet.xml.gz"
        self.source.write_bytes(gzip.compress(FIXTURE))
        self.destination = Path(temp) / "graph.sqlite3"
        build_index(self.source, self.destination)
        self.graph = WordNetGraph(self.destination)

    def test_senses_keep_relations_separate_and_links_work_both_ways(self):
        self.assertEqual(self.graph.senses(" BANK "), [
            ("bank-river", "n", "sloping land beside water"),
            ("bank-finance", "n", "a financial institution"),
        ])
        self.assertEqual(self.graph.relations("bank-river"), {
            "synonym": [("riverbank", "riverbank-sense", "sloping land beside water")],
        })
        self.assertEqual(self.graph.relations("bank-finance"), {
            "derivation": [("banking", "banking-sense", "conducting business with a bank")],
            "phrase": [("financial institution", "financial-institution-sense", "a financial institution")],
        })
        self.assertEqual(self.graph.relations("banking-sense"), {
            "derivation": [("bank", "bank-finance", "a financial institution")],
        })
        self.assertEqual(self.graph.relations("poor-sense"), {
            "antonym": [("rich", "rich-sense", "having considerable wealth")],
        })
        self.assertEqual(self.graph.relations("affluent-sense"), {
            "similar": [("rich", "rich-sense", "having considerable wealth")],
        })
        self.assertEqual(self.graph.senses("missing"), [])

    def test_chinese_gloss_uses_target_ili_and_falls_back_to_english(self):
        chinese = self.source.parent / "cow.xml"
        chinese.write_text(CHINESE_FIXTURE, encoding="utf-8")
        build_index(self.source, self.destination, chinese=chinese)
        self.assertEqual(self.graph.relations("bank-river"), {
            "synonym": [("riverbank", "riverbank-sense", "河岸")],
        })
        self.assertEqual(self.graph.relations("banking-sense"), {
            "derivation": [("bank", "bank-finance", "办理存款和贷款的金融机构")],
        })
        self.assertEqual(self.graph.relations("bank-finance")["derivation"], [
            ("banking", "banking-sense", "conducting business with a bank"),
        ])

    def test_invalid_source_preserves_existing_index(self):
        self.source.write_bytes(gzip.compress(b"<LexicalResource>"))
        with self.assertRaises(ParseError):
            build_index(self.source, self.destination)
        self.assertEqual(len(self.graph.senses("bank")), 2)

    def test_study_collocation_is_limited_to_its_sense_and_resolves_in_lookup(self):
        study = self.source.parent / "study.json"
        source = "https://example.com/usage"
        study.write_text(json.dumps({"bank": {
            "sense": "bank-finance",
            "source": source,
            "collocations": {"bank branch": "银行分行"},
        }}), encoding="utf-8")
        _study_index.cache_clear()
        self.addCleanup(_study_index.cache_clear)
        with patch("wordnet_graph.STUDY_DATA", study):
            self.assertEqual(self.graph.study_sense(" BANK "), "bank-finance")
            self.assertNotIn("collocation", self.graph.relations("bank-river"))
            word, target, gloss = self.graph.relations("bank-finance")["collocation"][0]
            self.assertEqual(self.graph.senses(word), [(target, "phrase", gloss)])
            self.assertEqual(self.graph.study_sources(target), [source])
