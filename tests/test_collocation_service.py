import tempfile
import unittest
from pathlib import Path

from collocation_service import (
    CollocationItem, CollocationService, PersonalCollocationProvider, ProviderResult,
)
from vocabulary_store import VocabularyStore


class FakeProvider:
    def __init__(self, items=(), *, words=None, error="", unavailable=""):
        self.items = tuple(items)
        self.words = words
        self.error = error
        self.unavailable = unavailable

    def load(self, word, sense_id=None):
        return ProviderResult(self.items, self.error, self.unavailable)

    def headwords(self):
        return self.words

    def search(self, query, limit):
        return ProviderResult(tuple(item for item in self.items if item.text.casefold().startswith(query))[:limit])

    def search_headwords(self, query, limit):
        from collocation_service import CollocationHeadword
        return [
            CollocationHeadword(word, "fake", "测试词典")
            for word in sorted(self.words or ()) if word.startswith(query)
        ][:limit]


class CollocationServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")

    def test_personal_entry_overrides_text_but_inherits_dictionary_content(self):
        self.store.save_personal_collocation("decision", "make a decision")
        shared = CollocationItem(
            "Make a Decision", "作出决定", example="We need to make a decision.",
            example_translation="我们需要作出决定。", sources=("dictionary",),
            meaning_en="choose something", source_id="shared",
        )
        service = CollocationService(self.store, [
            PersonalCollocationProvider(self.store), FakeProvider([shared]),
        ])

        result = service.for_word("decision")

        self.assertEqual(len(result.items), 1)
        item = result.items[0]
        self.assertEqual(item.text, "make a decision")
        self.assertEqual(item.translation, "作出决定")
        self.assertEqual(item.example, "We need to make a decision.")
        self.assertEqual(item.sources, ("dictionary",))
        self.assertIsNotNone(item.personal_id)

    def test_provider_order_selects_preferred_fields_and_merges_missing_content(self):
        preferred = CollocationItem(
            "maintain contact", "保持联系", source_id="curated", targets=("contact",),
        )
        supplement = CollocationItem(
            "Maintain Contact", "继续联系", pattern="verb_noun",
            example="We maintain contact.", source_id="oxford", targets=("maintain",),
        )
        service = CollocationService(self.store, [
            FakeProvider([preferred]), FakeProvider([supplement]),
        ])

        item, = service.for_word("contact").items

        self.assertEqual(item.translation, "保持联系")
        self.assertEqual(item.pattern, "verb_noun")
        self.assertEqual(item.example, "We maintain contact.")
        self.assertEqual(item.targets, ("contact", "maintain"))
        self.assertEqual(item.source_id, "curated")

    def test_saved_translation_fills_only_missing_dictionary_translation(self):
        self.store.save_collocation_translations({"rigid structure": "刚性结构"})
        service = CollocationService(self.store, [FakeProvider([
            CollocationItem("rigid structure"),
            CollocationItem("stable structure", "稳定结构"),
        ])])

        result = service.for_word("structure")

        self.assertEqual([item.translation for item in result.items], ["刚性结构", "稳定结构"])
        self.assertEqual(result.missing_translations, ())

    def test_unavailable_provider_is_reported_only_when_no_provider_has_content(self):
        unavailable = FakeProvider(unavailable="搭配词典尚未安装。")
        empty = CollocationService(self.store, [unavailable]).for_word("structure")
        available = CollocationService(self.store, [
            unavailable, FakeProvider([CollocationItem("rigid structure")]),
        ]).for_word("structure")

        self.assertEqual(empty.errors, ("搭配词典尚未安装。",))
        self.assertEqual(available.errors, ())
        self.assertEqual(available.missing_translations, ("rigid structure",))

    def test_headwords_are_unioned_across_available_providers(self):
        service = CollocationService(self.store, [
            FakeProvider(words={"decision"}), FakeProvider(words=None),
            FakeProvider(words={"structure"}),
        ])

        self.assertEqual(service.headwords(), {"decision", "structure"})


if __name__ == "__main__":
    unittest.main()
