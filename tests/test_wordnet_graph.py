import gzip
import json
import tempfile
import unittest
from pathlib import Path
from xml.etree.ElementTree import ParseError

from wordnet_graph import (
    COLLOCATION_DATA, WordNetGraph, build_index, format_collocation_report,
    validate_collocations,
)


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

    def test_search_words_returns_prefix_matches_with_exact_match_first(self):
        self.assertEqual(self.graph.search_words("bank"), ["bank", "banking"])
        self.assertEqual(self.graph.search_words("fin"), ["financial institution"])
        self.assertEqual(self.graph.search_words("   "), [])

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

    def test_collocation_is_stored_separately_and_limited_to_its_sense(self):
        collocations = self.source.parent / "collocations.jsonl"
        source = "https://example.com/usage"
        collocations.write_text(json.dumps({
            "text": "bank branch",
            "translation_zh": "银行分行",
            "pattern_type": "noun_noun",
            "frequency_band": "high",
            "targets": [{
                "lemma": "bank", "sense_source_key": "bank-finance", "role": "head",
            }],
            "examples": [{
                "text_en": "The bank branch closes at five.",
                "translation_zh": "这家银行分行五点关门。",
                "status": "reviewed",
                "source": {
                    "name": "Example", "url": "https://example.com/sentence/1",
                    "record_key": "1",
                },
            }],
            "sources": [{"name": "Usage", "url": source}],
            "status": "reviewed",
        }) + "\n", encoding="utf-8")
        build_index(self.source, self.destination, collocations=collocations)
        graph = WordNetGraph(self.destination)

        self.assertNotIn("collocation", graph.relations("bank-finance"))
        self.assertEqual(graph.collocations("bank", "bank-river"), [])
        self.assertEqual(len(graph.collocations("bank")), 1)
        result = graph.collocations(" BANK ", "bank-finance")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].text, "bank branch")
        self.assertEqual(result[0].translation, "银行分行")
        self.assertEqual(result[0].example, "The bank branch closes at five.")
        self.assertEqual(set(result[0].sources), {source, "https://example.com/sentence/1"})

        matches = graph.search_collocations("bank br")
        self.assertEqual(len(matches), 1)
        headword, match = matches[0]
        self.assertEqual(headword, "bank")
        self.assertEqual(match.text, "bank branch")
        self.assertEqual(match.translation, "银行分行")

    def test_bundled_collocations_pass_structure_validation(self):
        report = validate_collocations(COLLOCATION_DATA)

        self.assertEqual(report.total, 30)
        self.assertEqual(report.headwords, 10)
        self.assertEqual(report.with_translation, 30)
        self.assertEqual(report.with_sense, 30)
        self.assertEqual(report.with_sources, 30)
        self.assertEqual(report.with_examples, 30)
        self.assertEqual(report.with_frequency, 0)
        self.assertEqual(report.with_register, 0)
        self.assertEqual(report.with_license, 0)
        self.assertEqual(report.with_redistributable_source, 0)
        self.assertEqual(report.statuses, (("pilot", 30),))
        self.assertEqual(report.errors, ())
        self.assertIn("搭配数量：30", format_collocation_report(report))

    def test_validation_reports_duplicate_enums_and_unknown_sense(self):
        source = self.source.parent / "invalid-collocations.jsonl"
        valid = {
            "text": "bank branch", "translation_zh": "银行分行",
            "pattern_type": "noun_noun", "status": "reviewed",
            "targets": [{"lemma": "bank", "sense_source_key": "missing-sense"}],
            "sources": [{"name": "Usage", "url": "https://example.com"}],
        }
        invalid = dict(valid, pattern_type="mystery", status="ready")
        published = dict(
            valid, text="bank office", status="published",
            targets=[{"lemma": "bank", "sense_source_key": "bank-finance"}],
        )
        source.write_text(
            "\n".join((json.dumps(valid), json.dumps(invalid), json.dumps(published))) + "\n",
            encoding="utf-8",
        )
        with self.graph._connect() as db:
            report = validate_collocations(source, db)

        messages = {item.message for item in report.errors}
        self.assertTrue(any("不存在的义项" in message for message in messages))
        self.assertTrue(any("重复" in message for message in messages))
        self.assertTrue(any("未知搭配类型" in message for message in messages))
        self.assertTrue(any("未知审核状态" in message for message in messages))
        self.assertTrue(any("published 数据缺少" in message for message in messages))

    def test_published_data_accepts_catalogued_tatoeba_source(self):
        source = self.source.parent / "published-collocations.jsonl"
        source.write_text(json.dumps({
            "text": "bank branch", "translation_zh": "银行分行",
            "pattern_type": "noun_noun", "status": "published",
            "frequency_band": "high", "register": "neutral",
            "targets": [{"lemma": "bank", "sense_source_key": "bank-finance"}],
            "examples": [{
                "text_en": "The bank branch closes at five.",
                "translation_zh": "这家银行分行五点关门。", "status": "reviewed",
                "source": {
                    "source_key": "tatoeba_cc_by",
                    "url": "https://tatoeba.org/en/sentences/show/123",
                    "record_key": "123",
                },
            }],
            "sources": [{
                "source_key": "tatoeba_cc_by",
                "url": "https://tatoeba.org/en/sentences/show/123",
                "record_key": "123",
            }],
        }) + "\n", encoding="utf-8")
        with self.graph._connect() as db:
            report = validate_collocations(source, db)

        self.assertEqual(report.errors, ())
        self.assertEqual(report.with_license, 1)
        self.assertEqual(report.with_redistributable_source, 1)
